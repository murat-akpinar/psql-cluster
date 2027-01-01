#!/usr/bin/env bash
# Proves on the lab that a failover loses no acknowledged row. It kills the primary and stops the replicas,
# so it only ever talks to the three lab projects, pg1 to pg3. Asks first; --yes skips the question.
# Creates the role and database "failover_check" and drops them at the end.
set -euo pipefail
# A core dump would hold the passwords.
ulimit -c 0
cd "$(dirname "$0")/.."
# shellcheck source=scripts/drop-typed.sh
. scripts/drop-typed.sh

NAME=failover_check
STOP=/tmp/$NAME.stop
# For the statement that carries a password: no log setting of the cluster may write it to the log.
NO_STATEMENT_LOG='-c log_statement=none -c log_min_duration_statement=-1 -c log_min_duration_sample=-1 -c log_transaction_sample_rate=0 -c log_min_error_statement=panic'
role_created=""
database_created=""
writer=""
replicas_stopping=""

# -p: an exported COMPOSE_PROJECT_NAME would win over the lab files and point at another cluster.
node() {
  local n=$1
  shift
  COMPOSE_ENV_FILES=".env,lab/common.env,lab/node$n.env" docker compose -p "pg$n" "$@"
}
in_db() {
  local n=$1
  shift
  node "$n" exec -T db "$@"
}
# statement_timeout does not cover the wait for a synchronous standby at commit.
sql() { in_db "$1" timeout 60 psql -U postgres -X -v ON_ERROR_STOP=1 -Atq -d "$2" -c "$3" < /dev/null; }

fail() {
  echo "FAIL  $*" >&2
  exit 1
}
ok() { echo "ok    $*"; }

confirm() {
  local answer=""
  [ "$assume_yes" = no ] || return 0
  drop_typed
  read -r -p "$1 [y/N] " answer || true
  [ "$answer" = y ]
}

wait_for() {
  local seconds=$1 what=$2 end
  shift 2
  end=$((SECONDS + seconds))
  until "$@" > /dev/null 2>&1; do
    [ "$SECONDS" -lt "$end" ] || fail "$what: not within $seconds seconds"
    sleep 1
  done
}

is_leader() { [ "$(in_db "$1" cluster.py role < /dev/null)" = leader ]; }
healthy() { in_db "$1" cluster.py healthy < /dev/null; }
count() { wc -l < "$acked"; }
more_than() { [ "$(count)" -gt "$1" ]; }
waits_for_standby() {
  [ "$(sql "$1" postgres "SELECT count(*) > 0 FROM pg_stat_activity WHERE datname = '$NAME' AND wait_event = 'SyncRep'")" = t ]
}

# Sets leader and others (the two remaining nodes); returns 1 when there is no leader.
find_leader() {
  local n
  leader=""
  others=()
  for n in 1 2 3; do
    if is_leader "$n"; then leader=$n; else others+=("$n"); fi
  done
  [ -n "$leader" ]
}

# Writes through HAProxy like an application, one commit per row; a printed id is an acknowledged row.
# The time limit is longer than any wait below; without it a standby that never returns would hang this script.
# The password goes in on standard input: an argument would show in the process list.
start_writer() {
  # shellcheck disable=SC2016
  in_db "$1" env NAME="$NAME" STOP="$STOP" bash -c '
    read -r PGPASSWORD
    export PGPASSWORD
    rm -f "$STOP"
    while [ ! -e "$STOP" ] && [ "$SECONDS" -lt 900 ]; do
      yes "INSERT INTO written DEFAULT VALUES RETURNING id;" | head -n 200 |
        timeout 180 psql -XAtq "host=$NODE1_IP,$NODE2_IP,$NODE3_IP port=5000 dbname=$NAME user=$NAME connect_timeout=5 sslmode=verify-full sslrootcert=/certs/ca.crt" || sleep 0.2
    done' <<< "$password" >> "$acked" 2>> "$work/errors" &
  writer=$!
  writer_node=$1
}
stop_writer() {
  in_db "$writer_node" touch "$STOP" < /dev/null
  wait "$writer" || true
  writer=""
}

nothing_lost() {
  local missing
  sql "$1" "$NAME" "TRUNCATE acked"
  in_db "$1" timeout 60 psql -U postgres -X -v ON_ERROR_STOP=1 -q -d "$NAME" -c 'COPY acked FROM STDIN' < "$acked"
  missing=$(sql "$1" "$NAME" "SELECT count(*) FROM acked LEFT JOIN written USING (id) WHERE written.id IS NULL")
  [ "$missing" = 0 ] || fail "$2: $missing of $(count) acknowledged rows are missing"
  ok "$2: all $(count) acknowledged rows are there"
}

# --- START FEATURE: drop-failover-check ---
# Irreversible, on a running cluster: drops only what this run created itself.
drop_created() {
  wait_for 180 "cleanup: a healthy cluster" healthy 1
  find_leader || fail "cleanup: no leader"
  if [ -n "$database_created" ]; then sql "$leader" postgres "DROP DATABASE $NAME WITH (FORCE)"; fi
  if [ -n "$role_created" ]; then sql "$leader" postgres "DROP ROLE $NAME"; fi
}
# --- END FEATURE: drop-failover-check ---

