#!/usr/bin/env bash
# Rehearses the upgrade PostgreSQL 14 -> 16 -> 18 with pg_upgrade, on data and problems that it plants itself.
#   [ROWS=10000] scripts/update/test-upgrade.sh [target image]
# Everything happens in containers, a volume and an image of its own, and they are gone at the end: docs/OPERASYON.md
# Returns 0 if every step went as it should, 1 at the first one that did not.
set -euo pipefail

# Debian 12 for the server and Debian 13 for the binaries: moving to the target image changes glibc and ICU too.
OLD_SERVER=postgres:14.25-bookworm
BINARIES_14=postgres:14.25-trixie
BINARIES_16=postgres:16.16-trixie
ROWS=${ROWS:-10000}
STEP_SECONDS=${STEP_SECONDS:-1800}
FRESH_START=500

# What is planted and stops the upgrade: database, name in check-upgrade.sh, words of pg_upgrade --check, and the fix.
# In the order in which pg_upgrade --check gets to them, because it stops at the first group.
BLOCKERS=(
  "closed|-|must allow connections|DROP DATABASE closed"
  "shop|left behind|contains prepared transactions|ROLLBACK PREPARED 'left behind'"
  "shop|public.by_function.f|contains one of the reg* data types|DROP TABLE by_function"
  'shop|public.rights.a|contains the "aclitem" data type|DROP TABLE rights'
  "shop|public.nullable.a|inconsistent NOT NULL constraints|ALTER TABLE nullable ALTER a SET NOT NULL"
  "shop|pg_catalog.adminpack|loadable libraries that are missing|DROP EXTENSION adminpack"
)
# pg_upgrade --check does not see these two. The first stops the step to 16, the second the step to 18.
GONE_IN_16="CREATE VIEW public.in_backup AS"
GONE_IN_18="CREATE VIEW public.monitor AS"

die() {
  printf 'FAILED: %s\n' "$1" >&2
  exit 1
}

ok() { printf 'ok  %s\n' "$1"; }

shop_sql() {
  cat << 'SQL'
CREATE EXTENSION pg_trgm;
CREATE EXTENSION hstore;
CREATE TABLE customer (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text UNIQUE, tags hstore);
INSERT INTO customer (name, tags)
SELECT (ARRAY['Çam', 'çam', 'ılık', 'İnce', 'şal', 'co-op', 'coop', 'Zar', 'a b', '☃'])[1 + n % 10] || ' ' || md5(n::text), hstore('n', n::text)
FROM generate_series(1, :rows) n;
CREATE INDEX customer_trigram ON customer USING gin (name gin_trgm_ops);
CREATE INDEX customer_turkish ON customer (name COLLATE "tr-x-icu");
CREATE TABLE sale (id serial, customer bigint REFERENCES customer, amount numeric, day date, PRIMARY KEY (id, day)) PARTITION BY RANGE (day);
CREATE TABLE sale_2025 PARTITION OF sale FOR VALUES FROM ('2025-01-01') TO ('2026-01-01');
CREATE TABLE sale_2026 PARTITION OF sale FOR VALUES FROM ('2026-01-01') TO ('2027-01-01');
INSERT INTO sale (customer, amount, day) SELECT n, n / 7.0, date '2025-01-01' + n % 700 FROM generate_series(1, :rows) n;
CREATE MATERIALIZED VIEW per_day AS SELECT day, sum(amount) FROM sale GROUP BY day;
SELECT lo_from_bytea(0, convert_to(repeat('large object ', 1000), 'UTF8'));
CREATE TABLE lookup (a int);
CREATE FUNCTION looks_up(int) RETURNS int LANGUAGE plpgsql IMMUTABLE AS 'BEGIN RETURN (SELECT $1 + count(*) FROM lookup); END';
CREATE TABLE searching (a int);
INSERT INTO searching VALUES (1);
CREATE INDEX searching_index ON searching (looks_up(a));

CREATE VIEW in_backup AS SELECT pg_is_in_backup();
CREATE VIEW monitor AS SELECT buffers_backend FROM pg_stat_bgwriter;
CREATE TABLE by_function (f regproc);
CREATE TABLE rights (a aclitem);
CREATE TABLE parent (a int NOT NULL);
CREATE TABLE nullable () INHERITS (parent);
ALTER TABLE nullable ALTER a DROP NOT NULL;
CREATE EXTENSION adminpack;
SELECT pg_create_logical_replication_slot('cdc', 'pgoutput');
BEGIN;
CREATE TABLE late (a int);
PREPARE TRANSACTION 'left behind';
SQL
}

