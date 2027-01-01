#!/usr/bin/env python3
"""Cluster checks and the backup scheduler. Also starts PgBouncer. Runs inside the db, backup and pgbouncer containers.

  alive         exit 0 when PostgreSQL on this node is up
  healthy       exit 0 when it is safe to take one node down
  role          role of this node
  sync-standby  name of the synchronous standby
  backup-loop   take backups while this node is the primary
  backup-now    take one backup now, on the primary only
  backup-check  exit 0 when the last good backup is recent and no WAL after it is lost
  restore       fill the empty data directory of a new cluster from the repository, up to RESTORE_TO
  archive       archive_command: run the given command on a WAL file; on a replica wait until the primary has sent it
  pgbouncer     write the PgBouncer settings and become PgBouncer
"""
import contextlib
import fcntl
import hashlib
import json
import os
import pathlib
import re
import ssl
import string
import subprocess
import sys
import time
import urllib.request

DAY = 86400
FULL_EVERY = 7 * DAY
MAX_BACKUP_AGE = DAY + 6 * 3600
MAX_LAG = 16 * 1024 * 1024
NODES = 3
HAPROXY_PRIMARY_PORT = "5000"
POOL_DIR = "/run/pgbouncer"
WAL_SEGMENT = 16 * 1024 * 1024
SEGMENTS_PER_LOG = 2**32 // WAL_SEGMENT
# pg_control begins with the number that initdb gave the cluster.
SYSTEM_ID_BYTES = 8
FIRST_SEGMENT = "000000010000000000000001"
SEGMENT_FILE = re.compile(r"[0-9A-F]{24}(\.partial)?")
# A finished segment in the archive. While pgBackRest writes it, the name ends in .pgbackrest.tmp.
STORED_SEGMENT = re.compile(r"([0-9A-F]{24}(?:\.partial)?)-([0-9a-f]{40})(?:\.[a-z0-9]+)?")
# The offset is required: without it PostgreSQL would take the container's time zone, UTC.
MOMENT = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d+)?[+-]\d\d(:\d\d)?")
BACKUP_LABEL = re.compile(r"\d{8}-\d{6}F(_\d{8}-\d{6}[DI])?")
# pgBackRest: the archive already has this file with a different checksum.
ARCHIVED_DIFFERENTLY = 45
# pgBackRest: another process holds the lock.
LOCKED = 50
# pgBackRest: status of a repository that "info" could not read.
REPOSITORY_ERROR = 99
# Seconds a replica gives the primary to archive a new segment. There is no wait for older ones: after an outage
# there are many, and PostgreSQL does not stop, nor Patroni rejoin a node, before each was tried.
ARCHIVE_WAIT = 30
PUSH_TIMEOUT = 300


def problems(cluster):
    """Why a node must not be taken down now; empty when it is safe."""
    members = cluster["members"]
    roles = [m["role"] for m in members]
    found = []
    if len(members) != NODES:
        found.append(f"{len(members)} members instead of {NODES}")
    if roles.count("leader") != 1:
        found.append("no leader")
    if "sync_standby" not in roles:
        found.append("no synchronous standby")
    if cluster.get("pause"):
        found.append("cluster is paused")
    for m in members:
        expected = "running" if m["role"] == "leader" else "streaming"
        if m["state"] != expected:
            found.append(f"{m['name']} is {m['state']}, not {expected}")
        elif m["role"] != "leader":
            lag = m.get("lag", "unknown")
            if not isinstance(lag, int) or lag > MAX_LAG:
                found.append(f"{m['name']} lag is {lag}")
    return found


def backups(info):
    return [b for stanza in info for b in stanza.get("backup", [])]


def newest(taken):
    return max(taken, key=lambda b: b["timestamp"]["stop"], default=None)


def full_backups(info):
    # pgBackRest lists them by label, so by time.
    return [b for b in backups(info) if b["type"] == "full"]


def due(info, now):
    """Type of the backup to take now, or None."""
    taken = backups(info)
    full = newest(full_backups(info))
    # The next diff would build on a damaged full backup, so that one is replaced after a day.
    if not full or now - full["timestamp"]["stop"] >= (DAY if full.get("error") else FULL_EVERY):
        return "full"
    if now - max(b["timestamp"]["stop"] for b in taken) >= DAY:
        return "diff"
    return None


