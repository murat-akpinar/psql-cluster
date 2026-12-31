"""python3 image/test_cluster.py"""
import contextlib
import copy
import errno
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import string
import subprocess
import sys
import tempfile
from unittest import mock

from cluster import DAY, backup_is_fresh, backup_loop, due, main, pool_target, problems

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

assert due([{"backup": [backup("full", 8), backup("full", 0.5, error=True)]}], NOW) is None
assert due([{"backup": [backup("full", 5), backup("full", 1, error=True)]}], NOW) == "full", \
    "a damaged full backup counts as taken"
assert due([{"backup": [backup("full", 5), backup("diff", 1, error=True)]}], NOW) == "diff"

assert not backup_is_fresh([], NOW)
assert backup_is_fresh([{"backup": [backup("full", 1)]}], NOW)
assert not backup_is_fresh([{"backup": [backup("full", 2)]}], NOW)
assert not backup_is_fresh([{"backup": [backup("full", 1, error=True)]}], NOW)
# pgBackRest 2.60.2 marks a diff that still refers to a damaged file of its full backup, but not one that replaced it.
assert not backup_is_fresh([{"backup": [backup("full", 2, error=True), backup("diff", 1, error=True)]}], NOW)
assert backup_is_fresh([{"backup": [backup("full", 2, error=True), backup("diff", 1)]}], NOW)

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


def check_no_core_dump():
    """A core dump of a script or of what it starts would hold its passwords."""
    source = pathlib.Path(__file__).resolve().parent.parent
    for name in ("init-secrets.sh", "check-access.sh", "check-failover.sh"):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            (root / "scripts").mkdir()
            shutil.copy(source / "scripts" / name, root / "scripts")
            shutil.copy(source / ".env.example", root)
            executable(root / "docker", f'#!/bin/sh\nulimit -Hc >> {root}/limit\n')
            subprocess.run([root / "scripts" / name], env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}"}, cwd=root,
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            limits = set((root / "limit").read_text().split())
            assert limits == {"0"}, f"{name} can leave a core dump: {limits}"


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


FIRST_SEGMENT = "000000010000000000000001"
EMPTY_REPOSITORY = [{"backup": [], "db": [], "status": {"code": 1, "message": "missing stanza path"}}]
NEW_CLUSTER = (FIRST_SEGMENT, f"archive_status/{FIRST_SEGMENT}.ready")


def backup_loop_turn(psql, pgbackrest="exit 0", info=EMPTY_REPOSITORY, pg_wal=NEW_CLUSTER, turns=1):
    """Turns of the backup loop with fake tools: seconds until the next turn, the pgbackrest calls and the log."""
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root / "data/pg_wal/archive_status").mkdir(parents=True)
        for name in pg_wal:
            (root / "data/pg_wal" / name).touch()
        (root / "calls").touch()
        # pgBackRest does not escape the bytes of a file that it decrypted with the wrong key.
        (root / "info").write_bytes(json.dumps(info).replace("\\u001b", "\x1b").encode().replace(b"GARBAGE", b"\xa9"))
        executable(root / "psql", f"#!/bin/sh\n{psql}\n")
        executable(root / "pgbackrest", f"""#!/bin/sh
echo "$*" >> {root}/calls
case "$*" in *info) cat {root}/info ;; *) {pgbackrest} ;; esac
""")
        sleep = mock.Mock(side_effect=[None] * (turns - 1) + [SystemExit])
        env = {"PATH": f"{root}:{os.environ['PATH']}", "PGBACKREST_PG1_PATH": f"{root}/data",
               "PGBACKREST_REPO1_RETENTION_FULL": "4",
               "PGBACKREST_REPO1_PATH": f"{root}/repo", "PGBACKREST_STANZA": "main"}
        with mock.patch.dict(os.environ, env), \
                mock.patch("cluster.time", mock.Mock(time=lambda: NOW, sleep=sleep)), \
                contextlib.redirect_stderr(io.StringIO()) as shown:
            try:
                backup_loop()
            except SystemExit:
                pass
        return sleep.call_args.args[0], (root / "calls").read_text(), shown.getvalue()


def check_backup_loop():
    pause, calls, _ = backup_loop_turn("exit 2")
    assert pause == 60, f"looks again only after {pause} s when PostgreSQL is not up yet"
    assert "backup" not in calls
    log = backup_loop_turn("printf 'a\\033[2J\\nb%0999d' 0 >&2; exit 2")[2]
    assert "\x1b" not in log and len(log.splitlines()) == 1 and len(log) < 800, f"not cleaned: {log!r}"
    pause, calls, _ = backup_loop_turn("echo t")
    assert pause == 60 and "backup" not in calls, "a replica took a backup"
    pause, calls, _ = backup_loop_turn("echo f")
    assert calls.splitlines()[-1] == "--type=full backup", calls
    pause, _, _ = backup_loop_turn("echo f", pgbackrest="exit 1")
    assert pause == 600, f"a failed backup is tried again after {pause} s"


def repository(*taken):
    """What pgbackrest info shows, from (label, age in days, damaged)."""
    kinds = {"F": "full", "D": "diff"}
    return [{"db": [{"id": 1}], "backup": [
        {**backup(kinds[label[-1]], age, damaged), "label": label, "lsn": {"stop": "0/1000100"},
         "archive": {"start": FIRST_SEGMENT, "stop": FIRST_SEGMENT}}
        for label, age, damaged in taken]}]


