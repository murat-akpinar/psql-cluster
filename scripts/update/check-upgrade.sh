#!/usr/bin/env bash
# Lists what stands in the way of pg_upgrade from PostgreSQL 14 over 16 to 18, in every database. Changes nothing there.
#   PGHOST=10.0.0.5 PGUSER=postgres PGPASSWORD=... scripts/update/check-upgrade.sh [target image]
# Checks the step to 16 and the one to the image of compose.yaml, and says which one a blocker stops. With an image, 16 or
# 18, only the step to that one.
# BLOCKS stops pg_upgrade, part of it only after "pg_upgrade --check" has passed. ACTION is work before or after it.
# A terminal gets a list to read and a line per database, ready or not. A pipe gets one line per finding with four fields, separated by tabs.
# Each line says why and how to fix it. Fix what blocks and run this again, until the last line says that nothing does.
# Returns 1 if something blocks, 2 if the check itself failed, so its answer is not complete.
# Rules cover what pg_upgrade --check refuses and what needs work. For the rest the schema is loaded into an empty
# server of the new version, the way pg_upgrade does it: docs/OPERASYON.md
set -euo pipefail
# A core dump would hold PGPASSWORD.
ulimit -c 0
# shellcheck source=scripts/cleaned.sh
. "$(dirname "${BASH_SOURCE[0]}")/../cleaned.sh"
# For the image of 16 and require_target. Its die is replaced below.
# shellcheck source=scripts/update/steps.sh
. "$(dirname "${BASH_SOURCE[0]}")/steps.sh"

screen=no red="" yellow="" green="" reset=""
if [ -t 1 ]; then screen=yes; fi
if [ -t 1 ] && [ -t 2 ] && [ -z "${NO_COLOR:-}" ]; then red=$'\e[31m' yellow=$'\e[33m' green=$'\e[32m' reset=$'\e[0m'; fi

SOURCE=14
MAX_LENGTH=400
# It goes to psql as one argument, and Linux allows 128 KiB for that.
MAX_ICU_BYTES=120000
# For one database: to load it, and again to read the messages. The load runs code that anybody may have written, and that must not go on forever.
TRIAL_SECONDS=${TRIAL_SECONDS:-900}
# For each temporary file: what that code prints must not fill the disk of the machine this runs on.
MAX_FILE_MB=50
# For one line of it: longer than what is looked for below.
MAX_LINE=16000
# pg_dump's whole statement. The words alone can also be in a string or in a quoted name of another statement.
OWNER_STATEMENT='^ALTER ([^"'\'']|"([^"]|"")*")* OWNER TO ([a-z_][a-z0-9_$]*|"([^"]|"")*");$'
# What pg_restore is at: the OIDs of the catalog and of the object in the old server.
ORIGIN='^pg_restore: from TOC entry [0-9]+; ([0-9]+ [0-9]+) '
# For the body of one function: its words need many times that in the memory of the old server.
MAX_BODY_BYTES=1000000
# Up to the value, which may be a secret. " TO " can also be in a quoted name.
SETTING_STATEMENT='^(ALTER (ROLE|DATABASE) ([^"'\'']|"([^"]|"")*")* SET ([^ "'\'']+|"([^"]|"")*")) TO '
# Columns on the terminal: where an object starts, and a reason if that leaves it enough room.
OBJECT_AT=11
REASON_AT=38
REASON_ROOM=30
# The same for the summary: what it says about each step. A terminal without room for both has them one below the other.
CELLS_AT=(13 27)
CELLS_ROOM=40
# The last line names at most so many databases.
MAX_NAMED=3
# A name as pg_dump writes it, and the statements that the terminal shows by kind and name. What follows the name proves
# that its quotes are complete.
NAME='([a-z_][a-z0-9_]*|"([^"]|"")*")'
CREATED="^CREATE (VIEW|TABLE|FUNCTION) ($NAME\\.$NAME)(\\([^()\"']*\\))?([ (]|\$)"
CREATED_INDEX="^CREATE INDEX ($NAME) ON (ONLY )?($NAME)\\.$NAME "
UNSEEN_NOTE='(the name has invisible characters)'
# For sed in the C locale: a \1 before each character that may take two columns.
WIDE='s/[\xe1-\xf4]/\x01&/g'
# What comes before the first string. A "'" in a complete quoted name opens none.
BEFORE_STRING='^([^"'\'']|"([^"]|"")*")*'