start_all() {
  local n
  # A stop that was interrupted may still be under way and would undo the start: let it finish first.
  if [ -n "$replicas_stopping" ]; then
    for n in "${others[@]}"; do node "$n" stop db > /dev/null 2>&1; done
  fi
  for n in 1 2 3; do
    node "$n" start db > /dev/null 2>&1 || echo "node$n did not start. By hand: docker start pg$n-db-1" >&2
  done
}

cleanup() {
  local status=$? dropped
  trap - EXIT
  trap '' INT TERM HUP
  # A signal caught inside wait_for arrives here with its output still sent to /dev/null.
  exec 2>&3
  set +e
  start_all
  [ -z "$writer" ] || stop_writer
  # In a subshell with its own set -e, which "if ! (...)" would switch off.
  (set -e; drop_created)
  dropped=$?
  if [ "$dropped" -ne 0 ]; then
    echo "The role and database $NAME may still be there." >&2
    status=1
  fi
  if [ "$status" -eq 0 ]; then
    rm -f "$acked" "$work/errors" "$work/log"
    rmdir "$work"
  else
    echo "Acknowledged ids, client errors and the old primary's log: $work" >&2
  fi
  exit "$status"
}

assume_yes=no
case "${1:-}" in
  "") ;;
  --yes) assume_yes=yes ;;
  *) echo "Usage: $0 [--yes]" >&2; exit 2 ;;
esac
services=$(node 1 config --services)
grep -qx haproxy <<< "$services" || fail "this check writes through HAProxy: add haproxy to COMPOSE_PROFILES"
for n in 1 2 3; do healthy "$n"; done
find_leader || fail "no leader"
confirm "Kill the primary (pg$leader) and stop both replicas of the lab cluster pg1, pg2, pg3? Writes stop meanwhile." ||
  { echo "Nothing was changed."; exit 1; }

work=$(mktemp -d)
acked=$work/acked
: > "$acked"
password=$(openssl rand -hex 32)
exec 3>&2
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
# One at a time, each noted once it exists: something of this name that somebody else created must survive.
in_db "$leader" env PGOPTIONS="$NO_STATEMENT_LOG" timeout 60 psql -U postgres -X -q -v ON_ERROR_STOP=1 <<< "CREATE ROLE $NAME LOGIN PASSWORD '$password'" ||
  fail "CREATE ROLE $NAME: if it exists now, look at it before dropping it"
role_created=yes
sql "$leader" postgres "CREATE DATABASE $NAME" ||
  fail "CREATE DATABASE $NAME: if it exists now, look at it before dropping it"
database_created=yes
sql "$leader" "$NAME" "CREATE TABLE written (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY);
  ALTER TABLE written OWNER TO $NAME;
  CREATE TABLE acked (id bigint)"

echo "1/3 kill the primary (node$leader) while writing"
old=$leader
start_writer "${others[0]}"
wait_for 30 "first writes" more_than 1000
node "$old" kill db > /dev/null 2>&1
killed=$SECONDS
sleep 2
before=$(count)
promoted() { is_leader "${others[0]}" || is_leader "${others[1]}"; }
wait_for 120 "a replica is promoted" promoted
wait_for 60 "writes continue on the new primary" more_than "$before"
ok "writes continue $((SECONDS - killed)) seconds after the kill"
if is_leader "${others[0]}"; then leader=${others[0]}; else leader=${others[1]}; fi
stop_writer
nothing_lost "$leader" "after the failover"

echo "2/3 bring the old primary back"
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
node "$old" start db > /dev/null 2>&1
wait_for 180 "the old primary returns as a replica" healthy "$old"
node "$old" logs --since "$since" --no-log-prefix db > "$work/log" 2>&1
# Patroni's crash recovery always moves a killed primary past the point where the new timeline began.
grep -q 'pg_rewind exit code=0' "$work/log" || fail "node$old came back without pg_rewind"
ok "node$old is a replica again, by pg_rewind"

echo "3/3 stop both replicas while writing"
find_leader || fail "no leader"
start_writer "$leader"
wait_for 30 "writes before the stop" more_than "$(count)"
replicas_stopping=yes
node "${others[0]}" stop db > /dev/null 2>&1 &
first=$!
node "${others[1]}" stop db > /dev/null 2>&1
wait "$first"
replicas_stopping=""
wait_for 30 "the write waits for a standby" waits_for_standby "$leader"
before=$(count)
sleep 5
[ "$(count)" = "$before" ] || fail "rows were acknowledged with no replica"
ok "no row is acknowledged without a replica"
node "${others[0]}" start db > /dev/null 2>&1
wait_for 90 "writes continue with one replica" more_than "$before"
ok "writes continue when one replica is back"
stop_writer
node "${others[1]}" start db > /dev/null 2>&1
wait_for 90 "the cluster is healthy again" healthy "$leader"
nothing_lost "$leader" "at the end"
echo "No acknowledged row was lost."