def expired(*taken, pgbackrest="exit 0"):
    """What the loop removes before it takes the next backup from a repository with these ones."""
    calls = backup_loop_turn("echo f", pgbackrest, repository(*taken))[1].splitlines()
    assert calls[-1].endswith(" backup"), f"no backup after the removal: {calls}"
    return [call for call in calls if call.endswith("expire")]


def check_damaged_full():
    clean = [("1F", 29, False), ("2F", 22, False), ("3F", 15, False), ("4F", 8, False)]
    remove = "--set={} --repo1-retention-full=9999999 expire".format
    assert expired(*clean, ("5F", 1, False)) == ["expire"]
    assert expired(*clean, ("5F", 1, True)) == [], "a damaged full backup pushed out a clean one"
    assert expired(*clean, ("5F", 2, True), ("6F", 1, True)) == [remove("5F")], "damaged ones fill the disk"
    assert expired(*clean, ("5F", 3, True), ("6F", 2, True), ("7F", 1, False)) == [remove("5F"), remove("6F"), "expire"]
    assert expired(*clean, ("5F", 3, True), ("5F_1D", 2, True), ("6F", 1, True)) == [remove("5F")]
    assert expired(*clean, ("5F", 3, True), ("5F_1D", 2, False), ("6F", 1, True)) == [], "a good diff was removed"
    assert expired(*clean, ("5F", 3, True), ("5F_1D", 2, False), ("6F", 1, False)) == \
        ["--repo1-retention-full=5 expire"], "a damaged full backup kept for its diff pushed out a clean one"
    assert expired(("1F", 3, True), ("2F", 2, True), ("3F", 1, True)) == [remove("2F")], \
        "without a clean backup the oldest one is the only way back to the days before the newest"
    failing = 'case "$*" in *expire) exit 1 ;; esac'
    assert expired(*clean, ("5F", 2, True), ("6F", 1, False), pgbackrest=failing) == [remove("5F")], \
        "the retention counted a damaged backup that could not be removed"
    compose = pathlib.Path(__file__).parents[1].joinpath("compose.yaml").read_text()
    assert 'PGBACKREST_EXPIRE_AUTO: "n"' in compose, "pgBackRest removes clean backups by itself"


def check_expire_after_backup():
    """A full disk makes "check" fail, so the removal must not wait for it; and it comes soon after each backup."""
    full_disk = 'case "$*" in check) exit 1 ;; esac'
    calls = backup_loop_turn("echo f", full_disk, repository(("1F", 8, False)))[1].splitlines()
    assert "expire" in calls, f"a full repository cannot free itself: {calls}"
    calls = backup_loop_turn("echo f", info=repository(("1F", 8, False)), turns=2)[1].splitlines()
    taken = calls.index("--type=full backup")
    assert "expire" in calls[taken:], f"the old backup stays until the next one is due: {calls}"
    calls = backup_loop_turn("echo f", info=repository(("1F", 0.5, False)), turns=3)[1].splitlines()
    assert calls.count("expire") == 1, f"expire runs in every turn: {calls}"


def check_unmounted_repository():
    archived = (FIRST_SEGMENT, f"archive_status/{FIRST_SEGMENT}.done")
    for pg_wal in (archived, ("0000000400000001000000A3",)):
        pause, calls, log = backup_loop_turn("echo f", pg_wal=pg_wal)
        assert "stanza-create" not in calls and "backup" not in calls, f"an empty directory became the archive: {calls}"
        assert "BACKUP_DIR" in log and pause == 600, f"after {pause} s, logged: {log!r}"
    # The first segment is still being written: there is no status file yet.
    for pg_wal in (NEW_CLUSTER, (FIRST_SEGMENT,)):
        assert "stanza-create" in backup_loop_turn("echo f", pg_wal=pg_wal)[1], "no first stanza on a new cluster"
    # Recorded from pgBackRest 2.60.2 with a backup directory it may not read.
    denied = [{"backup": [], "db": [], "status": {"code": 99, "message": "other"}, "repo": [{"key": 1, "status": {
        "code": 99, "message": "[FileOpenError] unable to load info file:\nunable to open: [13] Permission denied\x1b[2JGARBAGE"}}]}]
    for pg_wal in (archived, NEW_CLUSTER):
        _, calls, log = backup_loop_turn("echo f", info=denied, pg_wal=pg_wal)
        assert "[13] Permission denied" in log and "stanza-create" not in log + calls, f"the cause is hidden: {log!r}"
        assert "\x1b" not in log and len(log.splitlines()) == 1, f"not cleaned: {log!r}"
    half_made = [{"backup": [], "db": [], "status": {"code": 3, "message": "missing stanza data"}}]
    assert "stanza-create" in backup_loop_turn("echo f", info=half_made)[1], "a stanza-create that was cut off"
    assert "stanza-create" not in backup_loop_turn("echo f", info=half_made, pg_wal=archived)[1], \
        "empty stanza directories left on the local disk became the archive"
    mounted = [{"backup": [], "db": [{"id": 1}], "status": {"code": 2}}]
    calls = backup_loop_turn("echo f", info=mounted, pg_wal=archived)[1]
    assert calls.splitlines()[-1] == "--type=full backup", "no backup after the repository came back"
    assert "stanza-create" not in calls, "the disk can be unmounted after the check, so an existing stanza is left alone"


