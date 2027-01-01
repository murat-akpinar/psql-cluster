#!/usr/bin/env bash
# Runs on the machine that holds the backup repository, as root, from a timer: NOT on a node (docs/decisions/014).
# Takes a read-only Btrfs snapshot of the repository and deletes the oldest ones beyond <keep>. The nodes can empty the
# repository but do not reach the snapshots.
# Calls HEARTBEAT_URL, if set, after a success: the service behind it raises the alarm when the calls stop.
set -euo pipefail
export LC_ALL=C

usage="Usage: $0 <repository, a Btrfs subvolume> <snapshot directory, not exported> [keep, default 240]"
if [ $# -lt 2 ] || [ $# -gt 3 ] || ! [[ ${3-240} =~ ^[1-9][0-9]{0,4}$ ]]; then
  echo "$usage" >&2
  exit 2
fi
repository=$(realpath -e -- "$1")
store=$(realpath -e -- "$2")
keep=${3-240}

fail() { echo "$1. Nothing was changed." >&2; exit 1; }

case "$store/" in "$repository"/*) fail "$store is inside the repository, where the nodes can write" ;; esac
[ "$(stat -c '%u %a' -- "$store")" = "$EUID 700" ] || fail "$store must be closed to others: chown it to root, chmod 700"
# Without this an emptied repository would push out the good snapshots, one by one.
compgen -G "$repository/backup/*/*/backup.manifest" > /dev/null || fail "There is no finished backup in $repository"

name=repo-$(date -u +%Y%m%dT%H%M%SZ)
btrfs subvolume snapshot -r "$repository" "$store/$name"

# --- START FEATURE: snapshot-retention ---
# Irreversible, and the snapshots are the last copy when a node empties the repository.
# By number and not by age: a clock that jumps ahead must not delete them all.
mapfile -t taken < <(find "$store" -mindepth 1 -maxdepth 1 -type d -regextype posix-extended \
  -regex '.*/repo-[0-9]{8}T[0-9]{6}Z' | sort)
# A clock that is behind would make the new one the oldest, and it would be deleted at once.
if [ "${#taken[@]}" = 0 ] || [ "${taken[-1]}" != "$store/$name" ]; then
  echo "$name is not the newest in $store: check the clock. It was taken, and none was deleted." >&2
  exit 1
fi
for ((i = 0; i < ${#taken[@]} - keep; i++)); do
  btrfs subvolume delete "${taken[i]}"
done
# --- END FEATURE: snapshot-retention ---

# On standard input: an argument would show in the process list.
[ -z "${HEARTBEAT_URL:-}" ] || curl -fsS --max-time 10 --retry 3 -o /dev/null --config - <<< "url = \"$HEARTBEAT_URL\""