# Names and server messages come from outside: a line break or an escape sequence must not reach the terminal.
clean() {
  # Cut first: replacing takes bash quadratic time.
  local text=${1:0:MAX_LENGTH}
  text=${text//[[:cntrl:]]/?}
  # With a byte that is not UTF-8 bash compares byte by byte and keeps a C1 control such as U+009B: drop the byte, again.
  text=$(iconv -c -f UTF-8 -t UTF-8 <<< "$text" || true)
  text=${text//[[:cntrl:]]/?}
  text=$(LC_ALL=C sed -E "$unseen" <<< "$text")
  if [ "${#1}" -gt "$MAX_LENGTH" ]; then text+=...; fi
  printf '%s' "$text"
}

# Sets width. It is asked again for each finding: the window can change while this runs.
read_width() {
  { width=$(stty size <&3 2> /dev/null | cut -d ' ' -f 2) || true; } 3>&1
  [[ $width =~ ^[1-9][0-9]*$ ]] || width=80
  if [ "$width" -lt 20 ]; then width=20; fi
}

# Adds the cleaned text $2 to row of the caller, from column $1 on: on a new line if column is there already. Every line
# is broken here and indented: after a break by the terminal a name could start at the left edge and look like a mark.
# What goes on is always right of OBJECT_AT, where the fix starts: a name could bring a line "Fix: ..." of its own.
place() {
  local indent=$1 room=$((width - $1)) deeper=$(($1 + 2)) rest line margin
  # Now its length is at least its width.
  rest=$(LC_ALL=C sed "$WIDE" <<< "$2")
  if [ "$deeper" -le "$OBJECT_AT" ]; then deeper=$((OBJECT_AT + 2)); fi
  printf -v margin '%*s' "$deeper" ''
  if [ "$column" -gt 0 ] && [ "$column" -ge "$indent" ]; then row+=$'\n' column=0; fi
  row+=${margin:0:indent-column}
  column=$((indent + ${#rest}))
  while [ "${#rest}" -gt "$room" ]; do
    line=${rest:0:room}
    if [[ ${rest:room:1} != ' ' && $line == *[!\ ]*\ * ]]; then line=${line% *}; fi
    if [[ $line == *$'\1' ]]; then line=${line%?}; fi
    rest=${rest:${#line}}
    rest=${rest# }
    row+=$line$'\n'$margin column=$width room=$((width - deeper))
  done
  row+=$rest
}

# A line that is no finding.
say() {
  local width row='' column=0
  if [ "$screen" = no ]; then printf '%s\n' "$1"; return; fi
  read_width
  place 0 "$1"
  printf '%s\n' "${row//$'\1'/}"
}

# The same on standard error, which can be a file while the list is on a terminal.
complain() { if [ -t 2 ]; then say "$1" >&2; else printf '%s\n' "$1" >&2; fi; }

warn() { complain "$(clean "$1")"; }

die() {
  local which=''
  # What the first step has found must not go down with the second.
  if [ "$mode" = second ]; then
    [ "$begun" = yes ] || begin_list
    show_rest
  fi
  if [ "$mode" = first ]; then which="Step to 16: "; fi
  complain "$which$(clean "$1") (This answer is not complete: the upgrade must not start.)"
  exit 2
}

# Runs a program whose output comes from outside. Only such a program has the limit: the report of this script may go
# to the end of a log that is longer.
limited() (
  ulimit -f $((MAX_FILE_MB * 1024)) || exit
  exec "$@"
)

# Runs a program of the new version that connects to the old server, to the database $1.
old() { limited docker exec -i -e PGDATABASE="$1" "$reader" "${@:2}"; }

# Runs the SQL on standard input; every field ends in a zero byte. BEGIN READ ONLY and not only an option of the
# connection: a pooler may drop those.
query() {
  { echo "BEGIN READ ONLY; SET LOCAL search_path = pg_catalog; SET LOCAL standard_conforming_strings = on;
          SET LOCAL statement_timeout = '5min'; SET LOCAL jit = off; SET LOCAL lock_timeout = '10s';"
    cat
  } | old "$1" psql -XqAtwz0 -v ON_ERROR_STOP=1 -v target="$TARGET" -v libraries="$libraries" -v extensions="$extensions" \
    -v glibc="$glibc" -v icu="$icu" -v settings="$settings" -v max_body_bytes="$MAX_BODY_BYTES" -f -
}

cluster_sql() {
  cat << 'SQL'
SELECT 'BLOCKS', datname, '-', 'accepts no connections, so it was not checked',
  format('allow them, or drop the database: ALTER DATABASE %I ALLOW_CONNECTIONS true;', datname), 'database'
FROM pg_database WHERE datname <> 'template0' AND NOT datallowconn AND datconnlimit <> -2
UNION ALL
SELECT 'BLOCKS', datname, '-', 'left by a DROP DATABASE that was interrupted', format('finish it: DROP DATABASE %I;', datname), 'database'
FROM pg_database WHERE datconnlimit = -2
UNION ALL
SELECT 'BLOCKS', datname, '-', 'accepts connections', 'template0 must not: ALTER DATABASE template0 ALLOW_CONNECTIONS false;', 'database'
FROM pg_database WHERE datname = 'template0' AND datallowconn
UNION ALL
SELECT 'BLOCKS', datname, '-', 'line break in the database name', 'rename the database', 'database' FROM pg_database WHERE datname ~ '[\n\r]'
UNION ALL
SELECT 'BLOCKS', database, gid, 'prepared transaction', 'end it in this database with COMMIT PREPARED or ROLLBACK PREPARED', 'transaction: ' || gid
FROM pg_prepared_xacts
UNION ALL
SELECT 'ACTION', '-', 'data checksums', 'off here, on by default in ' || :'target', 'pg_checksums --enable on the stopped old server, or initdb --no-data-checksums', 'data checksums'
WHERE :target >= 18 AND current_setting('data_checksums') = 'off'
UNION ALL
SELECT 'ACTION', '-', 'data checksums', 'on here, off by default in ' || :'target', 'create the new cluster with initdb --data-checksums', 'data checksums'
WHERE :target < 18 AND current_setting('data_checksums') = 'on'
UNION ALL
SELECT 'ACTION', '-', 'WAL segment size', format('%s here, 16MB by default', current_setting('wal_segment_size')),
  'create the new cluster with initdb --wal-segsize=' || pg_size_bytes(current_setting('wal_segment_size')) / 1048576, 'WAL segment size'
WHERE current_setting('wal_segment_size') <> '16MB'
UNION ALL
SELECT 'ACTION', '-', rolname, 'the role that created the server, not postgres', 'run initdb and pg_upgrade with -U and this name', 'role: ' || rolname
FROM pg_roles WHERE oid = 10 AND rolname <> 'postgres'
UNION ALL
SELECT 'ACTION', '-', rolname, 'md5 password, deprecated in 18', 'set it again with password_encryption = scram-sha-256', 'role: ' || rolname
FROM pg_authid WHERE :target >= 18 AND rolpassword LIKE 'md5%'
UNION ALL
SELECT 'ACTION', database, slot_name, 'logical replication slot, does not come over', 'create it again after the upgrade', 'slot: ' || slot_name
FROM pg_replication_slots WHERE slot_type = 'logical' AND NOT temporary
UNION ALL
SELECT 'ACTION', datname, subname, 'subscription, comes over disabled', 'set it up again after the upgrade, its table states are lost', 'subscription: ' || subname
FROM pg_subscription JOIN pg_database d ON d.oid = subdbid
SQL
}

database_sql() {
  cat << 'SQL'
WITH RECURSIVE
relation AS (
  SELECT c.oid, relkind, format('%I.%I', nspname, relname) AS name
  FROM pg_class c JOIN pg_namespace n ON n.oid = relnamespace
  WHERE nspname NOT IN ('pg_catalog', 'information_schema') AND nspname !~ '^pg_(toast_)?temp_'
),
-- check.c, data_types_usage_checks: the types whose stored form or OIDs do not survive, and all types built on them.
refused(oid, reason) AS (
  SELECT oid, CASE typname WHEN 'aclitem' THEN 'its format changed in 16' ELSE 'it stores OIDs that change' END
  FROM pg_type
  WHERE typnamespace = 'pg_catalog'::regnamespace
    AND typname IN ('regcollation', 'regconfig', 'regdictionary', 'regnamespace', 'regoper', 'regoperator', 'regproc', 'regprocedure', 'aclitem')
  UNION
  SELECT oid, 'it is the row type of a system table'
  FROM pg_type WHERE typtype = 'c' AND (oid < 16384 OR typnamespace = 'information_schema'::regnamespace)
  UNION
  SELECT built.oid, reason
  FROM refused CROSS JOIN LATERAL (
    SELECT oid FROM pg_type WHERE (typbasetype = refused.oid AND typtype = 'd') OR (typelem = refused.oid AND typtype = 'b')
    UNION ALL
    SELECT reltype FROM pg_class c JOIN pg_attribute a ON attrelid = c.oid WHERE atttypid = refused.oid AND NOT attisdropped AND reltype <> 0
    UNION ALL
    SELECT rngtypid FROM pg_range WHERE rngsubtype = refused.oid
  ) built
),
library AS (
  SELECT format('%s', p.oid::regprocedure) AS function, probin, e.oid AS extension
  FROM pg_proc p
  LEFT JOIN pg_depend d ON d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e'
  LEFT JOIN pg_extension e ON e.oid = d.refobjid
  WHERE prolang = (SELECT oid FROM pg_language WHERE lanname = 'c') AND probin IS NOT NULL AND p.oid >= 16384
    AND (probin !~ '^(\$libdir/|[^/]+$)'
      OR regexp_replace(probin, '^\$libdir/|\.so$', '', 'g') <> ALL (string_to_array(:'libraries', E'\n')))
),
extension AS (
  SELECT e.oid, format('%I.%I', nspname, extname) AS name, extname,
    format('install its package in the target image, or, if nothing uses it and without CASCADE, which drops columns: DROP EXTENSION %I;', extname) AS fix,
    format('extension: %I', extname) AS object
  FROM pg_extension e JOIN pg_namespace n ON n.oid = extnamespace
),
-- Everything an index or a materialized view calls, also through views, operators and other functions.
uses(name, object, classid, objid) AS (
  SELECT name, 'index: ' || name, 'pg_class'::regclass::oid, oid FROM relation WHERE relkind = 'i'
  UNION
  SELECT name, 'materialized view: ' || name, 'pg_rewrite'::regclass::oid, w.oid FROM relation r JOIN pg_rewrite w ON ev_class = r.oid WHERE relkind = 'm'
  UNION
  SELECT name, object, next.classid, next.objid
  FROM uses JOIN pg_depend d ON d.classid = uses.classid AND d.objid = uses.objid CROSS JOIN LATERAL (
    SELECT refclassid, refobjid WHERE refclassid <> 'pg_class'::regclass
    UNION ALL
    SELECT 'pg_proc'::regclass, amproc FROM pg_opclass c JOIN pg_amproc ON amprocfamily = opcfamily
    WHERE refclassid = 'pg_opclass'::regclass AND c.oid = refobjid
    UNION ALL
    SELECT 'pg_operator'::regclass, amopopr FROM pg_opclass c JOIN pg_amop ON amopfamily = opcfamily
    WHERE refclassid = 'pg_opclass'::regclass AND c.oid = refobjid
    UNION ALL
    SELECT 'pg_rewrite'::regclass, w.oid FROM pg_rewrite w JOIN pg_class v ON v.oid = ev_class
    WHERE refclassid = 'pg_class'::regclass AND ev_class = refobjid AND relkind = 'v'
  ) next(classid, objid)
),
finding(level, name, reason, fix, object) AS (
  SELECT 'BLOCKS', format('%s.%I', name, attname), format('column type %s: %s', format_type(atttypid, NULL), reason),
    CASE relkind WHEN 'r' THEN 'change the column to text, or drop it' ELSE 'drop it, and create it again without this type' END,
    format('column: %s.%I', name, attname)
  FROM pg_attribute a JOIN relation r ON r.oid = attrelid JOIN refused ON refused.oid = atttypid
  WHERE NOT attisdropped AND relkind IN ('r', 'm', 'i')
  UNION ALL
  SELECT 'BLOCKS', format('%s.%I', name, child.attname), 'NOT NULL in the parent table but not here',
    format('connect as the owner of the table, not as a superuser, and fill its empty values, then: ALTER TABLE %s ALTER %I SET NOT NULL;', name, child.attname),
    format('column: %s.%I', name, child.attname)
  FROM pg_inherits JOIN relation r ON r.oid = inhrelid
  JOIN pg_attribute child ON child.attrelid = inhrelid
  JOIN pg_attribute parent ON parent.attrelid = inhparent AND parent.attname = child.attname
  WHERE parent.attnum > 0 AND parent.attnotnull AND NOT child.attnotnull
  UNION ALL
  SELECT 'BLOCKS', coalesce(e.name, function), format('not in %s: library %s', :'target', probin),
    coalesce(e.fix, format('install the library in the target image, or drop the function: DROP ROUTINE %s;', function)), coalesce(e.object, 'function: ' || function)
  FROM library LEFT JOIN extension e ON e.oid = library.extension
  UNION ALL
  SELECT 'ACTION', name, format('not in %s, cannot be updated', :'target'), fix, object
  FROM extension e WHERE extname <> ALL (string_to_array(:'extensions', E'\n')) AND NOT EXISTS (SELECT FROM library WHERE extension = e.oid)
  UNION ALL
  SELECT 'ACTION', name, format('calls %s, which sets no search_path', p.oid::regprocedure),
    format('since 17 REINDEX and REFRESH see only pg_catalog, so if it uses other names, before the upgrade: ALTER FUNCTION %s SET search_path = ...;', p.oid::regprocedure), object
  FROM uses JOIN pg_proc p ON classid = 'pg_proc'::regclass AND objid = p.oid
  WHERE :target >= 17 AND p.oid >= 16384 AND prosqlbody IS NULL AND prolang IN (SELECT oid FROM pg_language WHERE lanname NOT IN ('c', 'internal'))
    AND NOT EXISTS (SELECT FROM unnest(proconfig) setting WHERE setting LIKE 'search_path=%')
  UNION ALL
  -- No finding: what fails with an extension whose library is missing, for failed_statement.
  SELECT 'MEMBER', format('%s %s', classid::oid, objid), '', '', ''
  FROM pg_depend WHERE refclassid = 'pg_extension'::regclass AND deptype = 'e' AND refobjid IN (SELECT extension FROM library)
)
SELECT DISTINCT level, current_database(), name, reason, fix, object FROM finding ORDER BY level DESC, name, reason, fix
SQL
}

# On its own and last: a body can be made to use up the time or the memory of the query, and then no other finding is lost.
hints_sql() {
  cat << 'SQL'
WITH
-- From the release notes of 15 to 18: "Migration to Version", and for pg_stat_checkpointer (17) and pg_stat_wal (18) the
-- monitoring part. The functions of adminpack (17) are from its own files. A name that also means something else counts
-- only next to the view it was removed from.
removed(release, names, view, fix) AS (
  VALUES (15, ARRAY['pg_start_backup'], NULL, 'after the upgrade call pg_backup_start, which has no exclusive mode'),
    (15, ARRAY['pg_stop_backup'], NULL, 'after the upgrade call pg_backup_stop, in the session that called pg_backup_start'),
    (15, ARRAY['pg_backup_start_time', 'pg_is_in_backup'], NULL, 'leave it out, because the exclusive backup mode is gone'),
    (15, ARRAY['plpythonu', 'plpython2u'], NULL, 'use plpython3u'),
    (15, ARRAY['stats_temp_directory'], NULL, 'leave it out, nothing replaces it'),
    (16, ARRAY['force_parallel_mode'], NULL, 'after the upgrade use its new name debug_parallel_query'),
    (16, ARRAY['vacuum_defer_cleanup_age'], NULL, 'use hot_standby_feedback or replication slots'),
    (16, ARRAY['promote_trigger_file'], NULL, 'call pg_promote'),
    (16, ARRAY['lc_collate', 'lc_ctype'], NULL, 'read datcollate and datctype of pg_database'),
    (17, ARRAY['old_snapshot_threshold', 'db_user_namespace', 'trace_recovery_messages'], NULL, 'leave it out, nothing replaces it'),
    (17, ARRAY['adminpack', 'pg_file_write', 'pg_file_sync', 'pg_file_rename', 'pg_file_unlink', 'pg_logdir_ls'], NULL, 'leave it out, because adminpack is gone'),
    (17, ARRAY['domain_default'], 'element_types', 'leave it out, nothing replaces it'),
    (17, ARRAY['buffers_backend', 'buffers_backend_fsync'], NULL, 'after the upgrade read pg_stat_io'),
    (17, ARRAY['checkpoints_timed', 'checkpoints_req', 'checkpoint_write_time', 'checkpoint_sync_time', 'buffers_checkpoint'], NULL,
      'after the upgrade read pg_stat_checkpointer, where the columns have other names'),
    (17, ARRAY['blk_read_time', 'blk_write_time'], 'pg_stat_statements', 'put shared_ before the name once the extension is updated'),
    (17, ARRAY['max_dead_tuples'], NULL, 'after the upgrade use max_dead_tuple_bytes'),
    (17, ARRAY['num_dead_tuples'], NULL, 'after the upgrade use num_dead_item_ids'),
    (18, ARRAY['parent'], 'pg_backend_memory_contexts', 'after the upgrade use the column path'),
    (18, ARRAY['wal_write', 'wal_sync', 'wal_write_time', 'wal_sync_time'], NULL, 'after the upgrade read pg_stat_io')
),
-- The trial load does not look into a body that is text. One that is parsed is not in prosrc. The n of a \n is no part of a word.
-- Materialized, or each body would be split again for each name.
body AS MATERIALIZED (
  SELECT format('%s', p.oid::regprocedure) AS function, CASE WHEN octet_length(prosrc) <= :max_body_bytes THEN regexp_split_to_array(lower(prosrc), '(?:\W|\\[bfnrt])+') END AS words
  FROM pg_proc p
  WHERE p.oid >= 16384 AND prolang IN (SELECT oid FROM pg_language WHERE lanname NOT IN ('c', 'internal'))
    AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e')
)
SELECT 'ACTION', current_database(), function,
  format('look at this: names %s, removed in %s (a name search, no proof)', string_agg(concat_ws('.', view, name), ', ' ORDER BY name), release), fix, 'function: ' || function
FROM body CROSS JOIN removed CROSS JOIN LATERAL unnest(names) name
WHERE release <= :target AND name = ANY (words) AND (view IS NULL OR view = ANY (words))
GROUP BY function, release, fix
UNION ALL
SELECT 'ACTION', current_database(), function, 'look at this: its body is too long to search for removed names', 'read it yourself', 'function: ' || function
FROM body WHERE words IS NULL
ORDER BY 3, 4
SQL
}

# pg_upgrade copies an index as it is. Another glibc or ICU may sort text differently, and then the index misses rows.
# The default collation has no version in 14: glibc has one for all its locales, so any of them tells it.
collation_sql() {
  cat << 'SQL'
WITH RECURSIVE libc AS (
  SELECT min(collversion) AS recorded, min(pg_collation_actual_version(oid)) AS actual
  FROM pg_collation WHERE collprovider = 'c' AND collversion IS NOT NULL
),
sorting AS (
  SELECT c.oid, format('%I.%I', nspname, collname) AS name, collprovider = 'i' AS is_icu,
    CASE collprovider WHEN 'd' THEN datcollate ELSE collcollate END AS locale,
    coalesce(collversion, libc.recorded) AS recorded, coalesce(pg_collation_actual_version(c.oid), libc.actual) AS actual
  FROM pg_collation c JOIN pg_namespace n ON n.oid = collnamespace CROSS JOIN libc
  JOIN pg_database ON datname = current_database()
),
compared AS (
  SELECT *, CASE WHEN is_icu THEN :'icu'::jsonb ->> name ELSE :'glibc' END AS target
  FROM sorting WHERE is_icu OR locale !~* '^(C|POSIX)(\.|$)'
),
indexes AS (
  SELECT c.oid, format('%I.%I', nspname, relname) AS name, amname, indcollation, indclass, concat(indexprs, indpred) AS expressions
  FROM pg_index JOIN pg_class c ON c.oid = indexrelid JOIN pg_namespace n ON n.oid = relnamespace JOIN pg_am a ON a.oid = relam
  WHERE relkind = 'i' AND c.oid >= 16384 AND nspname !~ '^pg_(toast_)?temp_'
),
-- The types of the keys and what they are built of: a composite type or a range sorts text inside it.
inside(name, type, collation_oid) AS (
  SELECT name, atttypid, 0::oid FROM indexes i JOIN pg_attribute ON attrelid = i.oid WHERE amname <> 'hash'
  UNION
  SELECT name, next.type, next.collation_oid
  FROM inside JOIN pg_type t ON t.oid = type CROSS JOIN LATERAL (
    SELECT typbasetype, 0::oid WHERE typtype = 'd'
    UNION ALL
    SELECT typelem, 0::oid WHERE typelem <> 0
    UNION ALL
    SELECT rngsubtype, rngcollation FROM pg_range WHERE t.oid IN (rngtypid, rngmultitypid)
    UNION ALL
    SELECT atttypid, attcollation FROM pg_attribute WHERE attrelid = typrelid AND typtype = 'c' AND attnum > 0 AND NOT attisdropped
  ) next(type, collation_oid)
),
sorted(name, collation_oid) AS (
  SELECT name, key.collation_oid
  FROM indexes CROSS JOIN LATERAL unnest(indcollation::oid[], indclass::oid[]) AS key(collation_oid, class_oid)
  JOIN pg_opclass o ON o.oid = class_oid JOIN pg_collation c ON c.oid = key.collation_oid
  WHERE opcname !~ '_pattern_ops$' AND NOT (amname = 'hash' AND collisdeterministic)
  UNION
  SELECT name, collation_oid FROM inside
  UNION
  -- <, <=, >= and > in an expression or a condition. The stored tree is the only place that has the collation.
  SELECT name, found[2]::oid
  FROM indexes CROSS JOIN LATERAL regexp_matches(expressions, ':opno (\d+) [^{}]*:inputcollid (\d+)', 'g') found
  WHERE EXISTS (SELECT FROM pg_amop JOIN pg_am a ON a.oid = amopmethod WHERE amopopr = found[1]::oid AND amname = 'btree' AND amopstrategy <> 3)
  UNION
  SELECT name, found[1]::oid
  FROM indexes CROSS JOIN LATERAL regexp_matches(expressions, '\{MINMAX [^{}]*:inputcollid (\d+)', 'g') found
)
SELECT DISTINCT 'ACTION', current_database(), sorted.name,
  format('sorted by %s of %s %s, the target image has %s', s.name, CASE WHEN is_icu THEN 'ICU' ELSE 'glibc' END,
    CASE WHEN recorded IS DISTINCT FROM target THEN coalesce(recorded, 'unknown') ELSE coalesce(actual, 'unknown') END, coalesce(target, 'unknown')),
  'REINDEX after the upgrade', 'index: ' || sorted.name
FROM sorted JOIN compared s ON s.oid = collation_oid
WHERE recorded IS DISTINCT FROM target OR actual IS DISTINCT FROM target
ORDER BY 3, 4
SQL
}

# What postgresql.conf, ALTER SYSTEM and the command line set. In a session the settings of its database, its role and its
# client hide that, so for those the text comes from the files. Only values that cannot be a secret leave the server.
settings_sql() {
  cat << 'SQL'
-- A message about a value that is refused would quote it.
\set VERBOSITY sqlstate
WITH line AS (
  SELECT name, setting, error, (pg_stat_file(sourcefile)).modification > pg_conf_load_time() AS is_newer, false AS is_command, seqno
  FROM pg_file_settings WHERE name IS NOT NULL
  UNION ALL
  -- PostgreSQL writes this file without escaping quotes, so a part of a value can look like an option: only what can be a
  -- name is one. Escaped, because a byte of another encoding is an error.
  SELECT coalesce(replace(found[1], '-', '_'), 'work_mem'), found[3], NULL, false, true, n
  FROM regexp_matches(encode(pg_read_binary_file('postmaster.opts'), 'escape'),
    '"(?:(?:-c" "|-c|--)([A-Za-z_][\w$-]*(?:\.[A-Za-z_][\w$-]*)*)=|-(S)(?:" ")?)([^"]*)"', 'g') WITH ORDINALITY o(found, n)
),
given AS (
  SELECT DISTINCT ON (key) *
  -- 14 still takes the two old names.
  FROM line CROSS JOIN LATERAL (SELECT CASE lower(name) WHEN 'sort_mem' THEN 'work_mem' WHEN 'vacuum_mem' THEN 'maintenance_work_mem' ELSE lower(name) END) k(key)
  ORDER BY key, is_command DESC, seqno DESC
),
configured AS (
  SELECT coalesce(s.name, given.name) AS name, lower(coalesce(s.name, given.name)) AS key, given.setting AS text, vartype, context, unit, reset_val,
    -- A file that the running server has not taken over, unless the command line wins anyway.
    source <> 'command line' AND (error IS NOT NULL OR (is_newer AND given.setting NOT IN (reset_val, current_setting(s.name)))) AS is_waiting,
    s.name IS NULL OR source NOT IN ('configuration file', 'command line') AS is_hidden
  FROM given FULL JOIN pg_settings s ON lower(s.name) = given.key
  WHERE CASE
    -- The server knows no such name: a setting of a library that is not loaded.
    WHEN s.name IS NULL THEN given.name LIKE '%.%'
    WHEN source IN ('configuration file', 'command line') THEN true
    ELSE given.name IS NOT NULL AND source <> 'override'
  END
  -- From initdb, the machine or Patroni.
  AND lower(coalesce(s.name, given.name)) <> ALL (ARRAY['cluster_name', 'hot_standby', 'wal_log_hints', 'port', 'listen_addresses', 'unix_socket_directories',
    'config_file', 'data_directory', 'hba_file', 'ident_file', 'external_pid_file', 'lc_messages', 'lc_monetary', 'lc_numeric', 'lc_time',
    'log_timezone', 'datestyle', 'default_text_search_config', 'dynamic_shared_memory_type'])
),
valued AS MATERIALIZED (
  SELECT name, key, vartype, CASE
    WHEN is_waiting THEN NULL
    WHEN coalesce(vartype, 'string') = 'string' THEN CASE WHEN is_hidden THEN text ELSE coalesce(reset_val, '') END
    -- Shown as 0 on a connection through a socket.
    WHEN NOT is_hidden AND name LIKE 'tcp\_%' THEN CASE reset_val WHEN '0' THEN '0' ELSE reset_val || coalesce(unit, '') END
    WHEN NOT is_hidden THEN current_setting(name)
    -- For this transaction only: the server writes the value the way it shows the others.
    WHEN context IN ('user', 'superuser') THEN set_config(name, text, true)
  END AS value
  FROM configured
),
compared AS (
  SELECT *, :'settings'::jsonb ? key AS is_known, :'settings'::jsonb ->> key AS target,
    CASE key WHEN 'force_parallel_mode' THEN 'debug_parallel_query' WHEN 'ssl_ecdh_curve' THEN 'ssl_groups' END AS renamed
  FROM valued
),
shown AS (
  SELECT *, name || CASE WHEN key = 'timezone' OR (name NOT LIKE '%.%' AND vartype IN ('bool', 'integer', 'real', 'enum')) THEN coalesce(' = ' || value, '') ELSE '' END AS line
  FROM compared
  WHERE NOT is_known OR value IS NULL OR CASE
    WHEN key = 'timezone' THEN replace(value, 'Etc/', '') <> replace(target, 'Etc/', '')
    -- initdb gives both as a number of WAL segments.
    WHEN key IN ('min_wal_size', 'max_wal_size') THEN
      pg_size_bytes(value) <> pg_size_bytes(target) * pg_size_bytes(current_setting('wal_segment_size')) / pg_size_bytes('16MB')
    -- log_connections is a text in 18, and empty when it is off.
    WHEN vartype = 'bool' THEN value <> coalesce(nullif(target, ''), 'off')
    ELSE value <> target
  END
)
SELECT 'ACTION', '-', line,
  CASE WHEN is_known OR name LIKE '%.%' THEN 'does not come over' WHEN renamed IS NOT NULL THEN format('called %s in %s', renamed, :'target') ELSE 'not in ' || :'target' END,
  CASE WHEN key = 'shared_preload_libraries' THEN 'set it in the new cluster before pg_upgrade, which loads the libraries'
    WHEN is_known OR name LIKE '%.%' THEN 'set it in the new cluster after the upgrade'
    WHEN renamed IS NOT NULL THEN 'set it in the new cluster after the upgrade, under its new name'
    ELSE 'leave it out, because the new server does not start with it' END,
  'setting: ' || line
FROM shown ORDER BY key COLLATE "C"
SQL
}

# LEVEL SCOPE DATABASE NAME REASON: sets key, by which a finding of one step is found in the other, and same, which also has
# the reason. A blocker is the same one with another reason too. An ACTION is not: what has to be done then differs as well.
set_key() {
  local name=$4
  # What the same finding says about its own version.
  same=${5/#not in 16/not in 18}
  same=${same/% in 16/ in 18}
  # Only pg_dump 18 writes this.
  if [[ $name == 'CREATE DATABASE '* ]]; then name=${name/ STRATEGY = FILE_COPY/}; fi
  key="$1 ${#2} $2 ${#3} $3 ${#name} $name"
  same="$key"$'\n'"$same"
  if [ "$1" = ACTION ]; then key=$same; fi
}

# LEVEL DATABASE: sets scope, what must have been checked to the end before a difference between the steps means anything.
# "always" is for what the server alone decides: it stops both, and what differs has changed between the two runs.
set_scope() {
  scope="=$2"
  if [ "$about" = server ] && [ "$2" = - ]; then scope=server; fi
  if [ "$about" = server ] && [ "$reading" = cluster ] && { [ "$1" = BLOCKS ] || [ "$2" != - ]; }; then scope=always; fi
}

# Notes that everything in the scope $1 was tried.
mark_checked() {
  checked["$1"]=yes
  [ "$mode" != first ] || printf '%s\0' "$1" >> "$shared/checked" || die "Cannot write to the temporary directory."
}

# DATABASE STATEMENT of a failure that is not shown, because it follows from another one: whether the statement is fine by
# itself was not seen in this step.
pass_over() {
  local key same
  if [ "$mode" = first ]; then
    printf '%s\0' PASSED "=$1" "$1" "$2" "" "" "" >> "$shared/found" || die "Cannot write to the temporary directory."
  fi
  set_key BLOCKS "=$1" "$1" "$2" ""
  passed["$key"]=yes
}

# The arguments of blocker. Sets step, what the reason of a finding of the step to 18 ends with, and also, what 16 says
# about the same blocker.
compare_with_first() {
  shown["$key"]=yes
  if [ -n "${earlier["$key"]:-}" ]; then
    step=''
    if [ "$level" = ACTION ]; then return; fi
    step=", stops the step to 16"
    if [ -n "${earlier["$same"]:-}" ]; then
      told["$same"]=yes
    elif [[ $2 == 'ALTER TABLE '* ]]; then
      # It can be another constraint of the same table. What 16 says then gets a line of its own.
      step=", step not known"
    else
      also="; in 16: $(clean "${earlier["$key"]}")"
      told["$key"]=yes
    fi
  elif [ "$scope" = always ]; then
    step=''
    if [ "$level" = BLOCKS ]; then step=", stops the step to 16"; fi
  elif [ -n "${checked_earlier["$scope"]:-}" ] && [ -z "${passed_earlier["$key"]:-}" ]; then
    step=", only for the step to 18"
    if [ "$level" = BLOCKS ]; then step=", stops only the step to 18"; fi
  fi
}

# LEVEL and the arguments of blocker: counts and shows it, or hands it over to the second step.
finding() {
  local level=$1 step='' also='' scope key same
  shift
  set_scope "$level" "$1"
  case "$mode" in
    first)
      printf '%s\0' "$level" "$scope" "$1" "$2" "$3" "$4" "${5:-$2}" >> "$shared/found" || die "Cannot write to the temporary directory."
      return
      ;;
    second)
      # Without one the end of the reason would be the choice of whoever wrote the message.
      step=", step not known"
      set_key "$level" "$scope" "$1" "$2" "$3"
      compare_with_first "$@"
      ;;
    without_first) if [ "$level" = BLOCKS ]; then step=", step not known"; fi ;;
  esac
  count_and_show "$@"
}

# Takes level, scope, step and also from the caller.
count_and_show() {
  if [ "$level" = BLOCKS ]; then
    blocks=$((blocks + 1))
    count_for_summary "$1"
  else
    actions=$((actions + 1))
  fi
  show_row "$@"
}

# A blocker of the database $1, or of the whole server. Takes scope and step from the caller.
count_for_summary() {
  local entry="=$1"
  if [ "$scope" = server ]; then entry=server; fi
  # The server comes first. template0, or a database that is gone by now, comes last.
  if [ -z "${listed["$entry"]:-}" ]; then
    listed["$entry"]=closed
    if [ "$entry" = server ]; then order=(server "${order[@]}"); else order+=("$entry"); fi
  fi
  # Once it is "shown", only what the step to 16 alone has found is left.
  if [ "$mode" != shown ]; then add_blocker "$TARGET $entry"; fi
  case "$step" in
    ", stops the step to 16"*) add_blocker "16 $entry" ;;
    ", step not known") unsure["16 $entry"]=yes ;;
  esac
}

add_blocker() {
  local count=${stops["$1"]:-0}
  stops["$1"]=$((count + 1))
}

# DATABASE NAME REASON FIX [OBJECT]. In a fix a command comes last, after ": ", and the words before it hold no name.
# OBJECT is what a terminal shows in place of NAME.
blocker() { finding BLOCKS "$@"; }

action() { finding ACTION "$@"; }

# Whether the text $1 has something that clean takes out without a trace, or a line separator. The dot keeps a line break at the end.
has_unseen() { [ "$(LC_ALL=C sed -E "$unseen" <<< "$1.")" != "$1." ]; }

# Takes level, step and also from the caller.
show_row() {
  local database reason fix
  database=$(clean "$1") reason=$(clean "$3") fix=$(clean "$4")
  # With a changed name the command would be for another object.
  if [ "$fix" != "$4" ]; then fix="${4%%: *} (no command here: the name cannot be shown as it is)"; fi
  # It looks like the name of another object, which may be a healthy one.
  if has_unseen "$1 $2"; then reason+=" $UNSEEN_NOTE"; fi
  # Last, so that no message from the server can stand in for it.
  reason+=$also$step
  if [ "$screen" = yes ]; then
    show_on_screen "$database" "$(clean "${5:-$2}")" "$reason" "$fix"
  else
    printf '%s\t%s\t%s\t%s: %s\n' "$level" "$database" "$(clean "$2")" "$reason" "$fix"
  fi
}

# DATABASE OBJECT REASON FIX, all of them cleaned. Takes level from the caller's caller.
show_on_screen() {
  local database=$1 fix=$4 row="$yellow!$reset" column=1 width reason_at=$REASON_AT
  if [ "$level" = BLOCKS ]; then row="$red✗$reset" fix="Fix: $4"; fi
  if [ "$database" = - ]; then database=server; fi
  read_width
  if [ $((width - REASON_AT)) -lt "$REASON_ROOM" ]; then reason_at=$((OBJECT_AT + 2)); fi
  place 2 "$database"
  place "$OBJECT_AT" "$2"
  place "$reason_at" "$3"
  place "$OBJECT_AT" "$fix"
  printf '%s\n' "${row//$'\1'/}"
}

# The kind and name of what the statement $1 creates, if it is a plain one: otherwise nothing.
created_object() {
  # Byte by byte, as in without_value.
  local LC_ALL=C
  if [[ $1 =~ $CREATED ]]; then
    # Without all its arguments it could be another function of the same name.
    if [ "${BASH_REMATCH[1]}" = FUNCTION ] && [ -z "${BASH_REMATCH[7]}" ]; then return; fi
    printf '%s: %s' "${BASH_REMATCH[1],,}" "${BASH_REMATCH[2]}${BASH_REMATCH[7]}"
  elif [[ $1 =~ $CREATED_INDEX ]]; then
    # An index is in the schema of its table.
    printf 'index: %s.%s' "${BASH_REMATCH[5]}" "${BASH_REMATCH[1]}"
  fi
}

# How to fix the statement $1 that failed. Never with a command: code in the old database can choose what the statement and
# the message say. And never "drop" for a table or a database: they hold data, and a table often only follows from another blocker.
statement_fix() {
  case "$1" in
    'ALTER ROLE '* | 'ALTER DATABASE '*) echo "take the setting that the message names back with RESET, or set a value that $TARGET accepts" ;;
    'GRANT '*) echo 'take the right back with REVOKE' ;;
    'REVOKE '*) echo 'give the right back with GRANT' ;;
    'CREATE DATABASE '*) echo 'add the locale to the target image, or move the data to a database with another one' ;;
    'CREATE TABLE '* | 'CREATE UNLOGGED TABLE '* | 'CREATE FOREIGN TABLE '*)
      echo 'fix the other blockers first, this can follow from them; if it stays, change the part of the table that the message is about'
      ;;
    'ALTER TABLE '*) echo 'change or drop the constraint or property that the message is about, not the table' ;;
    'CREATE '*) echo "drop the object, or rewrite it without what $TARGET refuses (a view on a removed column is dropped and created again without that column)" ;;
    *) echo 'fix the other blockers first; if it stays, change what the message is about' ;;
  esac
}

