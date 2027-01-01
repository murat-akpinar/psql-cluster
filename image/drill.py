#!/usr/bin/env python3
"""Proves that the last backup can be restored (docs/decisions/013). Works in a volume of its own: the data directory of
the cluster is not mounted and the repository is read-only.

  now    check the repository, restore the last backup, run pg_amcheck on it; exit 0 when all is well
  run    do that once a month while this node is the asynchronous replica
  check  exit 0 unless the last drill on this node failed
"""
import contextlib
import fcntl
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import threading
import time

from cluster import (BACKUP_LABEL, DAY, WAL_SEGMENT, api, archived_segments, backup_info, backups, clean, newest,
                     newest_history, problems, segment_number, timeline_ends, wal_position)
from monitor import FULL_PERCENT, MINUTE, cause, drill_node

HOME = pathlib.Path("/var/lib/postgresql")
EVERY = 30 * DAY
RETRY_AFTER = DAY
STEP_TIMEOUT = DAY
STOP_TIMEOUT = 30
# WAL that the restored server keeps while it replays the archive: max_wal_size.
WAL_ROOM = 2**30
MAX_LINES = 200
# A database or role can carry its own limits; the long checks must not end by them.
NO_LIMITS = " ".join(f"-c {name}" for name in ("statement_timeout=0", "lock_timeout=0", "transaction_timeout=0",
                                               "default_transaction_read_only=off"))
SERVER_SETTINGS = {
    # The copy must not reach anything: no clients, no archive, no subscription that takes WAL from a publisher.
    "listen_addresses": "", "archive_mode": "off", "max_logical_replication_workers": "0",
    "shared_preload_libraries": "", "event_triggers": "off", "ssl": "off", "logging_collector": "off",
    # The cluster's own limits do not matter without hot standby, except this one.
    "hot_standby": "off", "max_prepared_transactions": "1000",
    # It is thrown away.
    "fsync": "off", "autovacuum": "off",
}


class DrillFailed(Exception):
    pass


def show(lines):
    """Print the first lines, cleaned: names from the database can be in there. Returns these lines. The rest is only
    counted: for a badly damaged table pg_amcheck writes more than fits in memory."""
    shown, more = [], 0
    for line in lines:
        if len(shown) < MAX_LINES:
            shown.append(line.rstrip("\n"))
            print(clean(line), flush=True)
        else:
            more += 1
    if more:
        print(f"... {more} more lines", flush=True)
    return shown


def kill_group(process):
    """End a program with all its workers, and wait: they would go on writing into the copy while it is deleted."""
    with contextlib.suppress(ProcessLookupError):
        while True:
            os.killpg(process.pid, signal.SIGKILL)
            process.poll()
            time.sleep(0.05)


def step(name, *command, env=None):
    """The first lines of its output."""
    print(f"drill: {name}", flush=True)
    with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors="replace", start_new_session=True) as process:
        limit = threading.Timer(STEP_TIMEOUT, os.killpg, (process.pid, signal.SIGKILL))
        limit.daemon = True
        limit.start()
        try:
            shown = show(process.stdout)
            code = process.wait()
        except BaseException:
            kill_group(process)
            raise
        finally:
            limit.cancel()
    if code:
        raise DrillFailed(f"{name} failed, exit {code}")
    return shown


def scratch():
    return HOME / "drill"


def scratch_env():
    """For every program that touches the copy. Also the socket is in there: a server that is in use cannot be reached."""
    return {**os.environ, "PGBACKREST_PG1_PATH": str(scratch() / "data"), "PGHOST": str(scratch()),
            "PGOPTIONS": NO_LIMITS, "PGBACKREST_LOG_LEVEL_CONSOLE": "warn"}


# --- START FEATURE: drill-clean-up ---
# Deletes a whole restored copy. The path is fixed and takes no input: it must never point at a data directory.
def clean_up():
    if scratch().exists():
        shutil.rmtree(scratch())
# --- END FEATURE: drill-clean-up ---


def load():
    """The record of this node's drills. It starts with the first look, so that a drill that never runs is missed too."""
    try:
        return json.loads((HOME / "drill.json").read_text())
    except FileNotFoundError:
        return {"since": time.time(), "tried": 0, "succeeded": None, "problem": None}


def save(record):
    new = HOME / "drill.json.new"
    new.write_text(json.dumps(record))
    new.replace(HOME / "drill.json")