def good_backups(info):
    # "error" marks page checksum failures found while copying: not a backup to rely on. A diff has it too while it
    # still refers to a damaged file of its full backup.
    return [b for b in backups(info) if not b.get("error")]


def last_good_backup(info):
    return newest(good_backups(info))


def replaced(info):
    """Damaged full backups that are not needed: a newer full one exists and no good diff builds on them. The oldest
    full backup is left to the retention: it is the only way back to the time before the next one."""
    # A clean full backup is in here too: it needs itself.
    needed = {b["label"].split("_")[0] for b in good_backups(info)}
    return [b["label"] for b in full_backups(info)[1:-1] if b["label"] not in needed]


def backup_is_fresh(info, now):
    last = last_good_backup(info)
    return last is not None and now - last["timestamp"]["stop"] < MAX_BACKUP_AGE


def wal_position(lsn):
    log, offset = lsn.split("/")
    return (int(log, 16) << 32) + int(offset, 16)


def timeline_ends(history):
    """Where the cluster left each earlier timeline, from the newest history file."""
    lines = re.findall(r"^(\d+)\t([0-9A-F]+/[0-9A-F]+)\t", history, re.M)
    return {int(timeline): lsn for timeline, lsn in lines}


def on_our_timeline(info, history, timeline):
    """info without the backups that end on a timeline after the cluster had left it: after a restore to an earlier
    moment they are still there, and are the newest, but have no way to what this cluster wrote since."""
    ends = timeline_ends(history)

    def ours(backup):
        taken_on = int(backup["archive"]["stop"][:8], 16)
        return taken_on == timeline or (
            taken_on in ends and wal_position(backup["lsn"]["stop"]) <= wal_position(ends[taken_on]))

    return [{**stanza, "backup": [b for b in stanza.get("backup", []) if ours(b)]} for stanza in info]


def restore_options(target, timeline, label):
    """pgbackrest options for RESTORE_TO, RESTORE_TIMELINE and RESTORE_BACKUP."""
    if timeline and not re.fullmatch(r"[0-9]+", timeline):
        raise ValueError(f"RESTORE_TIMELINE must be a number, not {timeline!r}")
    if label and not BACKUP_LABEL.fullmatch(label):
        raise ValueError(f"RESTORE_BACKUP must be a backup's name from pgbackrest info, not {label!r}")
    along = [f"--target-timeline={timeline}"] if timeline else []
    along += [f"--set={label}"] if label else []
    if target == "latest":
        return along
    if not MOMENT.fullmatch(target):
        raise ValueError(f"RESTORE_TO must be latest or a time with its offset, like 2026-12-31 14:04:00+03, "
                         f"not {target!r}")
    return ["--type=time", f"--target={target}", "--target-action=promote", *along]


def timeline_end(segment, history):
    """Where the segment's timeline ended, if that was in or before this segment: its WAL is not in the history."""
    match = re.fullmatch(r"([0-9A-F]{8})([0-9A-F]{8})([0-9A-F]{8})(\.partial)?", segment)
    if not match:
        return None
    timeline, log, number = (int(part, 16) for part in match.groups()[:3])
    end = timeline_ends(history).get(timeline)
    return end if end and (log << 32) + number * WAL_SEGMENT + WAL_SEGMENT > wal_position(end) else None


def segment_number(segment):
    return int(segment[8:16], 16) * SEGMENTS_PER_LOG + int(segment[16:24], 16)


def lost_wal(start, segments, history, timeline):
    """Numbers missing from the backup's first segment to the newest one, on the timelines the cluster went through."""
    ours = {timeline} | set(timeline_ends(history))
    have = {segment_number(s) for s in segments if int(s[:8], 16) in ours and not timeline_end(s, history)}
    first = segment_number(start)
    # The backup itself needs its first segment, also when the archive has nothing newer.
    return [n for n in range(first, max(have | {first + 1})) if n not in have]


def pool_target(target, profiles, node_ip):
    """Host and port PgBouncer connects to: the given target, or else this node's HAProxy."""
    if target:
        match = re.fullmatch(r"([A-Za-z0-9.-]+):([0-9]+)", target)
        if not match:
            raise ValueError(f"PGBOUNCER_TARGET must be host:port, not {target!r}")
        return match.groups()
    # As Compose reads the list: spaces are trimmed and * means every profile.
    if {"haproxy", "*"} & {name.strip() for name in profiles.split(",")}:
        return node_ip, HAPROXY_PRIMARY_PORT
    raise ValueError("PgBouncer has nowhere to connect: HAProxy is off, so set PGBOUNCER_TARGET in .env "
                     "to the host:port of the load balancer in front of the primary")


