# shellcheck shell=bash
# Sourced by check-upgrade.sh, for the image of 16 and require_target, and by test-upgrade.sh and sample-upgrade.sh: the
# steps of an upgrade with pg_upgrade in one container, which has the binaries of all three versions and a data directory
# for each in /work. These two set work, a temporary directory here, and define bench, pg and sql, which run a program
# there: lint-exec-input.py checks their input within one file.
# shellcheck source=scripts/cleaned.sh
. "$(dirname "${BASH_SOURCE[0]}")/../cleaned.sh"

BINARIES_14=postgres:14.25-trixie
BINARIES_16=postgres:16.16-trixie
STEP_SECONDS=${STEP_SECONDS:-1800}

# The reason may have text from the container.
die() {
  cleaned printf 'FAILED: %s\n' "$1" >&2
  exit 1
}

# The image $1 must be here and have PostgreSQL 18, where the last step goes.
require_target() {
  local settings
  settings=$(docker image inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$1" 2> /dev/null) || die "The target image $1 is not on this machine: docker compose build"
  grep -qx PG_MAJOR=18 <<< "$settings" || die "The target image $1 is not PostgreSQL 18."
}

# For a Dockerfile: takes the servers of 14 and 16 from the official images of the same Debian release, or from the stages $1 and $2.
copy_binaries() {
  set -- "${1:-$BINARIES_14}" "${2:-$BINARIES_16}"
  printf 'COPY --from=%s /usr/lib/postgresql/%s /usr/lib/postgresql/%s\n' "$1" 14 14 "$2" 16 16
  printf 'COPY --from=%s /usr/share/postgresql/%s /usr/share/postgresql/%s\n' "$1" 14 14 "$2" 16 16
}

# One line for every table with its row count, a checksum of its content in any order and its kind, and one for every sequence.
snapshot_sql() {
  cat << 'SQL'
SET TimeZone = 'UTC';
SELECT format($$SELECT current_database(), %L, count(*), sum(('x' || left(md5(t::text), 16))::bit(64)::bigint::numeric), %L FROM %s t$$, name, relkind, name)
FROM (SELECT format('%I.%I', nspname, relname) AS name, relkind::text FROM pg_class c JOIN pg_namespace n ON n.oid = relnamespace
      WHERE relkind IN ('r', 'm') AND nspname NOT IN ('pg_catalog', 'information_schema')
      UNION ALL SELECT 'pg_catalog.pg_largeobject', 'large object') tables
ORDER BY name COLLATE "C" \gexec
SELECT format('SELECT current_database(), %L, last_value, is_called FROM %s', name, name)
FROM (SELECT format('%I.%I', nspname, relname) AS name FROM pg_class c JOIN pg_namespace n ON n.oid = relnamespace WHERE relkind = 'S') sequences
ORDER BY name COLLATE "C" \gexec
SQL
}

# Its socket is in /tmp, or in the directories that the caller has in sockets.
start_server() {
  pg "$1" pg_ctl -w -D "/work/$1" -l "/work/$1.log" -o "-k ${sockets:-/tmp} -c listen_addresses=" start < /dev/null > "${work:?}/output" 2>&1 ||
    die "PostgreSQL $1 does not start: $(tail -n 2 "$work/output"; bench tail -n 5 "/work/$1.log" < /dev/null)"
}

stop_server() { pg "$1" pg_ctl -w -D "/work/$1" -m fast stop < /dev/null > /dev/null; }

# Runs pg_upgrade from version $1 to $2, into the data directory $3. More arguments go to pg_upgrade.
upgrade() {
  pg "$2" pg_upgrade -b "/usr/lib/postgresql/$1/bin" -B "/usr/lib/postgresql/$2/bin" -d "/work/$1" -D "/work/$3" -s /tmp -U postgres "${@:4}" \
    < /dev/null > "${work:?}/output" 2>&1
}

new_directory() { pg "$1" initdb -N -A trust -U postgres --data-checksums -D "/work/$2" < /dev/null > /dev/null; }
