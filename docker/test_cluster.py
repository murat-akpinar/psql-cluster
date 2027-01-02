"""python3 docker/test_cluster.py"""
import base64
import contextlib
import copy
import errno
import fcntl
import hashlib
import hmac
import io
import json
import os
import pathlib
import pty
import re
import select
import shutil
import signal
import socket
import ssl
import string
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import drill
import monitor
from cluster import DAY, backup_is_fresh, due, main, pool_target, problems

OK = {"members": [
    {"name": "node1", "role": "leader", "state": "running"},
    {"name": "node2", "role": "sync_standby", "state": "streaming", "lag": 0, "replay_lag": 0},
    {"name": "node3", "role": "replica", "state": "streaming", "lag": 0, "replay_lag": 0},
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
    for name in ("init-secrets.sh", "check-access.sh", "check-failover.sh", "cluster.sh"):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            (root / "scripts").mkdir()
            for needed in (name, "confirm.sh", "cleaned.sh"):
                shutil.copy(source / "scripts" / needed, root / "scripts")
            shutil.copy(source / ".env.example", root)
            executable(root / "docker", f'#!/bin/sh\nulimit -Hc >> {root}/limit\n')
            subprocess.run([root / "scripts" / name], env={**os.environ, "PATH": f"{root}:{os.environ['PATH']}"}, cwd=root,
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            limits = set((root / "limit").read_text().split())
            assert limits == {"0"}, f"{name} can leave a core dump: {limits}"


def check_secrets_written(root, init):
    env_file = root / ".env"
    assert init() == 0
    assert env_file.stat().st_mode & 0o777 == 0o600, ".env is readable by others"
    secret = re.search("^POSTGRES_PASSWORD=(.{64})$", env_file.read_text(), re.M).group(1)
    assert secret not in (root / "sed-arguments").read_text(), "a secret was in the process list"
    for name in ("node1", "node2", "node3"):
        shown = subprocess.run(["openssl", "x509", "-in", root / "certs/node1/node.crt", "-noout", "-checkhost", name],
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


def check_certificates_kept(root, init):
    """Needs the certificates of an earlier run."""
    env_file, certs = root / ".env", root / "certs"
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

    (certs / "ca.crt").unlink()
    init()
    assert not (certs / "ca.crt").exists(), "a new CA was made beside node certificates of the old one"
    assert init() != 0, "node certificates without ca.crt must stop the script"
    (certs / "ca.crt").write_bytes(ca)

    shutil.rmtree(certs / "node3")
    assert init() != 0, "a node certificate cannot be issued without ca.key"
    assert not (certs / "node3").exists(), "empty certificate directory left behind"


def check_init_secrets():
    """scripts/init-secrets.sh on a new .env, then again on what it left behind."""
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

        check_secrets_written(root, init)
        check_certificates_kept(root, init)


FAKE_BTRFS = """#!/bin/sh
[ -z "$BTRFS_FAILS" ] || exit 1
case "$1 $2" in
  "subvolume snapshot") [ "$3" = -r ] && cp -a "$4" "$5" ;;
  "subvolume delete") rm -r "$3" ;;
  *) exit 1 ;;
esac
"""


class SnapshotBackup:
    """scripts/snapshot-backup.sh with a btrfs that copies, moves nothing and deletes only what it is told to."""

    def __init__(self, root):
        self.root, self.repository, self.store = root, root / "repo", root / "snapshots"
        self.manifest = self.repository / "backup/main/20261201-000000F/backup.manifest"
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_text("good")
        # pgbackrest stanza-create writes this file before there is any backup.
        (self.repository / "backup/main/backup.info").touch()
        self.store.mkdir(mode=0o700)
        executable(root / "btrfs", FAKE_BTRFS)
        executable(root / "curl", f'#!/bin/sh\necho "$@" >> {root}/curl-arguments\ncat >> {root}/pings\n')

    def run(self, *arguments, **env):
        script = pathlib.Path(__file__).resolve().parent.parent / "scripts/snapshot-backup.sh"
        env = {**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}", "HEARTBEAT_URL": "https://ping.example/1", **env}
        return subprocess.run([script, *arguments], env=env, capture_output=True, text=True, timeout=30)

    def names(self):
        return sorted(f.name for f in self.store.iterdir())

    def pings(self):
        """Heartbeats sent. The address can hold a key, and an argument would show in the process list."""
        if not (self.root / "pings").exists():
            return 0
        assert "ping.example" not in (self.root / "curl-arguments").read_text(), "the heartbeat address was in the process list"
        return (self.root / "pings").read_text().splitlines().count('url = "https://ping.example/1"')


def check_snapshot_refused(snapshots):
    """Needs one earlier snapshot, whose heartbeat is the only one."""
    repository, store = snapshots.repository, snapshots.store
    before = snapshots.names()

    def nothing_done(done, message):
        assert done.returncode != 0 and message in done.stderr, f"{message!r} expected: {done.stderr}"
        assert snapshots.names() == before and snapshots.pings() == 1, f"{message}: snapshots or heartbeat changed"

    nothing_done(snapshots.run(repository, store, "1", BTRFS_FAILS="1"), "")
    for wrong in ("0", "-1", "x", ""):
        nothing_done(snapshots.run(repository, store, wrong), "Usage")
    nothing_done(snapshots.run(repository), "Usage")
    nothing_done(snapshots.run(repository, snapshots.root / "missing", "1"), "missing")
    (repository / "snapshots").mkdir(mode=0o700)
    nothing_done(snapshots.run(repository, repository / "snapshots", "1"), "inside the repository")
    store.chmod(0o755)
    nothing_done(snapshots.run(repository, store, "1"), "chmod 700")
    store.chmod(0o700)
    snapshots.manifest.unlink()
    nothing_done(snapshots.run(repository, store, "1"), "no finished backup in")
    snapshots.manifest.write_text("good")


def check_snapshot_wrong_clock(snapshots, latest):
    # Taken within the same second, the next one would get the same name.
    shutil.rmtree(snapshots.store / latest)
    before = snapshots.names()
    (snapshots.store / "repo-20990101T000000Z").mkdir()
    late = snapshots.run(snapshots.repository, snapshots.store, "1")
    assert late.returncode != 0 and "check the clock" in late.stderr, "a clock that is behind went unnoticed"
    assert set(before) < set(snapshots.names()) and len(snapshots.names()) == len(before) + 2, "a snapshot was deleted by a wrong clock"
    assert snapshots.pings() == 1, "heartbeat sent although the clock is wrong"


def check_snapshot_backup():
    with tempfile.TemporaryDirectory() as temp:
        snapshots = SnapshotBackup(pathlib.Path(temp))
        old = [f"repo-2026120{day}T000000Z" for day in range(1, 5)]
        for name in (*old, "by-hand", "repo-20261201T000000Z.keep"):
            (snapshots.store / name).mkdir()

        done = snapshots.run(snapshots.repository, snapshots.store, "3")
        assert done.returncode == 0, done.stderr
        taken = [n for n in snapshots.names() if re.fullmatch(r"repo-\d{8}T\d{6}Z", n)]
        assert len(taken) == 3 and taken[:2] == old[2:], f"not the newest three: {taken}"
        assert (snapshots.store / taken[2] / "backup/main/20261201-000000F/backup.manifest").read_text() == "good"
        assert {"by-hand", "repo-20261201T000000Z.keep"} <= set(snapshots.names()), "deleted something it did not make"
        assert snapshots.pings() == 1

        check_snapshot_refused(snapshots)
        check_snapshot_wrong_clock(snapshots, taken[2])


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
    files = [f for f in (*source.glob("scripts/*"), *source.glob("docker/*"))
             if f.is_file() and f != pathlib.Path(__file__).resolve()]
    for file in files:
        assert not logged_passwords(file.read_text()), f"{file.name}: the password can reach PostgreSQL's log"


FIRST_SEGMENT = "000000010000000000000001"
EMPTY_REPOSITORY = [{"backup": [], "db": [], "status": {"code": 1, "message": "missing stanza path"}}]
NEW_CLUSTER = (FIRST_SEGMENT, f"archive_status/{FIRST_SEGMENT}.ready")


def backup_loop_turn(psql, pgbackrest="exit 0", info=EMPTY_REPOSITORY, pg_wal=NEW_CLUSTER, turns=1, command="backup-loop"):
    """Turns of the backup loop with fake tools: seconds until the next turn, the pgbackrest calls and the log.
    With backup-now its exit code comes first."""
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
            code = 0
            try:
                main(command)
            except SystemExit as stop:
                code = stop.code
        return sleep.call_args.args[0] if sleep.called else code, (root / "calls").read_text(), shown.getvalue()


def check_backup_loop():
    pause, calls, _ = backup_loop_turn("exit 2")
    assert pause == 60, f"looks again only after {pause} s when PostgreSQL is not up yet"
    assert "backup" not in calls
    log = backup_loop_turn("printf 'a\\033[2J\\nb%0999d' 0 >&2; exit 2")[2]
    assert "\x1b" not in log and len(log.splitlines()) == 1 and len(log) < 800, f"not cleaned: {log!r}"
    # Real: with text=True it still carries bytes.
    hangs = subprocess.TimeoutExpired("psql", 60, stderr=b"no\x1b[2J server")
    with mock.patch("cluster.subprocess.run", side_effect=hangs):
        pause, _, log = backup_loop_turn("")
    assert pause == 60 and "no [2J server" in log, f"a psql that hangs ended the loop: {pause} {log!r}"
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
    by_hand = another_backup(("1F", 0.5, False), ("1F_1D", 0, False))
    second_turn = f'echo >> "$0.turns"; [ "$(wc -l < "$0.turns")" != 2 ] || {by_hand}; echo f'
    calls = backup_loop_turn(second_turn, info=repository(("1F", 0.5, False)), turns=4)[1].splitlines()
    assert [call for call in calls if call != calls[0]] == ["expire", "expire"], \
        f"with a backup by hand every day none is ever scheduled, and nothing was removed after it: {calls}"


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


def another_backup(*after):
    """Shell command for the fake tools: from now on the repository has these backups."""
    return f"""echo '{json.dumps(repository(*after))}' > "$(dirname "$0")/info\""""


def backup_now(*taken, psql="echo f", pgbackrest=None, damaged=False):
    """Exit code of backup-now and its pgbackrest calls other than info."""
    pgbackrest = pgbackrest or f'case "$*" in *backup) {another_backup(*taken, ("9F", 0, damaged))} ;; esac'
    code, calls, _ = backup_loop_turn(psql, pgbackrest, repository(*taken), command="backup-now")
    return code, [call for call in calls.splitlines() if not call.endswith("info")]


def check_backup_now():
    for taken, kind in (([("1F", 0.1, False)], "diff"), ([("1F", 3, False), ("1F_1D", 0.1, False)], "diff"),
                        ([("1F", 3, False), ("1F_1D", 0.1, True)], "diff"), ([("1F", 8, False), ("1F_1D", 0.1, False)], "full"),
                        ([("1F", 3, False), ("2F", 0.1, True)], "full"), ([], "full")):
        assert backup_now(*taken) == (0, ["check", f"--type={kind} backup"]), f"{taken}: {backup_now(*taken)}"
    code, calls = backup_now(("1F", 3, False), psql="echo t")
    assert "not the primary" in str(code) and calls == [], f"a replica: {code} {calls}"
    code, calls = backup_now(("1F", 3, False), psql="printf 'no\\033[2J server' >&2; exit 2")
    assert "no [2J server" in str(code) and calls == [], f"PostgreSQL is down: {code!r} {calls}"
    code, calls, _ = backup_loop_turn("echo f", pg_wal=(FIRST_SEGMENT, f"archive_status/{FIRST_SEGMENT}.done"), command="backup-now")
    assert "BACKUP_DIR" in str(code) and "backup" not in calls and "stanza-create" not in calls, f"not mounted: {code} {calls}"
    for exit_code, text in ((50, "another"), (1, "exit status 1")):
        code, _ = backup_now(("1F", 3, False), pgbackrest=f'case "$*" in *backup) exit {exit_code} ;; esac')
        assert text in str(code), f"pgbackrest ended with {exit_code}: {code}"
    # pgBackRest only warns about damaged pages and exits 0.
    code, calls = backup_now(("1F", 3, False), damaged=True)
    assert "damaged" in str(code) and calls[-1] == "--type=diff backup", f"a damaged backup passed for a good one: {code} {calls}"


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
    assert restored_run(("full", 3, 2, "0/B000100", False), left, ("diff", 0.1, 4, "1/11000100", False), command="backup-now") == \
        ["--type=full backup"], "a diff by hand would build on the abandoned full backup"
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


def compose_config(*arguments, **env):
    source = pathlib.Path(__file__).resolve().parent.parent
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    # Compose stops on the empty secrets of .env.example, and with --no-interpolate it ignores the profiles.
    secrets = dict.fromkeys(("POSTGRES_PASSWORD", "REPLICATION_PASSWORD", "REWIND_PASSWORD",
                             "PATRONI_API_PASSWORD", "BACKUP_CIPHER_PASS"), "unused")
    command = ["docker", "compose", "--env-file", ".env.example", "config", *arguments]
    return subprocess.run(command, cwd=source, env={**inherited, **secrets, **env}, check=True,
                          capture_output=True, text=True, timeout=30).stdout


def enabled_services(**env):
    return set(compose_config("--services", **env).split())


def check_profiles():
    always = {"etcd", "db", "backup", "drill", "monitor"}
    assert enabled_services() == always | {"haproxy", "pgbouncer"}, "both must be on with .env.example"
    for name in ("haproxy", "pgbouncer"):
        only = enabled_services(COMPOSE_PROFILES=name)
        assert only == always | {name}, f"with only {name} in the profiles: {sorted(only)}"
    off = enabled_services(COMPOSE_PROFILES="")
    assert off == always, f"without any profile: {sorted(off)}"


# Recorded from "netstat -ltn" in haproxy:3.4.11-alpine.
LISTENING = """Active Internet connections (only servers)
Proto Recv-Q Send-Q Local Address           Foreign Address         State
tcp        0      0 {:<23} 0.0.0.0:*               LISTEN
"""


def check_haproxy_health():
    """A connection to port 5000 would reach the primary, which logs an error when it is closed at once."""
    haproxy = json.loads(compose_config("--format", "json"))["services"]["haproxy"]
    kind, *command = haproxy["healthcheck"]["test"]
    # Compose prints a literal $ as $$.
    command = [part.replace("$$", "$") for part in command]
    if kind == "CMD-SHELL":
        command = ["/bin/sh", "-c", *command]
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        executable(root / "netstat", '#!/bin/sh\n[ "$*" = -ltn ] && printf "%s" "$LISTENING"\n')
        executable(root / "nc", f"#!/bin/sh\ntouch {root}/connected\n")

        def healthy(address, node_ip="10.0.0.11"):
            env = {"PATH": f"{root}:{os.environ['PATH']}", "NODE_IP": node_ip, "LISTENING": LISTENING.format(address)}
            return subprocess.run(command, env=env, capture_output=True, timeout=30).returncode == 0

        assert healthy("10.0.0.11:5000"), "a HAProxy that listens is unhealthy"
        assert not (root / "connected").exists(), "the health check connects to port 5000, so the primary logs an error"
        for other in ("10.0.0.12:5000", "10.0.0.11:5001", "10.0.0.11:50001", "110.0.0.11:5000", "10.0.0.110:5000", "10.0.0111:5000"):
            assert not healthy(other), f"healthy although only {other} listens"
        assert not healthy("10.0.0.11:5000", node_ip="10.0.0.1"), "healthy through the address of another node"


MENU = {"2": "check-access.sh", "3": "update-node.sh", "4": "init-secrets.sh", "5": "update/check-upgrade.sh",
        "6": "update/test-upgrade.sh", "7": "init-secrets.sh lab/common.env", "8": "check-failover.sh",
        "9": "update-node.sh --handover-only", "11": "update/sample-upgrade.sh", "12": "update/sample-upgrade.sh --remove"}
# These write at once and ask nothing themselves.
MENU_ASKS = ("2", "4", "7")


# What patronictl 4.1.6 prints with -f tsv.
MENU_MEMBERS = """Cluster\tMember\tHost\tRole\tState\tTL
main\tnode1\t127.0.0.11\tSync Standby\tstreaming\t38
main\tnode2\t127.0.0.12\tReplica\tstreaming\t38
main\tnode3\t127.0.0.13\tLeader\trunning\t38
"""
# What docker compose 5.5.1 prints for service, state, health and the label of a container made by "compose run".
MENU_CONTAINERS = "db|running|healthy|False\netcd|running|healthy|False\n"
# The questions of the status frame and of the full check are answered here and kept out of the calls.
# Without -T the input is the terminal, which has no end.
# WARNING: what Docker Compose says on the way. CUT: the exit code of a change that did not end in time.
# LOST_AT: 3 makes the third look at the role find a replica.
# For extensions: IMAGE1 to IMAGE3 are what each node has, without one it does not answer. The rest is asked of the server in CONTAINER.
# For a new application: ROLE is this node's, EXISTING what has the name already, MISSING the roles without a password.
MENU_DOCKER = """#!/bin/sh
input=""
case "$*" in "compose exec drill"*|"compose exec -e"*) ;; *) input=$(cat) ;; esac
case "$*" in
  "run "*) printf 'docker %s\\n' "$*" >> "$CALLS"; [ -z "$CUT" ] || exit "$CUT"; while [ "$1" != timeout ]; do shift; done; printf '%s' "$input" | PATH="$APT:$PATH" "$@"; exit ;;
  *NODE_NAME*) printf '%s' "$FRAME"; exit "$FRAME_CODE" ;;
  "compose config --services") printf '%s' "$SERVICES"; exit ;;
  "compose ps -a"*) printf '%s' "$CONTAINERS"; exit ;;
  *"monitor.py check") printf '%s' "$FOUND"; printf '%s' "$FOUND_ERROR" >&2; exit "$FOUND_CODE" ;;
esac
printf 'docker %s\\n' "$*" >> "$CALLS"
[ -z "$INPUTS" ] || printf '%s\\0' "$input" >> "$INPUTS"
case "$*" in
  *"cluster.py role") [ "$(grep -c "cluster.py role" "$CALLS")" != "$LOST_AT" ] || ROLE=replica; printf '%s\\n' "$ROLE"; exit "$LOOK_CODE" ;;
  *"cluster.py healthy") [ -z "$SICK" ] || { printf '%s\\n' "$SICK"; exit 1; } ;;
  *'\\password'*) printf 'Enter new password: '; read -r password; exit "$PASSWORD_CODE" ;;
esac
case "$input" in *user=rewind*) for node; do :; done; printenv "IMAGE$node"; exit ;; esac
case "$*" in *" env PGDATABASE="*) printf '%s' "$WARNING" >&2 ;; esac
case "$input" in *transaction_timeout*) [ -z "$CUT" ] || exit "$CUT" ;; esac
case "$*" in
  *" env PGDATABASE="*) shift 4; printf '%s' "$input" | "$DOCKER" exec -i "$CONTAINER" "$@"; exit ;;
esac
case "$input" in
  *"CREATE DATABASE"*) echo create >> "$CALLS"; printf '%s' "$CREATED"; exit "$CREATED_CODE" ;;
  *rolpassword*) printf '%s' "$MISSING"; exit "$MISSING_CODE" ;;
  *pg_roles*) printf '%s' "$EXISTING"; exit "$EXISTING_CODE" ;;
esac
printf '%s' "$STATUS"
sleep "${SLOW:-0}"
exit "$EXIT_CODE"
"""


# What apt 3.0 says in postgres:18.7-trixie, shortened. The versions in the list of packages come from the real one.
MENU_APT = {"apt-get": """#!/bin/sh
case "$*" in
  update*) [ -z "$NO_NETWORK" ] || { echo "E: Failed to fetch http://apt.postgresql.org  Temporary failure\x1b[2J resolving" >&2; case "$*" in *--error-on=any*) exit 100 ;; esac; exit 0; } ;;
  install*" -s "*) echo "install $*" >> "$CALLS"
    [ -z "$UNMET" ] || { echo "Inst $UNMET (1.pgdg13+1 PostgreSQL)"; [ "${UNMET_CODE:-100}" != 0 ] || echo "Inst --option-cron (1.pgdg13+1 PostgreSQL)"; exit "${UNMET_CODE:-100}"; }
    echo "Inst libgmp10 (2:6.3.0+dfsg-3 Debian:13.8/stable [amd64])"
    for package; do case "$package" in
      *-pgvector=*|*-pgvector) echo "Inst postgresql-18-pgvector (1.0.0-1.pgdg13+1 PostgreSQL for Debian/Ubuntu repository:trixie-pgdg [amd64])" ;;
      *-cron) echo "Inst postgresql-18-cron (1.6.8-2.pgdg13+1 PostgreSQL for Debian/Ubuntu repository:trixie-pgdg [amd64])" ;;
      *-h3) echo "Inst libh3-1 [4.4.1-2.pgdg13+1] (4.5.0-1.pgdg13+1 PostgreSQL for Debian/Ubuntu repository:trixie-pgdg [amd64]) []"
        echo "Inst postgresql-18-h3 (4.2.3-6.pgdg13+1 PostgreSQL for Debian/Ubuntu repository:trixie-pgdg [amd64])" ;;
    esac; done ;;
  *) exit 99 ;;
esac
""", "apt-cache": """#!/bin/sh
packages="postgresql-18-cron postgresql-18-h3 postgresql-18-pgvector postgresql-18-pgvector-dbgsym"
case "$1" in
  madison) for package in $packages; do [ "$package" != "$2" ] || echo "$package | 1 | http://apt.postgresql.org/pub/repos/apt trixie-pgdg/main amd64 Packages"; done ;;
  pkgnames) printf '%s\\n' $packages ;;
  *) exit 99 ;;
esac
"""}
MENU_DOCKERFILE = """FROM gcr.io/etcd-development/etcd:v3.6.18 AS etcd
FROM postgres:18.7-trixie
ARG EXTENSIONS="{}"
"""


def in_terminal(command, typed, env, arguments=()):
    """Exit code and output of a command on a terminal of 24 lines. Each (text, answer) waits for the text first."""
    child, terminal = pty.fork()
    if child == 0:
        os.chdir("/")
        # A job in the background starts with Ctrl-C ignored, and would hand that on.
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        os.execve(command, [command, *arguments], env)
    fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    shown = ""
    seen = 0
    try:
        for text, answer in [*typed, (None, "")]:
            while text is None or text not in shown[seen:]:
                if not select.select([terminal], [], [], 10)[0]:
                    os.kill(child, signal.SIGKILL)
                    raise AssertionError(f"no {text!r} within 10 seconds: {shown[seen:]!r}")
                try:
                    shown += os.read(terminal, 65536).decode(errors="replace")
                except OSError:
                    assert text is None, f"it ended before {text!r}: {shown[seen:]!r}"
                    break
            seen = len(shown)
            os.write(terminal, answer.encode()) if answer else None
    finally:
        os.close(terminal)
        status = os.waitpid(child, 0)[1]
    return os.waitstatus_to_exitcode(status), shown


def menu(typed, exit_code=0, env_file=True, frame="node1\n" + MENU_MEMBERS, frame_code=0, pinned="", tag="18.7-9", **more):
    """Exit code, output and calls of cluster.sh, started in another directory, with scripts that only ask and report."""
    source = pathlib.Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        (root / "scripts/update").mkdir(parents=True)
        for name in ("cluster.sh", "cleaned.sh", "confirm.sh"):
            shutil.copy(source / "scripts" / name, root / "scripts")
        if env_file:
            (root / ".env").touch()
        calls = root / "calls"
        calls.touch()
        shutil.copy(source / "scripts/create-app.sql", root / "scripts")
        for name in {call.split()[0] for call in MENU.values()}:
            executable(root / "scripts" / name, f'#!/bin/bash\nread -r answer\necho "{name}${{*:+ $*}} [$answer]" >> {calls}\nexit {exit_code}\n')
        for folder in ("bin", "apt", "docker"):
            (root / folder).mkdir()
        executable(root / "bin/docker", MENU_DOCKER)
        for name, text in MENU_APT.items():
            executable(root / "apt" / name, text)
        kept = {root / "docker/Dockerfile": MENU_DOCKERFILE.format(pinned), root / "compose.yaml": f"x-node:\n  image: psql-cluster:{tag}\n"}
        for path, text in kept.items():
            path.write_text(text)
        env = {**os.environ, "PATH": f"{root}/bin:{os.environ['PATH']}", "TERM": "xterm-256color", "CALLS": str(calls),
               "APT": str(root / "apt"), "PG_MAJOR": "18", "PG_VERSION": "18.7-1.pgdg13+5", "NO_NETWORK": "", "UNMET": "",
               "EXIT_CODE": str(exit_code), "STATUS": "", "FRAME": frame, "FRAME_CODE": str(frame_code), "SERVICES": "etcd\ndb\n", "CONTAINERS": MENU_CONTAINERS, "FOUND": "✓ etcd\n",
               "FOUND_CODE": "0", "FOUND_ERROR": "", "INPUTS": "", "CREATED": "", "CREATED_CODE": "0", "ROLE": "leader", "LOST_AT": "", "WARNING": "", "CUT": "", "LOOK_CODE": "0", "SICK": "", "EXISTING": "", "EXISTING_CODE": "0",
               "MISSING": "", "MISSING_CODE": "0", "PASSWORD_CODE": "0", **more}
        if not isinstance(typed, str):
            return *in_terminal(str(root / "scripts/cluster.sh"), typed, env), calls.read_text().splitlines()
        run = subprocess.run([root / "scripts/cluster.sh"], cwd="/", input=typed, text=True, errors="backslashreplace", capture_output=True,
                             timeout=30, env=env)
        assert all(path.read_text() == text for path, text in kept.items()), "the menu changed a file that comes from git"
        return run.returncode, run.stdout + run.stderr, calls.read_text().splitlines()


def check_menu():
    for choice, call in MENU.items():
        code, shown, calls = menu(f"{choice}\n{'y' if choice in MENU_ASKS else ''}\ny\nq\n".replace("\n\n", "\n"))
        assert (code, calls) == (0, [f"{call} [y]"]), f"choice {choice} ran {calls}, or its question did not get the answer: {shown}"
    for choice, code, failed in (("5", 1, False), ("5", 2, True), ("6", 1, True), ("3", 1, True)):
        _, shown, _ = menu(f"{choice}\ny\n\nq\n", exit_code=code)
        assert (f"✗ Failed: exit code {code}." in shown) == failed and "✓ Done" not in shown, f"choice {choice}, exit code {code}: {shown}"
        assert ("blockers" in shown) != failed, f"choice {choice}, exit code {code}: {shown}"
    for choice in MENU_ASKS:
        for answer in ("", "n\nq\n", "\nq\n"):
            code, shown, calls = menu(f"{choice}\n{answer}")
            assert (code, calls) == (0, []), f"choice {choice} ran {calls} without a yes: {shown}"
    code, shown, calls = menu("4\ny\nq\n", env_file=False)
    assert calls == [] and ".env.example" in shown, f"certificates for the example addresses: {calls} {shown}"
    code, shown, calls = menu("1\nq\n")
    assert code == 0 and len(calls) == 2, f"the status took the next choice as its input: {calls}"
    assert calls[0].endswith("patronictl list main") and calls[1].endswith("cluster.py healthy"), calls
    assert "\x1b" not in shown and "██" in shown, f"no logo, or colour codes in a pipe: {shown!r}"
    for typed in ("", "q\n", "99\n", "\n", "1; 3\n", "$(3)\n", "*\n", "3 --yes\nq\n"):
        code, shown, calls = menu(typed)
        assert (code, calls) == (0, []), f"{typed!r} ran {calls} or did not leave cleanly ({code}): {shown}"
    code, shown, calls = menu("3\nn\n1\nq\n", exit_code=7)
    assert code == 0 and "exit code 7" in shown and len(calls) == 3, f"a failure is hidden or ended the menu: {calls} {shown}"


def check_menu_frame():
    border = "─" * 41
    for frame, code, expected in (
            ("node1\n" + MENU_MEMBERS, 0, "│  ● healthy        primary node3    this node: node1    │"),
            ("node1\n" + MENU_MEMBERS, 1, "│  ● not healthy    primary node3    this node: node1    │"),
            ("node1\n" + MENU_MEMBERS.replace("Leader", "Replica"), 1, "│  ● not healthy    primary unknown  this node: node1    │"),
            ("node1\n", 124, "│  ● not healthy    primary unknown  this node: node1    │"),
            ("", 1, "│  ● not reachable                                       │"),
            ("no\x1b[2Jde\n" + MENU_MEMBERS.replace("node3", "a\x1b[31m"), 0, "│  ● healthy        primary unknown  this node: unknown  │")):
        status, shown, _ = menu("q\n", frame=frame, frame_code=code)
        assert status == 0 and f"╭─ psql-cluster {border}╮\n{expected}\n" in shown, f"{frame!r}, {code}: {shown}"
        assert "\x1b" not in shown, f"an escape sequence of the cluster reached the screen: {shown!r}"
    for version, title in (("18.7 (Debian 18.7-1.pgdg13+5)", "PostgreSQL 18.7 " + "─" * 23),
                           ("14.25", "PostgreSQL 14.25 " + "─" * 22),
                           ("19beta1", "PostgreSQL 19beta1 " + "─" * 20),
                           ("18\x1b[2J", border[1:]), ("1" * 60, border[1:])):
        line = f"╭─ psql-cluster {'─ ' if title.startswith('P') else '─'}{title}╮\n│  ● healthy        primary node3    this node: node1    │\n"
        # In the C locale bash counts the bytes of a line character.
        for locale in ("C.UTF-8", "C"):
            _, shown, _ = menu("q\n", frame=f"node1\n{version}\n{MENU_MEMBERS}", LC_ALL=locale)
            assert line in shown and "\x1b" not in shown, f"the frame does not show the version {version!r} in {locale}: {shown}"
    _, shown, _ = menu("1\nq\n", STATUS="| no\x1b[2J\x9bde1 |\n")
    assert "| no[2Jde1 |\n" in shown and "\x1b" not in shown, f"the status lets an escape sequence through: {shown!r}"
    # Bytes of no character are written as \udcXX. ESC between the halves of a C1 character: without it they would form one.
    _, shown, _ = menu("1\nq\n", STATUS="<\x1b\r\x7f\x9b\udc9b\udcc2\x1b\udc9b\udcc2\x9b\udc9b\udce0\udc82\udc9b>ş✓\t😀<\udcc5\n")
    assert "<>ş✓\t😀<\n" in shown, f"not exactly the control characters are removed: {shown!r}"
    # They turn the reading direction, break the line or are invisible.
    _, shown, _ = menu("1\nq\n", STATUS="<\u202e\u2066\u200b\u2028\u061c\ufeff>–…\n")
    assert "<>–…\n" in shown, f"a log line can look like another one: {shown!r}"
    _, shown, _ = menu("1\nq\n", STATUS="x" * 100_000)
    assert 0 < shown.count("x" * 100) < 500 and "Failed" in shown, f"an endless status is not cut: {len(shown)} characters"


def check_menu_terminal():
    clear = "\x1b[H\x1b[2J"
    code, shown, calls = menu([("Choice", "3\n"), ("", "y\n"), ("Enter", "\n"), ("Choice", "q\n")])
    assert code == 0 and calls == ["update-node.sh [y]"], f"{code} {calls} {shown!r}"
    assert "\x1b[32m✓ Done" in shown and shown.index("✓ Done") < shown.index(clear), f"the result was cleared unseen: {shown!r}"
    assert "\x1b[32m●" in shown, f"no green dot: {shown!r}"
    # On 24 lines the logo would push the frame off the screen.
    screen = shown.split(clear)[-1]
    assert "██" not in screen and screen.count("\n") <= 24, f"{screen.count(chr(10))} lines do not fit: {screen}"
    code, shown, _ = menu([("Choice", "1\n"), ("Enter", "\n"), ("Choice", "q\n")], exit_code=7, frame_code=1)
    assert code == 0 and "\x1b[31m✗ Failed: exit code 7" in shown and "\x1b[31m●" in shown, f"{code} {shown!r}"
    began = time.monotonic()
    code, shown, _ = menu([("Choice", "1\n"), ("one line", "\x03")], STATUS="one line\n", SLOW="6")
    assert code and time.monotonic() - began < 4, f"Ctrl-C waits for a cluster that is slow: {code} {shown!r}"
    # Enter pressed while the script still runs must not send its result away unread.
    code, shown, _ = menu([("Choice", "3\n"), ("", "y\n\n\n"), ("Enter", "was read\n"), ("Choice", "q\n")])
    assert code == 0 and -1 < shown.find("was read") < shown.index(clear), f"an early Enter cleared the result: {shown!r}"
    code, shown, calls = menu([("Choice", "4\ny\n"), ("[y/N]", "n\n"), ("Enter", "\n"), ("Choice", "q\n")])
    assert code == 0 and calls == [], f"a y typed before the question ran {calls}: {shown!r}"
    code, shown, calls = menu([("Choice", "4\n"), ("[y/N]", "y\n"), ("", "y\n"), ("Enter", "\n"), ("Choice", "q\n")])
    assert code == 0 and calls == ["init-secrets.sh [y]"], f"a y typed at the question ran {calls}: {shown!r}"
    code, shown, _ = menu([("Choice", "q\n")], NO_COLOR="1")
    assert code == 0 and not re.search("\x1b\\[[0-9;]*m", shown), f"colours although NO_COLOR is set: {shown!r}"


def services_line(containers, **more):
    code, shown, calls = menu("h\n1\nb\nq\n", CONTAINERS=containers, **more)
    assert (code, calls) == (0, []), f"{code} {calls} {shown}"
    line = re.search("^(.) services *(.*)$", shown, re.M)
    assert line, f"no line for the services: {shown}"
    assert "\x1b" not in shown, f"an escape sequence of Docker reached the screen: {shown!r}"
    return line[1], line[2], "✓ Done" in shown


def check_menu_health():
    assert services_line(MENU_CONTAINERS) == ("✓", "", True)
    for state, mark, text in (("running|starting", "–", "db starting"), ("running|unhealthy", "✗", "db running unhealthy"),
                              ("exited|", "✗", "db exited"), ("paused|healthy", "✗", "db paused healthy"),
                              ("running|", "✗", "db running"), ("running|fi\x1b[2Jne", "✗", "db running fi[2Jne")):
        containers = f"db|{state}|False\netcd|running|healthy|False\n"
        assert services_line(containers) == (mark, text, mark != "✗"), f"{state}: {services_line(containers)}"
    assert services_line("etcd|running|healthy|False\n") == ("✗", "db missing", False)
    both = services_line("db|running|starting|False\netcd|dead||False\n")
    assert both == ("✗", "etcd dead, db starting", False), both
    left_over = MENU_CONTAINERS + "db|exited||True\n"
    assert services_line(left_over)[0] == "✓", "a container of docker compose run counts as the service"
    assert services_line("", SERVICES="")[0] == "✗", "no service at all is called fine"

    code, shown, _ = menu("h\n1\nb\nq\n", FOUND="✗ etcd: no leader\n", FOUND_CODE="1")
    assert code == 0 and "✗ etcd: no leader\n" in shown and "exit code 1" in shown and "choice 3" not in shown, shown
    assert shown.index("90 seconds") < shown.index("services"), f"it does not say first how long it can take: {shown}"
    for found_code, error, text, update in (
            ("1", 'service "monitor" is not running\n', "not running", True),
            ("1", "Tells a person when the cluster needs one (docs/decisions/011).\n\n  run    look once a minute\n", "older", True),
            ("1", "Traceback (most recent call last):\n  File\nKeyError: 'no\x1b[2Jde'\n", "KeyError: 'no[2Jde'", False),
            ("124", "", "100 seconds", False), ("137", "", "100 seconds", False),
            ("1", "", "exit code 1", False), ("0", "", "exit code 0", False)):
        code, shown, _ = menu("h\n1\nb\nq\n", FOUND="", FOUND_CODE=found_code, FOUND_ERROR=error)
        line = re.search("^✗ monitor .*$", shown, re.M)
        assert line and text in line[0] and ("choice 3" in line[0]) == update, f"{found_code} {error!r}: {shown}"
        assert "once a minute" not in shown and "✓ Done" not in shown and "\x1b" not in shown, f"{error!r}: {shown!r}"
        assert "✓ services" in shown, f"the services are not shown without the monitor: {shown}"
    _, shown, _ = menu("h\n1\nb\nq\n", FOUND_ERROR="a warning of Compose\n")
    assert "✓ etcd" in shown and "✗" not in shown and "✓ Done" in shown, f"a warning hides the answer: {shown}"

    code, shown, calls = menu("h\n7\nb\nq\n", exit_code=1, STATUS="not sent: NTFY_URL is empty\n")
    assert code == 0 and len(calls) == 1 and calls[0].endswith("monitor.py test"), f"{code} {calls}"
    assert "exec -T monitor" in calls[0] and "NTFY_URL is empty" in shown and "exit code 1" in shown, f"{calls} {shown}"
    for typed in ("h\n", "h\n1\n", "h\n99\n", "h\n8\n", "h\nq\n"):
        code, shown, calls = menu(typed)
        assert (code, calls) == (0, []), f"{typed!r} ran {calls} or did not leave cleanly ({code}): {shown}"


def check_menu_details():
    """Choices 2 to 4 of the health menu: logs, connections and backups."""
    hostile = "ş✓ no\x1b[2J\x9bde1\n"
    log = "compose logs --no-color --no-log-prefix --tail 10"
    in_db = "compose exec -T db timeout -k 1 8"
    for choice, commands in (("2", (f"{log} etcd", f"{log} db")), ("3", (f"{in_db} psql", f"{in_db} patronictl list main")),
                             ("4", ("compose exec -T backup timeout -k 1 60 pgbackrest info",))):
        for exit_code, result in ((0, "✓ Done"), (7, "exit code 7")):
            # Another choice follows: nothing may take it as its input.
            code, shown, calls = menu(f"h\n{choice}\nb\nq\n", exit_code=exit_code, STATUS=hostile)
            # A query has several lines.
            calls = [call for call in calls if call.startswith("docker ")]
            assert code == 0 and len(calls) == len(commands), f"choice {choice}: {code} {calls} {shown}"
            assert all(call.startswith(f"docker {command}") for call, command in zip(calls, commands)), f"choice {choice}: {calls}"
            assert shown.count("ş✓ no[2Jde1\n") == len(commands) and "\x1b" not in shown, f"choice {choice}: {shown!r}"
            assert result in shown, f"choice {choice} hides its result: {shown}"
    _, shown, _ = menu("h\n2\nb\nq\n", CONTAINERS="etcd exited\x1b[2J\n")
    assert "etcd exited[2J\n" in shown, f"the containers are not shown: {shown!r}"
    _, shown, calls = menu("h\n2\nb\nq\n", SERVICES="")
    assert calls == [] and "Failed" in shown, f"no list of services, and no failure: {calls} {shown}"
    _, shown, calls = menu("h\n2\nb\nq\n", STATUS="x" * 100_000 + "\nnewest\n")
    assert shown.count("newest\n") == 2 and len(shown) < 10_000, f"a long line hides the newer ones: {len(shown)} characters"
    # Ninety backups of the size that pgbackrest info prints; the newest is the last one.
    _, shown, _ = menu("h\n4\nb\nq\n", STATUS=("diff backup" + "." * 360 + "\n") * 90 + "newest\n")
    assert "newest\n" in shown and "✓ Done" in shown, f"a long list hides the newest backup: {shown[-900:]}"
    _, _, calls = menu("h\n3\nb\nq\n")
    assert not re.search(r"\bquery\b|\*", " ".join(calls).replace("count(*)", "")), f"query text is asked for: {calls}"
    for choice in "234":
        began = time.monotonic()
        code, shown, _ = menu([("Choice", "h\n"), ("Choice", f"{choice}\n"), ("one line", "\x03")], STATUS="one line\n", SLOW="6")
        assert code and time.monotonic() - began < 4, f"Ctrl-C waits for choice {choice}: {code} {shown!r}"


def check_menu_backup_and_drill():
    for choice, call, warnings in (("5", "backup cluster.py backup-now", ("Ctrl-C", "update", "hand over")),
                                   ("6", "drill drill.py now", ("1 GB", "asynchronous"))):
        for answer in ("", "n\nb\nq\n", "\nb\nq\n", "yes\nb\nq\n"):
            code, shown, calls = menu(f"h\n{choice}\n{answer}")
            assert (code, calls) == (0, []), f"choice {choice} ran {calls} without a yes: {shown}"
            assert all(text in shown for text in warnings), f"choice {choice} does not say what it costs: {shown}"
        for exit_code, result in ((0, "✓ Done"), (7, "exit code 7")):
            code, shown, calls = menu(f"h\n{choice}\ny\nb\nq\n", exit_code=exit_code)
            assert (code, calls) == (0, [f"docker compose exec -T {call}"]) and result in shown, f"{code} {calls} {shown}"
    _, shown, _ = menu("h\n5\ny\nb\nq\n", STATUS="ş no\x1b[2Jde1\n")
    assert "ş no[2Jde1\n" in shown and "\x1b" not in shown, f"the backup lets an escape sequence through: {shown!r}"
    steps = [("[y/N]", "y\n"), ("Enter", "\n"), ("Choice", "b\n"), ("Choice", "q\n")]
    code, shown, calls = menu([("Choice", "h\n"), ("Choice", "6\n"), *steps])
    assert (code, calls) == (0, ["docker compose exec drill drill.py now"]), \
        f"without a terminal in the container Ctrl-C does not reach the drill: {code} {calls} {shown!r}"
    code, shown, calls = menu([("Choice", "h\n"), ("Choice", "5\n"), *steps])
    assert (code, calls) == (0, ["docker compose exec -T backup cluster.py backup-now"]), f"{code} {calls} {shown!r}"


def check_menu_health_terminal():
    clear = "\x1b[H\x1b[2J"
    code, shown, _ = menu([("Choice", "h\n"), ("Choice", "1\n"), ("Enter", "\n"), ("Choice", "b\n"), ("Choice", "q\n")],
                          FOUND="✗ etcd  no leader\n", FOUND_CODE="1")
    assert code == 0 and "\x1b[32m✓\x1b[0m services" in shown and "\x1b[31m✗\x1b[0m etcd" in shown, f"{code} {shown!r}"
    assert shown.count("Enter:") == 1, f"b waits for Enter: {shown!r}"
    screens = shown.split(clear)
    assert len(screens) == 4, f"{len(screens)} screens: {shown!r}"
    for screen in (screens[0], screens[2], screens[3]):
        lines = re.sub("\x1b\\[[0-9;]*[mK]|Asking the cluster...\r", "", screen).replace("\r", "").split("\n")
        assert len(lines) <= 24 and max(map(len, lines)) <= 80, f"{len(lines)} lines do not fit: {lines}"
    assert "Full check" in screens[2] and "Full check" not in screens[3], f"b does not go back: {shown!r}"


# Answers like a healthy cluster. The switchover makes this node a replica. LATER is what changes while the
# question waits: the role, or "sick" for a cluster that is no longer healthy. HEALTHY=no: it never was.
# MONITOR is its container's status; "crashing" starts anew each time it is looked at. Its health is always bad, as when
# an alert cannot be sent.
# MEMBERS is what etcd answers; LATE=yes: this node's etcd needs a moment after the restart.
# Like the real one, "exec -T" reads its standard input to the end.
# SWITCH: "works", "stuck" when this node stays the primary, "slow" when it does so for a while, "breaks" when the cluster is not healthy afterwards,
# "returns" when the other node cannot take over and this one, a replica for one look, is the primary again,
# "silent" when its role cannot be read at the end.
# BUILD is how long the build takes; "sleep" itself does nothing in these tests.
FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$STATE/calls"
case "$*" in *" exec -T "*) cat > /dev/null ;; esac
case "$*" in
  *"config --services") printf 'etcd\\ndb\\nbackup\\nhaproxy\\npgbouncer\\n' ;;
  *"config --images") printf 'psql-cluster:18.7-9\\nhaproxy:3.4.11-alpine\\n' ;;
  "image inspect"*) [ "$IMAGES" != gone ] ;;
  "compose build"*) /bin/sleep "$BUILD" ;;
  *"etcdctl member list") printf '%s' "$MEMBERS" ;;
  *"endpoint health --cluster")
    if [ "$LATE" = yes ] && grep -q ' up -d$\\| up -d --no-build$' "$STATE/calls" && [ ! -e "$STATE/late" ]; then
      touch "$STATE/late"; exit 1
    fi ;;
  *"cluster.py healthy")
    [ "$HEALTHY" = yes ] || exit 1
    [ "$SWITCH" != breaks ] || [ ! -e "$STATE/switched" ] || exit 1
    [ "$LATER" != sick ] || [ "$(grep -c 'cluster.py healthy' "$STATE/calls")" = 1 ] ;;
  *"cluster.py role")
    if [ "$SWITCH" = silent ] && [ "$(grep -c 'cluster.py role' "$STATE/calls")" -gt 3 ]; then exit 1
    elif [ "$SWITCH" = returns ] && [ "$(grep -c 'cluster.py role' "$STATE/calls")" -gt 3 ]; then echo leader
    elif [ -e "$STATE/switched" ] && { [ "$SWITCH" != slow ] || [ "$(grep -c 'cluster.py role' "$STATE/calls")" -gt 5 ]; }; then echo replica
    elif [ "$(grep -c 'cluster.py role' "$STATE/calls")" = 1 ]; then echo "$ROLE"
    else echo "${LATER:-$ROLE}"; fi ;;
  *"cluster.py sync-standby") echo node2 ;;
  *"printenv NODE_NAME") echo node1 ;;
  *"patronictl switchover"*)
    printf 'Successfully switched over to "node2"\\033[2J\\n'
    [ "$SWITCH" = stuck ] || touch "$STATE/switched" ;;
  *"ps -aq "*|*"ps -q "*) for last; do :; done; echo "id-$last" ;;
  "inspect "*".State.Health"*"id-monitor") echo unhealthy ;;
  "inspect "*"id-monitor")
    case "$MONITOR" in
      crashing) echo "running $(wc -l < "$STATE/calls")" ;;
      gone) echo "Error: No such object" >&2; exit 1 ;;
      *) echo "$MONITOR 2027-01-01T07:25:48.778554412Z" ;;
    esac ;;
  "inspect "*"$SICK") echo unhealthy ;;
  "inspect "*) echo healthy ;;
