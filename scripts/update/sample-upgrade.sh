#!/usr/bin/env bash
# Upgrades five filled sample databases from PostgreSQL 14 over 16 to 18 and leaves the server running, to look at.
#   scripts/update/sample-upgrade.sh [target image]
#   scripts/update/sample-upgrade.sh --remove [--yes]
# Everything is in one container without a network and an image of its own. Sources and licences: docs/OPERASYON.md
# Returns 0 if every database is the same in 18 as in 14. After a blocker or a difference it stops there and returns 1;
# the server of that version keeps running. Any other failure removes everything.
set -euo pipefail
# shellcheck source=scripts/update/steps.sh
. "$(dirname "$0")/steps.sh"
# shellcheck source=scripts/drop-typed.sh
. "$(dirname "$0")/../drop-typed.sh"

LABEL=psql-cluster.sample-upgrade
bench="sample-upgrade"
BUILD_SECONDS=1800
DATABASES=(pagila chinook northwind search ledger)
VECTOR_14=0.8.7-2.pgdg13+1
VECTOR_16=1.0.0-1.pgdg13+1
# Name in the image, SHA-256, address. A dump runs as superuser of the server, so only these exact files are loaded.
SAMPLES=(
  "pagila-1.sql 8ce358e4c8014087b85296694a0893887bd7a4190e3ce407f2721b86b98e5707 https://raw.githubusercontent.com/devrimgunduz/pagila/fef9675714cfba1756df4719b5e36075a7ddf90e/pagila-schema.sql"
  "pagila-2.sql fb81bec377687c83e11d2a24916ae28656d85550bf0ada798305bf7e2af9823b https://raw.githubusercontent.com/devrimgunduz/pagila/fef9675714cfba1756df4719b5e36075a7ddf90e/pagila-data.sql"
  "chinook.sql 4362ba0c8a8c7851f58508f2880c869e02269237e486357c73acf6365ff0a855 https://github.com/lerocha/chinook-database/releases/download/v1.4.5/Chinook_PostgreSql_AutoIncrementPKs.sql"
  "northwind.sql 0ee30c01ba282f7194f38bf7f99cd6be0470b7ee5f67d0f7ca41fb058d735e0c https://raw.githubusercontent.com/pthom/northwind_psql/cd0ef28d66369fbe177778e604e4be0f153c9e5c/northwind.sql"
)

# No random(): every run makes the same rows.
search_sql() {
  cat << 'SQL'
CREATE EXTENSION pg_trgm;
CREATE EXTENSION vector;
CREATE TABLE product (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text NOT NULL);
INSERT INTO product (name)
SELECT concat_ws(' ', (ARRAY['red', 'green', 'blue', 'small', 'large'])[1 + n % 5], (ARRAY['chair', 'table', 'lamp', 'shelf', 'çanta', 'şemsiye', 'saat'])[1 + n % 7], left(md5(n::text), 8))
FROM generate_series(1, 20000) n;
CREATE INDEX product_name_trigram ON product USING gin (name gin_trgm_ops);
CREATE TABLE document (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, title text NOT NULL, embedding vector(32) NOT NULL);
INSERT INTO document (title, embedding)
SELECT 'Document ' || n, (SELECT array_agg(sin(n * k)::real ORDER BY k) FROM generate_series(1, 32) k)::vector FROM generate_series(1, 5000) n;
CREATE INDEX document_embedding ON document USING hnsw (embedding vector_l2_ops);
CREATE VIEW products_per_kind AS SELECT split_part(name, ' ', 2) AS kind, count(*) FROM product GROUP BY 1;
SQL
}