def api(path):
    context = ssl.create_default_context(cafile="/certs/ca.crt")
    url = f"https://{os.environ['NODE_IP']}:8008{path}"
    with urllib.request.urlopen(url, timeout=5, context=context) as reply:
        return json.load(reply)


def clean(text):
    """Text of another program, safe to log."""
    return "".join(c if c.isprintable() else " " for c in text)[:500].strip()


def output(*command):
    # pgBackRest's error for a wrong cipher key quotes the garbage it decrypted: not valid UTF-8.
    return subprocess.run(command, check=True, capture_output=True, text=True, errors="replace", timeout=60).stdout


def backup_info():
    return json.loads(output("pgbackrest", "--log-level-console=off", "--output=json", "info"), strict=False)


def is_primary():
    return output("psql", "-U", "postgres", "-Atc", "select pg_is_in_recovery()").strip() == "f"


def archive_folder():
    """Where the archive keeps this cluster's WAL. A major upgrade starts a new folder: 17-1, then 18-2."""
    stanza = pathlib.Path(os.environ["PGBACKREST_REPO1_PATH"], "archive", os.environ["PGBACKREST_STANZA"])
    return max(stanza.glob("*-*"), key=lambda folder: int(folder.name.split("-")[1]), default=stanza / "none")


def archived_segments():
    # The names are read from the directory because "pgbackrest repo-ls" also looks into every file: slow over NFS.
    stored = [STORED_SEGMENT.fullmatch(f.name) for f in archive_folder().glob("*/*")]
    return [match[1] for match in stored if match and len(match[1]) == 24]


def newest_history(pg_wal):
    return max(pg_wal.glob("*.history"), default=None)


def timeline_history():
    """Text of this node's newest history file, and its timeline."""
    file = newest_history(pathlib.Path(os.environ["PGBACKREST_PG1_PATH"], "pg_wal"))
    return (file.read_text(), int(file.stem, 16)) if file else ("", 1)


def wal_gap(info):
    """What is lost for good after the last good backup, or None. WAL that this node will still send is not lost."""
    last = last_good_backup(info)
    if not last:
        return None
    pg_wal = pathlib.Path(os.environ["PGBACKREST_PG1_PATH"], "pg_wal")
    # Waiting files first: one that is archived in between is then seen twice, not missed.
    waiting = [f.stem for f in pg_wal.glob("archive_status/*.ready") if re.fullmatch(r"[0-9A-F]{24}", f.stem)]
    lost = lost_wal(last["archive"]["start"], archived_segments() + waiting, *timeline_history())
    if not lost:
        return None
    log, number = divmod(lost[0], SEGMENTS_PER_LOG)
    count = f"{len(lost)} WAL segment{'s' if len(lost) > 1 else ''}"
    return f"{count} missing from the archive, first {log:08X}{number:08X} (without the timeline): " \
           "nothing after it can be restored until a new backup is taken"


def report_gap(info, reported):
    """Log a gap once. Its own error handling: a new backup is the cure, so a failed check must not stop one."""
    try:
        gap = wal_gap(info)
    except (OSError, ValueError) as error:
        gap = f"looking for missing WAL failed: {error}"
    if gap and gap != reported:
        print(f"archive: {gap}", file=sys.stderr, flush=True)
    return gap


def archived_before():
    """Whether this cluster ever had an archive. Until it does, archive_command fails and the primary keeps its first
    segment. A node cloned before the first stanza never had that segment: true for it as well, the safe side."""
    pg_wal = pathlib.Path(os.environ["PGBACKREST_PG1_PATH"], "pg_wal")
    return not (pg_wal / FIRST_SEGMENT).exists() or (pg_wal / f"archive_status/{FIRST_SEGMENT}.done").exists()


def unreadable(info):
    """Why pgBackRest cannot read the repository, or None. It exits 0 and shows such a repository without a stanza."""
    failed = [repo["status"]["message"] for stanza in info for repo in stanza.get("repo", [])
              if repo["status"]["code"] == REPOSITORY_ERROR]
    return failed[0] if failed else None


