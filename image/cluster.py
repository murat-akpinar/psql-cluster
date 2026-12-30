#!/usr/bin/env python3
"""Cluster checks and the backup scheduler. Runs inside the db and backup containers.

  alive         exit 0 when PostgreSQL on this node is up
  healthy       exit 0 when it is safe to take one node down
  role          role of this node
  sync-standby  name of the synchronous standby
  backup-loop   take backups while this node is the primary
  backup-check  exit 0 when the last good backup is recent
"""
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.request

DAY = 86400
FULL_EVERY = 7 * DAY
MAX_BACKUP_AGE = DAY + 6 * 3600
MAX_LAG = 16 * 1024 * 1024
NODES = 3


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
        pause = 60
        try:
            kind = due(backup_info(), time.time()) if is_primary() else None
            if kind:
                subprocess.run(["pgbackrest", "stanza-create"], check=True)
                subprocess.run(["pgbackrest", "check"], check=True)
                subprocess.run(["pgbackrest", f"--type={kind}", "backup"], check=True)
        except (subprocess.SubprocessError, ValueError) as error:
            detail = getattr(error, "stderr", None) or ""
            print(f"backup: {error} {detail}".strip(), file=sys.stderr, flush=True)
            pause = 600
        time.sleep(pause)


def main(command):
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
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
