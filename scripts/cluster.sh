#!/usr/bin/env bash
# A menu for the scripts in this directory. It starts them unchanged, and asks first where a script writes without asking.
set -euo pipefail
# A core dump would hold the passwords.
ulimit -c 0
cd "$(dirname "$0")/.."
# shellcheck source=scripts/confirm.sh
. scripts/confirm.sh
# shellcheck source=scripts/cleaned.sh
. scripts/cleaned.sh

blue="" bold="" dim="" red="" green="" yellow="" reset=""
if [ -t 1 ] && [ -t 2 ] && [ -z "${NO_COLOR:-}" ]; then
  blue=$'\e[36m' bold=$'\e[1m' dim=$'\e[2m' red=$'\e[31m' green=$'\e[32m' yellow=$'\e[33m' reset=$'\e[0m'
fi
terminal=no
if [ -t 0 ] && [ -t 1 ]; then terminal=yes; fi

logo() {
  printf '%s' "$blue"
  cat << 'LOGO'

██████╗ ███████╗ ██████╗ ██╗
██╔══██╗██╔════╝██╔═══██╗██║
██████╔╝███████╗██║   ██║██║
██╔═══╝ ╚════██║██║▄▄ ██║██║
██║     ███████║╚██████╔╝███████╗
╚═╝     ╚══════╝ ╚══▀▀═╝ ╚══════╝
 ██████╗██╗     ██╗   ██╗███████╗████████╗███████╗██████╗
██╔════╝██║     ██║   ██║██╔════╝╚══██╔══╝██╔════╝██╔══██╗
██║     ██║     ██║   ██║███████╗   ██║   █████╗  ██████╔╝
██║     ██║     ██║   ██║╚════██║   ██║   ██╔══╝  ██╔══██╗
╚██████╗███████╗╚██████╔╝███████║   ██║   ███████╗██║  ██║
 ╚═════╝╚══════╝ ╚═════╝ ╚══════╝   ╚═╝   ╚══════╝╚═╝  ╚═╝
LOGO
  printf '%s' "$reset"
}

# On a small terminal it would push the status frame off the screen.
logo_fits() {
  local lines
  [ "$terminal" = yes ] || return 0
  lines=$(stty size 2> /dev/null | cut -d ' ' -f 1)
  [ "${lines:-0}" -ge 40 ]
}

# send SECONDS SERVICE COMMAND... < INPUT
# Also inside: ending the client alone leaves the command running in the container. --foreground: Ctrl-C reaches it.
send() {
  local limit=$1 service=$2
  shift 2
  timeout --foreground -k 2 $((limit + 2)) docker compose exec -T "$service" timeout -k 1 "$limit" "$@"
}
ask() { send "$@" < /dev/null; }
ask_db() { ask 8 db "$@"; }
ask_compose() { timeout --foreground -k 2 10 docker compose "$@" < /dev/null; }

# A name comes from the cluster: nothing but a plain one may reach the terminal.
plain() { if [[ $1 =~ ^[A-Za-z0-9_-]{1,9}$ ]]; then echo "$1"; else echo unknown; fi; }