# --- START FEATURE: backup-retention ---
# Irreversible: deletes backups and their WAL. Called only once it is known which backups are abandoned, and there is
# no retention while the newest full backup is damaged.
def expire(info, ours):
    """Remove old backups. pgBackRest does not do it itself (expire-auto is off): it counts damaged full backups toward
    the retention, so a few in a row would push out every clean one. Here those that are not needed go first, and the
    retention waits until the newest full one is clean. Abandoned ones do not count either: they would push out the
    backup that a restore came from. A failure must not stop the next backup."""
    # Without its own retention, removing one backup would also remove WAL that the clean ones need.
    remove = replaced(info)
    commands = [[f"--set={label}", "--repo1-retention-full=9999999"] for label in remove]
    fulls = full_backups(info)
    if fulls and not fulls[-1].get("error"):
        kept = sum(bool(b.get("error")) or b not in backups(ours) for b in fulls) - len(remove)
        commands.append([f"--repo1-retention-full={int(os.environ['PGBACKREST_REPO1_RETENTION_FULL']) + kept}"]
                        if kept else [])
    for options in commands:
        if subprocess.run(["pgbackrest", *options, "expire"]).returncode:
            return
# --- END FEATURE: backup-retention ---


def take_backup(kind, info):
    if not any(stanza.get("db") for stanza in info):
        cause = unreadable(info)
        if cause:
            raise ValueError(f"the repository cannot be read: {clean(cause)}")
        if archived_before():
            raise ValueError("the repository is empty but this cluster has archived WAL before: is BACKUP_DIR mounted? "
                             "No backup is taken. If it is meant to be empty, run: pgbackrest stanza-create")
        subprocess.run(["pgbackrest", "stanza-create"], check=True)
    subprocess.run(["pgbackrest", "check"], check=True)
    subprocess.run(["pgbackrest", f"--type={kind}", "backup"], check=True)


def next_backup(info, ours):
    """Type of the backup to take now, or None; ours is info without the abandoned backups."""
    kind = due(ours, time.time())
    # pgBackRest restores the newest backup, so an abandoned one must not stay the newest.
    if not kind and newest(backups(info)) not in backups(ours):
        kind = "diff"
    # A diff builds on the newest full backup, also on an abandoned one.
    return "full" if kind and newest(full_backups(info)) not in backups(ours) else kind


def without_abandoned(info):
    """on_our_timeline for this node, None when its history cannot be read: that must not stop the backups."""
    try:
        return on_our_timeline(info, *timeline_history())
    except (OSError, ValueError) as error:
        print(f"backup: reading the timeline history failed: {error}", file=sys.stderr, flush=True)
        return None


def of_another_cluster(info):
    """Whether the repository belongs to another cluster, also when timelines and segment numbers fit: every new
    cluster starts at the same ones."""
    # pgBackRest adds an entry at a major upgrade; the one with the highest id is current.
    known = max((db for stanza in info for db in stanza.get("db", [])), key=lambda db: db["id"], default=None)
    try:
        with open(pathlib.Path(os.environ["PGBACKREST_PG1_PATH"], "global/pg_control"), "rb") as file:
            ours = int.from_bytes(file.read(SYSTEM_ID_BYTES), sys.byteorder)
    except FileNotFoundError:
        # Written last when a replica is cloned. The rest of the check still has an answer.
        print("backup: no pg_control yet, so whose repository this is was not checked", file=sys.stderr, flush=True)
        return False
    return known is not None and known["system-id"] != ours


def backup_problem():
    """Why the cluster could not be restored to the present from its backups, or None."""
    info = backup_info()
    if of_another_cluster(info):
        return "the repository belongs to another cluster: nothing of this one is archived. Was RESTORE_TO forgotten?"
    ours = on_our_timeline(info, *timeline_history())
    if backups(info) and newest(backups(info)) not in backups(ours):
        return "the newest backup is on a timeline this cluster has left: it is no use until a new one is taken"
    if not backup_is_fresh(ours, time.time()):
        return "no good backup in the last 30 hours"
    return wal_gap(ours)