stock_sql() {
  cat << 'SQL'
CREATE EXTENSION pgcrypto;
CREATE TABLE item (sku text PRIMARY KEY, digest bytea);
INSERT INTO item SELECT 'sku-' || n, digest('sku-' || n, 'sha256') FROM generate_series(1, :rows / 10) n;
CREATE SEQUENCE fresh START :fresh;
SQL
}

# One line for every table with its row count and a checksum of its content in any order, and one for every sequence.
snapshot_sql() {
  cat << 'SQL'
SET TimeZone = 'UTC';
SELECT format($$SELECT current_database(), %L, count(*), sum(('x' || left(md5(t::text), 16))::bit(64)::bigint::numeric) FROM %s t$$, name, name)
FROM (SELECT format('%I.%I', nspname, relname) AS name FROM pg_class c JOIN pg_namespace n ON n.oid = relnamespace
      WHERE relkind IN ('r', 'm') AND nspname NOT IN ('pg_catalog', 'information_schema')
      UNION ALL SELECT 'pg_catalog.pg_largeobject') tables
ORDER BY name COLLATE "C" \gexec
SELECT format('SELECT current_database(), %L, last_value, is_called FROM %s', name, name)
FROM (SELECT format('%I.%I', nspname, relname) AS name FROM pg_class c JOIN pg_namespace n ON n.oid = relnamespace WHERE relkind = 'S') sequences
ORDER BY name COLLATE "C" \gexec
SQL
}

# Every line must be t. Without sequential scans the first two are answered by the index.
shop_works_sql() {
  cat << 'SQL'
SET enable_seqscan = off;
SELECT count(*) = 1 FROM customer WHERE name LIKE '%' || md5('42') || '%';
SELECT count(*) = 1 FROM customer WHERE name = 'ılık ' || md5('42');
SELECT tags -> 'n' = '42' FROM customer WHERE id = 42;
SELECT similarity('word', 'words') > 0.5;
SQL
}

stock_works_sql() { echo "SELECT bool_and(digest = digest(sku, 'sha256') AND digest = sha256(sku::bytea)) FROM item;"; }

bench() { timeout --foreground "$STEP_SECONDS" docker exec -i "$bench" "$@"; }

# A program of PostgreSQL version $1.
pg() { bench "/usr/lib/postgresql/$1/bin/$2" "${@:3}"; }

sql() { bench psql -XqAt -v ON_ERROR_STOP=1 -d "$1" -f -; }

old_sql() { docker exec -i "$old" psql -XqAt -U postgres -v ON_ERROR_STOP=1 -v rows="$ROWS" -v fresh="$FRESH_START" -d "$1" -f - > /dev/null; }

start_server() {
  pg "$1" pg_ctl -w -D "/work/$1" -l "/work/$1.log" -o "-k /tmp -c listen_addresses=" start < /dev/null > /dev/null ||
    die "PostgreSQL $1 does not start: $(bench tail -n 5 "/work/$1.log" < /dev/null)"
}

stop_server() { pg "$1" pg_ctl -w -D "/work/$1" -m fast stop < /dev/null > /dev/null; }

snapshot() {
  local database
  sql postgres <<< "SELECT datname FROM pg_database WHERE datallowconn ORDER BY datname COLLATE \"C\"" > "$work/databases"
  while IFS= read -r database; do
    snapshot_sql | sql "$database"
  done < "$work/databases" > "$work/$1"
  grep -q '^shop|public.customer|' "$work/$1" || die "The snapshot $1 is not complete."
}