frame() {
  local answer code=0 node version primary color=$red text title="" line
  [ "$terminal" = no ] || printf 'Asking the cluster...'
  # The server tells its version: an image can hold several, and PG_VERSION names only one of them.
  answer=$(ask_db sh -c \
    'printenv NODE_NAME; PGCONNECT_TIMEOUT=2 timeout 2 psql -XAtqU postgres -d postgres -c "SHOW server_version"
    patronictl list main -f tsv; cluster.py healthy' 2> /dev/null) || code=$?
  [ "$terminal" = no ] || printf '\r\e[K'
  if [ -z "$answer" ]; then
    text="not reachable"
  else
    node=$(plain "${answer%%$'\n'*}")
    version=$(sed -n '2{s/ .*//;p;q}' <<< "$answer")
    if [[ $version =~ ^[0-9][0-9a-z.]{0,11}$ ]]; then title=" PostgreSQL $version "; fi
    primary=$(plain "$(awk -F '\t' '$4 == "Leader" { print $2 }' <<< "$answer")")
    text="not healthy"
    if [ "$code" = 0 ]; then text=healthy color=$green; fi
    text=$(printf '%-14s primary %-8s this node: %s' "$text" "$primary" "$node")
  fi
  printf -v line '%*s' $((40 - ${#title})) ""
  printf '\n%s╭─ psql-cluster ─%s%s╮%s\n' "$blue" "$title" "${line// /─}" "$reset"
  printf '%s│%s  %s●%s %-52s%s│%s\n' "$blue" "$reset" "$color" "$reset" "$text" "$blue" "$reset"
  printf '%s╰────────────────────────────────────────────────────────╯%s\n' "$blue" "$reset"
}

heading() { printf '%s%s%s%s %s%s%s\n' "$bold" "$blue" "$1" "$reset" "$dim" "${2:-}" "$reset"; }
choice() { printf '%s%3s%s  %-35s %s%s%s\n' "$bold" "$1" "$reset" "$2" "${4:-$dim}" "$3" "$reset"; }

choices() {
  heading "THIS NODE" "${COMPOSE_ENV_FILES:-.env}"
  choice 1 "Cluster status" "any node"
  choice 2 "Test the access rules" "the primary's node"
  choice 3 "Update this node" "one at a time, the primary last"
  choice 4 "Create secrets and certificates" "one machine, after .env is filled in"
  choice 9 "Hand the primary over" "the primary's node; cuts connections"
  choice 10 "Create an application's database" "the primary's node; two passwords"
  choice e "Extensions" "list, install, update, find"
  choice h "Health and backup" "checks, logs, connections, backups"
  heading "MAJOR UPGRADE" "PostgreSQL 14 to 18"
  choice 5 "Check the old server" "read-only; PGHOST, PGUSER, PGPASSWORD"
  choice 6 "Rehearse it in throwaway containers" "needs the image of compose.yaml"
  choice 11 "Upgrade sample databases to look at" "downloads them; the server stays up"
  choice 12 "Remove the sample databases" "the container and the image of 11"
  heading "LAB ONLY"
  choice 7 "Create secrets and certificates" "three nodes on this machine"
  choice 8 "Test a failover" "⚠ kills the primary of the lab" "$red"
  choice q "Quit" ""
}

status() {
  local code=0
  cleaned ask_db patronictl list main || code=$?
  cleaned ask_db cluster.py healthy || code=$?
  return "$code"
}

paint() { sed "s/^✓/$green✓$reset/; s/^✗/$red✗$reset/"; }

# From the host: a container cannot see whether another one runs.
services() {
  local expected containers service state mark=✓ bad="" starting=""
  if ! expected=$(ask_compose config --services 2> /dev/null) || [ -z "$expected" ] ||
    ! containers=$(ask_compose ps -a \
      --format '{{.Service}}|{{.State}}|{{.Health}}|{{.Label "com.docker.compose.oneoff"}}' 2> /dev/null); then
    echo "✗ services     Docker Compose gives no answer: is Docker running, and .env complete?"
    return 1
  fi
  while read -r service; do
    state=$(awk -F '|' -v service="$service" '$1 == service && $4 != "True" { print $2 ($3 == "" ? "" : " " $3) }' <<< "$containers")
    case "$state" in
      "running healthy") ;;
      "running starting") starting+=", $service starting" ;;
      *) bad+=", $service ${state:-missing}" ;;
    esac
  done <<< "$expected"
  if [ -n "$bad" ]; then mark=✗; elif [ -n "$starting" ]; then mark=–; fi
  bad+=$starting
  printf '%s services     %s\n' "$mark" "$(cleaned echo "${bad#, }")"
  [ "$mark" != ✗ ]
}

test_alert() { cleaned ask 30 monitor monitor.py test; }

# Cut: one long query in a log would hide the lines after it.
last_lines() { ask_compose logs --no-color --no-log-prefix --tail 10 "$1" 2>&1 | stdbuf -oL cut -b -500; }

logs() {
  local code=0 expected service
  cleaned ask_compose ps -a || code=$?
  expected=$(ask_compose config --services 2> /dev/null) || return
  [ -n "$expected" ] || return 1
  while read -r service; do
    echo
    heading "$service"
    cleaned last_lines "$service" || code=$?
  done <<< "$expected"
  return "$code"
}

# Counts only: the text of a query can carry personal data (docs/decisions/008).
connections_query="
  SELECT coalesce(a.datname, 'all') AS database, a.usename AS role, count(*) AS connections,
    count(*) FILTER (WHERE a.state = 'active') AS active,
    sum(count(*)) OVER (PARTITION BY grouping(a.usename), a.usename) AS role_total,
    CASE WHEN grouping(a.usename) = 1 THEN current_setting('max_connections')::int ELSE nullif(min(r.rolconnlimit), -1) END AS limit
  FROM pg_stat_activity a LEFT JOIN pg_roles r ON r.oid = a.usesysid
  WHERE a.backend_type = 'client backend'
  GROUP BY GROUPING SETS ((a.datname, a.usename), ())
  ORDER BY grouping(a.usename), role_total DESC, role, connections DESC, database"

connections() {
  local code=0
  echo "Connections to this node. The limit is for role_total; empty: the role has none of its own."
  cleaned ask_db psql -XU postgres -c "$connections_query" || code=$?
  cleaned ask_db patronictl list main || code=$?
  return "$code"
}

# It reads the backup disk over the network. The newest backup is the last one: a cut list would hide it.
backups() {
  local output_limit=200000
  cleaned ask 60 backup pgbackrest info
}

# No time limit: a full backup can take hours. A cut output would end in a failure while the backup goes on.
backup_now() {
  local output_limit=200000
  cleaned docker compose exec -T backup cluster.py backup-now < /dev/null
}

# drill.py cleans its output itself. Only with a terminal in the container does Ctrl-C reach it: it then deletes the copy.
drill_now() {
  if [ "$terminal" = yes ]; then
    docker compose exec drill drill.py now
  else
    docker compose exec -T drill drill.py now < /dev/null
  fi
}

# no_answer EXIT_CODE OUTPUT
# An update is the cure for two causes only.
no_answer() {
  local why
  case "$1 $2" in
    *"is not running"*) why="is not running. Main menu, choice 3 updates this node" ;;
    # The first words of its usage.
    *"Tells a person"*) why="has an older image. Main menu, choice 3 updates this node" ;;
    "124 "* | "137 "*) why="gives no answer in 100 seconds" ;;
    *) why="gives no answer, exit code $1: $(cleaned echo "$2" | awk 'NF { last = $0 } END { print last }')" ;;
  esac
  echo "✗ monitor      $why"
}