def primary_turn(info, reported, expire_next):
    """One look at the repository: the backup to take now, the gap that was logged and whether expire is still to run."""
    ours = without_abandoned(info)
    # Nothing is removed while it is not known which backups are abandoned.
    if expire_next and ours is not None:
        expire(info, ours)
        expire_next = False
    known = ours or info
    return next_backup(info, known), report_gap(known, reported), expire_next


def failure(error):
    """An error as one line, with what the failed program said."""
    said = getattr(error, "stderr", None) or ""
    # After a timeout these are bytes, whatever was asked for.
    return f"backup: {error} {clean(said.decode(errors='replace') if isinstance(said, bytes) else said)}".strip()


def backup_now():
    """Removes nothing: backup_loop does that once it sees the new backup."""
    try:
        if not is_primary():
            sys.exit("backup: this node is not the primary, and only the primary takes backups. Nothing was done")
        info = backup_info()
        known = without_abandoned(info) or info
        full = newest(full_backups(info))
        # A diff would build on the newest full backup, also on a damaged or an abandoned one.
        sound = full in backups(known) and not full.get("error")
        take_backup("diff" if sound and next_backup(info, known) != "full" else "full", info)
        if newest(backups(backup_info())).get("error"):
            sys.exit("backup: taken, but it contains damaged pages and does not count as a good one: docs/OPERASYON.md")
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        if getattr(error, "returncode", None) == LOCKED:
            sys.exit("backup: another backup or clean-up is running on this node and goes on. No new backup was taken")
        sys.exit(failure(error))


def backup_loop():
    # Runs on every node; only the primary acts, so a failover needs no reconfiguration.
    reported = None
    # Not part of take_backup: a full disk makes that fail, and removing old backups is the cure.
    expire_next = True
    latest = None
    while True:
        kind = None
        try:
            if is_primary():
                info = backup_info()
                # Also after a backup by hand: with one every day none would ever be due here.
                expire_next = expire_next or newest(backups(info)) != latest
                latest = newest(backups(info))
                kind, reported, expire_next = primary_turn(info, reported, expire_next)
            if kind:
                take_backup(kind, info)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            print(failure(error), file=sys.stderr, flush=True)
        expire_next = expire_next or bool(kind)
        # Only a backup is worth a long wait after an error. On a new cluster PostgreSQL is not up yet,
        # and WAL archiving fails until the first turn that finds it creates the stanza.
        time.sleep(600 if kind else 60)


def is_archived(wal):
    """Whether the archive has this file; a segment must also have the same content."""
    stored = archive_folder()
    if (stored / wal.name).exists() or (stored / wal.name[:16] / wal.name).exists():
        return True
    with wal.open("rb") as file:
        checksum = hashlib.file_digest(file, "sha1").hexdigest()
    copies = [STORED_SEGMENT.fullmatch(f.name) for f in stored.glob(f"{wal.name[:16]}/{wal.name}-*")]
    return any(match and match[2] == checksum for match in copies)


def archive_is_past(wal):
    """The primary sends in the order of the names, so it will not send this file once a later segment is there."""
    folders = archive_folder().glob("[0-9A-F]" * 16)
    newest = max(folders, key=lambda f: f.name, default=None)
    return newest is not None and any(f.name > wal.name and not f.name.startswith(wal.name) for f in newest.iterdir())


def primary_archives(wal):
    """True: the archive has the file. False: this node has to send it. None: the primary's turn, ask again later."""
    # A file from the future (the clock was set back) gets no more than the full wait.
    age = max(0, int(time.time() - wal.stat().st_mtime))
    for left in range(max(0, ARCHIVE_WAIT - age), -1, -1):
        if not (wal.parent.parent / "standby.signal").exists():
            return False
        # Asked before is_archived: the primary may send this file and the next one between the two questions.
        past = archive_is_past(wal)
        if is_archived(wal):
            return True
        if past:
            return False
        if left:
            time.sleep(1)
    return None


def lock_archive():
    """Lock in the repository, None before the stanza exists. Two nodes that write one file at once can damage it."""
    try:
        file = (archive_folder().parent / "push.lock").open("a")
    except FileNotFoundError:
        return None
    for _ in range(ARCHIVE_WAIT):
        with contextlib.suppress(BlockingIOError):
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return file
        time.sleep(1)
    file.close()
    raise TimeoutError("another node holds push.lock")


