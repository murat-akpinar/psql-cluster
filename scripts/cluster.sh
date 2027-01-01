#!/usr/bin/env bash
# A menu for the scripts in this directory. It starts them unchanged, and asks first where a script writes without asking.
set -euo pipefail
cd "$(dirname "$0")/.."

blue="" bold="" reset=""
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  blue=$'\e[36m' bold=$'\e[1m' reset=$'\e[0m'
fi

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

choices() {
  cat << CHOICES

${bold}This node${reset} (settings: ${COMPOSE_ENV_FILES:-.env})
  1  Cluster status                      any node
  2  Test the access rules               the primary's node
  3  Update this node                    one node at a time, the primary last
${bold}Setup${reset}
  4  Create secrets and certificates     one machine, once .env has the addresses
${bold}Major upgrade, PostgreSQL 14 to 18${reset}
  5  Check the old server (read-only)    needs PGHOST, PGUSER and PGPASSWORD
  6  Rehearse it in throwaway containers needs the image of compose.yaml here
${bold}Lab only${reset}
  7  Create secrets and certificates     for the three nodes on this machine
  8  Test a failover                     kills the primary of the lab
  q  Quit
CHOICES
}

status() {
  local code=0
  docker compose exec -T db patronictl list main < /dev/null || code=$?
  docker compose exec -T db cluster.py healthy < /dev/null || code=$?
  return "$code"
}

run() {
  local code=0
  "$@" || code=$?
  if [ "$code" = 0 ]; then echo "Done."; else echo "Failed: exit code $code." >&2; fi
}

confirm() {
  local answer=""
  read -r -p "$1 [y/N] " answer || true
  [ "$answer" = y ] || { echo "Nothing was done."; return 1; }
}

secrets_question="Create what is missing of .env and certs/ for the addresses in"

logo
while true; do
  choices
  read -r -p "Choice: " choice || { echo; exit 0; }
  case "$choice" in
    1) run status ;;
    2)
      if confirm "Create the role and database access_check on the running cluster, and drop them at the end?"; then
        run scripts/check-access.sh
      fi ;;
    3) run scripts/update-node.sh ;;
    4)
      # Without .env the certificates would be for the example addresses, and a later run keeps them.
      if [ ! -f .env ]; then
        echo "There is no .env. Copy .env.example to .env and fill in the addresses first." >&2
      elif confirm "$secrets_question .env?"; then
        run scripts/init-secrets.sh
      fi ;;
    5) run scripts/update/check-upgrade.sh ;;
    6) run scripts/update/test-upgrade.sh ;;
    7) if confirm "$secrets_question lab/common.env?"; then run scripts/init-secrets.sh lab/common.env; fi ;;
    8) run scripts/check-failover.sh ;;
    q) exit 0 ;;
    *) echo "There is no such choice." >&2 ;;
  esac
done