full_check() {
  local code=0 answered=0 output
  echo "Looking at everything once. A backup disk that hangs can take 90 seconds."
  services | paint || code=1
  output=$(ask 100 monitor monitor.py check 2>&1) || answered=$?
  # Its texts are cleaned in monitor.py. What else is there comes from Docker or Python.
  if ! grep -E '^(✓|✗|–) ' <<< "$output" | paint; then
    no_answer "$answered" "$output" | paint
    code=1
  fi
  [ "$answered" = 0 ] || code=1
  return "$code"
}

# query_app NAME < SQL
# As a superuser: without its own search_path an operator that somebody put into the schema public could run.
query_app() { send 8 db psql -XAtqU postgres -v ON_ERROR_STOP=1 -v app="$1"; }

healthy_primary() {
  local role
  role=$(ask_db cluster.py role) || role="unknown, no answer"
  if [ "$role" != leader ]; then echo "This node is not the primary. Its role: $role"; return 1; fi
  ask_db cluster.py healthy
}

# A second run of create-app.sql would set the connection limit back to 60.
can_create() {
  local found
  healthy_primary || return
  found=$(query_app "$1" << 'SQL'
SET search_path = pg_catalog, pg_temp;
SELECT 'database ' || datname FROM pg_database WHERE datname = :'app'
UNION ALL SELECT 'role ' || rolname FROM pg_roles WHERE rolname IN (:'app', :'app' || '_owner') ORDER BY 1;
SQL
  ) || { echo "PostgreSQL gives no answer."; return 1; }
  [ -z "$found" ] || { printf 'It exists already:\n%s\n' "$found"; return 1; }
}

# --- START FEATURE: app-passwords ---
# psql sends only the hash; these options keep that out of the log, whatever the settings of the cluster are.
# The double quotes must stay: without them psql takes My-Shop for my-shop and sets the password of another role.
NO_STATEMENT_LOG='-c log_statement=none -c log_min_duration_statement=-1 -c log_min_duration_sample=-1 -c log_transaction_sample_rate=0 -c log_min_error_statement=panic'

