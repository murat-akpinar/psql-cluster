"""python3 image/test_cluster.py"""
import contextlib
import copy
import io
import os
import pathlib
import re
import shutil
import string
import subprocess
import sys
import tempfile
from unittest import mock

from cluster import DAY, backup_is_fresh, backup_loop, due, pool_target, problems

OK = {"members": [
    {"name": "node1", "role": "leader", "state": "running"},
    {"name": "node2", "role": "sync_standby", "state": "streaming", "lag": 0},
    {"name": "node3", "role": "replica", "state": "streaming", "lag": 0},
]}


def broken(index, **change):
    cluster = copy.deepcopy(OK)
    cluster["members"][index].update(change)
    return problems(cluster)


def backup(kind, age_days, error=False):
    return {"type": kind, "timestamp": {"stop": NOW - age_days * DAY}, "error": error}


NOW = 100 * DAY
assert problems(OK) == []
assert problems({"members": OK["members"][:2]})
assert problems({**OK, "pause": True})
assert broken(0, role="replica")
assert broken(1, role="replica")
assert broken(2, state="stopped")
assert broken(2, lag="unknown")
assert broken(2, lag=10**9)

assert due([], NOW) == "full"
assert due([{"status": {"code": 1}}], NOW) == "full"
assert due([{"backup": [backup("full", 0.5)]}], NOW) is None
assert due([{"backup": [backup("full", 2)]}], NOW) == "diff"
assert due([{"backup": [backup("full", 2), backup("diff", 0.5)]}], NOW) is None
assert due([{"backup": [backup("full", 8), backup("diff", 0.5)]}], NOW) == "full"

assert not backup_is_fresh([], NOW)
assert backup_is_fresh([{"backup": [backup("full", 1)]}], NOW)
assert not backup_is_fresh([{"backup": [backup("full", 2)]}], NOW)
assert not backup_is_fresh([{"backup": [backup("full", 1, error=True)]}], NOW)

assert pool_target("", "haproxy,pgbouncer", "10.0.0.11") == ("10.0.0.11", "5000")
assert pool_target("db.example.com:5432", "haproxy,pgbouncer", "10.0.0.11") == ("db.example.com", "5432")
assert pool_target("10.0.0.50:5432", "pgbouncer", "10.0.0.11") == ("10.0.0.50", "5432")


def refused(target, profiles):
    try:
        pool_target(target, profiles, "10.0.0.11")
    except ValueError as error:
        return str(error)
    return ""


for listed in ("pgbouncer, haproxy", "*"):
    assert refused("", listed) == "", f"Compose starts HAProxy with {listed!r}"
assert "PGBOUNCER_TARGET" in refused("", "pgbouncer")
for wrong in ("db.example.com", "db.example.com:", ":5432", "a:5432 user=postgres", "a:5432\nb", "a,b:5432"):
    assert "host:port" in refused(wrong, "haproxy,pgbouncer"), f"accepted {wrong!r}"

no_password = subprocess.run([sys.executable, pathlib.Path(__file__).with_name("cluster.py"), "pgbouncer"],
                             env={"NODE_IP": "10.0.0.11", "COMPOSE_PROFILES": "haproxy", "PGBOUNCER_PASSWORD": ""},
                             capture_output=True, text=True, timeout=10)
assert no_password.returncode == 1 and "PGBOUNCER_PASSWORD is empty" in no_password.stderr


def executable(path, text):
    path.write_text(text)
    path.chmod(0o755)