# Timeline 2 ended inside segment 0D, timeline 3 exactly where segment 10 begins.
HISTORY = "1\t0/801C330\tno recovery target specified\n\n2\t0/D0000A0\tno recovery target specified\n\n" \
          "3\t1/10000000\tno recovery target specified\n"


def archive(segment, pgbackrest_exit, history=HISTORY):
    """Exit code and messages of the archive_command in patroni.yml.tmpl with a fake pgbackrest."""
    here = pathlib.Path(__file__).resolve().parent
    line = re.search("^    archive_command: (.*)$", (here / "patroni.yml.tmpl").read_text(), re.M).group(1)
    assert "pgbackrest" in line, "pgBackRest refuses to take a backup: error 068"
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root / "pg_wal").mkdir()
        (root / "pg_wal/00000002.history").write_text("1\t0/801C330\tno recovery target specified\n")
        if history:
            (root / "pg_wal/00000004.history").write_text(history)
        (root / "pg_wal" / segment).touch()
        executable(root / "pgbackrest", f"#!/bin/sh\nexit {pgbackrest_exit}\n")
        executable(root / "cluster.py", f'#!/bin/sh\nexec {sys.executable} {here / "cluster.py"} "$@"\n')
        command = string.Template(line).substitute().replace("%p", f"pg_wal/{segment}")
        run = subprocess.run(["sh", "-c", command], cwd=root, env={
            **os.environ, "PATH": f"{root}:{os.environ['PATH']}",
            "PGBACKREST_REPO1_PATH": temp, "PGBACKREST_STANZA": "main"},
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


def add_wal(folder, name, content=b"wal", suffix=""):
    """The file as pgBackRest stores it: a segment carries the SHA-1 of its content in its name."""
    segment = re.fullmatch(r"([0-9A-F]{24})(\.partial)?", name)
    stored = f"{name[:16]}/{name}-{hashlib.sha1(content).hexdigest()}.zst{suffix}" if segment else name
    target = folder / stored
    target.parent.mkdir(parents=True, exist_ok=True)
    target.touch()


def replica_archive(name, archived=(), push="exit 0", age=0, during_wait=lambda root: None, standby=True):
    """archive_command on a replica: exit code, the seconds it waited and whether it sent the file itself."""
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root / "data/pg_wal").mkdir(parents=True)
        if standby:
            (root / "data/standby.signal").touch()
        (root / f"data/pg_wal/{name}").write_bytes(b"wal")
        (root / "data/pg_wal/00000004.history").write_text(HISTORY)
        for other, content in archived:
            add_wal(root / "repo/archive/main/18-1", other, content)
        executable(root / "pgbackrest", f"#!/bin/sh\ntouch {root}/sent\nREPO={root}/repo/archive/main/18-1\n{push}\n")
        os.utime(root / f"data/pg_wal/{name}", (NOW - age, NOW - age))
        def pause(seconds):
            assert clock.sleep.call_count < 1000, "waits forever"
            during_wait(root)

        clock = mock.Mock(sleep=mock.Mock(side_effect=pause))
        clock.time = lambda: NOW + sum(call.args[0] for call in clock.sleep.call_args_list)
        env = {"PATH": f"{root}:{os.environ['PATH']}", "PGBACKREST_REPO1_PATH": f"{root}/repo",
               "PGBACKREST_STANZA": "main"}
        with mock.patch.dict(os.environ, env), mock.patch("cluster.time", clock), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                main("archive", "pgbackrest", "archive-push", f"{root}/data/pg_wal/{name}")
                code = 0
            except SystemExit as stop:
                code = stop.code or 0
        return code, sum(call.args[0] for call in clock.sleep.call_args_list), (root / "sent").exists()


def check_replica_archive():
    segment, later = "000000040000000100000011", "000000040000000100000012"
    assert replica_archive(segment, [(segment, b"wal")]) == (0, 0, False), "sent although the archive has it"
    code, waited, sent = replica_archive(segment)
    assert code != 0, "a segment the archive does not have may be removed from the replica"
    assert not sent and 0 < waited <= 60, f"sent: {sent}, waited {waited} s for the primary"
    code, waited, sent = replica_archive(segment, age=300)
    assert code != 0 and not sent and waited == 0, f"a restart in an outage waits {waited} s for each old segment"
    assert replica_archive(segment, [("000000040000000100000010", b"wal")])[2] is False, "did not wait for its turn"
    assert replica_archive(segment, [(later, b"x")]) == (0, 0, True), "the primary went past it and nobody sent it"
    assert replica_archive(segment, [(later, b"x")], push="exit 82")[0] == 82, "a failed push was hidden"
    assert replica_archive(segment, [(segment, b"other"), (later, b"x")], push="exit 45")[::2] == (45, True), \
        "a different copy was hidden"
    # The archive has only another file that starts with the same name.
    assert replica_archive(segment, [(f"{segment}.partial", b"wal")])[0] != 0
    assert replica_archive(segment, [(f"{segment[:16]}/{segment}.00000028.backup", b"")])[0] != 0
    for name in ("00000004.history", f"{segment}.00000028.backup"):
        stored = name if name.endswith(".history") else f"{segment[:16]}/{name}"
        assert replica_archive(name, [(stored, b"")])[::2] == (0, False), name
        assert replica_archive(name, [(later, b"x")])[::2] == (0, True), f"nobody sent {name}"

    code, waited, sent = replica_archive(
        segment, during_wait=lambda root: add_wal(root / "repo/archive/main/18-1", segment))
    assert (code, sent) == (0, False) and 0 < waited < 5, "did not notice that the primary sent it"
    unfinished = replica_archive(segment, during_wait=lambda root: add_wal(
        root / "repo/archive/main/18-1", segment, suffix=".pgbackrest.tmp"))
    assert unfinished[0] != 0, "a copy that pgBackRest is still writing counted as archived"
    code, waited, sent = replica_archive(
        segment, during_wait=lambda root: (root / "data/standby.signal").unlink(missing_ok=True))
    assert (code, sent) == (0, True) and waited < 5, "kept waiting after it became the primary"