app_passwords() {
  local first="\\password \"$1\"" second="\\password \"$1_owner\"" missing
  if [ "$terminal" = yes ]; then
    docker compose exec -e PGOPTIONS="$NO_STATEMENT_LOG" db \
      sh -c 'ulimit -c 0 && exec "$@"' sh psql -XU postgres -c "$first" -c "$second" || true
  fi
  # psql ends with 0 also when the two entries differ or are empty: only the server knows.
  missing=$(query_app "$1" 2> /dev/null << 'SQL'
SET search_path = pg_catalog, pg_temp;
SELECT name FROM unnest(ARRAY[:'app', :'app' || '_owner']) name
  WHERE NOT EXISTS (SELECT FROM pg_authid WHERE rolname = name AND rolpassword IS NOT NULL) ORDER BY length(name);
SQL
  ) || missing="unknown"
  [ -n "$missing" ] || return 0
  cleaned echo "No password yet: ${missing//$'\n'/, }"
  echo "Set both with:"
  echo "docker compose exec -e PGOPTIONS='$NO_STATEMENT_LOG' db psql -XU postgres -c '$first' -c '$second'"
  return 1
}
# --- END FEATURE: app-passwords ---

make_app() {
  # It prints a line for each role and database: a cut output would end it halfway.
  local code=0 output_limit=200000
  # The question may have waited for long.
  cleaned can_create "$1" || return
  cleaned send 60 db psql -XqU postgres -v app="$1" < scripts/create-app.sql || code=$?
  if [ "$code" != 0 ]; then
    echo "Part of it may exist, and this choice then refuses the name. To finish it, remove the cause and run:"
    echo "docker compose exec -T db psql -U postgres -X -v app=$1 < scripts/create-app.sql"
    echo "Then set the passwords: README.md, \"Connect\"."
    return "$code"
  fi
  app_passwords "$1"
}

# query_in SECONDS DATABASE [PSQL_OPTION...] < SQL
# The name goes into the environment: after -d psql takes one with "=" for a connection string.
query_in() {
  local limit=$1 database=$2
  shift 2
  send "$limit" db env PGDATABASE="$database" psql -XAtqU postgres -v ON_ERROR_STOP=1 "$@"
}

databases() {
  query_in 8 postgres << 'SQL'
SET search_path = pg_catalog, pg_temp;
SELECT datname FROM pg_database WHERE datallowconn ORDER BY datname;
SQL
}

# Name, installed version, version in the image, and: update, no way or nothing. After a step back to an older image
# the versions differ too, but nothing leads from the newer one to the older.
extension_query="
  SELECT extname AS name, extversion AS installed, default_version AS image,
    CASE WHEN extversion = default_version OR default_version IS NULL THEN ''
      WHEN EXISTS (SELECT FROM pg_extension_update_paths(extname) WHERE source = extversion AND target = default_version AND path IS NOT NULL)
      THEN 'update' ELSE 'no way' END AS state
  FROM pg_extension LEFT JOIN pg_available_extensions a ON a.name = extname ORDER BY extname"

extensions_in() { query_in 8 "$1" <<< "SET search_path = pg_catalog, pg_temp; $extension_query;"; }
updates_in() { cleaned extensions_in "$1" | awk -F '|' 'NF != 4 { print > "/dev/stderr" } $4 == "update"'; }

list_extensions() {
  local code=0 names database ready
  # Without the warnings of Docker Compose: each would count as a database. A name that changes by the cleaning is not
  # found below, and that is said.
  names=$(databases 2> /dev/null) || { cleaned databases; return 1; }
  names=$(cleaned printf '%s\n' "$names")
  while read -r database; do
    echo
    heading "$database"
    cleaned extensions_in "$database" | awk -F '|' '
      NF != 4 { print "  " $0; next }
      $3 == "" { note = "✗ not in the image of this node" }
      $3 != "" { note = "" }
      $4 == "update" { note = "↑ the image has " $3 ": choice 3 updates it" }
      $4 == "no way" { note = "✗ the image has " $3 ", and no way from " $2 " to it" }
      { printf "  %-24s %-8s %s\n", $1, $2, note }' || code=$?
  done <<< "$names"
  echo
  heading "READY TO INSTALL" "in the image of this node"
  ready=$(cleaned query_in 8 postgres << 'SQL'
SET search_path = pg_catalog, pg_temp;
SELECT string_agg(format('%s %s', name, default_version), ', ' ORDER BY name) FROM pg_available_extensions;
SQL
  ) || code=$?
  fold -s -w 78 <<< "$ready"
  return "$code"
}