same() { diff "$work/$1" "$work/$2" >&2 || die "$3: rows, content or sequences differ (above)."; }

# Runs pg_upgrade from version $1 to $2, into the data directory $3. More arguments go to pg_upgrade.
upgrade() {
  pg "$2" pg_upgrade -b "/usr/lib/postgresql/$1/bin" -B "/usr/lib/postgresql/$2/bin" -d "/work/$1" -D "/work/$3" -s /tmp -U postgres "${@:4}" \
    < /dev/null > "$work/output" 2>&1
}

new_directory() { pg "$1" initdb -N -A trust -U postgres --data-checksums -D "/work/$2" < /dev/null > /dev/null; }

milliseconds() { printf '%s' "$((${EPOCHREALTIME/./} / 1000))"; }

# Runs a command and prints how long it took.
timed() {
  local label=$1 start
  start=$(milliseconds)
  "${@:2}" || return
  printf 'time  %s: %s ms\n' "$label" "$(($(milliseconds) - start))"
}

wait_for_old() {
  local _
  for _ in $(seq 120); do
    # Over TCP: the server that runs the setup of the image listens only on the socket.
    if docker exec "$old" pg_isready -qh 127.0.0.1; then return; fi
    sleep 0.25
  done
  die "The old server does not start: $(docker logs --tail 5 "$old" 2>&1)"
}

# The binaries come from the official images of the same Debian release, so nothing is installed here.
build_bench() {
  docker build -q -t "$image" --build-arg "TARGET=$target" - > /dev/null << DOCKERFILE || die "Cannot build the image with all three versions."
ARG TARGET
FROM \$TARGET
COPY --from=$BINARIES_14 /usr/lib/postgresql/14 /usr/lib/postgresql/14
COPY --from=$BINARIES_14 /usr/share/postgresql/14 /usr/share/postgresql/14
COPY --from=$BINARIES_16 /usr/lib/postgresql/16 /usr/lib/postgresql/16
COPY --from=$BINARIES_16 /usr/share/postgresql/16 /usr/share/postgresql/16
DOCKERFILE
}

# setsid: a Ctrl-C while docker creates something would leave it behind.
start_containers() {
  setsid -w docker volume create "$volume" > /dev/null
  POSTGRES_PASSWORD=$PGPASSWORD setsid -w docker run -d --name "$old" -p 127.0.0.1::5432 -v "$volume:/work" -e PGDATA=/work/14 -e POSTGRES_PASSWORD \
    --entrypoint bash "$OLD_SERVER" -c 'chown postgres /work && exec docker-entrypoint.sh postgres' > /dev/null
  setsid -w docker run -d --name "$bench" --init --network none --user postgres --cap-drop ALL --security-opt no-new-privileges -v "$volume:/work" -w /work \
    -e PGHOST=/tmp -e PGUSER=postgres -e LC_ALL=C.UTF-8 --entrypoint sleep "$image" infinity > /dev/null
  wait_for_old
}

plant() {
  old_sql postgres <<< "ALTER SYSTEM SET wal_level = logical; ALTER SYSTEM SET max_prepared_transactions = 5;"
  docker restart "$old" > /dev/null
  wait_for_old
  old_sql postgres <<< "SET password_encryption = md5; CREATE ROLE legacy LOGIN PASSWORD 'throwaway';
    CREATE DATABASE shop; CREATE DATABASE stock; CREATE DATABASE closed; ALTER DATABASE closed ALLOW_CONNECTIONS false;"
  shop_sql | old_sql shop
  stock_sql | old_sql stock
}