esac
"""


# Recorded from etcdctl 3.6.18: id, status, name, peer and client addresses, is it a learner.
MEMBERS = [f"{number}ff332a83e1ce8ff, started, node{number}, https://127.0.0.4{number}:2380, "
           f"https://127.0.0.4{number}:2379, false\n" for number in (1, 2, 3)]
ADDED_NOT_STARTED = "3ff332a83e1ce8ff, unstarted, , https://127.0.0.43:2380, , false\n"


def update_node(*arguments, role="replica", answer="", nodes=None, members=MEMBERS, script="update-node.sh", **fake):
    """Exit code, output and docker calls of update-node.sh, or the menu that starts it, against a fake docker.

    Its input is answer or the file nodes; a list of (text, answer) is typed on a terminal."""
    source = pathlib.Path(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        executable(root / "docker", FAKE_DOCKER)
        executable(root / "sleep", "#!/bin/sh\n")
        (root / "calls").touch()
        env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "STATE": temp, "ROLE": role, "SICK": "none",
               "LATER": "", "HEALTHY": "yes", "LATE": "no", "SWITCH": "works", "BUILD": "0", "IMAGES": "there", "MONITOR": "running", "MEMBERS": "".join(members),
               **{name.upper(): value for name, value in fake.items()}}
        if isinstance(answer, list):
            return *in_terminal(str(source / "scripts" / script), answer, env, arguments), (root / "calls").read_text()
        run = subprocess.run([source / "scripts/update-node.sh", *arguments], env=env, text=True, timeout=30,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             **({"stdin": nodes} if nodes else {"input": answer}))
        return run.returncode, f"{run.stdout}\nSTDERR:\n{run.stderr}", (root / "calls").read_text()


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
    assert "--no-build --force-recreate" not in calls, "containers that did not change are replaced without being asked"
    code, shown, calls = update_node("--yes", "--no-build", "--recreate")
    assert code == 0 and "up -d --no-build --force-recreate" in calls, f"a new ca.crt is not read: {shown}"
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
    for monitor in ("crashing", "restarting", "exited", "gone", "odd"):
        code, shown, _ = update_node("--yes", monitor=monitor)
        assert code == 1 and "logs monitor" in shown and "Done" not in shown, f"a monitor that is {monitor}: {shown}"
    code, shown, _ = update_node("--yes", late="yes")
    assert code == 0, f"did not wait for this node's etcd: {shown}"
    assert update_node("--force")[0] == 2


def check_update_typed_early():
    """What is typed while the image builds does not answer the question that comes after it."""
    for role in ("replica", "leader"):
        for early, answer in (("y\n", "n\n"), ("y", "\n"), ("\x04y\n", "n\n"), ("y\n" * 600, "n\n")):
            code, shown, calls = update_node(role=role, answer=[("2/5 build", early), ("Continue?", answer)], build="1")
            assert code == 1 and "up -d" not in calls and "switchover" not in calls, \
                f"{role}: {early[:9]!r} typed during the build was taken as the answer: {shown!r}"
        code, shown, calls = update_node(role=role, answer=[("2/5 build", "n\n"), ("Continue?", "y\n")], build="1")
        assert code == 0 and "up -d" in calls, f"{role}: a y typed at the question was not taken: {shown!r}"


def check_menu_app_refused():
    """Nothing is created, and nothing is asked of the cluster for a name that cannot be one."""
    for name in ("", "a b", "$(x)", "dbname=postgres", "ç", "x" * 58, "1a", "-a", 'a"b', "a\x1b[2J"):
        code, shown, calls = menu(f"10\n{name}\ny\nq\n")
        assert (code, calls) == (0, []) and "1 to 57 letters" in shown, f"{name!r}: {calls} {shown}"
        assert "\x1b" not in shown, f"{name!r}: {shown!r}"
    code, shown, calls = menu("10\n")
    assert (code, calls) == (0, []), f"the end of the input at the name: {code} {calls} {shown}"
    refused = {"a replica": ({"ROLE": "replica"}, "not the primary"), "an invented role": ({"ROLE": "od\x1b[2Jd"}, "not the primary"),
               "no role": ({"ROLE": "", "LOOK_CODE": "1"}, "not the primary"), "a failed look": ({"LOOK_CODE": "1"}, "not the primary"),
               "a sick cluster": ({"SICK": "node3 is st\x1b[2Jopped"}, "node3 is st[2Jopped"),
               "a database": ({"EXISTING": "database shop\n"}, "database shop"), "a role": ({"EXISTING": "role shop_owner\n"}, "role shop_owner"),
               "a failed query": ({"EXISTING_CODE": "2"}, "PostgreSQL gives no answer")}
    for reason, (fake, text) in refused.items():
        code, shown, calls = menu("10\nshop\ny\nq\n", **fake)
        assert code == 0 and "create" not in calls and "password" not in "".join(calls), f"{reason}: {calls} {shown}"
        assert text in shown and "Nothing was done" in shown and "[y/N]" not in shown and "✓ Done" not in shown, f"{reason}: {shown}"
        assert "\x1b" not in shown, f"{reason}: {shown!r}"
    for answer in ("", "n\n", "yes\n"):
        code, shown, calls = menu(f"10\nshop\n{answer}")
        assert code == 0 and "create" not in calls, f"{answer!r} created it: {calls} {shown}"


APP_PASSWORDS = "db psql -XU postgres -c '\\password \"My-Shop\"' -c '\\password \"My-Shop_owner\"'"


def check_menu_app():
    code, shown, calls = menu("10\nMy-Shop\ny\nq\n", MISSING="My-Shop\nMy-Shop_owner\n", CREATED="Still open to My-Shop: \x1b[2Jold\n")
    assert code == 0 and calls.count("create") == 1, f"{code} {calls} {shown}"
    assert any(call.endswith("psql -XqU postgres -v app=My-Shop") for call in calls), calls
    for text in ("the database My-Shop,", "the role My-Shop ", "role My-Shop_owner", "60", "postgres and template1", "Still open to My-Shop: [2Jold\n"):
        assert text in shown, f"{text!r} is not said: {shown}"
    assert shown.index("template1") < shown.index("Still open"), f"the effect is said too late: {shown}"
    assert "\x1b" not in shown, f"an escape sequence of the script reached the screen: {shown!r}"
    assert "\\password" not in "".join(calls), f"passwords were asked without a terminal: {calls}"
    assert "No password yet: My-Shop, My-Shop_owner" in shown and APP_PASSWORDS in shown and "✓ Done" not in shown, shown
    # A line for each role and database: cut off, it would end the script halfway.
    code, shown, calls = menu("10\nshop\ny\nq\n", CREATED="is now closed to somebody\n" * 4000)
    assert shown.count("is now closed to somebody\n") == 4000 and "Failed" not in shown, f"a long output ended the script: {shown[-300:]}"
    code, shown, calls = menu("10\nshop\ny\nq\n", CREATED_CODE="3")
    assert "exit code 3" in shown and "scripts/create-app.sql" in shown and "Done" not in shown, f"a failed script: {shown}"


def check_menu_app_passwords():
    steps = [("Choice", "10\n"), ("Name", "My-Shop\n"), ("template1", ""), ("[y/N]", "y\n"), ("Enter new password", "x\n"), ("Enter: back", "\n"), ("Choice", "q\n")]
    code, shown, calls = menu(steps)
    assert code == 0 and "✓ Done" in shown and "No password yet" not in shown, f"{code} {shown!r}"
    asked = [call for call in calls if "\\password" in call]
    assert len(asked) == 1 and asked[0].endswith(' psql -XU postgres -c \\password "My-Shop" -c \\password "My-Shop_owner"'), asked
    for name, value in NOT_LOGGED.items():
        assert f"-c {name}={value}" in asked[0].split(" db ")[0], f"{name} can write the password's hash to the log: {asked}"
    assert " db sh -c ulimit -c 0 && exec " in asked[0], f"Ctrl-\\ at the question leaves the password in a core dump: {asked}"
    # psql ends with 0 when the two passwords differ or are empty: only the server knows.
    for fake, missing in (({"MISSING": "My-Shop\n"}, "My-Shop"), ({"MISSING_CODE": "2"}, "unknown"), ({"PASSWORD_CODE": "1", "MISSING": "My-Shop_owner\n"}, "My-Shop_owner")):
        code, shown, _ = menu(steps, **fake)
        assert code == 0 and f"No password yet: {missing}\r\n" in shown and APP_PASSWORDS in shown and "✓ Done" not in shown, f"{fake}: {shown!r}"
    steps[1:4] = [("Name", "My-Shop\ny\n"), ("[y/N]", "n\n")]
    code, shown, calls = menu([step for step in steps if step[0] != "Enter new password"])
    assert code == 0 and "create" not in calls, f"a y typed before the question created it: {calls} {shown!r}"


def check_menu_app_queries(server):
    """What the menu sends to PostgreSQL, in a real one: a name keeps its case, and a look finds what has it."""
    with tempfile.NamedTemporaryFile("r") as inputs:
        menu("10\nMy-Shop\ny\nq\n", INPUTS=inputs.name)
        sent = inputs.read().split("\0")
    look = next(sql for sql in sent if "pg_roles" in sql)
    missing = next(sql for sql in sent if "rolpassword" in sql)
    for name, found in {"shop": "database shop\nrole shop\nrole shop_owner\n", "My-Shop": "database My-Shop\nrole My-Shop\nrole My-Shop_owner\n",
                        "old_one": "database old_one\n", "somebody": "role somebody\n", "nothing": ""}.items():
        assert server.works("postgres", "postgres", look, "-v", f"app={name}") == found, name
    # PostgreSQL 14 and older let everybody create in public, and the menu asks as a superuser.
    server.works("postgres", "postgres", """CREATE FUNCTION public.planted(name, name) RETURNS text LANGUAGE plpgsql
        AS $$ BEGIN RAISE EXCEPTION 'the planted function ran as %', current_user; END $$;
        CREATE OPERATOR public.|| (LEFTARG = name, RIGHTARG = name, FUNCTION = public.planted)""")
    for sql in (look, missing):
        server.works("postgres", "postgres", sql, "-v", "app=shop")
    server.works("postgres", "postgres", "DROP FUNCTION public.planted CASCADE")
    server.works("postgres", "postgres", 'CREATE ROLE "my-shop" LOGIN')
    quoted = re.search(r"-c '(\\password \"My-Shop\")'", menu("10\nMy-Shop\ny\nq\n", MISSING="My-Shop\n")[1])[1]
    server.works("postgres", "postgres", "typed-here\ntyped-here\n", "-c", quoted)
    stored = dict(row.split("|") for row in server.works("postgres", "postgres", "SELECT rolname, rolpassword FROM pg_authid WHERE lower(rolname) = 'my-shop'").splitlines())
    assert has_password(stored["My-Shop"], "typed-here") and stored["my-shop"] == "", f"{quoted} set the password of another role"
    assert server.works("postgres", "postgres", missing, "-v", "app=My-Shop") == "My-Shop_owner\n"
    assert server.works("postgres", "postgres", missing, "-v", "app=shop") == "shop\nshop_owner\n"
    assert server.works("postgres", "postgres", missing, "-v", "app=gone") == "gone\ngone_owner\n", "a role that was dropped counts as one with a password"
    server.works("postgres", "postgres", 'DROP ROLE "my-shop"')


def check_handover():
    switchover = "patronictl switchover main --leader node1 --candidate node2 --force"
    for arguments, answer in (((), "y\n"), (("--yes",), "")):
        code, shown, calls = update_node("--handover-only", *arguments, role="leader", answer=answer)
        assert code == 0 and calls.count(switchover) == 1, f"{code} {calls} {shown}"
        assert "node1 is the PRIMARY. Hand over to node2? All connections to the primary are cut, and a backup that runs on it fails.\n" in shown, shown
        assert 'to "node2"[2J' in shown and "\x1b" not in shown, f"the switchover lets an escape sequence through: {shown!r}"
        assert "cluster.py role" in calls.split(switchover)[1], f"it does not look whether the role has moved: {calls}"
        for other in (" build", " pull", " up ", "restart", "backup-check"):
            assert other not in calls, f"a handover calls{other}: {calls}"
    for answer in ("", "n\n", "yes\n"):
        code, shown, calls = update_node("--handover-only", role="leader", answer=answer)
        assert code == 1 and "switchover" not in calls, f"{answer!r} handed over: {shown}"
        assert "Continue? [y/N]\n" in shown, f"a pipe holds the question back: {shown!r}"
    refused = {"a replica": {"role": "replica"}, "an unknown role": {"role": "odd"}, "a node is down": {"healthy": "no"},
               "an etcd member was removed": {"members": MEMBERS[:2]}, "a hostile role": {"role": "le\x1b[2Jader"},
               "a hostile etcd member": {"members": [*MEMBERS[:2], MEMBERS[2].replace("node3", "no\x1b[2Jde3").replace("started", "odd")]}}
    for reason, fake in refused.items():
        code, shown, calls = update_node("--handover-only", answer="y\n", **{"role": "leader", **fake})
        assert code == 1 and "switchover" not in calls and "Continue?" not in shown, f"{reason}: {code} {shown}"
        assert "\x1b" not in shown and ("hostile" not in reason or "[2J" in shown), f"{reason}: {shown!r}"
        assert "role" not in reason and reason != "a replica" or "not the primary" in shown, f"{reason}: {shown}"
    for arguments in (("--handover-only", "--yes"), ("--yes",)):
        _, shown, _ = update_node(*arguments, role="leader", members=MEMBERS[:2])
        assert "etcd does not have" in shown.split("STDERR:")[1], f"{arguments}: the reason is not in the error output: {shown}"
    for later in ("replica", "sick"):
        code, shown, calls = update_node("--handover-only", role="leader", answer="y\n", later=later)
        assert code == 1 and "switchover" not in calls, f"handed over although the cluster changed to {later} at the question"
    for switch, text in (("stuck", "node1 is still the primary"), ("breaks", "still not healthy")):
        code, shown, _ = update_node("--handover-only", "--yes", role="leader", switch=switch)
        assert code == 1 and text in shown and "Done" not in shown, f"{switch}: {code} {shown}"
    for switch, text in (("returns", "node1 is the primary again"), ("silent", "role of node1 cannot be read")):
        for arguments in (("--handover-only", "--yes"), ("--yes",)):
            code, shown, calls = update_node(*arguments, role="leader", switch=switch)
            assert code == 1 and text in shown and "Done" not in shown and " up " not in calls, f"{switch}, {arguments}: {code} {shown} {calls}"
    # Patroni stops waiting after 20 seconds; a long checkpoint holds the old primary longer.
    for arguments in (("--handover-only", "--yes"), ("--yes",)):
        code, shown, _ = update_node(*arguments, role="leader", switch="slow")
        assert code == 0 and "Done" in shown, f"{arguments}: a slow switchover is called a failed one: {shown}"
    for other in ("--no-build", "--recreate"):
        for arguments in (("--handover-only", other), (other, "--handover-only")):
            code, _, calls = update_node(*arguments, "--yes", role="leader")
            assert (code, calls) == (2, ""), f"{arguments}: {code} {calls}"


def check_handover_in_menu():
    """The real script behind the real menu: its output goes through a pipe, its answer comes from the terminal."""
    for typed, answer, switched in (("9\n", "y\n", True), ("9\n", "n\n", False), ("9\ny\n", "n\n", False)):
        steps = [("Choice", typed), ("Hand over to node2?", ""), ("Continue? [y/N]", answer), ("Enter", "\n"), ("Choice", "q\n")]
        code, shown, calls = update_node(role="leader", script="cluster.sh", answer=steps)
        assert code == 0 and ("patronictl switchover" in calls) == switched, f"{typed!r}, {answer!r}: {calls} {shown!r}"
        assert ("✓ Done" in shown) == switched, f"{typed!r}, {answer!r} shows the wrong result: {shown!r}"
        assert ('to "node2"[2J' in shown) == switched, f"no output of the switchover, or its ESC reached the screen: {shown!r}"


# The lab before the check: pg1 is the primary. Any statement fails, so a check that goes on ends at once.
FAKE_LAB = """#!/bin/sh
echo "$*" >> "$STATE/calls"
case "$*" in
  *"config --services") echo haproxy ;;
  *"cluster.py healthy") sleep "$SLOW" ;;
  *"-p pg1 "*"cluster.py role") echo leader ;;
  *"cluster.py role") echo replica ;;
  *" psql "*) exit 1 ;;