ledger_sql() {
  cat << 'SQL'
CREATE TYPE direction AS ENUM ('in', 'out');
CREATE TABLE account (id serial PRIMARY KEY, name text NOT NULL UNIQUE, settings jsonb NOT NULL);
INSERT INTO account (name, settings) SELECT 'Account ' || n, jsonb_build_object('limit', n * 10, 'tags', ARRAY['a' || n % 3]) FROM generate_series(1, 500) n;
CREATE TABLE entry (id bigserial, account int NOT NULL REFERENCES account, way direction NOT NULL, amount numeric(12, 2) NOT NULL CHECK (amount > 0),
  signed numeric(12, 2) GENERATED ALWAYS AS (CASE way WHEN 'in' THEN amount ELSE -amount END) STORED, day date NOT NULL, PRIMARY KEY (id, day)) PARTITION BY RANGE (day);
CREATE TABLE entry_2025 PARTITION OF entry FOR VALUES FROM ('2025-01-01') TO ('2026-01-01');
CREATE TABLE entry_2026 PARTITION OF entry FOR VALUES FROM ('2026-01-01') TO ('2027-01-01');
INSERT INTO entry (account, way, amount, day)
SELECT 1 + n % 500, CASE WHEN n % 3 = 0 THEN 'out' ELSE 'in' END::direction, 1 + n % 997 / 7.0, date '2025-01-01' + n % 730 FROM generate_series(1, 40000) n;
CREATE INDEX entry_account ON entry (account, day);
CREATE INDEX account_settings ON account USING gin (settings);
CREATE FUNCTION balance(account int, until date) RETURNS numeric LANGUAGE sql STABLE SET search_path = public AS
  'SELECT coalesce(sum(signed), 0) FROM entry WHERE entry.account = $1 AND day <= $2';
CREATE VIEW account_balance AS SELECT id, name, balance(id, '2026-12-31') FROM account;
CREATE MATERIALIZED VIEW entries_per_month AS SELECT date_trunc('month', day)::date AS month, count(*), sum(signed) FROM entry GROUP BY 1;
SELECT lo_from_bytea(0, convert_to(repeat('receipt ', 1000), 'UTF8'));
SQL
}

# One line for every view. The text of each row is made, so each column is computed; its order within an aggregate is
# not fixed, so only the number of rows is compared.
views_sql() {
  cat << 'SQL'
SELECT format('SELECT %L, count(md5(v::text)) FROM %s v', label, name)
FROM (SELECT format('view %I.%I', nspname, relname) AS label, format('%I.%I', nspname, relname) AS name FROM pg_class c JOIN pg_namespace n ON n.oid = relnamespace
      WHERE relkind = 'v' AND nspname NOT IN ('pg_catalog', 'information_schema')) views
ORDER BY name COLLATE "C" \gexec
SQL
}

# Functions, joins and searches whose answers must stay as they are in 14.
answers_sql() {
  case "$1" in
    pagila) cat << 'SQL' ;;
SELECT 'film_in_stock', * FROM film_in_stock(1, 1);
SELECT 'inventory_in_stock', count(*) FILTER (WHERE inventory_in_stock(inventory_id)) FROM inventory;
SELECT 'film_not_in_stock', * FROM film_not_in_stock(2, 2);
SELECT 'last_day', last_day(rental_date), count(*) FROM rental GROUP BY 2 ORDER BY 2;
SELECT 'full text', count(*) FROM film WHERE fulltext @@ to_tsquery('english', 'astronaut & !dog');
SQL
    chinook) cat << 'SQL' ;;
SELECT 'sold', artist.name, sum(l.quantity * l.unit_price) FROM artist JOIN album USING (artist_id) JOIN track USING (album_id) JOIN invoice_line l USING (track_id)
GROUP BY artist.name ORDER BY 3 DESC, artist.name COLLATE "C" LIMIT 10;
SQL
    northwind) cat << 'SQL' ;;
SELECT 'ordered', category_name, count(*), sum(quantity) FROM categories JOIN products USING (category_id) JOIN order_details USING (product_id)
GROUP BY category_name ORDER BY category_name COLLATE "C";
SQL
    # An error if the plan does not have the index: the search must go through it.
    search) cat << 'SQL' ;;
SET enable_seqscan = off;
CREATE FUNCTION pg_temp.through(index text, query text) RETURNS SETOF text LANGUAGE plpgsql AS $$
DECLARE line text; found bool := false;
BEGIN
  FOR line IN EXECUTE 'EXPLAIN (COSTS OFF) ' || query LOOP found := found OR strpos(line, index) > 0; END LOOP;
  IF NOT found THEN RAISE 'the index % is not used', index; END IF;
  RETURN QUERY EXECUTE query;
END $$;
SELECT 'trigram', * FROM pg_temp.through('product_name_trigram', $$SELECT name FROM product WHERE name LIKE '%a1b%' ORDER BY id$$);
SELECT 'vector', * FROM pg_temp.through('document_embedding', $$SELECT title FROM document ORDER BY embedding <-> (SELECT embedding FROM document WHERE id = 42) LIMIT 10$$);
SQL
    ledger) cat << 'SQL' ;;
SELECT 'balance', sum(balance(id, '2026-06-30')) FROM account;
SELECT 'jsonb', count(*) FROM account WHERE settings @> '{"tags": ["a1"]}';
SQL
  esac
}

