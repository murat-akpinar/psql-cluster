#!/usr/bin/env python3
"""Tells a person when the cluster needs one (docs/decisions/011). Runs on every node.

  run    look once a minute; send what lasts to NTFY_URL, and ping HEARTBEAT_URL
  test   send one notification now
  alive  exit 0 when the monitor is running and its alerts get through
  check  look once at everything, one line per group; exit 1 when a line is ✗. Sends nothing
"""
import contextlib
import http.client
import json
import os
import pathlib
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

from cluster import DAY, MAX_LAG, NODES, api, backup_info, backup_problem, backups, clean, newest, output, problems

MINUTE = 60
HOUR = 60 * MINUTE
# A restart during an update is shorter than this; it is also how long a problem must be gone to be over.
LASTS = 3 * MINUTE
# The first backup of a new cluster needs time.
LASTS_FOR = {"backup": HOUR}
REMIND_AFTER = DAY
CHECK_TIMEOUT = 90
HTTP_TIMEOUT = 10
ALIVE_FILE = "/tmp/alive"
ALIVE_FOR = 5 * MINUTE
# ntfy turns a message over 4096 bytes into an attachment.
MAX_MESSAGE = 3500

# Labels of at most 63 characters: Python stops with an error of its own on a longer or an empty one.
HOST = r"(?:[A-Za-z0-9-]{1,63}\.)*[A-Za-z0-9-]{1,63}"
MAX_PORT = 65535

FULL_PERCENT = 80
WAL_WAITS = 15 * MINUTE
LONG_TRANSACTION = HOUR
# Above both freeze limits of PostgreSQL (200 and 400 million): autovacuum does not keep up. Writes stop near 2 billion.
OLD_AGE = 500_000_000
CERTIFICATE_DAYS = 45
DRILL_DAYS = 40

DATA_DISKS = ["/var/lib/postgresql", "/var/lib/etcd"]
BACKUP_DISK = "/backup"
DRILL_FILE = "/drill/drill.json"
CA_FILE = "/certs/ca.crt"
CERTIFICATES = ["/certs/node/node.crt", CA_FILE]
# A service presents the certificate it has read, not the one on the disk. etcd reads the file for every connection.
SERVICES = {5432: "PostgreSQL", 8008: "Patroni", 6432: "PgBouncer"}
OPTIONAL_PORTS = {6432}
# The name of the problem that a check itself failed.
UNKNOWN = "unknown"
# Patroni did not say whose turn it is, so nobody looked. The check "patroni" reports that; here nothing changes.
NOT_ASKED = "not asked"
# Names of what "check" shows although it is no problem. With a space, so that no node has the same name.
FINE = "all well"
NEUTRAL = "no problem"

# No query text and no user data: an alert leaves the cluster (docs/decisions/008).
SERVER = """
SELECT json_build_object(
  'connections', (SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend'),
  'connection_limit', current_setting('max_connections')::int
    - current_setting('superuser_reserved_connections')::int - current_setting('reserved_connections')::int,
  'oldest', (SELECT json_build_object('pid', pid, 'database', datname,
                                      'seconds', extract(epoch FROM clock_timestamp() - xact_start)::bigint)
             FROM pg_stat_activity WHERE backend_type = 'client backend' AND xact_start IS NOT NULL
             ORDER BY xact_start LIMIT 1),
  'checksum_failures', (SELECT coalesce(sum(checksum_failures), 0) FROM pg_stat_database))"""