# What node 1, 2 or 3 has in its image: the files of an extension do not come with the replication.
# The role postgres is refused on the network; rewind may connect, and the container has its password.
node_extensions() {
  send 8 db sh -s "$1" << 'SH'
PGPASSWORD=$PATRONI_REWIND_PASSWORD exec psql -XAtqF ' ' -c 'SELECT name, default_version FROM pg_catalog.pg_available_extensions' \
  "host=$(printenv "NODE$1_IP") user=rewind dbname=postgres sslmode=verify-full sslrootcert=/certs/ca.crt connect_timeout=5" < /dev/null
SH
}

# on_every_node LINES, each with a name and a version, or a name alone for any version
# From .env, not from patronictl: a node that is down is missing there after a while.
on_every_node() {
  local code=0 advice="" anywhere="" node available name version found
  for node in 1 2 3; do
    if ! available=$(node_extensions "$node"); then
      echo "node$node gives no answer."
      code=1
      continue
    fi
    while read -r name version; do
      found=$(awk -v name="$name" '$1 == name { print $2 }' <<< "$available")
      [ -z "$found$version" ] || anywhere=yes
      if [ -n "$found" ] && [ "$found" = "${version:-$found}" ]; then continue; fi
      code=1 advice="Without the same version on every node its queries fail after a handover. Main menu, choice 3 updates a node."
      if [ -n "$found" ]; then echo "node$node has $name $found, not $version."; else echo "node$node does not have $name${version:+ $version}."; fi
    done <<< "$1"
  done
  # An update brings nothing that no node has.
  [ -z "$anywhere" ] || [ -z "$advice" ] || echo "$advice"
  return "$code"
}

# can_install DATABASE EXTENSION
can_install() {
  local found version installed
  healthy_primary || return
  # As text: a comparison with a name would cut a long one until it fits.
  found=$(query_in 8 "$1" -v extension="$2" << 'SQL'
SET search_path = pg_catalog, pg_temp;
SELECT default_version, installed_version FROM pg_available_extensions WHERE name::text = :'extension';
SQL
  ) || { echo "PostgreSQL gives no answer."; return 1; }
  if [ -z "$found" ]; then
    echo "This extension is not in the image of this node. Choice 1 lists what is, choice 4 finds the package of another."
    if [[ $2 =~ ^[A-Za-z0-9_-]+$ ]]; then on_every_node "$2" || true; fi
    return 1
  fi
  IFS='|' read -r version installed <<< "$found"
  [ -z "$installed" ] || { echo "It is installed already, version $installed."; return 1; }
  on_every_node "$2 $version" || return
  echo "Every node has $2 $version in its image."
}

# plantable DATABASE NAMES, one on each line
# The script of an extension runs as a superuser and looks into its schema and those of the extensions it requires. The
# owner of the database can install a trusted one without the menu, so only the others are a way up.
# The owner counts whatever its rights are now: it can plant something and then take its own right back.
plantable() {
  local roles
  roles=$(query_in 8 "$1" -v names="$2" << 'SQL'
SET search_path = pg_catalog, pg_temp;
SELECT string_agg(rolname, ', ' ORDER BY rolname) FROM pg_roles r WHERE rolcanlogin AND NOT rolsuper AND EXISTS (
  SELECT FROM pg_available_extension_versions v WHERE v.name::text = ANY (string_to_array(:'names', E'\n')) AND NOT v.trusted AND (
    pg_has_role(r.oid, (SELECT datdba FROM pg_database WHERE datname = current_database()), 'MEMBER')
    OR EXISTS (SELECT FROM pg_namespace n LEFT JOIN pg_extension e ON e.extnamespace = n.oid
      WHERE (n.nspname = coalesce(v.schema, 'public') OR e.extname = v.name OR e.extname = ANY (v.requires))
        AND has_schema_privilege(r.oid, n.oid, 'CREATE'))));
SQL
  ) || { echo "PostgreSQL gives no answer."; return 1; }
  [ -z "$roles" ] || echo "Its script runs as a superuser and could run what these roles put into the database. Go on only if you trust them: $roles"
}

# The server ends a slow one after 50 seconds, but not one whose commit waits for the synchronous standby.
unfinished() {
  case "$1" in 124 | 137) echo "No answer in time. It may still take effect: choice 1 shows it." ;; esac
}

