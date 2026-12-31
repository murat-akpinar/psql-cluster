#!/usr/bin/env bash
# Applies the current Dockerfile and compose.yaml to THIS node. Run it on one node at a time, the primary last.
# Stops before touching anything unless the cluster can lose this node without losing data.
# Not for a PostgreSQL major version (docs/OPERASYON.md).
set -euo pipefail
cd "$(dirname "$0")/.."

in_db() { docker compose exec -T db "$@"; }
wait_healthy() {
  for _ in $(seq 60); do
    if in_db cluster.py healthy 2>/dev/null; then return; fi
    sleep 10
  done
  echo "Cluster is still not healthy after 10 minutes. Do NOT update another node." >&2
  in_db cluster.py healthy
  exit 1
}

services=$(docker compose config --services)
running=$(docker compose ps -q haproxy)
if [ -n "$running" ] && ! grep -qx haproxy <<< "$services"; then
  echo "HAProxy is running but haproxy is not in COMPOSE_PROFILES, so it would not be updated. Add it in .env, or remove the container: docker compose rm -sf haproxy" >&2
  exit 1
fi

echo "1/5 build"
docker compose build --pull
docker compose pull --ignore-buildable

echo "2/5 checks: cluster, etcd, backup"
in_db cluster.py healthy
docker compose exec -T etcd etcdctl endpoint health --cluster
docker compose exec -T backup cluster.py backup-check

echo "3/5 role"
# Assigned first: a failing command inside [ "$(...)" ] would not stop the script.
role=$(in_db cluster.py role)
if [ "$role" = leader ]; then
  leader=$(in_db printenv NODE_NAME)
  candidate=$(in_db cluster.py sync-standby)
  in_db patronictl switchover main --leader "$leader" --candidate "$candidate" --force
  wait_healthy
  role=$(in_db cluster.py role)
  [ "$role" != leader ] || { echo "Switchover did not happen." >&2; exit 1; }
fi

echo "4/5 restart this node"
docker compose up -d

echo "5/5 wait for the cluster"
wait_healthy
docker compose exec -T etcd etcdctl endpoint health --cluster
echo "Done. Next node."
