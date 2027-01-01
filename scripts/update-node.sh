#!/usr/bin/env bash
# Applies the current Dockerfile and compose.yaml to THIS node. Run it on one node at a time, the primary last.
# Stops before touching anything unless the cluster can lose this node without losing data.
# Asks first; --yes skips the question. --no-build takes the images that are on this machine: the way back to an
# old tag, which may not build any more once PGDG has dropped its package versions.
# --recreate replaces every container although nothing changed for Compose: etcd, Patroni and HAProxy read ca.crt only
# when they start.
# --handover-only hands the primary over to the synchronous standby and updates nothing. It does not ask for a fresh
# backup: a handover is also a step of the cure for a damaged page, which keeps backups from being fresh.
# Not for a PostgreSQL major version (docs/OPERASYON.md).
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/drop-typed.sh
. scripts/drop-typed.sh
# shellcheck source=scripts/cleaned.sh
. scripts/cleaned.sh
# "docker compose exec -T" reads its input to the end: the answer to the question, or the caller's list of nodes.
exec 3<&0 < /dev/null

in_db() { docker compose exec -T db "$@"; }
# "endpoint health --cluster" asks only the members on the list, so a removed one is not missed there.
etcd_ready() {
  local members voting
  members=$(docker compose exec -T etcd etcdctl member list) || return 1
  voting=$(grep -cE '^[0-9a-f]+, started, .*, false$' <<< "$members" || true)
  if [ "$voting" != 3 ] || [ "$(wc -l <<< "$members")" != 3 ]; then
    printf 'etcd does not have exactly three started, voting members (docs/OPERASYON.md):\n%s\n' "$members" >&2
    return 1
  fi
  docker compose exec -T etcd etcdctl endpoint health --cluster
}
# && and not two lines: set -e is off inside a function that is called from "if".
ready() { in_db cluster.py healthy && etcd_ready; }
wait_ready() {
  for _ in $(seq 60); do
    if ready > /dev/null 2>&1; then return; fi
    sleep 10
  done
  echo "Cluster is still not healthy after 10 minutes. Do NOT update another node. The way back: docs/OPERASYON.md" >&2
  cleaned ready >&2 || true
  exit 1
}
stop_here() {
  echo "The database is fine, but $1 $2 after a minute. Do NOT update another node. See: docker compose logs $1" >&2
  exit 1
}
# Without this a service that does not start would go down on one node after the other.
wait_service() {
  local container
  container=$(docker compose ps -aq "$1")
  for _ in $(seq 30); do
    if [ "$(docker inspect -f '{{.State.Health.Status}}' "$container")" = healthy ]; then return; fi
    sleep 2
  done
  stop_here "$1" "is not healthy"
}
# Not its health: that is bad too while an ntfy server cannot be reached, and an update must not wait for that.
wait_monitor() {
  local container before after
  container=$(docker compose ps -aq monitor)
  for _ in $(seq 6); do
    before=$(docker inspect -f '{{.State.Status}} {{.State.StartedAt}}' "$container" || true)
    sleep 10
    after=$(docker inspect -f '{{.State.Status}} {{.State.StartedAt}}' "$container" || true)
    if [[ "$after" = "running "* && "$after" = "$before" ]]; then return; fi
  done
  stop_here monitor "does not keep running"
}

confirm() {
  local answer="" prompt=""
  [ "$assume_yes" = no ] || return 0
  drop_typed 3
  # The menu reads line by line from a pipe and would hold back a prompt without a line end.
  if [ -t 2 ]; then prompt="$1 [y/N] "; else echo "$1 [y/N]" >&2; fi
  read -r -u 3 -p "$prompt" answer || true
  [ "$answer" = y ]
}