def check_init_secrets():
    source = pathlib.Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root / "scripts").mkdir()
        (root / "bin").mkdir()
        shutil.copy(source / "scripts/init-secrets.sh", root / "scripts")
        env_file = root / ".env"
        shutil.copyfile(source / ".env.example", env_file)
        env_file.chmod(0o644)
        # Only the chown to uid 999 goes through docker.
        arguments = root / "sed-arguments"
        executable(root / "bin/docker", "#!/bin/sh\n")
        executable(root / "bin/sed", f'#!/bin/sh\necho "$@" >> {arguments}\nexec {shutil.which("sed")} "$@"\n')

        def init():
            path = f"{root / 'bin'}:{os.environ['PATH']}"
            return subprocess.run([root / "scripts/init-secrets.sh"], env={**os.environ, "PATH": path},
                                  capture_output=True, timeout=30).returncode

        certs = root / "certs"
        assert init() == 0
        assert env_file.stat().st_mode & 0o777 == 0o600, ".env is readable by others"
        secret = re.search("^POSTGRES_PASSWORD=(.{64})$", env_file.read_text(), re.M).group(1)
        assert secret not in arguments.read_text(), "a secret was in the process list"
        for name in ("node1", "node2", "node3"):
            shown = subprocess.run(["openssl", "x509", "-in", certs / "node1/node.crt", "-noout", "-checkhost", name],
                                   capture_output=True, text=True).stdout
            assert "does match" in shown, f"node1's certificate is not valid for {name}: {shown}"

        # An .env from before PgBouncer has no line for its password.
        older = "".join(line for line in env_file.read_text().splitlines(keepends=True)
                        if not line.startswith("PGBOUNCER_PASSWORD=")).rstrip("\n")
        env_file.write_text(older)
        assert init() == 0
        kept, _, added = env_file.read_text().rpartition("\nPGBOUNCER_PASSWORD=")
        assert len(added.strip()) == 64, "PGBOUNCER_PASSWORD was not added to an older .env"
        assert kept.rstrip("\n") == older, "init-secrets.sh changed the existing lines"

        ca = (certs / "ca.crt").read_bytes()
        shutil.rmtree(certs / "node3")
        settings = env_file.read_text()
        env_file.write_text(settings.replace("CERT_EXTRA_SAN=", "CERT_EXTRA_SAN=missing-DNS-prefix"))
        assert init() != 0
        env_file.write_text(settings)
        assert init() == 0
        assert (certs / "node3/node.crt").exists(), "failed certificate was not issued again"

        key = (certs / "ca.key").read_bytes()
        (certs / "ca.crt").unlink()
        assert init() != 0, "ca.key without ca.crt must stop the script"
        assert (certs / "ca.key").read_bytes() == key, "existing ca.key overwritten"
        (certs / "ca.crt").write_bytes(ca)

        (certs / "ca.key").unlink()
        assert init() == 0
        assert (certs / "ca.crt").read_bytes() == ca, "CA replaced after ca.key was moved away"

        shutil.rmtree(certs / "node3")
        assert init() != 0, "a node certificate cannot be issued without ca.key"
        assert not (certs / "node3").exists(), "empty certificate directory left behind"


NOT_LOGGED = {"log_statement": "none", "log_min_error_statement": "panic", "log_min_duration_statement": "-1",
              "log_min_duration_sample": "-1", "log_transaction_sample_rate": "0"}


# ponytail: reads line by line, so a statement split over lines is missed; join them if one appears.
def logged_passwords(text):
    """Lines that send a role's password while a setting of the server could still write the statement to its log."""
    settings, found = "", []
    shared = re.search("^NO_STATEMENT_LOG='(.*)'$", text, re.M)
    for line in text.splitlines():
        if line.startswith("SET "):
            settings += line
        if re.match(r"\s*(#|--)", line) or not re.search(r"\b(ROLE|USER)\b.*\bPASSWORD\b", line, re.I):
            continue
        active = settings + (shared.group(1) if shared and "$NO_STATEMENT_LOG" in line else "")
        if not all(re.search(rf"\b{name} ?= ?'?{value}\b", active) for name, value in NOT_LOGGED.items()):
            found.append(line.strip())
    return found


def check_passwords_not_logged():
    source = pathlib.Path(__file__).resolve().parent.parent
    statement = "ALTER ROLE app PASSWORD 'x'"
    options = " ".join(f"-c {name}={value}" for name, value in NOT_LOGGED.items())
    guarded = f"NO_STATEMENT_LOG='{options}'\nPGOPTIONS=$NO_STATEMENT_LOG psql -c \"{statement}\""
    assert logged_passwords(guarded) == []
    assert logged_passwords(guarded.replace("PGOPTIONS=$NO_STATEMENT_LOG ", ""))
    for name, value in NOT_LOGGED.items():
        assert logged_passwords(guarded.replace(f"-c {name}={value}", "")), f"{name} is not required"
    files = [f for f in (*source.glob("scripts/*"), *source.glob("image/*"))
             if f.is_file() and f != pathlib.Path(__file__).resolve()]
    for file in files:
        assert not logged_passwords(file.read_text()), f"{file.name}: the password can reach PostgreSQL's log"