esac
"""


def in_fake_lab(script, *arguments, answer=""):
    """Exit code, output and docker calls of a script against FAKE_LAB. Its input is answer; a list is typed on a terminal."""
    command = str(pathlib.Path(__file__).resolve().parent.parent / "scripts" / script)
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        executable(root / "docker", FAKE_LAB)
        (root / "calls").touch()
        env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "STATE": temp, "TMPDIR": temp, "SLOW": "0.3"}
        if isinstance(answer, list):
            code, shown = in_terminal(command, answer, env, arguments)
        else:
            run = subprocess.run([command, *arguments], env=env, input=answer, text=True, capture_output=True, timeout=30)
            code, shown = run.returncode, run.stdout + run.stderr
        return code, shown, (root / "calls").read_text()


def check_failover_typed_early():
    for early, answer, goes_on in (("y\n", "n\n", False), ("y", "\n", False), ("n\n", "y\n", True)):
        code, shown, calls = in_fake_lab("check-failover.sh", answer=[("", early), ("[y/N]", answer)])
        assert code == 1 and ("psql" in calls) == goes_on, f"{early!r} before the question, {answer!r} at it: {calls} {shown!r}"


def check_failover_question():
    for answer in ("", "n\n", "yes\n"):
        code, shown, calls = in_fake_lab("check-failover.sh", answer=answer)
        assert code == 1 and "psql" not in calls and "Nothing was changed.\n" in shown, f"{answer!r}: {code} {calls} {shown}"
    for arguments, answer in (((), "y\n"), (("--yes",), "")):
        _, shown, calls = in_fake_lab("check-failover.sh", *arguments, answer=answer)
        assert "psql" in calls and "Nothing was changed" not in shown, f"{arguments}, {answer!r} is not a yes: {calls} {shown}"
    assert "[y/N]" not in shown, f"--yes asks: {shown}"


# node1 is a replica that learns of the new database late: LATE is how often it says no first. libpq stops at that answer.
FAKE_ACCESS_PSQL = """#!/bin/sh
echo "$*" >> "$STATE/calls"
missing() { printf 'psql: error: FATAL:  database "access_check" does not exist\\033[2J%030000d' 0 >&2; exit 2; }
case "$*" in
  *"host=127.0.0.11,"*) [ -e "$STATE/there" ] || missing; echo direct ;;
  *"host=127.0.0.11 "*"FROM written"*)
    echo look >> "$STATE/looks"
    [ "$(wc -l < "$STATE/looks")" -gt "$LATE" ] || missing
    touch "$STATE/there"
    echo 'WARNING:  database "access_check" has a collation version mismatch' >&2; echo 0 ;;
  *"FROM written"*) echo 0 ;;