look() {
  # Assigned first: a failing command inside [ "$(...)" ] would not stop the script.
  role=$(in_db cluster.py role)
  node=$(in_db printenv NODE_NAME)
  candidate=""
  if [ "$role" = leader ]; then candidate=$(in_db cluster.py sync-standby); fi
}
ask_first() {
  local now
  # Printed as well: read shows its prompt only on a terminal.
  cleaned echo "$1"
  confirm "Continue?" || { echo "Nothing was changed on the running node."; exit 1; }
  # The question may have waited for long: what was checked and shown must still hold.
  cleaned ready >&2
  now=$(in_db cluster.py role)
  [ "$now" = "$role" ] || { cleaned echo "$node changed from $role to $now meanwhile. Nothing was changed; run this again." >&2; exit 1; }
}
hand_over() {
  cleaned in_db patronictl switchover main --leader "$node" --candidate "$candidate" --force
  # patronictl ends with 0 when it was refused, and after 20 seconds when a long checkpoint holds the switchover back.
  for _ in $(seq 30); do
    role=$(in_db cluster.py role) || role=leader
    [ "$role" = leader ] || break
    sleep 2
  done
  if [ "$role" = leader ]; then
    cleaned echo "$node is still the primary after a minute. The switchover was refused, or a long checkpoint holds it back and it still comes: docker compose exec db patronictl list main" >&2
    exit 1
  fi
  wait_ready
  # A candidate that cannot take over gives the lock back to this node.
  role=$(in_db cluster.py role) || { cleaned echo "The switchover ran, but the role of $node cannot be read. Nothing else was changed. See: docker compose exec db patronictl list main" >&2; exit 1; }
  [ "$role" != leader ] || { cleaned echo "$node is the primary again: the other node could not take over. Nothing else was changed. See: docker compose logs db, on $candidate" >&2; exit 1; }
}

usage() {
  echo "Usage: $0 [--yes] [--no-build] [--recreate] | --handover-only [--yes]" >&2
  exit 2
}

assume_yes=no
build=yes
handover_only=no
recreate=()
for argument in "$@"; do
  case "$argument" in
    --yes) assume_yes=yes ;;
    --no-build) build=no ;;
    --recreate) recreate=(--force-recreate) ;;
    --handover-only) handover_only=yes ;;
    *) usage ;;
  esac
done

if [ "$handover_only" = yes ]; then
  if [ "$build" = no ] || [ "${#recreate[@]}" != 0 ]; then usage; fi
  echo "1/2 checks: cluster, etcd"
  cleaned ready >&2
  look
  [ "$role" = leader ] || { cleaned echo "$node is not the primary ($role). Run this on the primary's node. Nothing was changed." >&2; exit 1; }
  ask_first "$node is the PRIMARY. Hand over to $candidate? All connections to the primary are cut, and a backup that runs on it fails."
  echo "2/2 hand over, then wait for the cluster"
  hand_over
  cleaned echo "Done. $node is not the primary any more."
  exit 0
fi

services=$(docker compose config --services)
for service in haproxy pgbouncer; do
  running=$(docker compose ps -q "$service")
  if [ -n "$running" ] && ! grep -qx "$service" <<< "$services"; then
    echo "$service is running but not in COMPOSE_PROFILES, so it would not be updated. Add it in .env, or remove the container: docker compose rm -sf $service" >&2
    exit 1
  fi
done

# Before the build: it would replace an image of the same tag.
echo "1/5 checks: cluster, etcd, backup"
cleaned ready >&2
docker compose exec -T backup cluster.py backup-check

if [ "$build" = yes ]; then
  echo "2/5 build"
  docker compose build --pull
  docker compose pull --ignore-buildable
else
  echo "2/5 no build, the images on this machine:"
  images=$(docker compose config --images | sort -u)
  while read -r image; do
    echo "  $image"
    docker image inspect "$image" > /dev/null || { echo "$image is not on this machine. Nothing was changed." >&2; exit 1; }
  done <<< "$images"
fi

echo "3/5 role"
look
if [ "$role" = leader ]; then
  ask_first "$node is the PRIMARY. Hand over to $candidate, then restart $node? All connections to the primary are cut, and a backup that runs on it fails."
  hand_over
else
  ask_first "Restart $node ($role)? Its client connections are cut."
fi

echo "4/5 restart this node"
# haproxy.cfg is a mounted file: Compose does not see that its content changed.
if grep -qx haproxy <<< "$services"; then docker compose up -d --force-recreate --no-deps haproxy; fi
docker compose up -d --no-build "${recreate[@]}"

echo "5/5 wait for the cluster"
wait_ready
for service in haproxy pgbouncer; do
  if grep -qx "$service" <<< "$services"; then wait_service "$service"; fi
done
wait_monitor
echo "Done. Next node."