def backup_loop_turn(psql, pgbackrest="exit 0"):
    """One turn of the backup loop with fake tools: seconds until the next turn and the pgbackrest calls."""
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root / "calls").touch()
        executable(root / "psql", f"#!/bin/sh\n{psql}\n")
        executable(root / "pgbackrest", f"""#!/bin/sh
echo "$*" >> {root}/calls
case "$*" in *info) echo '[]' ;; *) {pgbackrest} ;; esac
""")
        sleep = mock.Mock(side_effect=SystemExit)
        with mock.patch.dict(os.environ, PATH=f"{root}:{os.environ['PATH']}"), \
                mock.patch("cluster.time", mock.Mock(time=lambda: NOW, sleep=sleep)), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                backup_loop()
            except SystemExit:
                pass
        return sleep.call_args.args[0], (root / "calls").read_text()


def check_backup_loop():
    pause, calls = backup_loop_turn("exit 2")
    assert pause == 60, f"looks again only after {pause} s when PostgreSQL is not up yet"
    assert "backup" not in calls
    pause, calls = backup_loop_turn("echo t")
    assert pause == 60 and "backup" not in calls, "a replica took a backup"
    pause, calls = backup_loop_turn("echo f")
    assert calls.splitlines()[-1] == "--type=full backup", calls
    pause, _ = backup_loop_turn("echo f", pgbackrest="exit 1")
    assert pause == 600, f"a failed backup is tried again after {pause} s"


# Timeline 2 ended inside segment 0D, timeline 3 exactly where segment 10 begins.
HISTORY = "1\t0/801C330\tno recovery target specified\n\n2\t0/D0000A0\tno recovery target specified\n\n" \
          "3\t1/10000000\tno recovery target specified\n"


def archive(segment, pgbackrest_exit, history=HISTORY):
    """Exit code and messages of the archive_command in patroni.yml.tmpl with a fake pgbackrest."""
    here = pathlib.Path(__file__).resolve().parent
    line = re.search("^    archive_command: (.*)$", (here / "patroni.yml.tmpl").read_text(), re.M).group(1)
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root / "pg_wal").mkdir()
        (root / "pg_wal/00000002.history").write_text("1\t0/801C330\tno recovery target specified\n")
        if history:
            (root / "pg_wal/00000004.history").write_text(history)
        executable(root / "pgbackrest", f"#!/bin/sh\nexit {pgbackrest_exit}\n")
        executable(root / "cluster.py", f'#!/bin/sh\nexec {sys.executable} {here / "cluster.py"} "$@"\n')
        command = string.Template(line).substitute().replace("%p", f"pg_wal/{segment}")
        run = subprocess.run(["sh", "-c", command], cwd=root, env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}"},
                             capture_output=True, text=True, timeout=10)
        return run.returncode, run.stderr


def check_archive_command():
    assert archive("000000040000000100000011", 0) == (0, "")
    for ended in ("00000002000000000000000D", "00000002000000000000000E", "00000002000000000000000D.partial",
                  "000000030000000100000010"):
        code, shown = archive(ended, 45)
        assert code == 0, f"{ended} is not in the cluster's history, but stops archiving with {code}: {shown}"
        assert ended in shown, f"{ended} was skipped without a word"
    for needed in ("00000002000000000000000C", "00000003000000010000000F", "000000040000000100000011",
                   "000000050000000100000011", "00000004.history"):
        assert archive(needed, 45)[0] == 45, f"{needed} differs from the archive and that was hidden"
    assert archive("00000002000000000000000D", 82)[0] == 82, "a failure other than a different copy was hidden"
    assert archive("000000010000000000000001", 45, history="")[0] == 45, "a segment of the history was skipped"