def check_send_failures():
    segment, later = "000000040000000100000011", ("000000040000000100000012", b"x")
    with mock.patch("fcntl.flock", side_effect=OSError(errno.ENOLCK, "No locks available")):
        code, _, sent = replica_archive(segment, [later])
        assert code != 0 and not sent, "sent without the lock, so another node can write the same file"
    with mock.patch("cluster.subprocess.run", side_effect=subprocess.TimeoutExpired("pgbackrest", 1)):
        assert replica_archive(segment, [later])[0] != 0, "a push that hangs"
    code, waited, _ = replica_archive(segment, age=-7200)
    assert code != 0 and waited <= 60, f"waited {waited} s for a file from the future"
    half = "0000000400000001/000000040000000100000011-" + "a" * 40 + ".zst.pgbackrest.tmp"
    code, _, sent = replica_archive(segment, [later, (half, b"")], push=f'[ ! -e "$REPO/{half}" ]')
    assert (code, sent) == (0, True), "a node that was cut off can still write into the file this push creates"
    has_lock = "ls -l /proc/$$/fd | grep -q push.lock"
    assert replica_archive(segment, [later], push=has_lock)[0] == 0, "pgbackrest runs on without the lock"
    # The name of a history file says nothing about its content: pgBackRest has to look at it.
    assert replica_archive("00000004.history", [("00000004.history", b"")], standby=False)[2], "not compared"


def check_one_sender():
    segment, later = "000000040000000100000011", ("000000040000000100000012", b"x")

    def held(during_wait):
        """The push of a segment the primary skipped, while another node holds the lock."""
        with mock.patch("fcntl.flock", side_effect=BlockingIOError) as flock:
            return replica_archive(segment, [later], during_wait=lambda root: during_wait(root, flock))

    code, waited, sent = held(lambda root, flock: None)
    assert code != 0 and not sent and 0 < waited <= 60, f"two nodes send one segment: {code}, {waited} s, sent {sent}"

    def other_node_finished(root, flock):
        add_wal(root / "repo/archive/main/18-1", segment)
        flock.side_effect = None

    assert held(other_node_finished)[::2] == (0, False), "sent again after another node had sent it"


def wal(first, last, timeline="00000004"):
    return [f"{timeline}00000001{number:08X}" for number in range(first, last + 1)]


def gap_run(archived, waiting=(), sent=(), start=wal(0x11, 0x11)[0], turns=0, primary=True):
    """Output and exit code of backup-check, or the log of `turns` turns of the backup loop."""
    lsn = {"stop": f"{int(start[8:16], 16):X}/{int(start[16:], 16):02X}000100"}
    info = [{"backup": [{**backup("full", 0.5), "label": "1F", "lsn": lsn, "archive": {"start": start, "stop": start}}]}]
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        status = root / "data/pg_wal/archive_status"
        status.mkdir(parents=True)
        (root / "data/pg_wal/00000004.history").write_text(HISTORY)
        for names, state in ((waiting, "ready"), (sent, "done")):
            for name in names:
                (status / f"{name}.{state}").touch()
        (root / "repo/archive/main/18-2").mkdir(parents=True)
        for name in archived:
            add_wal(root / "repo/archive/main/18-2", name)
        add_wal(root / "repo/archive/main/17-1", wal(0x13, 0x13)[0])
        (root / "data/global").mkdir()
        (root / "data/global/pg_control").write_bytes(CONTROL_FILE)
        executable(root / "pgbackrest", f"#!/bin/sh\necho '{json.dumps(info)}'\n")
        executable(root / "psql", f"#!/bin/sh\necho {'f' if primary else 't'}\n")
        env = {"PATH": f"{root}:{os.environ['PATH']}", "PGBACKREST_REPO1_PATH": f"{root}/repo",
               "PGBACKREST_STANZA": "main", "PGBACKREST_PG1_PATH": f"{root}/data"}
        clock = mock.Mock(time=lambda: NOW, sleep=mock.Mock(side_effect=[None] * (turns - 1) + [SystemExit]))
        with mock.patch.dict(os.environ, env), mock.patch("cluster.time", clock), \
                contextlib.redirect_stderr(io.StringIO()) as shown:
            try:
                main("backup-loop" if turns else "backup-check")
                return 0, shown.getvalue()
            except SystemExit as stop:
                return stop.code or 0, shown.getvalue()