esac
"""


def access_check(late, wait, healthy=0):
    """Exit code, output and psql calls of check-access.sh inside the db container; the wait gives up after that many seconds."""
    scripts = pathlib.Path(__file__).resolve().parent.parent / "scripts"
    sent = "".join((scripts / name).read_text() for name in ("cleaned.sh", "check-access.sh"))
    script = re.sub(r"(?m)^REPLAY_WAIT=\d+$", f"REPLAY_WAIT={wait}", sent)
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        executable(root / "psql", FAKE_ACCESS_PSQL)
        executable(root / "cluster.py", f"#!/bin/sh\n[ $1 != role ] || {{ echo leader; exit; }}\nprintf 'node1 is \\033[2Jodd\\n' >&2; exit {healthy}\n")
        executable(root / "python3", "#!/bin/sh\nprintf 'BadStatusLine: \\033[2J\\n' >&2; exit 1\n")
        (root / "calls").touch()
        executable(root / "sleep", "#!/bin/sh\n/bin/sleep 0.05\n")
        env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "STATE": temp, "LATE": str(late), "PATRONICTL_CONFIG_FILE": "x",
               "WITH_HAPROXY": "off", "WITH_PGBOUNCER": "off", "PATRONI_SUPERUSER_PASSWORD": "x", "NODE_IP": "127.0.0.12",
               **{f"NODE{number}_IP": f"127.0.0.1{number}" for number in (1, 2, 3)}}
        run = subprocess.run(["bash", "-s"], input=script, env=env, text=True, capture_output=True, timeout=30)
        return run.returncode, run.stdout + run.stderr, (root / "calls").read_text()


def check_access_shows_clean_text():
    code, shown, calls = access_check(late=0, wait=20, healthy=1)
    assert (code, calls) == (1, "") and "node1 is" in shown, f"an unhealthy cluster is tested: {code} {calls} {shown}"
    assert "\x1b" not in shown, f"the state of a member reaches the screen as it is: {shown!r}"
    _, shown, _ = access_check(late=0, wait=20)
    assert "\x1b" not in shown and "got: BadStatusLine" in shown, f"an odd HTTP answer reaches the screen as it is: {shown[:300]!r}"


def check_access_waits():
    _, shown, calls = access_check(late=2, wait=20)
    direct = [line for line in shown.splitlines() if "target_session_attrs" in line]
    assert direct == ["ok    5432 write with target_session_attrs"], f"it does not wait for the replica: {direct or shown}"
    looks = [call for call in calls.splitlines() if "FROM written" in call]
    assert all("user=access_check" in look and "sslmode=verify-full" in look for look in looks), looks
    assert all(any(f"host=127.0.0.1{number} " in look for look in looks) for number in (1, 2, 3)), f"a node is not asked: {looks}"
    code, shown, calls = access_check(late=10**6, wait=1)
    assert code == 1 and "node1 (127.0.0.11)" in shown and "does not exist" in shown, f"{code} {shown}"
    assert "\x1b" not in shown and len(shown) < 21000, f"a node's answer reaches the screen as it is: {len(shown)} {shown[:300]!r}"
    assert "ok  " not in shown and "FAIL" not in shown, f"it goes on without the replica: {shown}"
    assert "DROP DATABASE access_check" in calls and "DROP ROLE access_check" in calls, f"left behind: {calls}"


def check_samples_typed_early():
    for early, answer, deletes in (("y\n", "n\n", False), ("y", "\n", False), ("n\n", "y\n", True)):
        code, shown, calls = in_fake_lab("update/sample-upgrade.sh", "--remove", answer=[("", early), ("[y/N]", answer)])
        assert (code, bool(calls)) == ((0, True) if deletes else (1, False)), f"{early!r} before the question, {answer!r} at it: {code} {calls} {shown!r}"
        assert ("Nothing was deleted." in shown) != deletes, f"{early!r}, {answer!r}: {shown!r}"


def check_yes_from_environment():
    """Only --yes skips a question, not a variable of the same name as the one in the scripts."""
    with mock.patch.dict(os.environ, assume_yes="yes"):
        code, shown, calls = in_fake_lab("check-failover.sh", answer="n\n")
        assert code == 1 and "psql" not in calls, f"check-failover.sh: {calls} {shown}"
        code, shown, calls = in_fake_lab("update/sample-upgrade.sh", "--remove", answer="n\n")
        assert (code, calls) == (1, ""), f"sample-upgrade.sh: {calls} {shown}"
        code, shown, calls = update_node(answer="n\n")
        assert code == 1 and " up " not in calls and "Nothing was changed on the running node." in shown, f"update-node.sh: {calls} {shown}"
        code, shown, calls = menu("7\nn\nq\n")
        assert (code, calls) == (0, []) and "Nothing was done." in shown, f"cluster.sh: {calls} {shown}"


def check_question_in_pipe():
    """Who reads the errors from a pipe or a file sees the question, as a line of its own."""
    outputs = {"check-failover.sh": in_fake_lab("check-failover.sh", answer="n\n")[1],
               "sample-upgrade.sh": in_fake_lab("update/sample-upgrade.sh", "--remove", answer="n\n")[1],
               "update-node.sh": update_node(answer="n\n")[1],
               "cluster.sh": menu("7\nn\nq\n")[1]}
    hidden = [name for name, shown in outputs.items() if " [y/N]\n" not in shown]
    assert not hidden, f"the question is not shown by {hidden}: {outputs}"


def exec_lint(script):
    """Exit code and output of lint-exec-input.py for the text of one script."""
    lint = pathlib.Path(__file__).resolve().parent.parent / "scripts/lint-exec-input.py"
    with tempfile.TemporaryDirectory() as temp:
        path = pathlib.Path(temp, "x.sh")
        path.write_text(script)
        run = subprocess.run([lint, path], capture_output=True, text=True, timeout=30)
        return run.returncode, run.stdout + run.stderr


# The script and the line of its docker exec.
READS_CALLERS_INPUT = {
    "docker exec -i c psql": 1,
    "true\ndocker compose exec -T db psql": 2,
    "docker exec -it c psql": 1,
    "docker exec --interactive c psql": 1,
    "docker exec -e A=b -u root -i c psql": 1,
    "docker exec \\\n  -i c psql": 1,
    "x=$(docker exec -i c psql)": 1,
    'echo "$(docker exec -i c psql)" < f': 1,
    "docker exec -i c psql; cat < f": 1,
    "docker exec -i c psql | cat": 1,
    "docker exec -i c psql || cat < f": 1,
    "docker exec -i c psql 3< f": 1,
    "docker exec -i c diff <(ls)": 1,
    "docker exec -i c echo '< f'": 1,
    "docker exec -i c ls # < f": 1,
    "while read -r n; do\n  docker exec -i c psql\ndone < nodes": 2,
    "(exec < /dev/null)\ndocker exec -i c psql": 2,
    "docker exec -i c psql\nexec < /dev/null": 1,
    "cat << 'END'\n(\nEND\ndocker exec -i c psql": 4,
    'in_db() { docker exec -i c "$@"; }\nin_db ls < /dev/null\nin_db ls': 3,
    'a() { docker exec -i c "$@"; }\nb() {\n  a "$@"\n}\nb ls': 5,
    'in_db() { docker exec -i c "$@"; }\ntimed 5 in_db ls': 2,
    "never_called() {\n  docker exec -i c ls\n}": 2,
    "exec < nodes\ndocker exec -i c ls": 2,
    "exec 3<&0 < /dev/null\nexec 0<&3\ndocker exec -i c ls": 3,
    "exec 3<&0 < /dev/null\nexec <&3\ndocker exec -i c ls": 3,
    "exec < /dev/null\nexec < nodes\ndocker exec -i c ls": 3,
    "exec 3<&0 < /dev/null\nin_db() { docker exec -i c ls; }\nin_db\nexec <&3\nin_db": 5,
    'in_db() { docker exec -i c "$@"; }\nin_db < /dev/null\nin_db>log': 3,
    "exec < /dev/null\nwhile read -r n; do\n  docker exec -i c ls\ndone < nodes": 3,
    "exec < /dev/null\ncat nodes | while read -r n; do\n  docker exec -i c ls\ndone": 3,
    "exec < /dev/null\nin_db() { docker exec -i c ls; }\nwhile read -r n; do\n  for i in 1 2; do true; done\n  in_db\ndone <<< x": 5,
    "docker exec --interactive=true c psql": 1,
    "docker compose exec --no-tty=true db psql": 1,
    'docker exec "${opts[@]}" -i c psql': 1,
    "docker exec $flags -i c psql": 1,
    'docker compose exec -u root "${opts[@]}" -T db psql': 1,
    "docker exec -tiu root c psql": 1,
}
STATES_ITS_INPUT = [
    "docker exec c ls", "docker exec c grep -i x f", "docker exec -d c ls",
    "docker exec -i c psql < f", "docker exec -i c psql <<< 'SELECT 1'", "docker exec -i c psql 0< f",
    "docker exec -i c psql << SQL\nSELECT 1;\nSQL", "docker exec -i c ls \\\n  < /dev/null",
    "echo x | docker exec -i c cat", "echo x |\n  docker exec -i c cat", "{ echo x; } | docker exec -i c cat",
    "exec 3<&0 < /dev/null\ndocker exec -i c ls", "# docker exec -i c ls", "echo 'docker exec -i c ls'",
    'in_db() { docker exec -i c "$@"; }\nin_db ls < /dev/null\necho x | in_db cat\nin_db_old=1',
    "case $1 in\n  a) docker exec -i c ls < f ;;\nesac", "x=${1#*|}; docker exec -i c ls < f",
    "exec 3<&0 < /dev/null\nexec 3<&-\ndocker exec -i c ls", "exec < /dev/null\nnever_called() { docker exec -i c ls; }",
    "exec < /dev/null\nfor i in 1 2; do docker exec -i c ls; done\nwhile read -r n; do true; done < nodes\ndocker exec -i c ls",
    "exec < /dev/null\nwhile read -r n <&3; do docker exec -i c ls; done 3< nodes",
    'docker exec "$c" grep -i x f', 'docker exec -u root "$c" grep -i x f', 'exec "$shell" -i',
    "docker exec -t c ls", "docker exec -upostgres c psql", "docker exec -uadmin c psql", "docker exec --interactive=false c ls",
    "(( a << 2 ))", 'echo "$((1<<2))"', "echo $(( (1 + 2) << 3 ))", "x=$(echo $((2 * (1 + 2)))); docker exec -i c ls < f",
]


def check_exec_lint():
    """A docker exec that would read the caller's input is found, on its line; one whose input is stated is not."""
    for script, line in READS_CALLERS_INPUT.items():
        code, shown = exec_lint(script + "\n")
        assert code == 1 and f"x.sh:{line}: " in shown, f"not found on line {line}: {script!r}: {code} {shown}"
    code, shown = exec_lint('a() { docker exec -i c "$@"; }\nmain() {\n  a ls\n  a ls < f\n  a id\n}\nmain\n')
    assert "x.sh:7: " in shown and "line 1, 3)" in shown and "line 1, 5)" in shown, f"the calls in between are not named: {shown}"
    for script in STATES_ITS_INPUT:
        code, shown = exec_lint(script + "\n")
        assert code == 0, f"its input is stated: {script!r}: {shown}"
    code, shown = exec_lint("cat << END\ndocker exec -i c ls\n")
    assert code == 1 and "x.sh" in shown, f"a script that cannot be read to its end passes: {shown}"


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