install_extension() {
  local code=0 output
  # The question may have waited for long.
  output=$(cleaned can_install "$1" "$2") || { printf '%s\n' "$output"; return 1; }
  # Not pg_catalog: the extension goes into the first schema of this path.
  output=$(cleaned query_in 60 "$1" -v extension="$2" << 'SQL'
SET transaction_timeout = '50s';
SET search_path = public;
CREATE EXTENSION :"extension";
SQL
  ) || code=$?
  [ -z "$output" ] || printf '%s\n' "$output"
  # pg_cron does not name the cause: a setting is unknown while its library is not loaded.
  if [ "$code" != 0 ] && [[ $output =~ preload|"unrecognized configuration parameter" ]]; then
    echo "Its library has to be loaded at the start of the server: docs/OPERASYON.md, \"Eklenti kurmak\", step 3."
  fi
  unfinished "$code"
  return "$code"
}

# can_update ROWS OF updates_in
can_update() {
  healthy_primary || return
  on_every_node "$(awk -F '|' '{ print $1, $3 }' <<< "$1")" || return
  echo "Every node has the new version in its image:"
  awk -F '|' '{ print "  " $1 " " $2 " → " $3 }' <<< "$1"
}

# update_extensions DATABASE ROWS: all of them or none.
update_extensions() {
  local code=0 output
  output=$(cleaned can_update "$2") || { printf '%s\n' "$output"; return 1; }
  [ "$(updates_in "$1")" = "$2" ] || { echo "The extensions have changed since the question."; return 1; }
  cleaned query_in 60 "$1" << SQL || code=$?
SET transaction_timeout = '50s';
SET search_path = pg_catalog, pg_temp;
BEGIN;
SELECT format('ALTER EXTENSION %I UPDATE TO %L', name, image) FROM ($extension_query) e WHERE state = 'update' \gexec
COMMIT;
SQL
  unfinished "$code"
  return "$code"
}

# look_up_package IMAGE NAME [PINNED PACKAGE...]
# The package and what PGDG brings along with it, as NAME=VERSION. Simulated like the build in docker/Dockerfile installs it.
# The time limit outside is for the download of the image, which BuildKit does not leave behind.
look_up_package() {
  local image=$1
  shift
  timeout --foreground -k 5 300 docker run --rm -i --quiet --user root --security-opt no-new-privileges "$image" \
    timeout -k 1 90 sh -s "$@" << 'SH'
name=$1 package=postgresql-$PG_MAJOR-$1
shift
# Without the option it ends with 0 although nothing was loaded.
apt-get update -qq --error-on=any < /dev/null || { echo "The package lists could not be loaded. Is there a network?"; exit 1; }
if [ -z "$(apt-cache madison "$package")" ]; then
  echo "PGDG has no such package: $package. Names that contain it:"
  apt-cache pkgnames "postgresql-$PG_MAJOR-" | grep -F -e "$name" | grep -v -e '-dbgsym$' | sort || echo "none"
  exit 1
fi
plan=$(apt-get install -s --no-install-recommends "postgresql-$PG_MAJOR=$PG_VERSION" "$@" "$package" < /dev/null) || { printf '%s\n' "$plan"; exit 1; }
printf '%s\n' "$plan" | sed -nE 's/^Inst ([^ ]+) (\[[^]]*\] )?\(([^ ]*\.pgdg[^ ]*) .*/\1=\3/p'
SH
}

# find_package NAME: says what to change and changes nothing, since these files come from git.
find_package() {
  local code=0 base pinned known output package image next="a new tag" list
  base=$(sed -n 's/^FROM \(postgres:[^ ]*\)$/\1/p' docker/Dockerfile)
  pinned=$(sed -n 's/^ARG EXTENSIONS="\(.*\)"$/\1/p' docker/Dockerfile)
  image=$(sed -n 's/^ *image: \(psql-cluster:.*\)/\1/p' compose.yaml)
  known=$(tr ' ' '\n' <<< "$pinned" | grep -E "^postgresql-[0-9]+-$1=") || true
  if [ -n "$known" ]; then echo "It is in docker/Dockerfile already: $known"; return; fi
  read -r -a list <<< "$pinned"
  output=$(cleaned look_up_package "$base" "$1" "${list[@]}") || code=$?
  if [ "$code" != 0 ]; then
    printf '%s\n' "$output"
    case "$code" in 124 | 137) echo "No answer in time." ;; esac
    return "$code"
  fi
  while read -r package; do
    if [[ $package =~ ^[a-z0-9][a-z0-9.+-]*=[A-Za-z0-9.+:~-]+$ && " $pinned " != *" $package "* ]]; then pinned+=" $package"; fi
  done <<< "$output"
  if [[ "$pinned " != *"-$1="* ]]; then printf 'This answer is not understood:\n%s\n' "$output"; return 1; fi
  if [[ $image =~ ^(.*-)([0-9]+)$ ]]; then next="${BASH_REMATCH[1]}$((10#${BASH_REMATCH[2]} + 1))"; fi
  cat << TEXT
