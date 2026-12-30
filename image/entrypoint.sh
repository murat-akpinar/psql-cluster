#!/bin/bash
# Fills ${VAR} in the Patroni template; an unset variable stops the start.
set -euo pipefail
umask 077
mkdir -p "$(dirname "$PGDATA")"
python3 -c 'import os, string, sys; sys.stdout.write(string.Template(sys.stdin.read()).substitute(os.environ))' \
  < /etc/patroni/patroni.yml.tmpl > "$PATRONICTL_CONFIG_FILE"
exec patroni "$PATRONICTL_CONFIG_FILE"
