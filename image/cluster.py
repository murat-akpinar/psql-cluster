#!/usr/bin/env python3
"""Cluster checks and the backup scheduler. Also starts PgBouncer. Runs inside the db, backup and pgbouncer containers.

  alive         exit 0 when PostgreSQL on this node is up
  healthy       exit 0 when it is safe to take one node down
  role          role of this node
  sync-standby  name of the synchronous standby
  backup-loop   take backups while this node is the primary
  backup-check  exit 0 when the last good backup is recent
  archive-failed  called by archive_command with the WAL file and pgBackRest's exit code
  pgbouncer     write the PgBouncer settings and become PgBouncer
"""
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
# pgBackRest: the archive already has this file with a different checksum.
ARCHIVED_DIFFERENTLY = 45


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


def due(info, now):
    """Type of the backup to take now, or None."""
    taken = backups(info)
    full = [b["timestamp"]["stop"] for b in taken if b["type"] == "full"]
    if not full or now - max(full) >= FULL_EVERY:
        return "full"
    if now - max(b["timestamp"]["stop"] for b in taken) >= DAY:
        return "diff"
    return None


def backup_is_fresh(info, now):
    # "error" marks page checksum failures found while copying: not a backup to rely on.
    good = [b["timestamp"]["stop"] for b in backups(info) if not b.get("error")]
    return bool(good) and now - max(good) < MAX_BACKUP_AGE


def timeline_end(segment, history):
    """Where the segment's timeline ended, if that was in or before this segment: its WAL is not in the history."""
    match = re.fullmatch(r"([0-9A-F]{8})([0-9A-F]{8})([0-9A-F]{8})(\.partial)?", segment)
    if not match:
        return None
    timeline, log, number = (int(part, 16) for part in match.groups()[:3])
    for line in history.splitlines():
        ended = re.match(r"(\d+)\t([0-9A-F]+)/([0-9A-F]+)\t", line)
        if ended and int(ended[1]) == timeline:
            position = (int(ended[2], 16) << 32) + int(ended[3], 16)
            return f"{ended[2]}/{ended[3]}" if (log << 32) + number * WAL_SEGMENT + WAL_SEGMENT > position else None
    return None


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


def output(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=60).stdout


def backup_info():
    return json.loads(output("pgbackrest", "--log-level-console=off", "--output=json", "info"))


def is_primary():
    return output("psql", "-U", "postgres", "-Atc", "select pg_is_in_recovery()").strip() == "f"


def backup_loop():
    # Runs on every node; only the primary acts, so a failover needs no reconfiguration.
    while True:
        kind = None
        try:
            kind = due(backup_info(), time.time()) if is_primary() else None
            if kind:
                subprocess.run(["pgbackrest", "stanza-create"], check=True)
                subprocess.run(["pgbackrest", "check"], check=True)
                subprocess.run(["pgbackrest", f"--type={kind}", "backup"], check=True)
        except (subprocess.SubprocessError, ValueError) as error:
            detail = getattr(error, "stderr", None) or ""
            print(f"backup: {error} {detail}".strip(), file=sys.stderr, flush=True)
        # Only a backup is worth a long wait after an error. On a new cluster PostgreSQL is not up yet,
        # and WAL archiving fails until the first turn that finds it creates the stanza.
        time.sleep(600 if kind else 60)


def archive_failed(path, code):
    """Exit code for archive_command. After a failover a replica can keep a stale copy of the segment in which the
    old timeline ended; once it is the primary PostgreSQL archives that copy, and the refusal would block all newer WAL."""
    wal = pathlib.Path(path)
    histories = sorted(wal.parent.glob("*.history"))
    end = timeline_end(wal.name, histories[-1].read_text()) if code == ARCHIVED_DIFFERENTLY and histories else None
    if not end:
        return code
    print(f"archive: skipped {wal.name}, the archive keeps its own copy: this timeline ended at {end}, "
          "and the next one has the WAL up to there", file=sys.stderr, flush=True)
    return 0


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
    elif command == "backup-check":
        if not backup_is_fresh(backup_info(), time.time()):
            sys.exit("no good backup in the last 30 hours")
    elif command == "archive-failed":
        path, code = arguments
        sys.exit(archive_failed(path, int(code)))
    elif command == "pgbouncer":
        run_pgbouncer()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(*sys.argv[1:] or [""])