def enabled_services(**env):
    source = pathlib.Path(__file__).resolve().parent.parent
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    # Compose stops on the empty secrets of .env.example, and with --no-interpolate it ignores the profiles.
    secrets = dict.fromkeys(("POSTGRES_PASSWORD", "REPLICATION_PASSWORD", "REWIND_PASSWORD",
                             "PATRONI_API_PASSWORD", "BACKUP_CIPHER_PASS"), "unused")
    command = ["docker", "compose", "--env-file", ".env.example", "config", "--services"]
    return set(subprocess.run(command, cwd=source, env={**inherited, **secrets, **env}, check=True,
                              capture_output=True, text=True, timeout=30).stdout.split())


def check_profiles():
    always = {"etcd", "db", "backup"}
    assert enabled_services() == always | {"haproxy", "pgbouncer"}, "both must be on with .env.example"
    for name in ("haproxy", "pgbouncer"):
        only = enabled_services(COMPOSE_PROFILES=name)
        assert only == always | {name}, f"with only {name} in the profiles: {sorted(only)}"
    off = enabled_services(COMPOSE_PROFILES="")
    assert off == always, f"without any profile: {sorted(off)}"


# Answers like a healthy cluster. The switchover makes this node a replica. LATER is what changes while the
# question waits: the role, or "sick" for a cluster that is no longer healthy.
FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$STATE/calls"
case "$*" in
  *"config --services") printf 'etcd\\ndb\\nbackup\\nhaproxy\\npgbouncer\\n' ;;
  *"cluster.py healthy") [ "$LATER" != sick ] || [ "$(grep -c 'cluster.py healthy' "$STATE/calls")" = 1 ] ;;
  *"cluster.py role")
    if [ -e "$STATE/switched" ]; then echo replica
    elif [ "$(grep -c 'cluster.py role' "$STATE/calls")" = 1 ]; then echo "$ROLE"
    else echo "${LATER:-$ROLE}"; fi ;;
  *"cluster.py sync-standby") echo node2 ;;
  *"printenv NODE_NAME") echo node1 ;;
  *"patronictl switchover"*) touch "$STATE/switched" ;;
  *"ps -aq "*|*"ps -q "*) for last; do :; done; echo "id-$last" ;;
  "inspect "*"$SICK") echo unhealthy ;;
  "inspect "*) echo healthy ;;
esac
"""


def update_node(*arguments, role="replica", answer="", sick="none", later=""):
    """Exit code, output and docker calls of update-node.sh against a fake docker."""
    source = pathlib.Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        executable(root / "docker", FAKE_DOCKER)
        executable(root / "sleep", "#!/bin/sh\n")
        (root / "calls").touch()
        env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "STATE": temp, "ROLE": role, "SICK": sick,
               "LATER": later}
        run = subprocess.run([source / "scripts/update-node.sh", *arguments], env=env, input=answer,
                             capture_output=True, text=True, timeout=30)
        return run.returncode, run.stdout + run.stderr, (root / "calls").read_text()


def check_update_node():
    for role in ("replica", "leader"):
        for answer in ("", "n\n"):
            code, shown, calls = update_node(role=role, answer=answer)
            assert code == 1 and "up -d" not in calls and "switchover" not in calls, f"{role} was touched without a yes"
            assert "node1" in shown, shown
    code, shown, calls = update_node(role="leader", answer="y\n")
    assert code == 0 and "--leader node1 --candidate node2" in calls, shown
    for later in ("leader", "sick"):
        code, shown, calls = update_node(answer="y\n", later=later)
        assert code == 1 and "up -d" not in calls, f"restarted although the cluster changed to {later} at the question"
    code, shown, calls = update_node("--yes")
    assert code == 0 and "switchover" not in calls, shown
    assert "up -d --force-recreate --no-deps haproxy" in calls, "an edited haproxy.cfg is not applied"
    for service in ("haproxy", "pgbouncer"):
        code, shown, _ = update_node("--yes", sick=f"id-{service}")
        assert code == 1 and f"logs {service}" in shown, f"a broken {service} was not noticed: {shown}"
    assert update_node("--force")[0] == 2


check_passwords_not_logged()
check_init_secrets()
check_backup_loop()
check_archive_command()
check_profiles()
check_update_node()
print("ok")