def check_wal_gap():
    assert gap_run(wal(0x11, 0x15)) == (0, ""), "no gap"
    assert gap_run(wal(0x11, 0x12) + wal(0x14, 0x15), waiting=wal(0x13, 0x13))[0] == 0, "it is still going to be sent"
    gap = wal(0x11, 0x12) + wal(0x15, 0x16)
    for sent in ((), wal(0x13, 0x14)):
        code, _ = gap_run(gap, sent=sent)
        assert "2 WAL segments" in str(code) and "0000000100000013" in str(code), f"the gap was not reported: {code}"
    assert gap_run(gap, start=wal(0x15, 0x15)[0])[0] == 0, "a newer backup does not need the lost WAL"
    # Timeline 3 ended where segment 10 begins: its own 10 has nothing the cluster needs. Numbers go on from FF to 1/00.
    old = [f"0000000300000000{number:08X}" for number in (0xFE, 0xFF)] + wal(0, 0xF, "00000003")
    assert gap_run(old + wal(0x10, 0x12), start=old[0])[0] == 0
    assert "1 WAL segment" in str(gap_run(old + wal(0x10, 0x10, "00000003") + wal(0x11, 0x12), start=old[0])[0])

    assert "1 WAL segment" in str(gap_run([])[0]), "an empty archive passed for one without a gap"
    dead = wal(0x13, 0x14, "00000003") + wal(0x13, 0x20, "00000005")
    assert "2 WAL segments" in str(gap_run(gap + dead)[0]), "a timeline the cluster left hides the gap"
    with mock.patch("cluster.wal_gap", side_effect=PermissionError("pg_wal")):
        pause, calls, _ = backup_loop_turn("echo f")
        assert calls.splitlines()[-1] == "--type=full backup", "a failed gap check stopped the backup"
    log = gap_run(gap, turns=3)[1]
    assert log.count("2 WAL segments") == 1, f"logged {log.count('WAL segments')} times in three turns: {log}"
    assert gap_run(gap, turns=1, primary=False)[1] == "", "a replica logged it too"


# From a lab node: the number in pgbackrest info, and the first bytes of its pg_control.
SYSTEM_ID = 7725348046051889194
CONTROL_FILE = SYSTEM_ID.to_bytes(8, sys.byteorder) + b"rest"


def restored_run(*taken, command="backup-check", calls=" backup", control=CONTROL_FILE):
    """Exit code of backup-check, or the calls of the loop that end so, in a cluster that went through HISTORY to timeline 4.
    A backup is (type, age in days, timeline, end position, damaged)."""
    info = [{"db": [{"id": 1, "system-id": 1}, {"id": 2, "system-id": SYSTEM_ID}], "backup": []}]
    for kind, age, timeline, position, damaged in taken:
        log, offset = (int(part, 16) for part in position.split("/"))
        segment = f"{timeline:08X}{log:08X}{offset >> 24:08X}"
        info[0]["backup"].append({**backup(kind, age, damaged), "label": f"{age}{kind[0].upper()}",
                                  "lsn": {"stop": position}, "archive": {"start": segment, "stop": segment}})
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root / "data/pg_wal/archive_status").mkdir(parents=True)
        (root / "data/pg_wal/00000004.history").write_text(HISTORY)
        (root / "data/global").mkdir()
        if control:
            (root / "data/global/pg_control").write_bytes(control)
        for name in [f"0000000200000000{n:08X}" for n in range(0xA, 0xD)] + \
                [f"0000000300000000{n:08X}" for n in range(0xD, 0x100)] + wal(0, 0xF, "00000003") + wal(0x10, 0x12):
            add_wal(root / "repo/archive/main/18-1", name)
        (root / "info").write_text(json.dumps(info))
        (root / "calls").touch()
        executable(root / "pgbackrest", f"""#!/bin/sh
case "$*" in *info) cat {root}/info ;; *) echo "$*" >> {root}/calls ;; esac
""")
        executable(root / "psql", "#!/bin/sh\necho f\n")
        env = {"PATH": f"{root}:{os.environ['PATH']}", "PGBACKREST_REPO1_PATH": f"{root}/repo",
               "PGBACKREST_REPO1_RETENTION_FULL": "4",
               "PGBACKREST_STANZA": "main", "PGBACKREST_PG1_PATH": f"{root}/data"}
        clock = mock.Mock(time=lambda: NOW, sleep=mock.Mock(side_effect=SystemExit))
        with mock.patch.dict(os.environ, env), mock.patch("cluster.time", clock), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                main(command)
                code = 0
            except SystemExit as stop:
                code = stop.code
        if command == "backup-check":
            return code
        return [call for call in (root / "calls").read_text().splitlines() if call.endswith(calls)]