def send(wal, command):
    try:
        with lock_archive() or contextlib.nullcontext() as lock:
            # Another node may have sent it before this one got the lock. Only a segment's name shows its content.
            if SEGMENT_FILE.fullmatch(wal.name) and is_archived(wal):
                return 0
            # --- START FEATURE: unfinished-push ---
            # Deletes from the backup repository: only under push.lock, and only the unfinished files of this one segment.
            # A node cut off from NFS in the middle of a push may still write to its file: start with a new one.
            for unfinished in archive_folder().glob(f"{wal.name[:16]}/{wal.name}-*.pgbackrest.tmp") if lock else []:
                unfinished.unlink(missing_ok=True)
            # --- END FEATURE: unfinished-push ---
            # pgBackRest inherits the lock, so it stays locked for as long as the push really runs.
            return subprocess.run(command, timeout=PUSH_TIMEOUT, pass_fds=[lock.fileno()] if lock else []).returncode
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"archive: {wal.name} not sent: {error}", file=sys.stderr, flush=True)
        return 1


def archive(command):
    """Exit code for archive_command. With archive_mode=always a replica keeps every segment until this returns 0, so
    WAL the primary could not archive survives a handover (docs/decisions/010). Two nodes must not send one file."""
    wal = pathlib.Path(command[-1])
    done = primary_archives(wal)
    if done is None:
        return 1
    # The command comes from archive_command because pgBackRest takes no backup unless it finds its own name there.
    code = 0 if done else send(wal, command)
    return archive_failed(wal, code) if code else 0


def archive_failed(wal, code):
    """After a failover a replica can keep a stale copy of the segment in which the old timeline ended; once it is the
    primary PostgreSQL archives that copy, and the refusal would block all newer WAL."""
    history = newest_history(wal.parent) if code == ARCHIVED_DIFFERENTLY else None
    end = timeline_end(wal.name, history.read_text()) if history else None
    if not end:
        return code
    print(f"archive: skipped {wal.name}, the archive keeps its own copy: this timeline ended at {end}, "
          "and the next one has the WAL up to there", file=sys.stderr, flush=True)
    return 0


def run_restore():
    try:
        options = restore_options(*(os.environ.get(f"RESTORE_{name}", "") for name in ("TO", "TIMELINE", "BACKUP")))
    except ValueError as error:
        sys.exit(str(error))
    os.execvp("pgbackrest", ["pgbackrest", *options, "restore"])


def write_private(name, text):
    with open(f"{POOL_DIR}/{name}", "w", opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
        file.write(text)


def run_pgbouncer():
    env = os.environ
    password = env.get("PGBOUNCER_PASSWORD")
    if not password:
        sys.exit("PGBOUNCER_PASSWORD is empty: docs/OPERASYON.md, PgBouncer")
    try:
        host, port = pool_target(env.get("PGBOUNCER_TARGET", ""), env.get("COMPOSE_PROFILES", ""), env["NODE_IP"])
    except ValueError as error:
        sys.exit(str(error))
    with open("/etc/pgbouncer/pgbouncer.ini.tmpl") as template:
        settings = string.Template(template.read()).substitute(env, TARGET_HOST=host, TARGET_PORT=port)
    write_private("pgbouncer.ini", settings)
    quoted = password.replace('"', '""')
    write_private("userlist.txt", f'"pgbouncer" "{quoted}"\n')
    os.execvp("pgbouncer", ["pgbouncer", f"{POOL_DIR}/pgbouncer.ini"])


def main(command, *arguments):
    if command == "alive":
        api("/health")
    elif command == "healthy":
        found = problems(api("/cluster"))
        if found:
            sys.exit("not healthy: " + "; ".join(found))
    elif command == "role":
        print(next(m["role"] for m in api("/cluster")["members"] if m["name"] == os.environ["NODE_NAME"]))
    elif command == "sync-standby":
        print(next(m["name"] for m in api("/cluster")["members"] if m["role"] == "sync_standby"))
    elif command == "backup-loop":
        backup_loop()
    elif command == "backup-now":
        backup_now()
    elif command == "backup-check":
        problem = backup_problem()
        if problem:
            sys.exit(problem)
    elif command == "restore":
        run_restore()
    elif command == "archive":
        sys.exit(archive(arguments))
    elif command == "pgbouncer":
        run_pgbouncer()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(*sys.argv[1:] or [""])