@contextlib.contextmanager
def only_one():
    with (HOME / "drill.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DrillFailed("another drill is running") from None
        yield lock


def verify():
    # Exit 0 also when it finds damage, and without --verbose a clean repository gives no output at all.
    # The second time: the primary can remove an old backup while verify reads it.
    for _ in range(2):
        lines = step("pgbackrest verify", "pgbackrest", "--log-level-console=warn", "--output=text", "--verbose", "verify")
        if {line for line in lines if line.startswith("status: ")} == {"status: ok"}:
            return
    raise DrillFailed("pgbackrest verify does not call the repository ok")


def last_backup():
    last = newest(backups(backup_info()))
    if not last:
        raise DrillFailed("the repository has no backup")
    if not BACKUP_LABEL.fullmatch(last["label"]):
        raise DrillFailed(f"{last['label']} is not the name of a backup")
    return last


def check_space(size):
    usage = shutil.disk_usage(HOME)
    percent = 100 * (usage.used + size + WAL_ROOM) / (usage.used + usage.free)
    if percent >= FULL_PERCENT:
        raise DrillFailed(f"no room: the copy of {size / 2**30:.1f} GB would fill the disk to {percent:.0f}%")


def restore(label):
    (scratch() / "tablespaces").mkdir(parents=True)
    step(f"restore of {label}", "pgbackrest", "--log-level-console=warn", f"--set={label}",
         f"--tablespace-map-all={scratch()}/tablespaces", "restore",
         env=scratch_env())


def query(sql):
    """One value from the restored server, or None while it does not answer."""
    done = subprocess.run(["psql", "-XAtq", "-U", "postgres", "-c", sql], env=scratch_env(), capture_output=True,
                          text=True, errors="replace", timeout=MINUTE)
    return None if done.returncode else clean(done.stdout.strip())


@contextlib.contextmanager
def server(lock):
    """The restored server, once it has replayed the whole archive."""
    files = {"config_file": "", "ident_file": "", "hba_file": "local all postgres peer\n"}
    for name, text in files.items():
        (scratch() / name).write_text(text)
    settings = {**SERVER_SETTINGS, "unix_socket_directories": scratch(), **{name: scratch() / name for name in files}}
    options = [part for name, value in settings.items() for part in ("-c", f"{name}={value}")]
    log = scratch() / "log"
    print("drill: start of the restored server", flush=True)
    with log.open("w") as output:
        # It keeps the lock: should this program be killed, no other drill deletes the files under a running server.
        process = subprocess.Popen(["postgres", "-D", str(scratch() / "data"), *options], env=scratch_env(),
                                   stdout=output, stderr=subprocess.STDOUT, pass_fds=[lock.fileno()])
    try:
        wait_until_replayed(process, log)
        yield
    finally:
        process.send_signal(signal.SIGQUIT)
        try:
            process.wait(STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def wait_until_replayed(process, log):
    end = time.monotonic() + STEP_TIMEOUT
    while query("SELECT pg_is_in_recovery()") != "f":
        if process.poll() is not None or time.monotonic() > end:
            show(log.read_text(errors="replace").splitlines()[-20:])
            raise DrillFailed("the restored server does not start")
        time.sleep(1)
    # PostgreSQL takes WAL that could not be read for the end of the archive.
    errors = [line for line in log.read_text(errors="replace").splitlines() if "ERROR: [" in line]
    if errors:
        show(errors)
        raise DrillFailed("the restored server could not read all WAL")


def check_replayed(archived):
    """PostgreSQL takes a segment that is missing for the end of the archive, and pgbackrest verify does not mind a gap.
    The history file of the promotion says where the replay ended."""
    ends = timeline_ends(newest_history(scratch() / "data/pg_wal").read_text())
    timeline = max(ends)
    last = max((s for s in archived if int(s[:8], 16) == timeline), default=None)
    if last and segment_number(last) * WAL_SEGMENT >= wal_position(ends[timeline]):
        raise DrillFailed(f"WAL is missing: the replay ended at {ends[timeline]}, but the archive goes on to {last}")


def check_backup(lock):
    clean_up()
    verify()
    last = last_backup()
    check_space(last["info"]["size"])
    try:
        restore(last["label"])
        # Before the start: what is archived during the replay need not be in it.
        archived = archived_segments()
        with server(lock):
            check_replayed(archived)
            step("pg_amcheck", "pg_amcheck", "-U", "postgres", "--all", "--install-missing", "--heapallindexed",
                 env=scratch_env())
            print(f"drill: {last['label']} is restored and clean, the last transaction in it is from "
                  f"{query('SELECT pg_last_xact_replay_timestamp()') or 'the backup itself'}", flush=True)
    finally:
        clean_up()


def drill(lock):
    """What is wrong, or None. An interrupted drill leaves the last result as it was."""
    record = {**load(), "tried": time.time()}
    save(record)
    try:
        check_backup(lock)
    except (DrillFailed, OSError, subprocess.SubprocessError, ValueError) as error:
        problem = clean(cause(error))
        save({**record, "problem": problem})
        print(f"drill: failed: {problem}", file=sys.stderr, flush=True)
        return problem
    save({**record, "problem": None, "succeeded": time.time()})
    return None


def due(record, now):
    return now - (record["succeeded"] or 0) >= EVERY and now - record["tried"] >= RETRY_AFTER


def note_turn(ours):
    """Since when this node is the one that drills: monitor.py gives the first drill of a turn time to finish."""
    turn = HOME / "turn"
    if not ours:
        turn.unlink(missing_ok=True)
    elif not turn.exists():
        turn.write_text(str(time.time()))


def must_drill():
    """Not while a node is missing or being updated, and not before the first backup."""
    cluster = api("/cluster")
    ours = drill_node(cluster) == os.environ["NODE_NAME"]
    note_turn(ours)
    return ours and due(load(), time.time()) and not problems(cluster) and bool(backups(backup_info()))


def run():
    save(load())
    with contextlib.suppress(DrillFailed), only_one():
        clean_up()
    while True:
        try:
            if must_drill():
                with only_one() as lock:
                    drill(lock)
        except (DrillFailed, OSError, subprocess.SubprocessError, ValueError) as error:
            print(f"drill: {clean(cause(error))}", file=sys.stderr, flush=True)
        time.sleep(MINUTE)


def stop(*_):
    """As an exception it goes through every "finally": the server stops and the copy is deleted. A second signal would
    end that halfway."""
    for end in (signal.SIGTERM, signal.SIGINT):
        signal.signal(end, signal.SIG_IGN)
    sys.exit("drill: stopped")


def main(command, *_):
    for end in (signal.SIGTERM, signal.SIGINT):
        signal.signal(end, stop)
    if command == "run":
        run()
    elif command == "now":
        try:
            with only_one() as lock:
                problem = drill(lock)
        except DrillFailed as error:
            sys.exit(f"drill: {error}")
        if problem:
            sys.exit(1)
    elif command == "check":
        problem = load()["problem"]
        if problem:
            sys.exit(f"the last drill failed: {problem}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(*sys.argv[1:] or [""])