# Prints and counts the findings of one database.
report() {
  local level where name reason fix object
  "$2" | query "$1" > "$work/rows" 2> "$work/errors" || return 1
  while IFS= read -r -d '' level && IFS= read -r -d '' where && IFS= read -r -d '' name && IFS= read -r -d '' reason &&
    IFS= read -r -d '' fix && IFS= read -r -d '' object; do
    case "$level" in
      MEMBER) members["$name"]=yes ;;
      BLOCKS) blocker "$where" "$name" "$reason" "$fix" "$object" ;;
      *) action "$where" "$name" "$reason" "$fix" "$object" ;;
    esac
  done < "$work/rows"
}

# A dbname in a service file or a pooler can lead to another database than the one that was asked for.
reached() {
  local actual
  query "$1" <<< "SELECT current_database()" > "$work/rows" 2> "$work/errors" || return 1
  IFS= read -r -d '' actual < "$work/rows"
  [ "$actual" = "$1" ] || { echo "the connection leads to $actual instead" > "$work/errors"; return 1; }
}

# Loading a schema runs code from it: a partition key is evaluated when it is created, and any role of the old server
# could have written it. So the trial server is a container of its own, without network, passwords and mounted files, and
# each database gets a new one: the code could change what the next database finds.
start_trial() {
  # The one of a database whose check failed.
  docker rm -fv "$trial" > /dev/null 2>&1 || true
  # The local log driver: a failed statement with a password in it goes away with the container.
  # shellcheck disable=SC2016
  setsid -w docker run -d --name "$trial" --pull never --init --network none --user postgres --read-only --tmpfs /tmp:size=1g --cap-drop ALL \
    --memory 2g --memory-swap 2g --pids-limit 200 --log-driver local \
    --security-opt no-new-privileges -e PGOPTIONS="-c default_transaction_read_only=off" -e LC_ALL=C.UTF-8 -e PGHOST=/tmp -e PGUSER="$installer" --entrypoint bash "$image" -c '
      export PATH=/usr/lib/postgresql/$PG_MAJOR/bin:$PATH
      initdb -N -A trust -U "$PGUSER" -E UTF8 --locale=C.UTF-8 -D /tmp/data > /dev/null &&
        exec postgres -D /tmp/data "$@"' - \
    -b -c listen_addresses= -c unix_socket_directories=/tmp -c fsync=off -c "shared_preload_libraries=$preload" > /dev/null ||
    die "Cannot start an empty PostgreSQL $TARGET."
  for _ in $(seq 120); do
    if docker exec "$trial" pg_isready -q; then return; fi
    [ "$(docker inspect -f '{{.State.Running}}' "$trial")" = true ] || break
    sleep 0.5
  done
  die "The empty PostgreSQL $TARGET does not start: $(docker logs --tail 5 "$trial" 2>&1)"
}

