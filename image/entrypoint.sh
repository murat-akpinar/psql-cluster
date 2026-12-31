#!/bin/bash
# Fills ${VAR} in the Patroni template; an unset variable stops the start.
set -euo pipefail
umask 077
# Patroni knows of a restore only until it is restarted; then it would replay past the target without a word.
# Both are gone once a restore has finished, and a replica cloned from the repository has no target.
if [ -e "$PGDATA/recovery.signal" ] && grep -q '^recovery_target' "$PGDATA/postgresql.auto.conf"; then
  echo "The restore was interrupted and cannot go on: start again with a new COMPOSE_PROJECT_NAME (docs/OPERASYON.md)" >&2
  exit 1
fi
mkdir -p "$(dirname "$PGDATA")"
python3 -c 'import os, string, sys; sys.stdout.write(string.Template(sys.stdin.read()).substitute(os.environ))' \
  < /etc/patroni/patroni.yml.tmpl > "$PATRONICTL_CONFIG_FILE"
exec patroni "$PATRONICTL_CONFIG_FILE"