AGES = """
SELECT json_build_object('transaction', max(age(datfrozenxid)), 'multixact', max(mxid_age(datminmxid)))
FROM pg_database"""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the token to another server."""

    def redirect_request(self, *_):
        return None


def sql(query):
    return json.loads(output("psql", "-XAtq", "-U", "postgres", "-c", query))


def reports_for_cluster(cluster):
    """One node tells what is true for the whole cluster: the leader, or every node when there is none."""
    leaders = [m["name"] for m in cluster["members"] if m["role"] == "leader"]
    return not leaders or os.environ["NODE_NAME"] in leaders


def drill_node(cluster):
    """Name of the node that restores a backup once a month, or None. The asynchronous replica: a busy disk there slows
    neither writes nor commits."""
    others = [m for m in cluster["members"] if m["role"] != "leader"]
    chosen = min(others, key=lambda m: (m["role"] != "replica", m["name"]), default=None)
    return chosen["name"] if chosen and len(cluster["members"]) == NODES else None


def drills_here(cluster):
    return drill_node(cluster) == os.environ["NODE_NAME"]


def by_one_node(check, ours_in=None):
    def turn():
        try:
            ours = (ours_in or reports_for_cluster)(api("/cluster"))
        except OSError:
            return {NOT_ASKED: ""}
        return check() if ours else None

    return turn


def patroni_state():
    api("/cluster")
    return {}


def cluster_state():
    cluster = api("/cluster")
    names = [m["name"] for m in cluster["members"]]
    found = {}
    for problem in problems(cluster):
        first, second = problem.split()[:2]
        if second == "members":
            # One problem for each lost node: the second loss is news, but not the end of the first.
            found.update({f"lost {count + 1}": problem for count in range(max(1, NODES - len(names)))})
        else:
            # A member keeps its name while its state changes: "stopped" and "starting" in turn are one problem.
            found[first if first in names else problem] = problem
    for member in cluster["members"]:
        # "lag" counts WAL that a replica has received, also when it does not apply it.
        lag = member.get("replay_lag", "unknown")
        if member["role"] != "leader" and member["name"] not in found and (not isinstance(lag, int) or lag > MAX_LAG):
            found[member["name"]] = f"{member['name']} replay lag is {lag}"
    return {name: f"{problem} (Patroni sees {', '.join(names) or 'nobody'})" for name, problem in found.items()}


def etcd_health():
    context = ssl.create_default_context(cafile="/certs/ca.crt")
    context.load_cert_chain("/certs/node/node.crt", "/certs/node/node.key")
    url = f"https://{os.environ['NODE_IP']}:2379/health"
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT, context=context) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        # An unhealthy etcd says why in the body of a 503.
        if error.code != http.client.SERVICE_UNAVAILABLE:
            raise
        with error:
            return json.load(error)


def etcd_state():
    health = etcd_health()
    return {} if health["health"] == "true" else {"etcd": f"etcd is not healthy: {health.get('reason')}"}


def waiting_wal():
    folder = pathlib.Path(os.environ["PGBACKREST_PG1_PATH"], "pg_wal/archive_status")
    since = []
    # iterdir and not glob: glob answers "nothing" when the directory cannot be read.
    for file in folder.iterdir():
        if file.suffix == ".ready":
            try:
                since.append(file.stat().st_mtime)
            except FileNotFoundError:
                continue  # archived in between
    waited = time.time() - min(since, default=time.time())
    if waited < WAL_WAITS:
        return {}
    count = f"{len(since)} WAL file{'s' if len(since) > 1 else ''}"
    return {"wal": f"{count} not in the archive yet, the oldest for {int(waited // MINUTE)} min"}


def fullness(path):
    usage = shutil.disk_usage(path)
    # As df counts it: space that only root may use is not free.
    percent = 100 * usage.used / (usage.used + usage.free)
    return {path: f"the disk of {path} is {percent:.0f}% full"} if percent >= FULL_PERCENT else {}


def data_disks():
    different = {os.stat(path).st_dev: path for path in reversed(DATA_DISKS)}
    return {name: text for path in different.values() for name, text in fullness(path).items()}


def server_state():
    values = sql(SERVER)
    found = {}
    used, limit, oldest = values["connections"], values["connection_limit"], values["oldest"]
    if used >= limit * FULL_PERCENT / 100:
        found["connections"] = f"{used} of {limit} connections are in use"
    if oldest and oldest["seconds"] >= LONG_TRANSACTION:
        found[f"transaction {oldest['pid']}"] = (f"a transaction is open for {oldest['seconds'] // MINUTE} min: "
                                f"pid {oldest['pid']}, database {oldest['database']}")
    if values["checksum_failures"]:
        found["checksum"] = f"{values['checksum_failures']} page checksum failures: this node's disk damages data"
    return found


def ages():
    return {kind: f"{kind} ID age is {age:,}: vacuum does not keep up, and writes stop near 2 billion"
            for kind, age in sql(AGES).items() if age >= OLD_AGE}


def ends_soon(end):
    left = (ssl.cert_time_to_seconds(end) - time.time()) / DAY
    if left >= CERTIFICATE_DAYS:
        return None
    return f"expires in {int(left)} days" if left > 0 else "has expired"


def served_end(port):
    context = ssl.create_default_context(cafile=CA_FILE)
    # PostgreSQL takes TLS from the first byte only from a client that names its protocol.
    context.set_alpn_protocols(["postgresql"])
    node = os.environ["NODE_IP"]
    with socket.create_connection((node, port), HTTP_TIMEOUT) as plain, \
         context.wrap_socket(plain, server_hostname=node) as tls:
        end = tls.getpeercert()["notAfter"]
        # Without the closing message of TLS, PostgreSQL and Patroni log an error for every look. Whether the service
        # answers it does not matter: the certificate is read.
        with contextlib.suppress(OSError):
            tls.unwrap()
        return end


def served_certificates():
    found = {}
    for port, service in SERVICES.items():
        try:
            soon = ends_soon(served_end(port))
        except ssl.SSLError as error:
            found[str(port)] = f"the certificate that {service} presents is refused: {error}"
        except ConnectionRefusedError:
            # Down: another check reports it, and what was known about its certificate is not over. PgBouncer may be off.
            if port not in OPTIONAL_PORTS:
                found[NOT_ASKED] = ""
        except OSError as error:
            found[str(port)] = f"the certificate that {service} presents cannot be read: {error}"
        else:
            if soon:
                found[str(port)] = f"the certificate that {service} presents {soon}"
    return found


def certificate_state():
    ends = {path: output("openssl", "x509", "-noout", "-enddate", "-in", path).strip().removeprefix("notAfter=")
            for path in CERTIFICATES}
    files = {path: f"{path} {soon}" for path, end in ends.items() if (soon := ends_soon(end))}
    return {**files, **served_certificates()}


def backup_state():
    problem = backup_problem()
    # Only the text of a gap changes while it is the same problem.
    found = {"gap" if "WAL segment" in problem else problem: problem} if problem else {}
    last = newest(backups(backup_info()))
    if last and last.get("error"):
        found["checksum"] = f"backup {last['label']} contains pages with a wrong checksum"
    return found


def drill_failure():
    problem = json.loads(pathlib.Path(DRILL_FILE).read_text())["problem"]
    return {"failed": f"the restore drill failed: {problem}"} if problem else {}


def drill_age():
    record = json.loads(pathlib.Path(DRILL_FILE).read_text())
    turn = pathlib.Path(DRILL_FILE).with_name("turn")
    now = time.time()
    days = (now - (record["succeeded"] or record["since"])) / DAY
    # When the turn has just come, a drill begins within a minute: the old record is no news while it runs.
    just_come = turn.exists() and now - float(turn.read_text()) < DAY
    return {"old": f"no restore drill has succeeded on this node for {int(days)} days"} \
        if days >= DRILL_DAYS and not just_come else {}


def last_drill():
    """"drill age" for a person: also when the last one was, and who does the next."""
    node = drill_node(api("/cluster"))
    succeeded = json.loads(pathlib.Path(DRILL_FILE).read_text())["succeeded"]
    last = time.strftime("%Y-%m-%d", time.gmtime(succeeded)) if succeeded else "none"
    if node != os.environ["NODE_NAME"]:
        return {NEUTRAL: f"last success on this node: {last}; {node or 'no node'} drills now"}
    return drill_age() or {FINE if succeeded else NEUTRAL: f"last success: {last}"}


# True for the whole cluster: every node can look, and one of them reports it.
SHARED = {
    "cluster": cluster_state,
    "backup disk": lambda: fullness(BACKUP_DISK),
    "wraparound": ages,
    "backup": backup_state,
}
CHECKS = {
    "patroni": patroni_state,
    "cluster": by_one_node(SHARED["cluster"]),
    "etcd": etcd_state,
    "wal": waiting_wal,
    "disk": data_disks,
    "backup disk": by_one_node(SHARED["backup disk"]),
    "postgres": server_state,
    "wraparound": by_one_node(SHARED["wraparound"]),
    "certificates": certificate_state,
    "backup": by_one_node(SHARED["backup"]),
    # By the node that has it, whoever drills now: a failure must not go silent when the roles change.
    "drill": drill_failure,
    "drill age": by_one_node(drill_age, drills_here),
}
# What "check" shows on one line.
GROUPS = {
    "cluster": ("patroni", "cluster"),
    "etcd": ("etcd",),
    "backup": ("wal", "backup"),
    "last drill": ("drill", "last drill"),
    "certificates": ("certificates",),
    "disk": ("disk", "backup disk"),
    "database": ("postgres", "wraparound"),
}


def cause(error):
    if not isinstance(error, subprocess.SubprocessError):
        return str(error) or type(error).__name__
    # Its own text is the whole command, SQL included, and no room is left for the reason.
    result = f"exit {error.returncode}" if isinstance(error, subprocess.CalledProcessError) else "timed out"
    return f"{error.cmd[0]} {result} {error.stderr or ''}"


def attempt(check):
    """Its problems by name, or None when another node reports them. Every text passes here, so it is cleaned here."""
    try:
        found = check()
    # Whatever goes wrong in a check is a finding: it must neither pass for "no problem" nor end the monitor.
    except Exception as error:
        found = {UNKNOWN: f"the check failed: {cause(error)}"}
    return found if found is None else {name: clean(text) for name, text in found.items()}


def look(running, checks=None):
    """What every check says now. A call to a dead NFS server never returns and cannot be stopped, so each check has a
    thread, and one that hangs is not started again."""
    for name in [name for name, (thread, _) in running.items() if not thread.is_alive()]:
        del running[name]
    for name, check in (checks or CHECKS).items():
        if name not in running:
            answer = []
            thread = threading.Thread(target=lambda c=check, a=answer: a.append(attempt(c)), daemon=True)
            thread.start()
            running[name] = thread, answer
    end = time.perf_counter() + CHECK_TIMEOUT
    for thread, _ in running.values():
        thread.join(max(0, end - time.perf_counter()))
    return {name: answer[0] if answer else {UNKNOWN: "the check gives no answer"}
            for name, (_, answer) in running.items()}


def verdict(answers):
    """Mark and text for the answers of one group."""
    found = [(name, text or "not everything was checked: a service gives no answer")
             for answer in answers for name, text in answer.items()]
    wrong = [text for name, text in found if name not in (FINE, NEUTRAL)]
    if wrong:
        # Without Patroni two checks fail with one text.
        return "✗", "; ".join(dict.fromkeys(wrong))
    return "–" if any(name == NEUTRAL for name, _ in found) else "✓", "; ".join(text for _, text in found)


def check_once():
    """Shows every group. Whether none has a problem."""
    answers = look({}, {**CHECKS, **SHARED, "last drill": last_drill})
    shown = {group: verdict([answers[name] for name in names]) for group, names in GROUPS.items()}
    for group, (mark, text) in shown.items():
        print(f"{mark} {group:<12} {text}".rstrip())
    return all(mark != "✗" for mark, _ in shown.values())


def follow(known, answer, now, delay):
    """The problems of one check by name. A problem is "open" once it has lasted for the delay, and gone when it was not
    seen for LASTS."""
    # A check without an answer does not mean that what it had found is over.
    unsure = {UNKNOWN, NOT_ASKED} & set(answer)
    merged = {name: {**p, "seen": now} if unsure else p for name, p in known.items()}
    for name, text in answer.items():
        if name != NOT_ASKED:
            old = known.get(name, {"since": now, "open": False})
            merged[name] = {"since": old["since"], "seen": now, "text": text,
                            "open": old["open"] or now - old["since"] >= delay}
    return {name: p for name, p in merged.items() if now - p["seen"] < LASTS}


def news(state, now):
    """What to say about a check: "problem", "still open" or "resolved", or None. It is always about all that is open
    now, not about single problems: one can hide another, and then the end of the first would be good news by mistake."""
    names = {name for name, p in state["known"].items() if p["open"]}
    if names - state["told"] or (names and now - state["at"] >= REMIND_AFTER):
        return "problem"
    # Fewer than before. While something else is about to open, that decides.
    if state["told"] - names and len(names) == len(state["known"]):
        return "still open" if names else "resolved"
    return None


def update(states, answers, now):
    new = {}
    for check, answer in answers.items():
        state = states.get(check, {"known": {}, "told": set(), "at": now})
        if answer is None:
            continue  # another node reports these now
        # The long delay is for the first alarm only.
        delay = LASTS if state["told"] else LASTS_FOR.get(check, LASTS)
        new[check] = {**state, "known": follow(state["known"], answer, now, delay)}
    return new


def open_texts(state):
    return [p["text"] for p in state["known"].values() if p["open"]]


def lines_for(check, state, said):
    if said == "resolved":
        return [f"{check}: resolved"]
    # Two lost nodes are two problems with one text.
    prefix = f"{check}: still open: " if said == "still open" else f"{check}: "
    return [prefix + text for text in dict.fromkeys(open_texts(state))]


def as_told(state, now):
    return {**state, "told": {name for name, p in state["known"].items() if p["open"]}, "at": now}


def address(name):
    """A URL from the environment, or None. It can be a secret itself, so the message does not repeat it."""
    url = os.environ.get(name, "")
    match = re.fullmatch(rf"https?://{HOST}(?::([0-9]{{1,5}}))?/[\x21-\x7e]+", url)
    if url and not (match and int(match[1] or 0) <= MAX_PORT):
        raise ValueError(f"{name} must be a full http:// or https:// address with a path and without a password in it")
    return url or None


def settings():
    ntfy, heartbeat = address("NTFY_URL"), address("HEARTBEAT_URL")
    token = os.environ.get("NTFY_TOKEN", "")
    if token and not re.fullmatch(r"[\x21-\x7e]+", token):
        raise ValueError("NTFY_TOKEN contains a space or a character that no token has")
    if token and ntfy and not ntfy.startswith("https://"):
        raise ValueError("NTFY_TOKEN would be sent in the clear: NTFY_URL must start with https://")
    return ntfy, token, heartbeat


def request(url, body=None, headers=None):
    """Why it failed, or None."""
    try:
        opener = urllib.request.build_opener(NoRedirect)
        with opener.open(urllib.request.Request(url, body, headers or {}), timeout=HTTP_TIMEOUT):
            return None
    except urllib.error.HTTPError as error:
        return f"the server answered {error.code}"
    except (OSError, http.client.HTTPException) as error:
        return clean(str(error)) or type(error).__name__


def notify(ntfy, token, title, lines, urgent):
    headers = {"Title": f"{os.environ['NODE_NAME']}: {title}", "Priority": "high" if urgent else "default"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = "\n".join(lines).encode()
    if len(body) > MAX_MESSAGE:
        body = body[:MAX_MESSAGE].decode(errors="ignore").encode() + "\n… more in the log of monitor".encode()
    return request(ntfy, body, headers)


def tell(ntfy, token, states, said):
    """Log what is new and send it. True when nothing is left to send."""
    if not said:
        return True
    lines = [line for check, what in said.items() for line in lines_for(check, states[check], what)]
    print("\n".join(lines), flush=True)
    title = next(what for what in ("problem", "still open", "resolved") if what in said.values())
    failed = notify(ntfy, token, title, lines, title == "problem") if ntfy else None
    if failed:
        print(f"not sent, trying again in a minute: {failed}", file=sys.stderr, flush=True)
    return not failed


def run(ntfy, token, heartbeat):
    if not ntfy:
        print("NTFY_URL is empty: alerts are only written here", file=sys.stderr, flush=True)
    states, running = {}, {}
    while True:
        answers = look(running)
        now = time.monotonic()
        states = update(states, answers, now)
        said = {check: what for check, state in states.items() if (what := news(state, now))}
        # While an alert cannot be sent the heartbeat stops too: the other side then raises the alarm.
        if tell(ntfy, token, states, said):
            states = {check: as_told(state, now) if check in said else state for check, state in states.items()}
            pathlib.Path(ALIVE_FILE).touch()
            failed = request(heartbeat) if heartbeat else None
            if failed:
                print(f"heartbeat failed: {failed}", file=sys.stderr, flush=True)
        time.sleep(MINUTE)


def main(command, *_):
    if command == "alive":
        if time.time() - os.stat(ALIVE_FILE).st_mtime > ALIVE_FOR:
            sys.exit("the monitor hangs or cannot send its alerts: see its log")
        return
    if command == "check":
        sys.exit(0 if check_once() else 1)
    if command not in ("run", "test"):
        sys.exit(__doc__)
    try:
        ntfy, token, heartbeat = settings()
    except ValueError as error:
        sys.exit(str(error))
    if command == "run":
        run(ntfy, token, heartbeat)
    failed = notify(ntfy, token, "test", ["Alerts from this node arrive."], False) if ntfy else "NTFY_URL is empty"
    if failed:
        sys.exit(f"not sent: {failed}")


if __name__ == "__main__":
    main(*sys.argv[1:] or [""])