# The first line of a statement, up to its first string or the value of its setting: both may be a secret.
without_value() {
  # Byte by byte: in UTF-8 a name with an invalid byte would not match.
  local LC_ALL=C text=$1
  if [[ $1 =~ $SETTING_STATEMENT ]]; then
    printf '%s' "${BASH_REMATCH[1]}"
    return
  fi
  # The rest of a name with a line break: its quotes cannot be told apart.
  if [[ $text =~ ^ALTER\ (ROLE|DATABASE)\  ]]; then text=${text%% SET *}; fi
  [[ $text =~ $BEFORE_STRING ]]
  text=${text:${#BASH_REMATCH[0]}}
  printf '%s%s' "${BASH_REMATCH[0]}" "${text%%\'*}"
}

# The first line of the statement of $work/globals that ends in line $1. That line itself can be a part of a value.
global_statement() {
  LC_ALL=C awk -v last="$1" '
    !inside && /^(--|\\|$)/ { next }
    !inside { first = $0; inside = 1 }
    NR == last { print first; exit }
    {
      # Only the open quote goes on to the next line: a value can have millions of lines.
      line = quote $0
      gsub(/"[^"]*"|\047[^\047]*\047/, "", line)
      quote = match(line, /["\047]/) ? substr(line, RSTART, 1) : ""
      if (quote == "" && line ~ /;$/) inside = 0
    }
  ' "$work/globals"
}

# psql names only the line: the statement itself says which role it is about.
load_globals() {
  local number reason statement failed=0
  limited docker exec -i "$trial" psql -Xqd template1 -f - < "$work/globals" > /dev/null 2> "$work/errors" || return 1
  while IFS=: read -r number reason; do
    failed=$((failed + 1))
    [ "$globals_shown" = no ] || continue
    statement=$(without_value "$(global_statement "$number")")
    blocker - "$statement" "$reason" "$(statement_fix "$statement")"
  done < <(sed -nE 's/^psql:<stdin>:([0-9]+): ERROR: +/\1:/p' "$work/errors")
  globals_shown=yes
  # An error in another form than the one above must not get lost.
  [ "$(grep -c 'ERROR: ' "$work/errors")" = "$failed" ] || return 1
  mark_checked server
}

# REASON STATEMENT of an error: whether it only follows from another finding. Adds to followed of the caller.
follows() {
  local reason=$1 statement=$2 known
  # A missing library is a finding of the rules already.
  if [[ $reason == 'could not access file "'* ]]; then return 0; fi
  # pg_dump sets the owner right after it creates the object, so an object that is missing here has failed before.
  # What fails later with the same words only follows from that.
  if [[ $statement =~ $OWNER_STATEMENT && $reason != 'role "'* && $reason == *' does not exist' ]]; then
    followed+=("$reason")
    return 0
  fi
  # It comments only on what it creates too.
  if [[ $statement == 'COMMENT ON '* && $reason == *' does not exist'* ]]; then return 0; fi
  # Only the first half of the type could be created. Any other right can be on a function of the system that the new
  # version does not have.
  if [[ $statement =~ ^(COMMENT|(GRANT|REVOKE)\ .*)\ ON\ TYPE\  && $reason == 'type "'*'" is only a shell' ]]; then return 0; fi
  for known in "${followed[@]}"; do
    if [ "$known" = "$reason" ]; then return 0; fi
  done
  return 1
}

# One failed statement of the trial load. A message is the choice of code in the old database and can hold any words.
# Such code can add lines to what pg_restore prints but not take one away, and an error that it raises has a "CONTEXT:".
# So only an error with no such line and one "Command was:" ($4 is then 1:0) may be passed over, or one of an object that
# the old server lists as a part of an extension whose library is missing ($5 is then yes): that is a finding already.
failed_statement() {
  local database=$1 reason=$2 statement=$3 object=''
  if { [ "$4" = 1:0 ] && follows "$reason" "$statement"; } || [ "$5" = yes ]; then
    pass_over "$database" "$statement"
    return
  fi
  # After more than one "Command was:" it can be a mix of two statements.
  if [[ $4 == 1:* ]]; then object=$(created_object "$statement"); fi
  blocker "$database" "$statement" "$reason" "$(statement_fix "$statement")" "$object"
}

# Sets the name of the finding from a line of the caller's error, if it is the one that names the statement.
take_statement() {
  local line=$1
  [[ $wanted = 1 && $line =~ ^(CREATE|ALTER|GRANT|REVOKE|COMMENT|SET|UPDATE|SECURITY|DROP|INSERT)\  ]] || return 0
  # The connection string of a subscription may hold a password.
  line=${line%% CONNECTION *} wanted=0
  # This can be the rest of a quoted name: which quote opens a string is not known, so the first one ends it.
  if [ "$commands" -gt 1 ]; then line=${line%% TO \'*} line=${line%% TO E\'*} line=${line%%\'*}; fi
  line=$(without_value "$line")
  # The message and the statement may have a "Command was:" too, and which one is pg_restore's cannot be told:
  # the name then has what follows the first one and what follows the last one.
  if [ -z "$first" ]; then
    first=$line statement=$line
  elif [ "$line" != "$first" ]; then
    statement="${first:0:MAX_LENGTH/3} or ${line:0:MAX_LENGTH/3}"
  fi
}

# Sets member of the caller: whether the next error is about a part of an extension whose library is missing. pg_restore
# names the object by its OIDs in the old server, right before the first error about it. Text from the old database can
# only add such lines: with more than one it is not known which is real. With none the error is about the same object again.
find_member() {
  [ "$origins" -gt 0 ] || return 0
  member=no
  if [ "$origins" = 1 ]; then member=${members["$origin"]:-no}; fi
  origins=0
}

# "ERROR: reason" and what else the server says, then "Command was:" with the statement, which may start with lines that
# only set OIDs. Counts into failed of the caller; returns 1 when the time is up.
read_errors() {
  local database=$1 line message reason='' statement='' first='' wanted=0 commands=0 context=0 late=0 end
  local member=no origin='' origins=0
  local -a followed=()
  end=$((SECONDS + TRIAL_SECONDS))
  while IFS= read -r line; do
    if [ "$SECONDS" -ge "$end" ]; then late=1; break; fi
    line=${line:0:MAX_LINE}
    if [[ $line =~ ^pg_restore:\ error:\ could\ not\ execute\ query:\ ERROR:\ +(.*)$ ]]; then
      # Before failed_statement, which matches too.
      message=${BASH_REMATCH[1]}
      if [ -n "$reason" ]; then failed_statement "$database" "$reason" "$statement" "$commands:$context" "$member"; fi
      find_member
      # Never empty: an empty reason means that no statement has failed, and this one is counted.
      reason=${message:-its error message has no text on the first line}
      failed=$((failed + 1))
      statement='' first='' wanted=0 commands=0 context=0
      continue
    fi
    if [[ $line =~ $ORIGIN ]]; then origin=${BASH_REMATCH[1]} origins=$((origins + 1)); fi
    # The server's comes before the statement, whose own text may have such a line.
    [[ $commands != 0 || $line != CONTEXT:* ]] || context=1
    if [[ $line == 'Command was: '* ]]; then
      commands=$((commands + 1)) wanted=1 line=${line#Command was: }
    fi
    take_statement "$line"
  done < "$work/restore"
  if [ -n "$reason" ]; then failed_statement "$database" "$reason" "$statement" "$commands:$context" "$member"; fi
  return "$late"
}

try_schema() {
  local database=$1 failed=0 ignored into=template1
  local -a options=(--create) status
  # Only so it says which object an error is about: find_member. Not always, because it then also prints the name of each
  # object that is fine, and a name can hold lines that look like an error.
  if [ "${#members[@]}" -gt 0 ]; then options+=(--verbose); fi
  # --clean drops the database, so the load cannot start in it.
  case "$database" in
    template1) options+=(--clean --if-exists) into=postgres ;;
    postgres) options+=(--clean --if-exists) ;;
  esac
  # Not through a file: a schema holds the passwords of user mappings and subscriptions. A statement that fails still
  # reaches $work with its password; only this user can read that directory, and cleanup removes it.
  old "$database" pg_dump -w -Fc -E UTF8 --schema-only --binary-upgrade --no-tablespaces --lock-wait-timeout=10s < /dev/null 2> "$work/errors" |
    limited timeout --foreground "$TRIAL_SECONDS" docker exec -i "$trial" pg_restore "${options[@]}" -d "$into" > /dev/null 2> "$work/output" && status=(0 0) || status=("${PIPESTATUS[@]}")
  [ "${status[0]}" = 0 ] || return 1
  # Names of an SQL_ASCII database can be in any encoding.
  iconv -c -f UTF-8 -t UTF-8 "$work/output" > "$work/restore" || true
  read_errors "$database" || status[1]=124
  ignored=$(sed -nE 's/^pg_restore: warning: errors ignored on restore: ([0-9]+)$/\1/p' "$work/restore")
  # Anything but a load that ran to its end with every error understood: killed, out of memory, no such database.
  # Every error line counts: text can only add some, so an equal number means that none of them is forged.
  if ! { [ "${status[1]}" = 0 ] && [ "$failed" = 0 ]; } && ! { [ "${status[1]}" = 1 ] && [ "$failed" -gt 0 ] && [ "$ignored" = "$failed" ] &&
    [ "$(grep -c '^pg_restore: error: ' "$work/restore")" = "$failed" ]; }; then
    # Not the other lines: they are statements and may hold a password.
    { echo "its schema was not tried to the end (status ${status[1]}, 124: longer than $TRIAL_SECONDS s; at most $MAX_FILE_MB MB of messages are read):"
      grep -E '^pg_restore: (error|warning|detail|hint): ' "$work/restore" | tail -n 3 || true
    } > "$work/errors"
    return 1
  fi
}

# Sets settings: the names of the target and what each has after initdb. Before any schema is loaded: its code could change them.
read_settings() {
  # What start_trial and the connection set does not count.
  settings=$(docker exec -i -e PGCLIENTENCODING=UTF8 "$trial" psql -XqAtwd template1 -v ON_ERROR_STOP=1 -f - 2> "$work/errors" << 'SQL'
SELECT jsonb_object_agg(lower(name), coalesce(CASE WHEN source IN ('command line', 'client') THEN boot_val WHEN vartype = 'string' THEN reset_val ELSE current_setting(name) END, ''))
FROM pg_settings
SQL
  )
}

# The settings of the old server, once: they are the same for each database.
report_settings() {
  [ "$settings_shown" = no ] || return 0
  if ! { read_settings && report "$1" settings_sql; }; then
    local reason
    reason=$(< "$work/errors")
    echo "its settings could not be read: $reason" > "$work/errors"
    return 1
  fi
  settings_shown=yes
}

# The versions depend on the locale, so they are asked where the schema, with its own collations, has just been loaded.
read_icu() {
  icu=$(limited timeout --foreground 60 docker exec -i -e PGDATABASE="$1" -e PGCLIENTENCODING=UTF8 "$trial" psql -XqAtw -v ON_ERROR_STOP=1 -f - 2> "$work/errors" << 'SQL' | head -c "$MAX_ICU_BYTES"
SET search_path = pg_catalog;
SELECT coalesce(jsonb_object_agg(format('%I.%I', nspname, collname), pg_collation_actual_version(c.oid)), '{}')
FROM pg_collation c JOIN pg_namespace n ON n.oid = collnamespace WHERE collprovider = 'i'
SQL
  ) || {
    local reason
    reason=$(head -c "$MAX_LENGTH" "$work/errors")
    echo "its ICU collations could not be read; together they may have $MAX_ICU_BYTES bytes: $reason" > "$work/errors"
    return 1
  }
}

check_database() {
  local -A members=()
  icu='{}'
  about=database
  reached "$1" && report "$1" database_sql || return 1
  # pg_dump cannot reach such a name; it is a finding already.
  [[ $1 != *[$'\n\r']* ]] || return 0
  start_trial
  about=server reading=rest
  report_settings "$1" || return 1
  load_globals || return 1
  about=database
  try_schema "$1" || return 1
  read_icu "$1" && report "$1" collation_sql && report "$1" hints_sql || return 1
  docker rm -fv "$trial" > /dev/null
}

files() { docker exec "$reader" find "$1" -name "*$2" -printf '%P\n' | sed "s/\\$2\$//"; }

cleanup() {
  # A second Ctrl-C must not stop this halfway; setsid keeps it away from docker too.
  # Nor a terminal or a pipe that is closed by now.
  trap '' INT TERM HUP PIPE
  if [ -n "$shared" ] && [ "$work" = "$shared" ]; then show_messages || true; fi
  rm -rf "$work"
  [ -n "$reader" ] || return 0
  setsid docker rm -fv "$reader" "$trial" > /dev/null 2>&1 || true
  if [ -n "$(docker ps -aq --filter "name=^($reader|$trial)\$")" ]; then
    echo "Could not remove a container that may know the password: docker rm -f $reader $trial" >&2
  fi
}

# A command that fails ends this script with 1 as well, which would mean that the check has worked and found blockers.
finish() {
  local code=$?
  # With "||" a part that fails does not end it: the containers have to go in any case.
  cleanup || true
  if [ "$code" = 1 ] && [ "$answered" = no ]; then
    complain "The check broke off. (This answer is not complete: the upgrade must not start.)" || true
    exit 2
  fi
}

# The container that talks to the old server: psql and pg_dump of the new version, the PG* variables and their files.
start_reader() {
  local name value
  local -a options=()
  for name in PGSSLROOTCERT PGSSLCERT PGSSLKEY PGSSLCRL PGSSLCRLDIR PGPASSFILE PGSERVICEFILE; do
    value=${!name:-}
    if [ -n "$value" ] && [ "$value" != system ] && ! [[ $value == /* && -e $value ]]; then
      die "$name must be the full path of a file that exists: $value"
    fi
  done
  for name in $(compgen -e | grep -E '^PG[A-Z]+$' | grep -vx PGDATA); do
    options+=(-e "$name")
    # A certificate, a password file or the directory of the socket.
    if [[ ${!name} == /* && -e ${!name} ]]; then options+=(--mount "type=bind,src=${!name},dst=${!name},readonly"); fi
  done
  # --pull never: the image gets the password. setsid: a Ctrl-C while it starts would leave the container behind.
  setsid -w docker run -d --name "$reader" --pull never --init --network host --user "$(id -u):$(id -g)" --read-only --cap-drop ALL \
    --security-opt no-new-privileges "${options[@]}" --entrypoint sleep "$image" infinity > /dev/null || die "Cannot start $image."
}

# What the first step had to say, which would have broken the line that is waiting on the terminal.
show_messages() {
  local line
  [ -e "$shared/messages" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do complain "$line"; done < "$shared/messages"
  rm -f "$shared/messages"
}

# What the summary calls a key of listed. In quotes if it could look like the line of the server or a line with other cells.
summary_name() {
  local name
  if [ "$1" = server ]; then printf server; return; fi
  name=$(clean "${1#*=}")
  if [[ $name = server || ! $name =~ ^[[:alnum:]_.-]+$ ]]; then name="\"$name\""; fi
  if [[ $1 == '!'* ]] || has_unseen "$1"; then name+=" $UNSEEN_NOTE"; fi
  printf '%s' "$name"
}

# VERSION and a key of listed: sets cell, what is known about that step. Only what was tried to the end is ready. One that
# accepts no connections is not tried, but its blocker is known.
set_cell() {
  local count=${stops["$1 $2"]:-0} tried=${checked["$2"]:-}
  if [ "$1" != "$TARGET" ]; then tried=${checked_earlier["$2"]:-}; fi
  if [ -z "$tried" ] && { [ "$count" = 0 ] || [ "${listed["$2"]}" = open ]; }; then
    cell="not checked"
  elif [ "$count" -gt 1 ]; then
    cell="$count blockers"
  elif [ "$count" = 1 ]; then
    cell="1 blocker"
  elif [ -n "${unsure["$1 $2"]:-}" ]; then
    cell="not checked"
  else
    cell=ready
  fi
}

# One line of the summary: MARK NAME CELL...
summary_line() {
  local row=$1 column=0 width number=0 at cell
  [ -z "$1" ] || column=1
  read_width
  if [ -n "$2" ]; then place 2 "$2"; fi
  for cell in "${@:3}"; do
    at=${CELLS_AT[number]}
    if [ "$width" -lt "$CELLS_ROOM" ]; then at=${CELLS_AT[0]}; fi
    place "$at" "$cell"
    number=$((number + 1))
  done
  printf '%s\n' "${row//$'\1'/}"
}

# For a terminal: what stands in the way of each step, a line for each database. Sets to_fix, the names of those with a blocker.
summary() {
  local entry name version cell mark
  local -a versions=(16 18) cells
  if [ "$mode" = alone ]; then versions=("$TARGET"); fi
  summary_line "" "" "${versions[@]}"
  for entry in "${order[@]}"; do
    name=$(summary_name "$entry") cells=() mark="$green✓$reset"
    for version in "${versions[@]}"; do
      set_cell "$version" "$entry"
      cells+=("$cell")
      if [ "$cell" = "not checked" ]; then mark="$yellow?$reset"; fi
    done
    if [ -n "${stops["16 $entry"]:-}${stops["$TARGET $entry"]:-}" ]; then
      mark="$red✗$reset"
      to_fix+=("$name")
    fi
    summary_line "$mark" "$name" "${cells[@]}"
  done
}

# The names of to_fix in one text.
names_to_fix() {
  local names more=$((${#to_fix[@]} - MAX_NAMED))
  printf -v names '%s, ' "${to_fix[@]:0:MAX_NAMED}"
  names=${names%, }
  if [ "$more" -gt 0 ]; then names+=" and $more more"; fi
  printf '%s' "$names"
}

# The end of the report and the exit code. $1 is the number of databases that could not be checked.
answer() {
  local what="the upgrade"
  local -a to_fix=()
  if [ "$screen" = yes ]; then
    if [ $((blocks + actions + $1)) -gt 0 ]; then echo; fi
    summary
    echo
    say "$blocks BLOCKS (✗), $actions ACTION (!)"
  else
    echo "$blocks BLOCKS, $actions ACTION"
  fi
  if [ "$mode" = without_first ]; then
    say "The step to 16 was not checked: its image is not on this machine. Get it and run this again:"
    say "docker pull $BINARIES_16"
  fi
  [ "$1" -eq 0 ] || die "$1 database(s) could not be checked to the end."
  [ "$first_code" -eq 0 ] || die "The step to 16 could not be checked to the end."
  if [ "$blocks" -gt 0 ]; then
    if [ "$screen" = yes ]; then
      say "The upgrade must not start. Fix the blockers of $(names_to_fix), and run this again."
    else
      say "The upgrade must not start. Fix the blockers and run this again."
    fi
    answered=yes
    exit 1
  fi
  if [ "$screen" = yes ] && [ "$mode" = without_first ]; then what="the step to $TARGET"; fi
  if [ "$actions" -gt 0 ]; then
    say "Nothing that was found stops $what. The ACTION lines are the work that is left, before or after it."
  else
    say "Nothing that was found stops $what, and no work is left."
  fi
}

# Reads all databases but template0 into order and listed of the caller. The key is "=" and the name. psql drops bytes that
# are not UTF-8, and what is left can be the name of another database: such a one has "!" and a number before that.
list_databases() {
  local database state bytes entry
  query "$1" > "$work/databases" 2> "$work/errors" << 'SQL' || die "Cannot list the databases: $(< "$work/errors")"
SELECT datname, CASE WHEN datallowconn AND datconnlimit <> -2 THEN 'open' ELSE 'closed' END, octet_length(textsend(datname::text))
FROM pg_database WHERE datname <> 'template0' ORDER BY datname
SQL
  while IFS= read -r -d '' database && IFS= read -r -d '' state && IFS= read -r -d '' bytes; do
    entry="=$database"
    if [ "$(LC_ALL=C; printf '%s' "${#database}")" != "$bytes" ]; then entry="!${#order[@]}$entry"; fi
    order+=("$entry")
    listed["$entry"]=$state
  done < "$work/databases"
}

is_reachable() {
  [[ $1 == '!'* ]] || return 0
  echo "its name has bytes that are not UTF-8, so it cannot be opened from here. Rename it." > "$work/errors"
  return 1
}

# Checks those that accept connections and counts into unread of the caller.
check_databases() {
  local entry database name failed
  for entry in "${order[@]}"; do
    [ "${listed["$entry"]}" = open ] && [ "$entry" != server ] || continue
    database=${entry#*=}
    failed=no
    if is_reachable "$entry" && check_database "$database"; then
      mark_checked "=$database"
    else
      name=$(clean "$database")
      if has_unseen "$database"; then name+=" $UNSEEN_NOTE"; fi
      if [ "$mode" = first ] || [ "$mode" = second ]; then name+=", step to $TARGET"; fi
      warn "NOT CHECKED: database $name: $(< "$work/errors")"
      failed=yes
    fi
    if [ "$mode" = second ] && [ -z "${checked_earlier["$entry"]:-}" ]; then failed=yes; fi
    if [ "$failed" = yes ]; then unread=$((unread + 1)); fi
  done
}

# Starts the reader, looks at what the image has and makes sure that the server is the right one. Sets TARGET and preload.
connect() {
  local version creator standby
  start_reader
  TARGET=$(docker exec "$reader" printenv PG_MAJOR) || true
  [[ $TARGET =~ ^(16|18)$ ]] || die "The target image is not PostgreSQL 16 or 18."
  extensions=$(files "/usr/share/postgresql/$TARGET/extension" .control) || die "The target image is not one of the Debian based ones."
  libraries=$(files "/usr/lib/postgresql/$TARGET/lib" .so) || die "The target image is not one of the Debian based ones."
  glibc=$(docker exec "$reader" getconf GNU_LIBC_VERSION) || die "The target image is not one of the Debian based ones."
  glibc=${glibc#glibc }

  query "$1" > "$work/rows" 2> "$work/errors" << 'SQL' || die "Cannot connect: $(< "$work/errors")"
SELECT current_setting('server_version_num')::int / 10000, oid = 10, pg_is_in_recovery(), (SELECT rolname FROM pg_roles WHERE oid = 10)
FROM pg_roles WHERE rolname = current_user
SQL
  { IFS= read -r -d '' version && IFS= read -r -d '' creator && IFS= read -r -d '' standby && IFS= read -r -d '' installer; } < "$work/rows"
  [ "$version" = "$SOURCE" ] || die "The server is PostgreSQL $version, the rules here are for $SOURCE."
  [ "$creator" = t ] || die "Connect as $installer, the role that created the server: pg_upgrade accepts no other."
  [ "$standby" = f ] || die "This is a standby. It does not show prepared transactions and slots: connect to the primary."
  query "$1" > "$work/rows" 2> "$work/errors" << 'SQL' || die "Cannot read the settings: $(< "$work/errors")"
SELECT string_agg(name, ',') FROM unnest(string_to_array(replace(current_setting('shared_preload_libraries'), ' ', ''), ',')) name
WHERE name = ANY (string_to_array(:'libraries', E'\n'))
SQL
  IFS= read -r -d '' preload < "$work/rows"
}

# Adds what only the first step has found, after everything of the second is shown.
show_rest() {
  local level scope where name reason fix object key same step also=''
  mode=shown
  while IFS= read -r -d '' level && IFS= read -r -d '' scope && IFS= read -r -d '' where && IFS= read -r -d '' name &&
    IFS= read -r -d '' reason && IFS= read -r -d '' fix && IFS= read -r -d '' object; do
    [ "$level" != PASSED ] || continue
    set_key "$level" "$scope" "$where" "$name" "$reason"
    if [ "$level" = ACTION ]; then
      [ -z "${shown["$key"]:-}" ] || continue
      step=", for the step to 16"
      if [ "$scope" = always ]; then step=''; elif [ -n "${checked["$scope"]:-}" ]; then step=", only for the step to 16"; fi
    else
      # The same object can also stand there with a reason of 18 alone.
      [ -z "${told["$key"]:-}${told["$same"]:-}" ] || continue
      step=", stops the step to 16"
      if [ -z "${shown["$key"]:-}${passed["$key"]:-}" ] && [ -n "${checked["$scope"]:-}" ]; then step+=", going straight to 18 avoids it"; fi
    fi
    count_and_show "$where" "$name" "$reason" "$fix" "$object"
  done < "$shared/found"
}

# What the first step has left in $shared, for the second one.
read_first() {
  local level scope where name reason fix object key same before
  while IFS= read -r -d '' level && IFS= read -r -d '' scope && IFS= read -r -d '' where && IFS= read -r -d '' name &&
    IFS= read -r -d '' reason && IFS= read -r -d '' fix && IFS= read -r -d '' object; do
    if [ "$level" = PASSED ]; then
      set_key BLOCKS "$scope" "$where" "$name" ""
      passed_earlier["$key"]=yes
      continue
    fi
    set_key "$level" "$scope" "$where" "$name" "$reason"
    before=${earlier["$key"]:-}
    if [ "${#before}" -lt "$MAX_LENGTH" ]; then earlier["$key"]="$before${before:+; }$reason"; fi
    earlier["$same"]=yes
  done < "$shared/found"
  while IFS= read -r -d '' scope; do checked_earlier["$scope"]=yes; done < "$shared/checked"
}

# Where the list begins on the terminal.
begin_list() {
  begun=yes
  case "$mode" in
    first) ;;
    second)
      read_first
      if [ "$screen" = yes ]; then printf '\e[%dA\e[J' "$waiting_lines"; fi
      show_messages
      ;;
    *)
      if [ "$screen" = yes ]; then
        say "Upgrade check: PostgreSQL $SOURCE → $TARGET"
        echo
      fi
      ;;
  esac
}

# Checks the one step to $image. mode: "first" hands its findings over in $shared, "second" shows them joined with its
# own and then is "shown". "alone" and "without_first" know nothing of another step.
check_step() {
  local first=${PGDATABASE:-postgres} preload unread=0
  local about=server reading=cluster
  local -A checked=() checked_earlier=() earlier=() shown=() told=() passed=() passed_earlier=()
  # For the summary. The keys are scopes, with the version before them in stops and unsure.
  local -a order=()
  local -A listed=() stops=() unsure=()
  blocks=0 actions=0 globals_shown=no settings_shown=no icu='{}' settings='{}'
  # Names that are known before the containers exist: an interrupted "docker run" does not tell its id.
  reader=check-upgrade-$1-reader
  trial=check-upgrade-$1-trial
  connect "$first"
  begin_list
  list_databases "$first"
  about=server reading=cluster
  report "$first" cluster_sql || die "Cannot read the server: $(< "$work/errors")"
  old "$first" pg_dumpall -w --globals-only --binary-upgrade --no-role-passwords --no-tablespaces < /dev/null > "$work/globals" 2> "$work/errors" ||
    die "Cannot read the roles: $(< "$work/errors")"
  check_databases
  case "$mode" in
    first) exit $((unread > 0 ? 2 : 0)) ;;
    second) show_rest ;;
  esac
  answer "$unread"
}

# check_step in a subshell, with a directory and containers of its own that are gone when it ends. Sets code. A job in a
# process group of its own: bash runs the trap of this script at once while it waits for a job, and the trap ends the group.
# The group is not the one of the terminal, and nothing here reads from that.
run_step() {
  set -m
  (
    set +m
    mode=$1 image=$2
    # Here and not for the function: on a signal this script would then read the file while it writes to it.
    if [ "$mode" = first ]; then exec 2> "$shared/messages"; fi
    work=$shared/$3
    trap finish EXIT
    trap 'exit 130' INT TERM HUP
    # After "stty tostop" a terminal stops each job that writes to it, for good.
    trap '' TTOU
    mkdir "$work"
    check_step "${shared##*/}-$3"
  ) &
  job=$!
  set +m
  code=0
  wait "$job" || code=$?
  job=''
}

# The job removes its own containers, so this waits for it. INT for each signal: after a TERM bash prints the command that it ended.
stop() {
  trap '' INT TERM HUP
  if [ -n "$job" ]; then
    kill -INT -- "-$job" 2> /dev/null || true
    wait "$job" || true
  fi
  exit 130
}

# The line stays until the list begins: the findings of the first step have to wait for the second.
say_waiting() {
  local width row='' column=0 breaks
  say "Upgrade check: PostgreSQL $SOURCE → 16 → 18"
  echo
  read_width
  place 0 "Checking the step to 16 first, the list comes after it"
  printf '%s\n' "$row"
  breaks=${row//[!$'\n']/}
  waiting_lines=$((${#breaks} + 1))
}

check_both_steps() {
  local code
  if [ "$screen" = yes ]; then say_waiting; fi
  : > "$shared/found"
  : > "$shared/checked"
  run_step first "$BINARIES_16" 16
  first_code=$code
  run_step second "$image" 18
  answered=yes
  exit "$code"
}

main() {
  mode=alone begun=no answered=no first_code=0 waiting_lines=0 shared="" reader="" trial="" job=""
  export LC_ALL=C.UTF-8 PGAPPNAME=check-upgrade PGCONNECT_TIMEOUT=${PGCONNECT_TIMEOUT:-10} PGCLIENTENCODING=UTF8
  export PGOPTIONS="${PGOPTIONS:-} -c default_transaction_read_only=on"
  [[ $TRIAL_SECONDS =~ ^[1-9][0-9]*$ ]] || die "TRIAL_SECONDS must be a whole number of seconds: $TRIAL_SECONDS"
  work=$(mktemp -d) || die "Cannot create a temporary directory."
  trap finish EXIT
  trap stop INT TERM HUP
  image=${1:-}
  if [ -z "$image" ]; then
    image=$(sed -n 's/^ *image: \(psql-cluster:.*\)/\1/p' "$(dirname "$0")/../../compose.yaml")
    require_target "$image"
    if docker image inspect "$BINARIES_16" > /dev/null 2>&1; then
      shared=$work
      check_both_steps
    fi
    mode=without_first
  fi
  check_step "${work##*/}"
}

main "$@"