# One line for everything that is wrong, none if all is well. Each sequence is set back after it was asked for a value.
problems_sql() {
  cat << 'SQL'
SELECT 'invalid index ' || indexrelid::regclass FROM pg_index WHERE NOT (indisvalid AND indisready AND indislive);
SELECT format('extension %s is %s, the server has %s', extname, extversion, coalesce(default_version, 'none'))
FROM pg_extension LEFT JOIN pg_available_extensions ON name = extname WHERE default_version IS DISTINCT FROM extversion;
CREATE FUNCTION pg_temp.goes_on(sequence regclass) RETURNS bool LANGUAGE plpgsql AS $$
DECLARE last bigint; used bool; step bigint; got bigint;
BEGIN
  EXECUTE format('SELECT last_value, is_called FROM %s', sequence) INTO last, used;
  SELECT CASE WHEN used THEN seqincrement ELSE 0 END INTO step FROM pg_sequence WHERE seqrelid = sequence;
  got := nextval(sequence);
  PERFORM setval(sequence, last, used);
  RETURN got = last + step;
END $$;
SELECT 'sequence ' || seqrelid::regclass || ' does not go on' FROM pg_sequence WHERE NOT pg_temp.goes_on(seqrelid);
CREATE TABLE public.written_by_the_check (a int PRIMARY KEY, b text);
INSERT INTO public.written_by_the_check SELECT n, 'row ' || n FROM generate_series(1, 100) n;
SELECT 'written rows are missing' FROM public.written_by_the_check HAVING count(*) <> 100;
DROP TABLE public.written_by_the_check;
SQL
}

bench() { timeout --foreground "$STEP_SECONDS" docker exec -i "$bench" "$@"; }

# A program of PostgreSQL version $1.
pg() { bench "/usr/lib/postgresql/$1/bin/$2" "${@:3}"; }

sql() { bench psql -XqAt -v ON_ERROR_STOP=1 -d "$1" -f -; }

extensions_sql() { echo "SELECT coalesce(string_agg(extname || ' ' || extversion, ', ' ORDER BY extname), '') FROM pg_extension WHERE extname <> 'plpgsql';"; }

has_samples() { [ -n "$(docker ps -aq --filter "label=$LABEL")" ]; }

# quietly WHAT COMMAND...: its output is shown only if it fails, and that ends the run.
quietly() { "${@:2}" > "$work/output" 2>&1 || die "$1: $(tail -n 5 "$work/output")"; }

# For a Dockerfile. From the archive of PGDG: the live repository drops old versions. It has only HTTPS, and the image no certificates.
install_vector() {
  cat << DOCKERFILE
RUN rm /etc/apt/sources.list.d/pgdg.list && apt-get update -qq --error-on=any && apt-get install -y -qq --no-install-recommends ca-certificates \\
 && echo "deb [signed-by=/usr/local/share/keyrings/postgres.gpg.asc] https://apt-archive.postgresql.org/pub/repos/apt trixie-pgdg-archive main" > /etc/apt/sources.list.d/pgdg.list \\
 && apt-get update -qq --error-on=any && apt-get install -y -qq --no-install-recommends postgresql-$1-pgvector=$2
DOCKERFILE
}

# The image has the sums and the addresses, so BuildKit refuses a file that is another one. Only this step has a network.
build_image() {
  local name sum address
  timeout --foreground "$BUILD_SECONDS" docker build -q -t "$bench:$id" --label "$LABEL=$id" --build-arg "TARGET=$target" - > /dev/null 2> "$work/output" << DOCKERFILE ||
ARG TARGET
FROM $BINARIES_14 AS v14
$(install_vector 14 "$VECTOR_14")
FROM $BINARIES_16 AS v16
$(install_vector 16 "$VECTOR_16")
FROM scratch AS samples
$(for sample in "${SAMPLES[@]}"; do
    read -r name sum address <<< "$sample"
    printf 'ADD --chmod=0644 --checksum=sha256:%s %s /samples/%s\n' "$sum" "$address" "$name"
  done)
FROM \$TARGET
$(copy_binaries v14 v16)
COPY --from=samples /samples /samples
USER root
RUN install -d -o postgres /work
USER postgres
DOCKERFILE
    die "Cannot build the image with the samples: $(tail -n 15 "$work/output")"
}