1. docker/Dockerfile, the same on every node:
  ARG EXTENSIONS="${pinned# }"
2. compose.yaml, the tag of the image: $image → $next
3. Main menu, choice 3 on one node after the other, the primary last.
4. Choice 2 here, on the primary's node. Some have to be loaded at the start of the server first: docs/OPERASYON.md, "Eklenti kurmak", step 3.
TEXT
}

result() { if [ "$1" = 0 ]; then echo "$green✓ Done.$reset"; else echo "$red✗ Failed: exit code $1.$reset" >&2; fi; }

run() {
  local code=0
  "$@" || code=$?
  result "$code"
}

# Its exit code 1 is an answer: the check itself worked.
check_upgrade() {
  local code=0
  scripts/update/check-upgrade.sh || code=$?
  if [ "$code" = 1 ]; then echo "$yellow! The check found blockers.$reset"; else result "$code"; fi
}

agreed() { confirm "$1" || { echo "Nothing was done."; return 1; }; }

# In the C locale: elsewhere a range of letters can hold others too.
app_name() { (LC_ALL=C; [[ $1 =~ ^[A-Za-z_][A-Za-z0-9_-]{0,56}$ ]]); }

create_app() {
  local app
  read -r -p "Name of the application: " app || { echo; exit 0; }
  if ! app_name "$app"; then
    echo "A name is 1 to 57 letters, digits, \"_\" or \"-\", and starts with a letter or \"_\"." >&2
    return
  fi
  if ! cleaned can_create "$app"; then echo "Nothing was done."; return; fi
  echo "Creates the database $app, the role $app for the application (at most 60 connections) and the role ${app}_owner"
  echo "for its tables and migrations. The first application also closes the databases postgres and template1 to all other roles."
  if agreed "Create them?"; then run make_app "$app"; fi
}

is_database() {
  local names
  names=$(databases) || { echo "PostgreSQL gives no answer."; return 1; }
  if [ -z "$1" ] || ! grep -qxF -e "$1" <<< "$names"; then echo "There is no such database. Choice 1 lists them."; return 1; fi
}

# Sets the variable database of the caller.
ask_database() {
  cleaned healthy_primary || return
  read -r -p "Database: " database || { echo; exit 0; }
  cleaned is_database "$database"
}

ask_install() {
  local database extension
  if ! ask_database; then echo "Nothing was done."; return; fi
  read -r -p "Extension: " extension || { echo; exit 0; }
  if ! cleaned can_install "$database" "$extension"; then echo "Nothing was done."; return; fi
  if ! cleaned plantable "$database" "$extension"; then echo "Nothing was done."; return; fi
  echo "Ctrl-C does not stop it once it runs."
  if agreed "Install it in the database $database?"; then run install_extension "$database" "$extension"; fi
}

ask_update() {
  local database updates
  if ! ask_database; then echo "Nothing was done."; return; fi
  if ! updates=$(updates_in "$database"); then echo "PostgreSQL gives no answer. Nothing was done."; return; fi
  if [ -z "$updates" ]; then echo "Nothing to update: the image has no newer version."; return; fi
  if ! cleaned can_update "$updates"; then echo "Nothing was done."; return; fi
  if ! cleaned plantable "$database" "$(cut -d '|' -f 1 <<< "$updates")"; then echo "Nothing was done."; return; fi
  echo "There is no way back to the old version but a restore. Queries that use them can wait for up to 50 seconds."
  echo "Ctrl-C does not stop it once it runs."
  if agreed "Update them in the database $database?"; then run update_extensions "$database" "$updates"; fi
}

ask_package() {
  local name
  echo "The name of the package without \"postgresql-18-\": pgvector, cron, postgis-3."
  read -r -p "Package: " name || { echo; exit 0; }
  if ! (LC_ALL=C; [[ $name =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]]); then
    echo "A name is 1 to 63 lower case letters, digits or \"-\", and does not start with \"-\"." >&2
    return
  fi
  echo "Asking PGDG in a throwaway container. The first time it also downloads the base image."
  run find_package "$name"
}