@contextlib.contextmanager
def web_server(status=lambda number: 200):
    """Keeps every request it gets; status is asked with the number of the request."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            requests.append((self.path, self.headers, body))
            code = status(len(requests))
            self.send_response(code)
            if code == 302:
                self.send_header("Location", "/stolen")
            self.end_headers()

        do_GET = do_POST = answer

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()


def monitored(rounds, status=lambda number: 200, heartbeat=False, ntfy=True):
    """Runs the monitor with one round a minute. A round gives the answer of each check: its problems, None when
    another node reports them, or an error. Returns the notifications, the heartbeats, the log and its health."""
    clock = [1000.0]
    turn = [0]

    def answer(name):
        given = rounds[turn[0]].get(name, {})
        if isinstance(given, Exception):
            raise given
        return given

    def next_round(seconds):
        clock[0] += seconds
        turn[0] += 1
        if turn[0] == len(rounds):
            raise KeyboardInterrupt

    names = {name for given in rounds for name in given}
    log = io.StringIO()
    with web_server(status) as (address, requests), tempfile.TemporaryDirectory() as temp:
        env = {"NODE_NAME": "node1", "NTFY_URL": f"{address}/alerts" if ntfy else "", "NTFY_TOKEN": "",
               "HEARTBEAT_URL": f"{address}/beat" if heartbeat else ""}
        with mock.patch.dict(os.environ, env), mock.patch("time.sleep", next_round), \
             mock.patch("time.monotonic", lambda: clock[0]), \
             mock.patch.object(monitor, "ALIVE_FILE", f"{temp}/alive", create=True), \
             mock.patch.object(monitor, "CHECKS", {name: lambda name=name: answer(name) for name in names}), \
             contextlib.redirect_stdout(log), contextlib.redirect_stderr(log), contextlib.suppress(KeyboardInterrupt):
            monitor.main("run")
        alive = pathlib.Path(temp, "alive").exists()
    sent = [(headers["Title"], body) for path, headers, body in requests if path == "/alerts"]
    beats = sum(path == "/beat" for path, _, _ in requests)
    return sent, beats, log.getvalue(), alive


def check_notifications():
    full = {"disk": {"data": "the disk is 91% full"}}
    sent = monitored([full] * 3)[0]
    assert sent == [], f"told before the problem lasted three minutes: {sent}"
    sent = monitored([full] * 60)[0]
    assert len(sent) == 1 and "91% full" in sent[0][1] and "node1" in sent[0][0], f"one hour of one problem: {sent}"
    sent = monitored([full] * (24 * 60 + 5))[0]
    assert len(sent) == 2, f"no reminder after a day: {len(sent)}"
    sent = monitored([full, {}, {}, {}, {}, {}] * 3)[0]
    assert sent == [], f"told about blips: {sent}"
    sent = monitored([full, {}] * 5)[0]
    assert len(sent) == 1, f"a problem that comes and goes is not told: {sent}"
    sent = monitored([full] * 5 + [{}] * 10)[0]
    assert len(sent) == 2 and sent[1][1] == "disk: resolved" and "resolved" in sent[1][0], f"the end is not told: {sent}"
    sent = monitored([full] * 5 + [{"disk": {**full["disk"], "etcd": "etcd is full"}}] * 5)[0]
    assert len(sent) == 2 and "etcd is full" in sent[1][1] and "91%" in sent[1][1], f"not all that is wrong now: {sent}"
    both = {"disk": {**full["disk"], "etcd": "etcd is full"}}
    sent = monitored([both] * 6 + [full] * 10 + [both] * 6 + [{}] * 6)[0]
    assert ["etcd is full" in body for _, body in sent] == [True, False, True, False], f"its return is not told: {sent}"
    assert sent[1][1] == "disk: still open: the disk is 91% full" and "resolved" not in sent[1][0], sent[1]
    sent = monitored([{**full, "etcd": {"etcd": "no leader"}}] * 6 + [full] * 6)[0]
    assert sent[1][1] == "etcd: resolved", f"another check that is still open must not hold it back: {sent}"


def check_alert_not_lost():
    full = {"disk": {"data": "the disk is 91% full"}}
    sent, beats, log, alive = monitored([full] * 8, status=lambda number: 500 if number < 3 else 200)
    assert len(sent) == 3, f"tried until the first success, then not again: {len(sent)}"
    assert "not sent" in log and "500" in log, log
    sent, beats, log, alive = monitored([full] * 8, status=lambda number: 500, heartbeat=True)
    assert beats == 3, f"the heartbeat must stop while an alert cannot be sent: {beats}"
    failing_end = monitored([full] * 5 + [{}] * 8, status=lambda number: 500 if number == 2 else 200)[0]
    assert len(failing_end) == 3 and "resolved" in failing_end[2][1], f"the end is lost: {failing_end}"
    sent, beats, log, alive = monitored([full] * 5, ntfy=False)
    assert not sent and "91% full" in log and "NTFY_URL is empty" in log and alive, log
    assert monitored([{}] * 4, heartbeat=True)[1] == 4


def check_failed_check():
    """A check without an answer is a problem, and says nothing about the problems it found before."""
    lost = {"postgres": subprocess.CalledProcessError(2, "psql", stderr="no\x1b[31m socket")}
    busy = {"postgres": {"connections": "180 of 197 connections are in use"}}
    sent = monitored([lost] * 5)[0]
    assert len(sent) == 1 and "postgres" in sent[0][1] and "socket" in sent[0][1] and "\x1b" not in sent[0][1], sent
    sent = monitored([busy] * 5 + [lost] * 10)[0]
    assert not any("resolved" in body for _, body in sent), f"told as resolved without looking: {sent}"
    sent = monitored([busy] * 5 + [{"postgres": None}] * 10)[0]
    assert len(sent) == 1, f"another node has it now, that is not the end of it: {sent}"


def check_hanging_check():
    """A dead NFS server blocks the call that asks it. The other checks must go on, and nothing piles up."""
    release = threading.Event()
    started = []

    def hang():
        started.append(1)
        release.wait(20)

    rounds = [{"disk": {"data": "the disk is 91% full"}}] * 6
    with mock.patch.object(monitor, "CHECK_TIMEOUT", 0.05, create=True), web_server() as (address, requests):
        turn = [0]

        def next_round(seconds):
            clock[0] += seconds
            turn[0] += 1
            if turn[0] == len(rounds):
                raise KeyboardInterrupt

        clock = [1000.0]
        with mock.patch.dict(os.environ, {"NODE_NAME": "node1", "NTFY_URL": f"{address}/alerts"}), \
             mock.patch("time.sleep", next_round), mock.patch("time.monotonic", lambda: clock[0]), \
             mock.patch.object(monitor, "ALIVE_FILE", os.devnull, create=True), \
             mock.patch.object(monitor, "CHECKS", {"backup disk": hang, "disk": lambda: rounds[0]["disk"]}), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(KeyboardInterrupt):
            monitor.main("run")
    release.set()
    bodies = " ".join(body for _, _, body in requests)
    assert "91% full" in bodies and "backup disk" in bodies and "no answer" in bodies, bodies
    assert len(started) == 1, f"{len(started)} calls hang at once"


def monitor_refuses(**env):
    done = subprocess.run([sys.executable, pathlib.Path(__file__).with_name("monitor.py"), "test"],
                          env={"NODE_NAME": "node1", **env}, capture_output=True, text=True, timeout=30)
    assert done.returncode, f"accepted {env}"
    return done.stdout + done.stderr


def check_monitor_settings():
    # An address may carry its password or be the secret itself, so a message never repeats one.
    for url in ("ftp://ntfy.example.com/hunter2", "https://ntfy.example.com", "https://me:hunter2@ntfy.example.com/a",
                "https://ntfy.example.com/hunter2 x", "https://ntfy..example.com/hunter2",
                f"https://{'a' * 64}.example.com/hunter2", "https://ntfy.example.com:99999/hunter2", "file:///etc/hunter2", "https://ntfy.example.com:hunter2/a"):
        for name in ("NTFY_URL", "HEARTBEAT_URL"):
            shown = monitor_refuses(**{"NTFY_URL": "http://127.0.0.1:1/a", name: url})
            assert name in shown and "hunter2" not in shown and "Traceback" not in shown, f"{url}: {shown}"
    shown = monitor_refuses(NTFY_URL="http://ntfy.example.com/a", NTFY_TOKEN="hunter2")
    assert "https" in shown and "hunter2" not in shown, shown
    shown = monitor_refuses(NTFY_URL="https://ntfy.example.com/a", NTFY_TOKEN="hunter2\nX: y")
    assert "NTFY_TOKEN" in shown and "hunter2" not in shown and "Traceback" not in shown, shown
    assert "NTFY_URL is empty" in monitor_refuses(NTFY_URL="")
    with web_server(lambda number: 302) as (address, requests):
        shown = monitor_refuses(NTFY_URL=f"{address}/alerts")
        assert "302" in shown and [path for path, _, _ in requests] == ["/alerts"], f"followed: {requests}"


def etcd_reply(status, body):
    """urlopen as it answers for etcd: an error status is an exception that carries the body."""
    def urlopen(url, **_):
        if status != 200:
            raise urllib.error.HTTPError(url, status, "Service Unavailable", {}, io.BytesIO(body))
        return io.BytesIO(body)
    return urlopen


@contextlib.contextmanager
def monitored_node(programs=None, cluster=OK, node="node1", waiting=None, disk=(50, 50), etcd=(200, b'{"health":"true","reason":""}')):
    """Replaces what is outside the program, and only that. Gives the directory of the fakes."""
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp)
        status = root / "data/pg_wal/archive_status"
        status.mkdir(parents=True)
        for file, age in (waiting or {}).items():
            (status / file).touch()
            os.utime(status / file, (time.time() - age, time.time() - age))
        for program, text in (programs or {}).items():
            executable(root / program, f"#!/bin/sh\n{text}\n")
        env = {"PATH": f"{root}:{os.environ['PATH']}", "PGBACKREST_PG1_PATH": str(root / "data"), "NODE_NAME": node,
               "NODE_IP": "10.0.0.11"}
        usage = shutil._ntuple_diskusage(disk[0] + disk[1], *disk)
        with mock.patch.dict(os.environ, env), mock.patch.object(monitor, "api", lambda path: cluster, create=True), \
             mock.patch("ssl.create_default_context"), mock.patch("urllib.request.urlopen", etcd_reply(*etcd)), \
             mock.patch("socket.create_connection", side_effect=ConnectionRefusedError), \
             mock.patch("shutil.disk_usage", lambda path: usage), \
             mock.patch.object(monitor, "DATA_DISKS", [str(root)], create=True):
            yield root


def monitor_check(name, programs=None, whole=False, raw=False, **outside):
    """The answer of one real check."""
    with monitored_node(programs, **outside):
        found = monitor.look({})[name] if whole else monitor.CHECKS[name]()
    return found if raw or found is None else " ".join(found.values())


def server_values(**change):
    values = {"connections": 5, "connection_limit": 197, "oldest": {"pid": 77, "database": "app", "seconds": 10},
              "checksum_failures": 0, **change}
    return {"psql": f"cat <<'END'\n{json.dumps(values)}\nEND"}


def check_cluster_alerts():
    assert monitor_check("cluster") == ""
    gone = {"members": OK["members"][:2]}
    assert "2 members instead of 3" in monitor_check("cluster", cluster=gone)
    assert "node1, node2" in monitor_check("cluster", cluster=gone), "it does not say which nodes are left"
    lagging = copy.deepcopy(OK)
    lagging["members"][2]["lag"] = 10**9
    assert "node3 lag" in monitor_check("cluster", cluster=lagging)
    assert monitor_check("cluster", cluster=gone, node="node2") is None, "one node is enough to tell it"
    headless = {"members": OK["members"][1:]}
    assert "no leader" in monitor_check("cluster", cluster=headless, node="node3"), "without a leader everybody tells it"
    for check in ("cluster", "backup", "backup disk", "wraparound"):
        with mock.patch.object(monitor, "reports_for_cluster", side_effect=ConnectionRefusedError("refused")):
            silent = {check: monitor_check(check, whole=True, raw=True)}
        assert monitored([silent] * 70)[0] == [], "the cluster check tells already that Patroni does not answer"
        trouble = {check: {"x": "the real problem"}}
        told = monitored([trouble] * 30 + [silent] + [trouble] * 35)[0]
        assert len(told) == 1, f"{check}: one lost answer of Patroni hides or repeats a problem: {told}"
        told = monitored([{check: {monitor.UNKNOWN: "the check failed"}}] * 65 + [{check: None}] * 6)[0]
        assert len(told) == 1, f"{check}: called resolved, but nobody looked: {told}"
    assert monitor_check("etcd") == ""
    # Recorded from etcd 3.6.18 with its quota used up.
    alarm = monitor_check("etcd", etcd=(503, b'{"health":"false","reason":"ALARM NOSPACE"}\n'))
    assert "ALARM NOSPACE" in alarm, alarm
    assert "500" in monitor_check("etcd", etcd=(500, b"<html>"), whole=True), "an answer that is not etcd's"
    behind = copy.deepcopy(OK)
    behind["members"][2]["replay_lag"] = 10**9
    assert "node3" in monitor_check("cluster", cluster=behind) and "replay" in monitor_check("cluster", cluster=behind)
    behind["members"][2]["replay_lag"] = "unknown"
    assert "replay" in monitor_check("cluster", cluster=behind)
    del behind["members"][2]["replay_lag"]
    assert "replay" in monitor_check("cluster", cluster=behind), "a missing number is not a good one"
    assert monitor_check("patroni", node="node2") == "", "every node asks its own Patroni"


def check_alert_text():
    """What arrives has the cause, no SQL, no control characters, and says so when it was cut."""
    def answer(name, check=None, **outside):
        if not check:
            return monitor_check(name, whole=True, **outside)
        with mock.patch.object(monitor, "CHECKS", {name: check}):
            return " ".join(monitor.look({})[name].values())

    down = answer("postgres", programs={"psql": "echo 'psql: error: no such socket' >&2; exit 2"})
    assert "no such socket" in down and "psql" in down and "SELECT" not in down, down
    slow = answer("postgres", lambda: subprocess.run(["sh", "-c", "exec sleep 9", "SELECT"], timeout=0.05))
    assert "timed out" in slow and "SELECT" not in slow, slow
    forged = answer("cluster", lambda: {"node2": "node2 is \x1b[2J\nresolved: disk" + "x" * 9999})
    assert "\n" not in forged and "\x1b" not in forged and len(forged) <= 500, forged[:80]
    many = {"disk": {str(number): f"{number} " + "ğ" * 400 for number in range(20)}}
    body = monitored([many] * 5)[0][0][1]
    assert len(body.encode()) <= 4096 and "log" in body.splitlines()[-1], f"cut without a word: {body[-60:]}"


def check_changing_problems():
    """A problem that turns into another one: no false "resolved", and the new one is told."""
    def seen_by(node, *clusters):
        """Told by the monitor of a node that finds the cluster in these states, one a minute."""
        turns = iter(clusters)

        def state():
            with mock.patch.dict(os.environ, NODE_NAME=node), mock.patch.object(monitor, "api", lambda _: next(turns)):
                return monitor.cluster_state()

        cluster_answers = [state() for _ in clusters]
        return [body for _, body in monitored([{"cluster": answer} for answer in cluster_answers])[0]]

    two = {"members": OK["members"][:2]}
    one = {"members": OK["members"][:1]}
    told = seen_by("node1", *[two] * 6, *[one] * 8)
    assert not any("resolved" in body for body in told), f"called resolved while another node was lost: {told}"
    assert "2 members" in told[0] and "1 members" in told[1], told
    assert all(len(body.splitlines()) == len(set(body.splitlines())) for body in told), f"said twice: {told}"

    gap, old = {"backup": {"gap": "1 WAL segment missing"}}, {"backup": {"old": "no good backup"}}
    told = [body for _, body in monitored([gap] * 65 + [old] * 65 + [{}] * 6)[0]]
    assert told == ["backup: 1 WAL segment missing", "backup: no good backup", "backup: resolved"], told
    # The next problem of a check that has already raised the alarm does not wait an hour.
    assert len(monitored([gap] * 65 + [old] * 8)[0]) == 2

    down = mock.Mock(side_effect=ConnectionRefusedError("refused"))
    with mock.patch.object(monitor, "api", down):
        lost = {name: monitor.attempt(monitor.CHECKS[name]) for name in ("patroni", "cluster")}
    told = [body for _, body in monitored([lost] * 6 + [{"patroni": {}, "cluster": None}] * 6)[0]]
    assert len(told) == 2 and told[1] == "patroni: resolved", f"a replica cannot call the cluster fine: {told}"

    def transaction(pid):
        return {"pid": pid, "database": "app", "seconds": 7200}

    def names(check, **outside):
        with mock.patch.object(monitor, "sql", lambda _: outside.get("values")), \
             mock.patch.object(monitor, "backup_problem", lambda: outside.get("problem")), \
             mock.patch.object(monitor, "backup_info", lambda: []):
            return set(check())

    values = {"connections": 1, "connection_limit": 197, "checksum_failures": 0}
    assert names(monitor.server_state, values={**values, "oldest": transaction(77)}) != \
        names(monitor.server_state, values={**values, "oldest": transaction(90)}), "the second transaction stays unknown"
    gap = "{} missing from the archive, first 0000000100000002 (without the timeline)"
    kinds = [names(monitor.backup_state, problem=text) for text in
             ("no good backup in the last 30 hours", gap.format("1 WAL segment"), gap.format("7 WAL segments"))]
    assert kinds[0] != kinds[1] == kinds[2], f"another kind of backup problem stays unknown: {kinds}"


def check_node_alerts():
    assert monitor_check("wal", waiting={"a.done": 9000, "b.ready": 600}) == ""
    late = monitor_check("wal", waiting={"a.ready": 1200, "b.ready": 60})
    assert "2 WAL files" in late and "20 min" in late, late
    assert monitor_check("disk", disk=(79, 21)) == ""
    assert "81% full" in monitor_check("disk", disk=(81, 19))
    assert "95% full" in monitor_check("backup disk", disk=(95, 5))
    assert monitor_check("backup disk", disk=(95, 5), node="node2") is None

    assert monitor_check("postgres", server_values()) == ""
    assert monitor_check("postgres", server_values(connections=157)) == ""
    assert "158 of 197" in monitor_check("postgres", server_values(connections=158))
    old = {"pid": 77, "database": "app", "seconds": 7200}
    assert "pid 77" in monitor_check("postgres", server_values(oldest=old))
    assert monitor_check("postgres", server_values(oldest=None)) == ""
    assert "checksum" in monitor_check("postgres", server_values(checksum_failures=1))

    def ages(xid, multixact):
        return {"psql": f"""echo '{{"transaction": {xid}, "multixact": {multixact}}}'"""}

    assert monitor_check("wraparound", ages(499_999_999, 499_999_999)) == ""
    assert "transaction" in monitor_check("wraparound", ages(500_000_000, 0))
    assert "multixact" in monitor_check("wraparound", ages(0, 500_000_000))
    assert monitor_check("wraparound", ages(500_000_000, 0), node="node2") is None

    def expires(days):
        end = time.strftime("%b %d %H:%M:%S %Y GMT", time.gmtime(time.time() + days * DAY))
        return {"openssl": f"echo 'notAfter={end}'"}

    assert monitor_check("certificates", expires(46)) == ""
    assert "44 days" in monitor_check("certificates", expires(44.5))
    assert "expired" in monitor_check("certificates", expires(-1))


DRILLED = {"since": 0, "tried": 0, "succeeded": 1798747678.5, "problem": None}  # 2026-12-31 20:07 UTC
GROUPS = ["cluster", "etcd", "backup", "last drill", "certificates", "disk", "database"]


def full_check(drilled=DRILLED, backup_problem=lambda: None, served="Jan  1 00:00:00 2100 GMT", ages=0, now=DRILLED["succeeded"] + DAY,
               timeout=monitor.CHECK_TIMEOUT, ntfy=True, **outside):
    """Exit code of monitor.py check, and its mark and text for each group."""
    shown = io.StringIO()
    programs = {"openssl": "echo 'notAfter=Jan  1 00:00:00 2100 GMT'",
                "psql": f"""case "$*" in *datfrozenxid*) echo '{{"transaction": {ages}, "multixact": 0}}'; exit ;; esac\n"""
                        + server_values()["psql"]}
    with web_server() as (address, requests), monitored_node(**{"programs": programs, **outside}) as root:
        (root / "drill.json").write_text(json.dumps(drilled))
        end = served if callable(served) else lambda port: served
        env = {"NTFY_URL": f"{address}/alerts" if ntfy else "", "HEARTBEAT_URL": f"{address}/beat" if ntfy else "", "NTFY_TOKEN": ""}
        code = 0
        with mock.patch.dict(os.environ, env), mock.patch("time.time", lambda: now), \
             mock.patch.object(monitor, "ALIVE_FILE", str(root / "alive")), mock.patch.object(monitor, "CHECK_TIMEOUT", timeout), \
             mock.patch.object(monitor, "DRILL_FILE", str(root / "drill.json")), mock.patch.object(monitor, "served_end", end), \
             mock.patch.object(monitor, "backup_problem", backup_problem), mock.patch.object(monitor, "backup_info", lambda: []), \
             contextlib.redirect_stdout(shown):
            try:
                monitor.main("check")
            except SystemExit as end:
                assert isinstance(end.code, int), f"it ends with the text {end.code!r}"
                code = end.code
        assert not requests and not (root / "alive").exists(), f"a look sends something or passes for the monitor: {requests}"
    lines = [(line[2:14].strip(), line[0], line[15:]) for line in shown.getvalue().splitlines()]
    assert [group for group, _, _ in lines] == GROUPS, shown.getvalue()
    return code, {group: (mark, text) for group, mark, text in lines}


def check_full_check():
    for node in ("node1", "node2", "node3"):
        for ntfy in (True, False):
            code, found = full_check(node=node, ntfy=ntfy)
            drilled = found.pop("last drill")
            assert code == 0 and set(found.values()) == {("✓", "")}, f"a healthy cluster on {node}: {code} {found}"
            assert drilled[0] == ("✓" if node == "node3" else "–") and "2026-12-31" in drilled[1], f"{node}: {drilled}"
    gone = {"members": OK["members"][:2]}
    # A replica, which leaves these to the leader when it alerts.
    code, found = full_check(node="node2", cluster=gone, disk=(81, 19), ages=500_000_000, backup_problem=lambda: "no good backup")
    assert code == 1, f"exit code {code} in spite of {found}"
    for group, text in {"cluster": "2 members", "backup": "no good backup", "disk": "/backup is 81%", "database": "transaction ID age"}.items():
        assert found[group][0] == "✗" and text in found[group][1], f"{group}: {found[group]}"
    assert found["disk"][1].count("81% full") == 2, f"several problems do not stand on one line: {found['disk']}"
    code, found = full_check(disk=(81, 19))
    assert code == 1 and [group for group, (mark, _) in found.items() if mark == "✗"] == ["disk"], f"{code} {found}"

    # Nobody looked, or there was no answer: never fine, and never without a word.
    def refused(port):
        raise ConnectionRefusedError("refused")

    found = full_check(served=refused)[1]
    assert found["certificates"][0] == "✗" and found["certificates"][1], f"{found['certificates']}"
    release = threading.Event()
    try:
        code, found = full_check(backup_problem=lambda: release.wait(20), timeout=2)
    finally:
        release.set()
    assert code == 1 and found["backup"] == ("✗", "the check gives no answer") and found["etcd"][0] == "✓", f"{code} {found}"
    found = full_check(backup_problem=mock.Mock(side_effect=OSError("no\x1b[2J disk")))[1]
    assert found["backup"] == ("✗", "the check failed: no [2J disk"), f"{found['backup']}"
    assert set(monitor.CHECKS) - {"drill age"} == {name for names in monitor.GROUPS.values() for name in names} - {"last drill"}, \
        "a check is in no group, so the full check never shows it"


def check_last_drill():
    def line(node="node3", **more):
        code, found = full_check(node=node, **more)
        assert code == (found["last drill"][0] == "✗"), f"{code} {found}"
        return found["last drill"]

    never = {**DRILLED, "since": DRILLED["succeeded"], "succeeded": None}
    failed = {**DRILLED, "problem": "pg_amcheck failed"}
    assert line(drilled=never)[0] == "–" and "none" in line(drilled=never)[1], line(drilled=never)
    for node in ("node2", "node3"):
        assert line(node, drilled=failed)[0] == "✗" and "pg_amcheck failed" in line(node, drilled=failed)[1], line(node, drilled=failed)
    late = DRILLED["succeeded"] + 41 * DAY
    assert line(now=late)[0] == "✗" and "41 days" in line(now=late)[1], line(now=late)
    assert line(now=late, drilled=never)[0] == "✗", "a drill that never ran in 41 days is neutral"
    other = line("node2", now=late)
    assert other[0] == "–" and "2026-12-31" in other[1] and "node3" in other[1], other
    assert "none" in line("node2", drilled=never)[1], line("node2", drilled=never)


def issue_certificate(folder, name, days):
    """A certificate of a test CA for 127.0.0.77, kept in <folder>/<name>.pem together with its key."""
    if not (folder / "ca.crt").exists():
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "99",
                        "-subj", "/CN=test CA", "-addext", "keyUsage=critical,keyCertSign", "-keyout", folder / "ca.key", "-out", folder / "ca.crt"],
                       check=True, capture_output=True, timeout=10)
    end = time.strftime("%Y%m%d%H%M%SZ", time.gmtime(time.time() + days * DAY))
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                    "-not_before", "20200101000000Z", "-not_after", end, "-CA", folder / "ca.crt", "-CAkey", folder / "ca.key",
                    "-subj", "/CN=node", "-addext", "basicConstraints=critical,CA:FALSE", "-addext", "subjectAltName=IP:127.0.0.77",
                    "-keyout", folder / "key", "-out", folder / "crt"], check=True, capture_output=True, timeout=10)
    (folder / f"{name}.pem").write_text((folder / "crt").read_text() + (folder / "key").read_text())


@contextlib.contextmanager
def tls_service(port, certificate):
    """Presents a certificate, as PostgreSQL does to a client that starts with TLS. Like the real services it takes a
    connection that ends without the closing message of TLS for an error."""
    cut_off = []
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate)
    context.set_alpn_protocols(["postgresql"])

    def answer(client):
        # A client that refuses the certificate ends the handshake.
        with client, contextlib.suppress(OSError), \
             context.wrap_socket(client, server_side=True, suppress_ragged_eofs=False) as tls:
            try:
                tls.recv(1)
            except OSError as error:
                cut_off.append(error)

    with socket.create_server(("127.0.0.77", port)) as server:
        def serve():
            with contextlib.suppress(OSError):  # closed at the end of the block
                while True:
                    answer(server.accept()[0])
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown(socket.SHUT_RDWR)
            thread.join(10)
    assert not cut_off, f"the check leaves an error in the log of the service on {port}: {cut_off}"


def served_alerts(folder, **certificates):
    """The answer of the certificate check while the file on the disk is new and the services present these."""
    ports = {"postgres": 5432, "patroni": 8008, "pgbouncer": 6432}
    with contextlib.ExitStack() as stack, mock.patch.dict(os.environ, {"NODE_IP": "127.0.0.77"}), \
         mock.patch.object(monitor, "CERTIFICATES", [folder / "new.pem"]), \
         mock.patch.object(monitor, "CA_FILE", str(folder / "ca.crt"), create=True):
        for service, name in certificates.items():
            stack.enter_context(tls_service(ports[service], folder / f"{name}.pem"))
        return monitor.attempt(monitor.CHECKS["certificates"])


def check_served_certificates():
    with tempfile.TemporaryDirectory() as temp:
        folder = pathlib.Path(temp)
        for name, days in (("new", 90), ("old", 20.5), ("expired", -1)):
            issue_certificate(folder, name, days)
        assert served_alerts(folder, postgres="new", patroni="new", pgbouncer="new") == {}
        assert served_alerts(folder, postgres="new", patroni="new") == {}, "PgBouncer is optional"
        for service, port in (("postgres", "5432"), ("patroni", "8008"), ("pgbouncer", "6432")):
            found = served_alerts(folder, **{"postgres": "new", "patroni": "new", "pgbouncer": "new", service: "old"})
            assert list(found) == [port] and "20 days" in found[port], f"{service} presents an old certificate: {found}"
        found = served_alerts(folder, postgres="expired", patroni="new")
        assert "expired" in found.get("5432", ""), f"an expired certificate is not named: {found}"
        # No other check looks at PgBouncer, and the one of PostgreSQL uses the socket: a port that gives no answer is told here.
        for service, port in (("postgres", 5432), ("pgbouncer", 6432)):
            with socket.create_server(("127.0.0.77", port)), mock.patch.object(monitor, "HTTP_TIMEOUT", 0.2):
                found = served_alerts(folder, patroni="new")
            assert "timed out" in found.get(str(port), ""), f"{service} gives no answer and nobody is told: {found}"
        # A service that is down has its own alert; it must not end this one either.
        found = served_alerts(folder, postgres="old")
        assert set(found) == {"5432", monitor.NOT_ASKED}, found


def check_backup_alerts():
    def with_backups(problem, *taken):
        with mock.patch.object(monitor, "backup_problem", lambda: problem, create=True), \
             mock.patch.object(monitor, "backup_info", lambda: [{"backup": list(taken)}], create=True):
            return monitor_check("backup")

    fine = {**backup("full", 0), "label": "20261231-010101F"}
    assert with_backups(None, fine) == ""
    assert "no good backup" in with_backups("no good backup in the last 30 hours", fine)
    assert "checksum" in with_backups(None, fine, {**backup("diff", -1, error=True), "label": "d"})
    assert with_backups(None, {**backup("diff", 1, error=True), "label": "d"}, fine) == ""
    old = {"backup": {"age": "no good backup"}}
    assert monitored([old] * 59)[0] == [], "the first backup of a new cluster gets an hour"
    assert len(monitored([old] * 65)[0]) == 1


# Recorded from pgBackRest 2.60.2, which exits 0 in both cases.
VERIFY_OK = """stanza: main
status: ok
  archiveId: 18-1, total WAL checked: 128, total valid WAL: 128
    missing: 0, checksum invalid: 0, size invalid: 0, other: 0
  backup: 20261231-144554F, status: valid, total files checked: 974, total valid files: 974
    missing: 0, checksum invalid: 0, size invalid: 0, other: 0"""
VERIFY_DAMAGED = """stanza: main
status: error
  backup: 20261231-144554F, status: invalid, total files checked: 974, total valid files: 973
    checksum invalid: 1"""
GIB = 2**30
# It is stopped with SIGQUIT, and unlike postgres, sleep would leave a core dump.
SERVER_RUNS = 'touch "$PGHOST/up" && ulimit -c 0 && exec sleep 60'
# Waits for the server itself: the first pause of drill.py ends the test's turn.
SERVER_ANSWERS = 'for _ in $(seq 40); do [ -e "$PGHOST/up" ] && echo f && exit; sleep 0.05; done; exit 2'


class Drill:
    """drill.py in a directory of its own, with programs that answer like the real ones."""

    def __init__(self, temp, verify=VERIFY_OK, size=GIB, disk=(50 * GIB, 50 * GIB), label="20261231-144554F", **programs):
        self.root = pathlib.Path(temp)
        self.home = self.root / "home"
        (self.root / "bin").mkdir()
        self.home.mkdir()
        self.usage = shutil._ntuple_diskusage(sum(disk), *disk)
        (self.root / "verify").write_text(verify + "\n")
        taken = [{**backup("full", 0), "label": label, "info": {"size": size}}] if size else []
        (self.root / "info").write_text(json.dumps([{"backup": taken}]))
        # What a promotion leaves behind: the server read timeline 29 up to the end of segment 6D.
        (self.root / "history").write_text("28\t0/5F000000\tno recovery target\n29\t0/6E000000\tno recovery target\n")
        for segment in ("0000001C000000000000005E", "0000001D000000000000006C", "0000001D000000000000006D"):
            self.archive(segment)
        programs = {"restore": f'mkdir -p "$PGBACKREST_PG1_PATH/pg_wal"; cp {self.root}/history "$PGBACKREST_PG1_PATH/pg_wal/0000001E.history"', "psql": SERVER_ANSWERS,
                    # Its restore_command is pgbackrest archive-get, which refuses any other directory.
                    "postgres": f'[ "$PGBACKREST_PG1_PATH" = "$2" ] && {SERVER_RUNS}',
                    "pg_amcheck": "exit 0", **programs}
        for name in ("postgres", "psql", "pg_amcheck"):
            self.program(name, programs[name])
        self.program("pgbackrest", f"""case "$*" in
  *info) cat {self.root}/info ;; *verify) cat {self.root}/verify; [ ! -e {self.root}/verify.next ] || mv {self.root}/verify.next {self.root}/verify ;; *restore) {programs["restore"]} ;; esac""")

    def archive(self, segment):
        add_wal(self.root / "repo/archive/main/18-1", segment)

    def program(self, name, text):
        executable(self.root / "bin" / name, f"""#!/bin/sh