def check_foreign_repository():
    """RESTORE_TO was forgotten: a new, empty cluster runs on the repository of the lost one."""
    fresh = ("full", 0.5, 4, "1/11000100", False)
    assert restored_run(fresh) == 0, "its own repository"
    for other in (SYSTEM_ID + 1, 1):
        code = restored_run(fresh, control=other.to_bytes(8, sys.byteorder) + b"rest")
        assert "another cluster" in str(code), f"the backups of another cluster passed for its own: {code}"
    # pg_basebackup and pgbackrest restore write pg_control last.
    assert restored_run(fresh, control=None) == 0, "a replica that is being cloned"
    assert restored_run(("full", 2, 4, "1/11000100", False), control=None) == "no good backup in the last 30 hours"


def check_abandoned_timeline():
    """HISTORY: timeline 2 was left at 0/D0000A0, timeline 3 at 1/10000000."""
    ancestor = ("full", 0.6, 2, "0/B000100", False)
    for name, left in {"after the switch, in the same segment": ("diff", 0.5, 2, "0/D0000B0", False),
                       "in a later segment": ("diff", 0.5, 2, "0/E000100", False),
                       "on a timeline that is not in the history": ("diff", 0.5, 1, "0/9000100", False),
                       "on a newer timeline that was left": ("diff", 0.5, 5, "1/12000100", False)}.items():
        assert "timeline" in str(restored_run(ancestor, left)), f"a backup {name} counted: {restored_run(ancestor, left)}"
        assert restored_run(ancestor, left, command="backup-loop") == ["--type=diff backup"], f"none taken: {name}"
    left = ("full", 0.5, 2, "0/E000100", False)
    assert restored_run(("full", 8, 2, "0/B000100", False), left, command="backup-loop") == ["--type=full backup"], \
        "the abandoned full backup counted as this week's"
    assert restored_run(("full", 3, 2, "0/B000100", False), left, command="backup-loop") == ["--type=full backup"], \
        "a diff would build on the abandoned full backup, which may be damaged"
    weeks = [("full", 27, 2, "0/B000100", False), *(("full", age, 2, "0/E000100", False) for age in (20, 13, 6))]
    assert restored_run(*weeks, ("full", 0.1, 4, "1/11000100", False), command="backup-loop", calls="expire") == \
        ["--repo1-retention-full=7 expire"], "the abandoned backups pushed out the one the restore came from"
    for valid in (("diff", 0.5, 2, "0/D0000A0", False), ("diff", 0.5, 3, "1/10000000", False),
                  ("diff", 0.5, 4, "1/11000100", False)):
        assert restored_run(ancestor, valid) == 0, f"{valid} is in the history: {restored_run(ancestor, valid)}"
        assert restored_run(ancestor, valid, command="backup-loop") == [], f"backup for nothing after {valid}"
    with mock.patch("cluster.timeline_history", side_effect=PermissionError("pg_wal")):
        assert restored_run(("full", 8, 2, "0/B000100", False), command="backup-loop") == ["--type=full backup"], \
            "an unreadable history file stopped the backups"
        assert restored_run(("full", 8, 2, "0/B000100", False), command="backup-loop", calls="expire") == [], \
            "backups were removed although it is not known which ones are abandoned"
    old, new = ("full", 3, 2, "0/B000100", False), ("diff", 0.1, 4, "1/11000100", True)
    assert restored_run(old, left, new) == "no good backup in the last 30 hours", \
        "the abandoned backup counted because the new one is damaged"


def restore(target, timeline="", label=""):
    """The pgbackrest call of "cluster.py restore", or its message."""
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        executable(root / "pgbackrest", "#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        run = subprocess.run([sys.executable, pathlib.Path(__file__).with_name("cluster.py"), "restore"], text=True,
                             env={"PATH": f"{root}:{os.environ['PATH']}", "RESTORE_TO": target,
                                  "RESTORE_TIMELINE": timeline, "RESTORE_BACKUP": label}, capture_output=True, timeout=10)
        return run.stderr if run.returncode else run.stdout.splitlines()


def check_restore():
    moment = "2026-12-31 14:04:00+03"
    to_moment = ["--type=time", f"--target={moment}", "--target-action=promote"]
    assert restore("latest") == ["restore"], restore("latest")
    assert restore(moment) == [*to_moment, "restore"], restore(moment)
    assert restore(moment, "2") == [*to_moment, "--target-timeline=2", "restore"], restore(moment, "2")
    # The newest backup is no use for going back to a timeline that was left before it.
    for label in ("20261231-112104F", "20261231-112104F_20261231-112147D"):
        assert restore("latest", "2", label) == ["--target-timeline=2", f"--set={label}", "restore"], \
            restore("latest", "2", label)
    for wrong in ("x", "20261231-112104F --delta", "../20261231-112104F"):
        assert "RESTORE_BACKUP" in restore("latest", "2", wrong), f"accepted {wrong!r}"
    # Without an offset PostgreSQL would take the container's time zone, UTC, and restore to another moment.
    for wrong in ("", "2026-12-31 14:04:00", "yesterday", moment + " --set=x", moment + "\n"):
        assert "RESTORE_TO" in restore(wrong), f"accepted {wrong!r}"
    for wrong in ("x", "-1", "2 --set=x"):
        assert "RESTORE_TIMELINE" in restore(moment, wrong), f"accepted {wrong!r}"