# The directory for the socket is how check-upgrade.sh gets in: there is no network. setsid: a Ctrl-C while docker creates
# something would leave it behind.
start_container() {
  mkdir "$work/socket"
  # Another user in the container writes there; nobody else here can enter $work.
  chmod 777 "$work/socket"
  setsid -w docker run -d --name "$bench" --pull never --init --network none --cap-drop ALL --security-opt no-new-privileges \
    --memory 2g --memory-swap 2g --pids-limit 200 --shm-size 256m --mount "type=bind,src=$work/socket,dst=/socket" -w /work \
    -e PGHOST=/tmp -e PGUSER=postgres -e LC_ALL=C.UTF-8 --entrypoint sleep "$bench:$id" infinity > /dev/null 2> "$work/output" ||
    die "Cannot start the container: $(tail -n 5 "$work/output")"
}

load() {
  quietly "initdb 14" new_directory 14 14 < /dev/null
  sockets=/tmp,/socket start_server 14
  {
    printf 'CREATE DATABASE %s;\n' pagila northwind search ledger | sql postgres &&
      bench psql -Xq -v ON_ERROR_STOP=1 -d pagila -f /samples/pagila-1.sql -f /samples/pagila-2.sql < /dev/null &&
      # The dump leaves it empty.
      sql pagila <<< "REFRESH MATERIALIZED VIEW rental_by_category" &&
      bench psql -Xq -v ON_ERROR_STOP=1 -d northwind -f /samples/northwind.sql < /dev/null &&
      bench psql -Xq -v ON_ERROR_STOP=1 -d postgres -f /samples/chinook.sql < /dev/null &&
      sql postgres <<< "ALTER DATABASE chinook_auto_increment RENAME TO chinook" &&
      search_sql | sql search &&
      ledger_sql | sql ledger
  } > "$work/output" 2>&1 || die "A sample does not load: $(tail -n 5 "$work/output")"
  quietly "vacuumdb 14" pg 14 vacuumdb --all --analyze --quiet < /dev/null
}

# What is wrong with the database $2 in version $1, one line each. Its content goes to a file; the one of 14 is kept.
find_problems() {
  local version=$1 database=$2
  { snapshot_sql; views_sql; answers_sql "$database"; } | sql "$database" > "$work/now" 2> "$work/errors" || echo "a query fails: $(head -n 2 "$work/errors")"
  if [ "$version" = 14 ]; then cp "$work/now" "$work/$database"; fi
  diff "$work/$database" "$work/now" > "$work/changed" || { echo "not the same as in 14 (<), now (>):"; grep '^[<>]' "$work/changed"; }
  problems_sql | sql "$database" 2> "$work/errors" || echo "a check fails: $(head -n 2 "$work/errors")"
  pg "$version" pg_amcheck -d "$database" --install-missing --heapallindexed --parent-check --rootdescend < /dev/null > "$work/errors" 2>&1 ||
    echo "pg_amcheck finds damage: $(tail -n 5 "$work/errors")"
  sql "$database" <<< "DROP EXTENSION IF EXISTS amcheck" 2> "$work/errors" || echo "amcheck stays: $(head -n 2 "$work/errors")"
}

# Returns 1 if something is wrong in a database.
check_databases() {
  local version=$1 database mark failed=0 tables rows extensions
  for database in "${DATABASES[@]}"; do
    find_problems "$version" "$database" > "$work/problems"
    read -r tables rows < <(awk -F '|' '$5 == "r" { tables++; rows += $3 } END { print tables + 0, rows + 0 }' "$work/now")
    [ "$rows" -gt 0 ] || echo "it has no rows" >> "$work/problems"
    extensions=$(extensions_sql | sql "$database" 2> "$work/errors") || echo "the extensions cannot be read: $(head -n 2 "$work/errors")" >> "$work/problems"
    mark=✓
    if [ -s "$work/problems" ]; then mark=✗ failed=1; fi
    cleaned printf '%s PostgreSQL %s  %-10s %3s tables %7s rows  %s\n' "$mark" "$version" "$database" "$tables" "$rows" "$extensions"
    cleaned head -n 10 "$work/problems" | sed 's/^/    /'
  done
  return "$failed"
}

look_at() {
  kept=yes
  cat << TEXT

PostgreSQL $1 keeps running, without a network. To look at a database (${DATABASES[*]}):
  docker exec -it $bench psql pagila
To remove it: scripts/update/sample-upgrade.sh --remove, in the menu choice 12.
TEXT
}

# The server of version $1 stays as it is.
stop_here() {
  look_at "$1"
  die "$2"
}