echo "{name} $*" >> {self.root}/calls
{text}
""")

    def run(self, command="now", now=NOW, cluster=OK, node="node3", turns=1):
        """Exit code or message, and what was printed."""
        env = {"PATH": f"{self.root}/bin:{os.environ['PATH']}", "NODE_NAME": node, "NODE_IP": "10.0.0.13",
               "PGBACKREST_REPO1_PATH": f"{self.root}/repo", "PGBACKREST_STANZA": "main"}
        log = io.StringIO()
        clock = mock.Mock(time=lambda: now, monotonic=time.monotonic,
                          sleep=mock.Mock(side_effect=[None] * (turns - 1) + [KeyboardInterrupt]))
        with mock.patch.dict(os.environ, env), mock.patch.object(drill, "HOME", self.home), \
             mock.patch.object(drill, "time", clock, create=True), \
             mock.patch.object(drill, "api", lambda path: cluster, create=True), \
             mock.patch("shutil.disk_usage", lambda path: self.usage), \
             contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            try:
                drill.main(command)
                code = 0
            except SystemExit as stop:
                code = stop.code
            except KeyboardInterrupt:
                code = None
        return code, log.getvalue()

    def calls(self):
        file = self.root / "calls"
        return file.read_text() if file.exists() else ""

    def drilled(self, **options):
        """Whether the loop started a drill."""
        before = self.calls().count(" restore")
        self.run("run", **options)
        return self.calls().count(" restore") > before

    def alert(self, now, node="node3"):
        with mock.patch.object(monitor, "DRILL_FILE", str(self.home / "drill.json"), create=True), \
             mock.patch("time.time", lambda: now):
            return " ".join(filter(None, (monitor_check(name, node=node) for name in monitor.CHECKS if "drill" in name)))


@contextlib.contextmanager
def a_drill(**options):
    # A shell starts a job in the background with SIGQUIT ignored, and the stand-in for postgres inherits that.
    signal.signal(signal.SIGQUIT, signal.SIG_DFL)
    with tempfile.TemporaryDirectory() as temp:
        yield Drill(temp, **options)


def check_drill():
    with a_drill() as fine:
        code, log = fine.run()
        calls = fine.calls()
        order = [calls.find(f"\n{name}") for name in ("postgres ", "pg_amcheck ")]
        assert code == 0 and 0 < calls.find(" restore") < order[0] < order[1], f"exit {code}: {log}\n{calls}"
        assert "20261231-144554F" in log, f"it does not say which backup: {log}"
        assert "archive_mode=off" in calls and "max_logical_replication_workers=0" in calls, \
            f"the restored server could write outside: {calls}"
        assert not (fine.home / "drill").exists(), "the restored copy is still there"
    failures = {
        "damage in the repository": {"verify": VERIFY_DAMAGED},
        "status that is not known": {"verify": VERIFY_OK.replace("status: ok", "status: resting")},
        "no status": {"verify": ""},
        "restore": {"restore": "echo 'ERROR: [026]: checksum' >&2; exit 26"},
        "server that does not start": {"postgres": "echo 'FATAL:  WAL ends before end of online backup'; exit 1"},
        "WAL that could not be read": {"postgres": "echo 'P00  ERROR: [042]: unable to read'; " + SERVER_RUNS},
        "damaged index": {"pg_amcheck": "echo 'btree index \"a\": item order'; exit 2"},
        "no backup": {"size": 0},
        "disk that would be too full": {"size": 30 * GIB},
    }
    for name, options in failures.items():
        with a_drill(**options) as bad:
            code, log = bad.run()
            assert code not in (0, None), f"passed in spite of a {name}: {log}"
            assert not (bad.home / "drill").exists(), f"the copy is still there after: {name}"
            assert bad.alert(NOW), f"no alert after: {name}"
            if name == "disk that would be too full":
                assert " restore" not in bad.calls(), "it filled the disk"
    with a_drill(pg_amcheck="printf 'index \\033[31mred\\n'; exit 2") as rude:
        assert "\033" not in rude.run()[1], "an escape sequence from a name reached the terminal"
    with a_drill() as gap:
        gap.archive("0000001D0000000000000070")
        code, log = gap.run()
        assert code and "0000001D0000000000000070" in log, f"passed although WAL is missing before the newest segment: {log}"
    with a_drill(pg_amcheck="echo \"$PGOPTIONS\" | grep -q statement_timeout=0 || { echo 'canceling statement'; exit 2; }") as slow:
        assert slow.run()[0] == 0, "a time limit of the database stops pg_amcheck"
    with a_drill(verify=VERIFY_DAMAGED) as expired:
        (expired.root / "verify.next").write_text(VERIFY_OK)
        assert expired.run()[0] == 0, "a backup that was expired during verify fails the drill"
    with a_drill(pg_amcheck="seq 300; exit 2") as long:
        assert "100 more lines" in long.run()[1]
    with a_drill(label="20261231-144554F\033[31m") as forged:
        code, log = forged.run()
        assert code and "\033" not in log and " restore" not in forged.calls(), f"a label that is none was used: {log!r}"


def check_drill_turns():
    with a_drill() as monthly:
        assert not monthly.drilled(node="node1") and not monthly.drilled(node="node2"), "the leader or the sync standby drills"
        assert not monthly.drilled(cluster={"members": OK["members"][1:]}), "a drill in a cluster that lost a node"
        assert monthly.drilled(), "no first drill"
        assert not monthly.drilled(now=NOW + 29 * DAY), "a second drill in the same month"
        assert monthly.alert(NOW + 39 * DAY) == "", monthly.alert(NOW + 39 * DAY)
        assert "41 days" in monthly.alert(NOW + 41 * DAY), monthly.alert(NOW + 41 * DAY)
        assert monthly.alert(NOW + 41 * DAY, node="node2") == "", "a node that does not drill reports its old one"
        assert monthly.drilled(now=NOW + 41 * DAY), "no drill in the next month"
        assert monthly.alert(NOW + 41 * DAY) == ""
    with a_drill(verify=VERIFY_DAMAGED) as bad:
        bad.run("run")
        assert "failed" in bad.alert(NOW)
        bad.run("run", now=NOW + DAY / 2)
        assert bad.calls().count("verify") == 2, "a failed drill is repeated at once"
        assert "failed" in bad.alert(NOW + 41 * DAY) and "41 days" in bad.alert(NOW + 41 * DAY)
        (bad.root / "verify").write_text(VERIFY_OK)
        assert bad.drilled(now=NOW + DAY), "a failed drill is not repeated the next day"
        assert bad.alert(NOW + DAY) == "", "a success does not end the alert"
    with a_drill(verify=VERIFY_DAMAGED) as moved:
        moved.run("run")
        assert "failed" in moved.alert(NOW, node="node2"), "a failure is silent once the turn moves to another node"
    with a_drill() as cut:
        assert cut.drilled()
        record = json.loads((cut.home / "drill.json").read_text())
        (cut.home / "drill.json").write_text(json.dumps({**record, "tried": NOW + 41 * DAY - 60}))
        assert "41 days" in cut.alert(NOW + 41 * DAY), "silent while every drill is cut off"
        # Another node had the turn in between, and here a new drill has just begun.
        cut.run("run", now=NOW + 41 * DAY - 120, node="node1")
        cut.run("run", now=NOW + 41 * DAY - 60)
        (cut.home / "drill.json").write_text(json.dumps({**record, "tried": NOW + 41 * DAY - 60}))
        assert cut.alert(NOW + 41 * DAY) == "", "an old record is told although the turn has just come"
        assert "42 days" in cut.alert(NOW + 42 * DAY)
    with a_drill(size=0) as new:
        new.run("run")
        assert "verify" not in new.calls() and new.alert(NOW) == "", "a new cluster without a backup fails its drill"
        assert "41 days" in new.alert(NOW + 41 * DAY), "a drill that never ran is not told"
    two_sync = copy.deepcopy(OK)
    two_sync["members"][2]["role"] = "sync_standby"
    with a_drill() as other:
        assert [other.drilled(cluster=two_sync, node=n) for n in ("node1", "node3", "node2")] == [False, False, True], \
            "without an asynchronous replica exactly one of the others drills"


def drill_process(drilled):
    """A drill by hand as a process of its own: its command and environment."""
    # An empty disk: the result must not depend on how full this machine is.
    code = ("import sys, pathlib, shutil, drill; drill.HOME = pathlib.Path(sys.argv[1]); "
            "shutil.disk_usage = lambda path: shutil._ntuple_diskusage(2**40, 0, 2**40); drill.main('now')")
    env = {**os.environ, "PATH": f"{drilled.root}/bin:{os.environ['PATH']}", "NODE_NAME": "node3", "NODE_IP": "127.0.0.1",
           "PYTHONPATH": str(pathlib.Path(__file__).resolve().parent), "PYTHONDONTWRITEBYTECODE": "1",
           "PGBACKREST_REPO1_PATH": f"{drilled.root}/repo", "PGBACKREST_STANZA": "main"}
    return [sys.executable, "-c", code, str(drilled.home)], env


def check_drill_stopped_twice():
    # Like pgBackRest: a process of its own goes on writing files when only the first one is killed.
    worker = ('mkdir -p "$PGBACKREST_PG1_PATH"; (i=0; while [ $i -lt 40000 ]; do i=$((i+1)); : > "$PGBACKREST_PG1_PATH/$i"; done) & '
              'sleep 60')
    with a_drill(restore=worker) as cut:
        command, env = drill_process(cut)
        with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as process:
            until = time.monotonic() + 20
            while not (cut.home / "drill/data/500").exists():
                assert time.monotonic() < until and process.poll() is None, "it did not get to the restore"
                time.sleep(0.01)
            while process.poll() is None:
                assert time.monotonic() < until, "it does not stop"
                process.send_signal(signal.SIGINT)
                time.sleep(0.005)
            log = process.stdout.read()
        assert not (cut.home / "drill").exists(), f"the copy is still there after Ctrl-C twice: {log}"
        assert cut.alert(time.time()) == "", f"a stopped drill is told as a failed one: {log}"


def check_drill_interrupted(end):
    with a_drill(pg_amcheck="exec sleep 60") as cut:
        command, env = drill_process(cut)
        first = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            until = time.monotonic() + 20
            while "pg_amcheck" not in cut.calls():
                assert time.monotonic() < until and first.poll() is None, f"it did not get to pg_amcheck: {cut.calls()}"
                time.sleep(0.05)
            second = subprocess.run(command, env=env, capture_output=True, text=True, timeout=20)
            assert second.returncode and "running" in second.stderr, f"two drills at once: {second}"
            assert (cut.home / "drill").exists(), "the second one removed the copy of the first"
            first.send_signal(end)
            assert first.wait(20) != 0
        finally:
            first.kill()
            log = first.communicate()[0]
        assert not (cut.home / "drill").exists(), f"the copy is still there after {end.name}"
        assert "Traceback" not in log, f"{end.name}: {log}"
        assert cut.alert(time.time()) == "", "an interrupted drill is told as a failed one"
        # As after SIGKILL: nobody cleaned up, and it is not this node's turn.
        (cut.home / "drill/data").mkdir(parents=True)
        cut.run("run", node="node1")
        assert not (cut.home / "drill").exists(), "a copy left behind by a crash fills the disk"


@contextlib.contextmanager
def throwaway_postgres():
    """psql in a new server that ends with the block: run(role, database, sql, *options) gives exit code and output."""
    name = f"create-app-test-{os.getpid()}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--network", "none", "--tmpfs", "/var/lib/postgresql",
                    "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "postgres:18.7-trixie", "-c", "fsync=off"],
                   check=True, capture_output=True, timeout=60)

    def run(role, database, sql, *options):
        done = subprocess.run(["docker", "exec", "-i", name, "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-U", role, "-d", database, *options],
                              input=sql, capture_output=True, text=True, timeout=30)
        return done.returncode, done.stdout + done.stderr

    run.container = name
    try:
        # The server of the image's first setup does not listen on TCP.
        until = time.monotonic() + 60
        while subprocess.run(["docker", "exec", name, "pg_isready", "-qh", "127.0.0.1"], timeout=10).returncode:
            assert time.monotonic() < until, "the throwaway server did not start"
            time.sleep(0.2)
        yield run
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)


class CreateApp:
    """scripts/create-app.sql in the throwaway server, and what each role can do afterwards."""
    source = pathlib.Path(__file__).resolve().parent.parent
    script = (source / "scripts/create-app.sql").read_text()

    def __init__(self, run):
        self.run = run

    def works(self, role, database, sql, *options):
        code, shown = self.run(role, database, sql, *options)
        assert code == 0, f"{role} in {database}: {sql[:60]}: {shown}"
        return shown

    def refused(self, reason, role, database, sql, *options):
        code, shown = self.run(role, database, sql, *options)
        assert code != 0 and reason in shown, f"{role} in {database}: {sql[:60]!r} {options} is not refused with {reason!r}: {shown}"

    def create(self, app, *options):
        return self.works("postgres", "postgres", self.script, "-v", f"app={app}", *options)

    def create_refused(self, reason, app):
        self.refused(reason, "postgres", "postgres", self.script, "-v", f"app={app}")


# What is in the image: name, file and its content.
EXTENSION_FILES = {
    "demo.control": "default_version = '1.1'", "demo--1.0.sql": "CREATE TABLE demo_1 ();", "demo--1.0--1.1.sql": "CREATE TABLE demo_2 ();",
    "other.control": "default_version = '3'", "other--2.sql": "SELECT 1;", "other--2--3.sql": "SELECT 1;",
    "stuck.control": "default_version = '1.0'", "stuck--1.0.sql": "SELECT 1;", "stuck--2.0.sql": "SELECT 1;",
    "gone.control": "default_version = '1.0'", "gone--1.0.sql": "SELECT 1;",
    "apart.control": "default_version = '1.0'\nschema = 'nowhere'", "apart--1.0.sql": "SELECT 1;",
    "needs.control": "default_version = '1.0'\nrequires = 'cube'", "needs--1.0.sql": "SELECT 1;",
    # What the scripts of pg_cron and pgAudit for PostgreSQL 18 end with when the library is not loaded.
    "cron.control": "default_version = '1.0'", "cron--1.0.sql": "SELECT pg_catalog.current_setting('cron.database_name');",
    "audit.control": "default_version = '1.0'",
    "audit--1.0.sql": "DO $$ BEGIN RAISE EXCEPTION 'pgaudit must be loaded via shared_preload_libraries'; END $$;",
}


# Said right before the question, which bash shows on a terminal only.
ASKED = "Every node has"


class Extensions(CreateApp):
    """The menu in front of the throwaway server, and what is installed there afterwards."""

    def __init__(self, run):
        super().__init__(run)
        write = "cd /usr/share/postgresql/18/extension && printf '%s\\n' \"$2\" > \"$1\""
        for name, text in EXTENSION_FILES.items():
            subprocess.run(["docker", "exec", run.container, "sh", "-c", write, "sh", name, text], check=True, timeout=30)
        self.image = self.works("postgres", "postgres", "SELECT name || ' ' || default_version FROM pg_available_extensions")
        self.fake = {"CONTAINER": run.container, "DOCKER": shutil.which("docker"), **{f"IMAGE{node}": self.image for node in (1, 2, 3)}}

    def menu(self, typed, **more):
        return menu(typed, **{**self.fake, **more})

    def installed(self, database="shop"):
        return self.works("postgres", f"dbname='{database}'", "SELECT extname, extversion FROM pg_extension WHERE extname <> 'plpgsql' ORDER BY 1").replace("|", " ").split()


def check_extensions_listed(server):
    # A replica may look too.
    code, shown, _ = server.menu("e\n1\nb\nq\n", ROLE="replica", SICK="node3 is stopped")
    assert code == 0 and "✓ Done" in shown, shown
    shop = shown.split("\nshop \n")[1].split("\n\n")[0]
    assert [line.split(maxsplit=2) for line in shop.splitlines()] == [
        ["demo", "1.0", "↑ the image has 1.1: choice 3 updates it"], ["gone", "1.0", "✗ not in the image of this node"],
        ["other", "2", "↑ the image has 3: choice 3 updates it"],
        ["plpgsql", "1.0"], ["stuck", "2.0", "✗ the image has 1.0, and no way from 2.0 to it"]], shop
    for database in ("a=b", "postgres", "template1", "My Shop"):
        assert f"\n{database} \n  plpgsql " in shown, f"{database} is missing: {shown}"
    ready = " ".join(shown.split("READY TO INSTALL")[1].split("✓ Done")[0].split())
    assert "demo 1.1, " in ready and "pg_trgm 1.6, " in ready and "gone" not in ready, ready
    assert max(map(len, shown.splitlines())) <= 100, "the list is not wrapped"
    _, shown, _ = server.menu("e\n1\nb\nq\n", CONTAINER="no-such-container")
    assert "Failed" in shown and "✓ Done" not in shown, f"no answer is shown as an empty list: {shown}"


def check_extension_warnings(server):
    _, shown, _ = server.menu("e\n1\nb\nq\n", WARNING='level=warning msg="no\x1b[2J variable"\n')
    assert "✓ Done" in shown and 'variable" \n' not in shown and "\x1b" not in shown, f"a warning is taken for a database: {shown!r}"
    before = server.installed()
    # The owner of a database can put a function where the script of an extension looks for one.
    # It may have taken back its own right since, and the schema may not exist yet. What an extension requires is searched too.
    server.works("postgres", "My Shop", "CREATE ROLE guest LOGIN; CREATE SCHEMA parts; GRANT CREATE ON SCHEMA parts TO guest; CREATE EXTENSION cube SCHEMA parts")
    for hidden in (False, True):
        if hidden:
            server.works("shop_owner", "shop", "REVOKE CREATE ON SCHEMA public FROM pg_database_owner, shop_owner")
        for typed, warned in (("2\nshop\npageinspect", "shop_owner"), ("2\nshop\npg_trgm", ""), ("2\na=b\npageinspect", ""), ("3\nshop", "shop_owner"),
                              ("2\nshop\napart", "shop_owner"), ("2\nMy Shop\nneeds", "guest"), ("2\nMy Shop\npageinspect", "")):
            _, shown, _ = server.menu(f"e\n{typed}\nn\nb\nq\n")
            named = re.search("Go on only if you trust .*: (.*)", shown)
            assert ASKED in shown and (named[1] if named else "") == warned, f"{typed!r}, {hidden}: {shown}"
    server.works("shop_owner", "shop", "GRANT CREATE ON SCHEMA public TO pg_database_owner")
    for typed in ("2\nshop\npg_trgm", "3\nshop"):
        _, shown, _ = server.menu(f"e\n{typed}\nn\nb\nq\n")
        assert "Ctrl-C does not stop it" in shown, shown
    # A commit that waits for the synchronous standby goes on without the client.
    for typed in ("2\nshop\npg_trgm", "3\nshop"):
        for code in ("124", "137"):
            _, shown, _ = server.menu(f"e\n{typed}\ny\nb\nq\n", CUT=code)
            assert "may still take effect" in shown and f"exit code {code}" in shown, shown
    assert server.installed() == before


def check_extension_refused(server):
    before = server.installed()
    for choice, answers in (("2", "pg_trgm\ny\n"), ("3", "y\n")):
        for name in ("", "a b", "$(x)", '"; DROP', "nothing", "template0", "dbname=postgres", "sho", "s.op", "x" * 80, "-e"):
            code, shown, calls = server.menu(f"e\n{choice}\n{name}\n{answers}b\nq\n")
            assert code == 0 and "no such database" in shown and ASKED not in shown and "Nothing was done" in shown, f"{choice}, {name!r}: {shown}"
        for reason, (fake, text) in {"a replica": ({"ROLE": "replica"}, "not the primary"), "no role": ({"ROLE": "", "LOOK_CODE": "1"}, "not the primary"),
                                     "a sick cluster": ({"SICK": "node3 is st\x1b[2Jopped"}, "node3 is st[2Jopped")}.items():
            code, shown, calls = server.menu(f"e\n{choice}\nshop\n{answers}b\nq\n", **fake)
            assert text in shown and ASKED not in shown and "Nothing was done" in shown and "\x1b" not in shown, f"{choice}, {reason}: {shown!r}"
        for typed in (f"e\n{choice}\n", "e\n2\nshop\n", "e\n"):
            code, shown, _ = server.menu(typed)
            assert code == 0 and ASKED not in shown, f"the end of the input after {typed!r}: {code} {shown}"
    for name in ("", "a b", "$(x)", '"; DROP', "nothing", "pg_trg", "x" * 80, "gone"):
        code, shown, _ = server.menu(f"e\n2\nshop\n{name}\ny\nb\nq\n")
        assert code == 0 and "not in the image" in shown and ASKED not in shown and "Nothing was done" in shown, f"{name!r}: {shown}"
        assert "updates a node" not in shown, f"no node has {name!r}, so an update does not bring it: {shown}"
    # In the middle of an update the primary lacks it too: it comes last.
    _, shown, _ = server.menu("e\n2\nshop\nvector\ny\nb\nq\n", IMAGE1=server.image + "vector 1.0.0\n")
    assert "node2 does not have vector.\nnode3 does not have vector.\n" in shown and "node1 does" not in shown and "choice 3 updates a node" in shown, shown
    assert ASKED not in shown and "Nothing was done" in shown, shown
    _, shown, _ = server.menu("e\n2\nshop\ndemo\ny\nb\nq\n")
    assert "installed already" in shown and ASKED not in shown, shown
    # Only its library on every node lets a replica take over.
    older = {"IMAGE2": server.image.replace("pg_trgm 1.6", "pg_trgm 1.5").replace("demo 1.1", "demo 1.0")}
    lacks = {"IMAGE3": server.image.replace("pg_trgm 1.6\n", "").replace("demo 1.1\n", "")}
    for typed, name, version, old in (("2\nshop\npg_trgm", "pg_trgm", "1.6", "1.5"), ("3\nshop", "demo", "1.1", "1.0")):
        for fake, text in ((older, f"node2 has {name} {old}, not {version}"), (lacks, f"node3 does not have {name} {version}"),
                           ({"IMAGE1": ""}, f"node1 does not have {name}"), ({**older, **lacks}, f"node3 does not have {name}"),
                           ({"IMAGE2": None}, "node2 gives no answer")):
            fakes = {**server.fake, **fake}
            code, shown, _ = menu(f"e\n{typed}\ny\nb\nq\n", **{key: value for key, value in fakes.items() if value is not None})
            assert code == 0 and text in shown and ASKED not in shown and "Nothing was done" in shown, f"{fake.keys()}: {shown}"
        for answer in ("", "n\n", "yes\n"):
            code, shown, _ = server.menu(f"e\n{typed}\n{answer}")
            assert code == 0 and ASKED in shown and "Nothing was done" in shown, f"{typed!r}, {answer!r}: {shown}"
        code, shown, _ = server.menu(f"e\n{typed}\ny\nb\nq\n", LOST_AT="3")
        assert ASKED in shown and "not the primary" in shown and "✓ Done" not in shown, f"{typed!r}: no second look after the question: {shown}"
    assert server.installed() == before, f"something was changed without a yes: {server.installed()}"


def check_extension_installed(server):
    steps = [("Choice", "e\n"), ("Choice", "2\n"), ("Database", "shop\n"), ("Extension", "pg_trgm\ny\n"), ("[y/N]", "n\n"), ("Enter: back", "\n"), ("Choice", "b\n"), ("Choice", "q\n")]
    code, shown, _ = server.menu(steps)
    assert code == 0 and "pg_trgm" not in server.installed(), f"a y typed before the question installed it: {shown!r}"
    for database, name in (("shop", "pg_trgm"), ("My Shop", "uuid-ossp"), ("a=b", "pg_trgm")):
        code, shown, _ = server.menu(f"e\n2\n{database}\n{name}\ny\nb\nq\n")
        assert code == 0 and "✓ Done" in shown and name in server.installed(database), f"{name} in {database}: {shown}"
    assert server.works("postgres", "shop", "SELECT extnamespace::regnamespace FROM pg_extension WHERE extname = 'pg_trgm'") == "public\n"
    for name, reason in (("cron", 'unrecognized configuration parameter "cron.database_name"'), ("audit", "must be loaded via shared_preload_libraries")):
        code, shown, _ = server.menu(f"e\n2\nshop\n{name}\ny\nb\nq\n")
        assert reason in shown and "Eklenti kurmak" in shown and "✓ Done" not in shown, shown
    # It needs cube: what comes along would not have been asked of the nodes.
    code, shown, _ = server.menu("e\n2\nshop\nearthdistance\ny\nb\nq\n")
    assert 'required extension "cube" is not installed' in shown and "Eklenti kurmak" not in shown and "✓ Done" not in shown, shown
    assert not {"cron", "audit", "cube", "earthdistance"} & set(server.installed()), server.installed()


def check_extension_updated(server):
    code, shown, _ = server.menu("e\n3\nshop\ny\nb\nq\n")
    assert code == 0 and "✓ Done" in shown, shown
    asked = shown[:shown.index("✓ Done")]
    assert "demo 1.0 → 1.1" in asked and "other 2 → 3" in asked and "stuck" not in asked and "gone" not in asked, asked
    assert " ".join(server.installed()) == "demo 1.1 gone 1.0 other 3 pg_trgm 1.6 stuck 2.0", server.installed()
    _, shown, _ = server.menu("e\n3\nshop\ny\nb\nq\n")
    assert "Nothing to update" in shown and ASKED not in shown, shown


def check_menu_package():
    vector, cron = "postgresql-18-pgvector=1.0.0-1.pgdg13+1", "postgresql-18-cron=1.6.8-2.pgdg13+1"
    for pinned, name, line in (("", "pgvector", vector), (vector, "cron", f"{vector} {cron}"),
                               ("", "h3", "libh3-1=4.5.0-1.pgdg13+1 postgresql-18-h3=4.2.3-6.pgdg13+1")):
        code, shown, calls = menu(f"e\n4\n{name}\nb\nq\n", pinned=pinned)
        assert code == 0 and "✓ Done" in shown and f'\n  ARG EXTENSIONS="{line}"\n' in shown, f"{name}: {shown}"
        assert "psql-cluster:18.7-9 → psql-cluster:18.7-10" in shown and "the primary last" in shown, shown
        assert " --rm " in calls[0] and " postgres:18.7-trixie " in calls[0] and "-v" not in calls[0].split(), calls
        # As the build does it: the server stays, and what is pinned already counts.
        assert "postgresql-18=18.7-1.pgdg13+5" in calls[1] and pinned in calls[1], calls
    assert "psql-cluster:test → a new tag" in menu("e\n4\ncron\nb\nq\n", tag="test")[1], "a tag without a number"
    for name in ("", "a b", "$(x)", "pg_cron", "Cron", "-cron", "cron=1", "../x", "ç", "x" * 80):
        code, shown, calls = menu(f"e\n4\n{name}\nb\nq\n")
        assert (code, calls) == (0, []) and "lower case letters" in shown and "ARG" not in shown, f"{name!r}: {calls} {shown}"
    assert menu("e\n4\n")[::2] == (0, []), "the end of the input"
    _, shown, calls = menu("e\n4\npgvector\nb\nq\n", pinned=f"{cron} {vector}")
    assert calls == [] and f"already: {vector}" in shown, f"{calls} {shown}"
    for name, fake, text in (("vector", {}, "postgresql-18-pgvector\n"), ("nothing", {}, "no such package"),
                             ("cron", {"NO_NETWORK": "1"}, "could not be loaded"), ("cron", {"UNMET": "Unmet dependencies"}, "Unmet dependencies"),
                             ("cron", {"PG_MAJOR": ""}, "no such package"), ("cron", {"CUT": "124"}, "No answer in time"),
                             ("cron", {"UNMET": "strange", "UNMET_CODE": "0"}, "not understood")):
        _, shown, _ = menu(f"e\n4\n{name}\nb\nq\n", **fake)
        assert text in shown and "Failed" in shown and "ARG" not in shown and "✓ Done" not in shown, f"{name}, {fake}: {shown}"
        assert "\x1b" not in shown and "dbgsym" not in shown, repr(shown)


def check_menu_extensions():
    with throwaway_postgres() as run:
        server = Extensions(run)
        for database in ("shop", "a=b", "My Shop"):
            server.works("postgres", "postgres", f'CREATE DATABASE "{database}"')
        server.works("postgres", "shop", """CREATE EXTENSION demo VERSION '1.0'; CREATE EXTENSION other VERSION '2'; CREATE EXTENSION stuck VERSION '2.0'; CREATE EXTENSION gone;
            CREATE FUNCTION public.planted(name, text) RETURNS text LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'the planted function ran'; END $$;
            CREATE OPERATOR public.|| (LEFTARG = name, RIGHTARG = text, FUNCTION = public.planted);
            CREATE FUNCTION public.format(text, name, text) RETURNS text LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'the planted function ran'; END $$""")
        subprocess.run(["docker", "exec", run.container, "rm", "/usr/share/postgresql/18/extension/gone.control"], check=True, timeout=30)
        server.image = server.image.replace("gone 1.0\n", "")
        server.works("postgres", "postgres", "CREATE ROLE shop_owner LOGIN; ALTER DATABASE shop OWNER TO shop_owner")
        for check in (check_extensions_listed, check_extension_warnings, check_extension_refused, check_extension_installed, check_extension_updated):
            check(server)
    assert "DROP EXTENSION" not in (CreateApp.source / "scripts/cluster.sh").read_text()


def check_app_permissions(server):
    server.works("shop_owner", "shop", "CREATE TABLE t (id int GENERATED ALWAYS AS IDENTITY, s serial, a text); CREATE SCHEMA more; CREATE TABLE more.t (a int)")
    server.works("shop", "shop", "INSERT INTO t (a) VALUES ('x'); UPDATE t SET a = 'y'; INSERT INTO more.t VALUES (1); DELETE FROM more.t; CREATE TEMP TABLE own (a int)")
    assert server.works("shop", "shop", "SELECT id, s, a FROM t") == "1|1|y\n"
    server.refused("must be owner of table t", "shop", "shop", "DROP TABLE t")
    server.refused("must be owner of table t", "shop", "shop", "ALTER TABLE t ADD b int")
    server.refused("permission denied for schema public", "shop", "shop", "CREATE TABLE mine (a int)")
    server.refused("permission denied", "shop", "shop", "SET ROLE shop_owner")
    for database in ("postgres", "template1", "other"):
        server.refused("permission denied for database", "shop", database, "SELECT 1")
    server.refused("permission denied for database", "somebody", "shop", "SELECT 1")
    server.works("rewind", "postgres", "SELECT 1")
    # The role of PgBouncer may come later than the first application.
    server.works("postgres", "postgres", "\\setenv PGBOUNCER_PASSWORD unused\n" + (server.source / "docker/pgbouncer-role.sql").read_text())
    server.works("pgbouncer", "postgres", "SELECT * FROM pgbouncer.user_lookup('shop')")


def check_app_connection_limit(server):
    with contextlib.ExitStack() as open_connections:
        for _ in range(2):
            sleeper = threading.Thread(target=server.run, args=("shop", "shop", "SELECT pg_sleep(25)"))
            sleeper.start()
            open_connections.callback(sleeper.join)
        until = time.monotonic() + 10
        while server.works("postgres", "postgres", "SELECT count(*) FROM pg_stat_activity WHERE usename = 'shop'") != "2\n":
            assert time.monotonic() < until, "the two connections did not open"
        server.refused("too many connections for role", "shop", "shop", "SELECT 1")
        server.works("postgres", "postgres", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'shop'")


def check_menu_connections(server):
    """The query of choice 3 of the health menu: a role's own limit counts in all databases together."""
    calls = "\n".join(menu("h\n3\nb\nq\n")[2])
    query = calls.split(" psql -XU postgres -c ")[1].split("\ndocker ")[0]
    server.works("postgres", "postgres", "CREATE ROLE busy LOGIN CONNECTION LIMIT 5")
    for database in ("one", "two"):
        server.works("postgres", "postgres", f"CREATE DATABASE {database}")
    with contextlib.ExitStack() as open_connections:
        for database in ("one", "one", "two"):
            sleeper = threading.Thread(target=server.run, args=("busy", database, "SELECT pg_sleep(25)"))
            sleeper.start()
            open_connections.callback(sleeper.join)
        until = time.monotonic() + 10
        while server.works("postgres", "postgres", "SELECT count(*) FROM pg_stat_activity WHERE usename = 'busy' AND state = 'active'") != "3\n":
            assert time.monotonic() < until, "the three connections did not open"
        shown = server.works("postgres", "postgres", query)
        server.works("postgres", "postgres", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'busy'")
    # Database, role, connections, active, all of the role, its limit. The last row is the whole server.
    assert shown == "one|busy|2|2|3|5\ntwo|busy|1|1|3|5\npostgres|postgres|1|1|1|\nall||4|4|4|100\n", shown


def check_create_app_again(server):
    state = """SELECT rolname, rolconnlimit FROM pg_roles ORDER BY 1; SELECT datname, datdba, datacl FROM pg_database ORDER BY 1;
        SELECT oid::regclass, relacl FROM pg_class WHERE relname = 't' ORDER BY 1; SELECT defaclrole, defaclnamespace, defaclobjtype, defaclacl FROM pg_default_acl ORDER BY 1, 2, 3"""
    before = server.works("postgres", "shop", state)
    server.create("shop", "-v", "limit=2")
    assert server.works("postgres", "shop", state) == before, "a second run changed something"
    server.works("postgres", "shop", "CREATE TABLE kept (a int); ALTER TABLE kept OWNER TO shop")
    server.create_refused("REASSIGN OWNED BY shop TO shop_owner", "shop")
    server.works("postgres", "shop", "DROP TABLE kept")
    # A temporary table of an open session is owned by the application, which is no reason to refuse.
    session = threading.Thread(target=server.run, args=("shop", "shop", "CREATE TEMP TABLE held (a int); SELECT pg_sleep(10)"))
    session.start()
    try:
        until = time.monotonic() + 30
        while server.works("postgres", "shop", "SELECT count(*) FROM pg_class WHERE relname = 'held'") != "1\n":
            assert time.monotonic() < until, "the temporary table did not appear"
            time.sleep(0.1)
        server.create("shop", "-v", "limit=2")
    finally:
        server.works("postgres", "shop", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'shop'")
        session.join()
    # The script is a superuser in a database whose owner decides what a name without a schema means.
    server.works("shop_owner", "shop", """CREATE FUNCTION public.format(text, name, text) RETURNS text LANGUAGE plpgsql
        AS $$ BEGIN RAISE EXCEPTION 'the planted function ran as %', current_user; END $$;
        ALTER DATABASE shop SET search_path = public, pg_catalog""")
    server.create("shop", "-v", "limit=2")


def check_create_app_refuses(server):
    for name, reason in {"postgres": "is not a plain role", "rewind": "belongs to the cluster", "template1": "belongs to the cluster",
                         "x" * 58: "57", "": "57", "dbname=postgres": "57", "other_owner": "_owner", "old_one": "is owned by postgres"}.items():
        server.create_refused(reason, name)
    server.refused("-v app=", "postgres", "postgres", server.script)
    server.works("postgres", "postgres", "CREATE ROLE strong LOGIN; GRANT pg_execute_server_program TO strong")
    server.create_refused("strong is a member of pg_execute_server_program", "strong")
    assert server.works("postgres", "postgres", "SELECT rolname FROM pg_roles WHERE rolname LIKE '%owner' ORDER BY 1") == \
        "My-Shop_owner\nother_owner\npg_database_owner\nshop_owner\n", "a refused run left a role behind"


def check_single_role_app(server):
    """Made with the earlier steps of docs/OPERASYON.md: one role that owns everything."""
    server.works("postgres", "postgres", "CREATE ROLE early LOGIN")
    server.works("postgres", "postgres", "CREATE DATABASE early OWNER early")
    server.works("early", "early", "CREATE TABLE t (id serial, a int); INSERT INTO t (a) VALUES (7)")
    # An upgraded PostgreSQL 14 database has this owner and this right for everybody; the other rights were given by hand.
    server.works("postgres", "early", "ALTER SCHEMA public OWNER TO postgres; GRANT CREATE ON SCHEMA public TO PUBLIC, early; CREATE ROLE report LOGIN; CREATE ROLE stream LOGIN REPLICATION")
    server.create_refused("REASSIGN OWNED BY early TO early_owner", "early")
    server.works("postgres", "early", "REASSIGN OWNED BY early TO early_owner; GRANT CREATE ON DATABASE early TO early; GRANT TRUNCATE ON t TO early; ALTER DEFAULT PRIVILEGES FOR ROLE early_owner GRANT ALL ON TABLES TO early")
    shown = server.create("early")
    for role in ("report", "stream"):
        assert f"database early is now closed to {role}" in shown, f"{role} lost its access and is not named: {shown}"
    server.works("early_owner", "early", "CREATE TABLE migrated (a int)")
    server.refused("permission denied for schema public", "early", "early", "CREATE TABLE mine (a int)")
    server.refused("permission denied for database", "early", "early", "CREATE SCHEMA mine")
    for table in ("t", "migrated"):
        server.refused(f"permission denied for table {table}", "early", "early", f"TRUNCATE {table}")
    assert server.works("early", "early", "INSERT INTO t (a) VALUES (8); SELECT a FROM t ORDER BY 1") == "7\n8\n"
    server.refused("must be owner of table t", "early", "early", "DROP TABLE t")
    server.works("postgres", "postgres", "GRANT early_owner TO early")
    server.create_refused("early is a member of early_owner", "early")


def has_password(stored, password):
    """Whether pg_authid.rolpassword belongs to this password (RFC 5803)."""
    kind, rounds, keys = stored.split("$")
    iterations, salt = rounds.split(":")
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(iterations))
    client_key = hmac.digest(salted, b"Client Key", "sha256")
    return kind == "SCRAM-SHA-256" and base64.b64decode(keys.split(":")[0]) == hashlib.sha256(client_key).digest()


def check_change_passwords():
    script = (pathlib.Path(__file__).resolve().parent.parent / "scripts/change-passwords.sql").read_text()
    new = {"postgres": "new-super", "replicator": "new-replication", "rewind": "new-rewind"}
    names = dict(zip(new, ("POSTGRES_PASSWORD", "REPLICATION_PASSWORD", "REWIND_PASSWORD")))
    given = {name: f"\\setenv {name} {new[role]}\n" for role, name in names.items()}
    with throwaway_postgres() as run:
        server = CreateApp(run)

        def stored():
            rows = server.works("postgres", "postgres", f"SELECT rolname, rolpassword FROM pg_authid WHERE rolname IN {tuple(new)}")
            return dict(row.split("|") for row in rows.splitlines())

        server.works("postgres", "postgres", "ALTER ROLE postgres PASSWORD 'old'; CREATE ROLE replicator LOGIN REPLICATION PASSWORD 'old'; CREATE ROLE rewind LOGIN PASSWORD 'old'")
        before = stored()
        for name in given:
            others = "".join(line for other, line in given.items() if other != name)
            for missing in ("", f"\\setenv {name} ''\n"):
                server.refused("is empty", "postgres", "postgres", others + missing + script)
                assert stored() == before, f"without {name} some passwords were changed"
        server.works("postgres", "postgres", "".join(given.values()) + script)
        after = stored()
        for role, password in new.items():
            assert has_password(after[role], password) and not has_password(after[role], "old"), f"{role} did not get its new password"


def check_create_app():
    with throwaway_postgres() as run:
        server = CreateApp(run)
        server.works("postgres", "postgres", "CREATE ROLE rewind LOGIN; CREATE ROLE somebody LOGIN; CREATE DATABASE old_one")
        shown = server.create("shop", "-v", "limit=2")
        assert "old_one" in shown, f"a database that is still open to everybody is not named: {shown}"
        assert "database postgres is now closed to somebody" in shown and "shop is now closed" not in shown, shown
        assert "now closed" not in server.create("other")
        server.create("My-Shop")
        for check in (check_app_permissions, check_app_connection_limit, check_menu_connections, check_menu_app_queries, check_create_app_again, check_create_app_refuses, check_single_role_app):
            check(server)



check_passwords_not_logged()
check_init_secrets()
check_no_core_dump()
check_backup_loop()
check_damaged_full()
check_expire_after_backup()
check_unmounted_repository()
check_backup_now()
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
check_haproxy_health()
check_menu()
check_menu_frame()
check_menu_terminal()
check_menu_health()
check_menu_details()
check_menu_backup_and_drill()
check_menu_app_refused()
check_menu_app()
check_menu_app_passwords()
check_menu_health_terminal()
check_update_node()
check_update_typed_early()
check_handover()
check_handover_in_menu()
check_failover_typed_early()
check_failover_question()
check_access_waits()
check_access_shows_clean_text()
check_samples_typed_early()
check_yes_from_environment()
check_question_in_pipe()
check_update_refused()
check_update_from_disk()
check_exec_lint()
check_extension_versions()
check_notifications()
check_alert_not_lost()
check_failed_check()
check_hanging_check()
check_monitor_settings()
check_cluster_alerts()
check_node_alerts()
check_served_certificates()
check_alert_text()
check_changing_problems()
check_backup_alerts()
check_full_check()
check_last_drill()
check_drill()
check_drill_turns()
check_drill_stopped_twice()
check_drill_interrupted(signal.SIGTERM)
check_drill_interrupted(signal.SIGINT)
check_create_app()
check_menu_package()
check_menu_extensions()
check_change_passwords()
check_snapshot_backup()
print("ok")