def check_unfinished_restore():
    """Patroni forgets the target when it is restarted during recovery, and would replay past it."""
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root / "data").mkdir()
        executable(root / "patroni", "#!/bin/sh\necho started\n")
        executable(root / "python3", "#!/bin/sh\n")
        script = pathlib.Path(__file__).with_name("entrypoint.sh").read_text().replace("/etc/patroni/", f"{root}/")
        (root / "patroni.yml.tmpl").touch()

        def start(target=""):
            return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=10, env={
                "PATH": f"{root}:{os.environ['PATH']}", "PGDATA": f"{root}/data", "RESTORE_TO": target,
                "PATRONICTL_CONFIG_FILE": f"{root}/patroni.yml"})

        moment = "2026-12-31 14:04:00+03"
        assert "started" in start(moment).stdout, start(moment).stderr
        (root / "data/recovery.signal").touch()
        settings = root / "data/postgresql.auto.conf"
        settings.write_text("restore_command = 'x'\n")
        assert "started" in start(moment).stdout, "a replica that was being cloned"
        settings.write_text(f"restore_command = 'x'\nrecovery_target_time = '{moment}'\n")
        stopped = start()
        assert stopped.returncode and "started" not in stopped.stdout, "an interrupted restore went on without its target"
        assert "COMPOSE_PROJECT_NAME" in stopped.stderr, stopped.stderr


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
# question waits: the role, or "sick" for a cluster that is no longer healthy. HEALTHY=no: it never was.
# MEMBERS is what etcd answers; LATE=yes: this node's etcd needs a moment after the restart.
# Like the real one, "exec -T" reads its standard input to the end.
FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$STATE/calls"
case "$*" in *" exec -T "*) cat > /dev/null ;; esac
case "$*" in
  *"config --services") printf 'etcd\\ndb\\nbackup\\nhaproxy\\npgbouncer\\n' ;;
  *"config --images") printf 'psql-cluster:18.7-9\\nhaproxy:3.4.11-alpine\\n' ;;
  "image inspect"*) [ "$IMAGES" != gone ] ;;
  *"etcdctl member list") printf '%s' "$MEMBERS" ;;
  *"endpoint health --cluster")
    if [ "$LATE" = yes ] && grep -q ' up -d$\\| up -d --no-build$' "$STATE/calls" && [ ! -e "$STATE/late" ]; then
      touch "$STATE/late"; exit 1
    fi ;;
  *"cluster.py healthy") [ "$HEALTHY" = yes ] || exit 1; [ "$LATER" != sick ] || [ "$(grep -c 'cluster.py healthy' "$STATE/calls")" = 1 ] ;;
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


# Recorded from etcdctl 3.6.18: id, status, name, peer and client addresses, is it a learner.
MEMBERS = [f"{number}ff332a83e1ce8ff, started, node{number}, https://127.0.0.4{number}:2380, "
           f"https://127.0.0.4{number}:2379, false\n" for number in (1, 2, 3)]
ADDED_NOT_STARTED = "3ff332a83e1ce8ff, unstarted, , https://127.0.0.43:2380, , false\n"


def update_node(*arguments, role="replica", answer="", nodes=None, members=MEMBERS, **fake):
    """Exit code, output and docker calls of update-node.sh against a fake docker. Its input is answer or the file nodes."""
    source = pathlib.Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        executable(root / "docker", FAKE_DOCKER)
        executable(root / "sleep", "#!/bin/sh\n")
        (root / "calls").touch()
        env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "STATE": temp, "ROLE": role, "SICK": "none",
               "LATER": "", "HEALTHY": "yes", "LATE": "no", "IMAGES": "there", "MEMBERS": "".join(members),
               **{name.upper(): value for name, value in fake.items()}}
        run = subprocess.run([source / "scripts/update-node.sh", *arguments], env=env, text=True, timeout=30,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             **({"stdin": nodes} if nodes else {"input": answer}))
        return run.returncode, run.stdout + run.stderr, (root / "calls").read_text()


def check_update_refused():
    """Nothing is touched, not even the image, while the cluster cannot lose this node."""
    learner = MEMBERS[2].replace("false", "true")
    refused = {"a node is down": {"healthy": "no"},
               "an etcd member was removed": {"members": MEMBERS[:2]},
               "an etcd member never started": {"members": [*MEMBERS[:2], ADDED_NOT_STARTED]},
               "an etcd member has no vote": {"members": [*MEMBERS[:2], learner]},
               "an etcd member is in an unknown state": {"members": [*MEMBERS[:2], MEMBERS[2].replace("started", "odd")]},
               "etcd has a fourth member": {"members": [*MEMBERS, ADDED_NOT_STARTED]}}
    for reason, fake in refused.items():
        code, shown, calls = update_node("--yes", **fake)
        assert code == 1 and "up -d" not in calls, f"{reason}, but the node was restarted: {shown}"
        assert " build" not in calls, f"{reason}, but the image was built again"
        assert "etcd" not in reason or "etcd" in shown, f"{reason}, but the message does not say so: {shown}"