find_blockers() {
  local code=0
  PGHOST=$work/socket PGUSER=postgres "$(dirname "$0")/check-upgrade.sh" "$target" > "$work/report" 2>&1 || code=$?
  case "$code" in
    0) echo "check-upgrade.sh finds nothing that stops the upgrade." ;;
    1)
      echo "These stop the upgrade (database, object, reason):"
      grep '^BLOCKS' "$work/report" | cut -f 2- | sed 's/^/  ✗ /; s/\t/  /g'
      stop_here 14 "Nothing was upgraded." ;;
    *) die "check-upgrade.sh could not finish: $(tail -n 5 "$work/report")" ;;
  esac
}

step() {
  local from=$1 to=$2
  quietly "PostgreSQL $from does not stop" stop_server "$from" < /dev/null
  quietly "initdb $to" new_directory "$to" "$to" < /dev/null
  if ! upgrade "$from" "$to" "$to"; then
    cleaned tail -n 15 "$work/output"
    start_server "$from"
    stop_here "$from" "pg_upgrade $from -> $to stopped."
  fi
  start_server "$to"
  # ALTER EXTENSION ... UPDATE for each that is older than the one of the new server.
  if bench test -e /work/update_extensions.sql < /dev/null; then
    bench psql -Xq -v ON_ERROR_STOP=1 -d postgres -f /work/update_extensions.sql < /dev/null > "$work/output" 2>&1 ||
      stop_here "$to" "An extension cannot be updated: $(tail -n 5 "$work/output")"
    bench rm /work/update_extensions.sql < /dev/null
  fi
  quietly "vacuumdb $to" pg "$to" vacuumdb --all --analyze --quiet < /dev/null
  check_databases "$to" || stop_here "$to" "A database is not as it was in 14."
}

# --- START FEATURE: sample-removal ---
# Deletes containers and images by their label, $1, never by name: only what this script made has it.
remove_samples() {
  local found
  local -a list
  found=$(docker ps -aq --filter "label=$1") || return
  mapfile -t list <<< "$found"
  [ -z "$found" ] || setsid -w docker rm -fv "${list[@]}" > /dev/null || return
  found=$(docker images -q --filter "label=$1" | sort -u) || return
  mapfile -t list <<< "$found"
  [ -z "$found" ] || setsid -w docker rmi -f "${list[@]}" > /dev/null || return
}
# --- END FEATURE: sample-removal ---

cleanup() {
  local container
  # A second Ctrl-C must not stop this halfway.
  trap '' INT TERM HUP
  # What code from a dump left in the directory of the socket belongs to the user of the container: only that one can delete it.
  container=$(docker ps -q --filter "label=$LABEL=$id") || true
  [ -z "$container" ] || setsid -w docker exec "$container" find /socket -mindepth 1 -delete || true
  [ "$kept" = yes ] || remove_samples "$LABEL=$id" || echo "Could not remove everything: scripts/update/sample-upgrade.sh --remove" >&2
  rm -rf "$work" || echo "Could not delete $work" >&2
}

main() {
  # A PGSERVICE or PGHOSTADDR in this shell would lead check-upgrade.sh to a real server.
  unset "${!PG@}"
  export LC_ALL=C.UTF-8
  if has_samples; then die "The sample databases are there already: docker exec -it $bench psql pagila. Remove them first: $0 --remove, in the menu choice 12."; fi
  docker image inspect "$target" > /dev/null 2>&1 || die "The target image $target is not on this machine: docker compose build"
  work=$(mktemp -d)
  id=${work##*/} kept=no
  trap cleanup EXIT
  trap 'exit 130' INT TERM HUP
  echo "Downloading the samples and the old versions, and building an image. The first time this takes minutes."
  build_image
  start_container
  load
  check_databases 14 || stop_here 14 "A sample is not in order before the upgrade."
  find_blockers
  step 14 16
  step 16 18
  look_at 18
}

if [ "${1:-}" = --remove ]; then
  answer=""
  if [ "${2:-}" = --yes ]; then
    answer=y
  else
    drop_typed
    read -r -p "Delete the container and the image of the sample databases, with everything that was changed in them? [y/N] " answer || true
  fi
  [ "$answer" = y ] || { echo "Nothing was deleted."; exit 1; }
  remove_samples "$LABEL"
  echo "No sample databases are left."
  exit
fi
target=${1:-$(sed -n 's/^ *image: \(psql-cluster:.*\)/\1/p' "$(dirname "$0")/../../compose.yaml")}
main