# Runs check-upgrade.sh against the old server; it must find something that blocks.
report() {
  local code=0 port
  port=$(docker port "$old" 5432/tcp)
  PGHOST=127.0.0.1 PGPORT=${port##*:} PGUSER=postgres "$(dirname "$0")/check-upgrade.sh" "$target" > "$work/report" 2>&1 || code=$?
  [ "$code" = 1 ] || die "check-upgrade.sh returned $code, not 1: $(< "$work/report")"
}

reported() { grep -qF "$(printf '%s\t%s\t%s' "$1" "$2" "$3")" "$work/report" || die "check-upgrade.sh does not report $1 $2 $3: $(< "$work/report")"; }

check_report() {
  local entry database name
  report
  for entry in "${BLOCKERS[@]}"; do
    IFS='|' read -r database name _ <<< "$entry"
    reported BLOCKS "$database" "$name"
  done
  reported BLOCKS shop "$GONE_IN_16"
  reported BLOCKS shop "$GONE_IN_18"
  for name in cdc public.searching_index public.customer_name_key public.customer_turkish; do reported ACTION shop "$name"; done
  reported ACTION stock public.item_pkey
  reported ACTION - legacy
  reported ACTION - "data checksums"
  # Database and index, for the REINDEX later.
  grep -F ': REINDEX after the upgrade' "$work/report" | cut -f 2,3 > "$work/reindex"
  ok "check-upgrade.sh reports everything that was planted"
}

refused() {
  if upgrade 14 18 18-check --check; then die "pg_upgrade --check accepts: $1"; fi
  grep -qF "$1" "$work/output" || die "pg_upgrade --check does not say \"$1\": $(< "$work/output")"
  ok "pg_upgrade --check refuses: $1"
}

# Every problem has to be the reason for a refusal before it is fixed.
fix_blockers() {
  local entry database words fix
  new_directory 18 18-check
  refused "old cluster does not use data checksums but the new one does"
  pg 14 pg_checksums --enable --no-sync -D /work/14 < /dev/null > "$work/output" 2>&1 || die "pg_checksums: $(< "$work/output")"
  for entry in "${BLOCKERS[@]}"; do
    IFS='|' read -r database _ words fix <<< "$entry"
    refused "$words"
    # A database that accepts no connections is changed from another one.
    if [ "$database" = closed ]; then database=postgres; fi
    start_server 14
    sql "$database" <<< "$fix"
    stop_server 14
  done
  upgrade 14 18 18-check --check || die "pg_upgrade --check still refuses: $(< "$work/output")"
  ok "pg_upgrade --check accepts the rest, also the views that will stop it"
}

# The step from $1 to $2 must break at the view $3, and the old version must start again with everything in it.
failed_step() {
  start_server "$1"
  snapshot before
  stop_server "$1"
  new_directory "$2" "$2-failed"
  upgrade "$1" "$2" "$2-failed" --check || die "pg_upgrade --check sees the view $3: $(< "$work/output")"
  if upgrade "$1" "$2" "$2-failed"; then die "The step to $2 passes in spite of the view $3."; fi
  bench grep -rqF "CREATE VIEW \"public\".\"$3\"" "/work/$2-failed/pg_upgrade_output.d" < /dev/null ||
    die "The step to $2 broke somewhere else: $(< "$work/output")"
  start_server "$1"
  snapshot after
  same before after "$1 after a failed step to $2"
  sql shop <<< "DROP VIEW $3"
  stop_server "$1"
  ok "the step to $2 fails at the view $3, and $1 starts again with the same content"
}

reindex() {
  local database index
  while IFS=$'\t' read -r database index; do sql "$database" <<< "REINDEX INDEX $index" || return; done < "$work/reindex"
}

# The sequences of step number $1 give the value after the last one, also the one that was never used.
check_sequences() {
  local id fresh
  id=$(sql shop <<< "INSERT INTO customer (name) VALUES ('step $1') RETURNING id")
  fresh=$(sql stock <<< "SELECT nextval('fresh')")
  [ "$id $fresh" = "$((ROWS + $1)) $((FRESH_START + $1 - 1))" ] || die "Sequences go on with $id and $fresh."
}

check_extensions() {
  local results
  results=$(shop_works_sql | sql shop && stock_works_sql | sql stock)
  [ "$results" = $'t\nt\nt\nt\nt' ] || die "Extensions or indexes give wrong answers: $results"
}

# Step number $1, from version $2 to $3.
step() {
  local from=$2 to=$3
  start_server "$from"
  snapshot before
  stop_server "$from"
  new_directory "$to" "$to"
  timed "pg_upgrade $from -> $to" upgrade "$from" "$to" "$to" || die "pg_upgrade $from -> $to: $(tail -n 20 "$work/output")"
  start_server "$to"
  snapshot after
  same before after "$from -> $to"
  if bench test -e /work/update_extensions.sql < /dev/null; then bench psql -Xq -v ON_ERROR_STOP=1 -d postgres -f /work/update_extensions.sql < /dev/null; fi
  # glibc and ICU changed with the first step; the second one stays on the same image.
  if [ "$1" = 1 ]; then timed REINDEX reindex; fi
  timed "vacuumdb --analyze" pg "$to" vacuumdb --all --analyze --quiet < /dev/null
  pg "$to" pg_amcheck --all --install-missing --heapallindexed --parent-check --rootdescend < /dev/null > "$work/output" 2>&1 ||
    die "pg_amcheck finds damage in $to: $(tail -n 20 "$work/output")"
  check_sequences "$1"
  check_extensions
  stop_server "$to"
  ok "$from -> $to: $(grep -c . "$work/after") tables and sequences are equal, pg_amcheck is clean, sequences and extensions work"
}

# --- START FEATURE: rehearsal-clean-up ---
# Deletes containers, a volume and an image. Their names carry the random id of this run, so nothing else can match.
cleanup() {
  # A second Ctrl-C must not stop this halfway; setsid keeps it away from docker too.
  trap '' INT TERM HUP
  rm -rf "$work"
  setsid docker rm -fv "$old" "$bench" > /dev/null 2>&1 || true
  setsid docker volume rm -f "$volume" > /dev/null 2>&1 || true
  setsid docker rmi -f "$image" > /dev/null 2>&1 || true
  if [ -n "$(docker ps -aq --filter "name=^($old|$bench)\$"; docker volume ls -q --filter "name=^$volume\$"; docker images -q "$image")" ]; then
    echo "Could not remove everything: docker rm -fv $old $bench; docker volume rm $volume; docker rmi $image" >&2
  fi
}
# --- END FEATURE: rehearsal-clean-up ---

main() {
  # A PGSERVICE or PGHOSTADDR in this shell would lead check-upgrade.sh to a real server.
  unset "${!PG@}"
  export LC_ALL=C.UTF-8 PGPASSWORD
  if ! [[ $ROWS =~ ^[1-9][0-9]{2,8}$ ]]; then die "ROWS must be a number from 100 to 999999999."; fi
  docker image inspect "$target" > /dev/null 2>&1 || die "The target image $target is not on this machine: docker compose build"
  PGPASSWORD=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
  work=$(mktemp -d)
  local id=${work##*/}
  image=test-upgrade:$id old=test-upgrade-$id-old bench=test-upgrade-$id-bench volume=test-upgrade-$id
  trap cleanup EXIT
  trap 'exit 130' INT TERM HUP
  build_bench
  start_containers
  plant
  check_report
  old_sql shop <<< "SELECT pg_drop_replication_slot('cdc'); ALTER FUNCTION looks_up SET search_path = public;"
  docker stop -t 60 "$old" > /dev/null
  fix_blockers
  failed_step 14 16 in_backup
  docker start "$old" > /dev/null
  wait_for_old
  report
  reported BLOCKS shop "$GONE_IN_18"
  grep -q '^1 BLOCKS, ' "$work/report" || die "More than one view is left to fix: $(< "$work/report")"
  docker stop -t 60 "$old" > /dev/null
  ok "check-upgrade.sh reports only the view that stops the step to 18"
  echo "size  $(bench du -sh /work/14 < /dev/null | cut -f 1)"
  step 1 14 16
  failed_step 16 18 monitor
  step 2 16 18
  echo "The rehearsal passed."
}

target=${1:-$(sed -n 's/^ *image: \(psql-cluster:.*\)/\1/p' "$(dirname "$0")/../../compose.yaml")}
main