def check_update_from_disk():
    """--no-build goes back to an image that can no longer be built."""
    code, shown, calls = update_node("--yes", "--no-build")
    assert code == 0 and "up -d --no-build" in calls, shown
    assert " build" not in calls and " pull" not in calls, f"--no-build still builds or pulls: {calls}"
    assert "psql-cluster:18.7-9" in shown, f"the image is not named: {shown}"
    code, shown, calls = update_node("--yes", "--no-build", images="gone")
    assert code == 1 and "up -d" not in calls and "is not on this machine" in shown, f"a missing image: {shown}"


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
    with tempfile.TemporaryFile("w+") as nodes:
        nodes.write("node2\nnode3\n")
        nodes.seek(0)
        assert update_node("--yes", nodes=nodes)[0] == 0
        assert os.read(nodes.fileno(), 100) == b"node2\nnode3\n", "a loop over the nodes would end after the first one"
    assert "up -d --force-recreate --no-deps haproxy" in calls, "an edited haproxy.cfg is not applied"
    for service in ("haproxy", "pgbouncer"):
        code, shown, _ = update_node("--yes", sick=f"id-{service}")
        assert code == 1 and f"logs {service}" in shown, f"a broken {service} was not noticed: {shown}"
    code, shown, _ = update_node("--yes", late="yes")
    assert code == 0, f"did not wait for this node's etcd: {shown}"
    assert update_node("--force")[0] == 2


SERVER = "18.7-1.pgdg13+1"
# Lists what is installed; what an extension brings along is there once apt-get was called with EXTENSIONS.
FAKE_DPKG_QUERY = """#!/bin/sh
printf '%s\\n' "postgresql-18=$PG_VERSION" patroni=4.1.6-1.pgdg13+1 libc6=2.41-12
[ -z "$EXTENSIONS" ] || ! grep -qF -- "$EXTENSIONS" calls || printf '%s\\n' $EXTENSIONS $PULLED_IN
"""


def image_packages(extensions, pulled_in=""):
    """Exit code, output and apt-get calls of the Dockerfile's RUN step. PATH has only fakes: nothing is installed."""
    dockerfile = pathlib.Path(__file__).with_name("Dockerfile").read_text()
    step = re.search(r"^RUN ((?:.*\\\n)*.*)$", dockerfile, re.M).group(1)
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        for name in ("apt-get", "apt-mark", "rm", "install"):
            executable(root / name, f'#!/bin/sh\necho "{name} $*" >> calls\n')
        executable(root / "dpkg-query", FAKE_DPKG_QUERY)
        (root / "grep").symlink_to(shutil.which("grep"))
        (root / "calls").touch()
        run = subprocess.run(["/bin/sh", "-c", step], cwd=temp, capture_output=True, text=True, timeout=10,
                             env={"PATH": temp, "PG_MAJOR": "18", "PG_VERSION": SERVER, "EXTENSIONS": extensions,
                                  "PULLED_IN": pulled_in})
        return run.returncode, run.stdout + run.stderr, (root / "calls").read_text()


def check_extension_versions():
    """Nodes are built on different days: only an exact version gives them the same package."""
    vector, cron = "postgresql-18-pgvector=1.0.0-1.pgdg13+1", "postgresql-18-cron=1.6.8-2.pgdg13+1"
    for pinned in ("", vector, f"{vector} {cron}", "postgresql-18-x=1:2.0~rc1-1"):
        code, shown, calls = image_packages(pinned)
        assert code == 0 and all(word in calls for word in pinned.split()), f"{pinned!r} is not installed: {shown}{calls}"
    for loose in ("postgresql-18-pgvector", "postgresql-18-pgvector=", "postgresql-18-pgvector=1.0.0-*",
                  "postgresql-18-pgvector/trixie-pgdg", "postgresql-18-pgvector = 1.0.0-1.pgdg13+1"):
        for listed in (loose, f"{vector} {loose}", f"{loose} {vector}"):
            code, shown, calls = image_packages(listed)
            assert code != 0 and "apt-get" not in calls, f"{listed!r} was accepted, its version depends on the day"
            assert loose.split()[0] in shown and "exact version" in shown, f"the message does not help: {shown!r}"
    h3 = "postgresql-18-h3=4.2.3-6.pgdg13+1"
    for brought in ("libh3-1=4.4.1-2.pgdg13+1", "postgresql-18-roaringbitmap=1.3.0-1.pgdg13+1"):
        code, shown, _ = image_packages(h3, pulled_in=brought)
        assert code != 0, f"{brought} came along without a fixed version and was accepted"
        assert brought in shown and h3 not in shown and "patroni" not in shown, f"the message is not what to add: {shown!r}"
        code, shown, _ = image_packages(f"{h3} {brought}")
        assert code == 0, f"refused although all are pinned: {shown}"
    assert image_packages(h3, pulled_in="libgmp10=2:6.3.0-3")[0] == 0, "a Debian library must not stop the build"
    calls = image_packages(h3)[2]
    assert re.search(f"install .*postgresql-18={re.escape(SERVER)} .*{re.escape(h3)}", calls), "an extension can upgrade the server"


check_passwords_not_logged()
check_init_secrets()
check_no_core_dump()
check_backup_loop()
check_damaged_full()
check_expire_after_backup()
check_unmounted_repository()
check_archive_command()
check_replica_archive()
check_one_sender()
check_send_failures()
check_wal_gap()
check_foreign_repository()
check_abandoned_timeline()
check_restore()
check_unfinished_restore()
check_profiles()
check_update_node()
check_update_refused()
check_update_from_disk()
check_extension_versions()
print("ok")