secrets_question="Create what is missing of .env and certs/ for the addresses in"

clear_screen() {
  [ "$terminal" = yes ] || return 0
  printf '\e[H\e[2J'
  if logo_fits; then logo; fi
}

# The result stays on the screen until it was read.
pause() {
  [ "$terminal" = yes ] || return 0
  # Enter pressed while the script was running would clear its result unread.
  drop_typed
  read -r -p "${dim}Enter: back to the menu$reset" || { echo; exit 0; }
  clear_screen
}

health_menu() {
  local choice
  while true; do
    frame
    heading "HEALTH AND BACKUP" "${COMPOSE_ENV_FILES:-.env}"
    choice 1 "Full check" "every check once, sends nothing"
    choice 2 "Containers and logs" "the last 10 lines of each service"
    choice 3 "Connections and replication lag" "per database and role"
    choice 4 "Backups" "can take 60 seconds"
    choice 5 "Take a backup now" "the primary's node; can take hours"
    choice 6 "Restore drill" "proves that the last backup opens"
    choice 7 "Send a test alert" "to NTFY_URL"
    choice b "Back" ""
    read -r -p "${bold}Choice ›$reset " choice || { echo; exit 0; }
    case "$choice" in
      1) run full_check ;;
      2) run logs ;;
      3) run connections ;;
      4) run backups ;;
      5)
        echo "A full backup when one is due or the last one is damaged, otherwise only what changed since the last full one."
        echo "Ctrl-C does not stop it: the backup goes on in the container. Do not update or hand over this node before it has finished."
        if agreed "Take a backup now?"; then run backup_now; fi ;;
      6)
        echo "Restores the last backup on this node, checks it and deletes the copy. The cluster is not touched."
        echo "It needs room for a copy of the data + 1 GB and loads the disk: best on the asynchronous replica. Ctrl-C ends it."
        if agreed "Run the drill now?"; then run drill_now; fi ;;
      7) run test_alert ;;
      b) return ;;
      *) echo "There is no such choice." >&2 ;;
    esac
    pause
  done
}

extension_menu() {
  local choice
  while true; do
    frame
    heading "EXTENSIONS" "${COMPOSE_ENV_FILES:-.env}"
    choice 1 "List" "installed per database, and in the image"
    choice 2 "Install one" "the primary's node"
    choice 3 "Update to the version in the image" "the primary's node"
    choice 4 "Find the package of a new one" "any node; changes nothing"
    choice b "Back" ""
    read -r -p "${bold}Choice ›$reset " choice || { echo; exit 0; }
    case "$choice" in
      1) run list_extensions ;;
      2) ask_install ;;
      3) ask_update ;;
      4) ask_package ;;
      b) return ;;
      *) echo "There is no such choice." >&2 ;;
    esac
    pause
  done
}

if logo_fits; then logo; fi
while true; do
  frame
  choices
  read -r -p "${bold}Choice ›$reset " choice || { echo; exit 0; }
  case "$choice" in
    1) run status ;;
    2)
      if agreed "Create the role and database access_check on the running cluster, and drop them at the end?"; then
        run scripts/check-access.sh
      fi ;;
    3) run scripts/update-node.sh ;;
    4)
      # Without .env the certificates would be for the example addresses, and a later run keeps them.
      if [ ! -f .env ]; then
        echo "There is no .env. Copy .env.example to .env and fill in the addresses first." >&2
      elif agreed "$secrets_question .env?"; then
        run scripts/init-secrets.sh
      fi ;;
    5) check_upgrade ;;
    6) run scripts/update/test-upgrade.sh ;;
    7) if agreed "$secrets_question lab/common.env?"; then run scripts/init-secrets.sh lab/common.env; fi ;;
    8) run scripts/check-failover.sh ;;
    9) run cleaned scripts/update-node.sh --handover-only ;;
    10) create_app ;;
    11) run scripts/update/sample-upgrade.sh ;;
    12) run scripts/update/sample-upgrade.sh --remove ;;
    e | h)
      clear_screen
      if [ "$choice" = e ]; then extension_menu; else health_menu; fi
      clear_screen
      continue ;;
    q) exit 0 ;;
    *) echo "There is no such choice." >&2 ;;
  esac
  pause
done
