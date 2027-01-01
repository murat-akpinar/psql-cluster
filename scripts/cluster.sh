#!/usr/bin/env bash
# A menu for the scripts in this directory. It starts them unchanged, and asks first where a script writes without asking.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/drop-typed.sh
. scripts/drop-typed.sh

blue="" bold="" dim="" red="" green="" reset=""
if [ -t 1 ] && [ -t 2 ] && [ -z "${NO_COLOR:-}" ]; then
  blue=$'\e[36m' bold=$'\e[1m' dim=$'\e[2m' red=$'\e[31m' green=$'\e[32m' reset=$'\e[0m'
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

# Also inside: ending the client alone leaves the command running in the container. --foreground: Ctrl-C reaches it.
ask_db() { timeout --foreground -k 2 10 docker compose exec -T db timeout -k 1 8 "$@" < /dev/null; }
printable() { stdbuf -o0 head -c 20000 | LC_ALL=C tr -cd '\11\12\40-\176'; }

# A name comes from the cluster: nothing but a plain one may reach the terminal.
plain() { if [[ $1 =~ ^[A-Za-z0-9_-]{1,9}$ ]]; then echo "$1"; else echo unknown; fi; }

frame() {
  local answer code=0 node primary color=$red text
  [ "$terminal" = no ] || printf 'Asking the cluster...'
  answer=$(ask_db sh -c \
    'printenv NODE_NAME; patronictl list main -f tsv; cluster.py healthy' 2> /dev/null) || code=$?
  [ "$terminal" = no ] || printf '\r\e[K'
  if [ -z "$answer" ]; then
    text="not reachable"
  else
    node=$(plain "${answer%%$'\n'*}")
    primary=$(plain "$(awk -F '\t' '$4 == "Leader" { print $2 }' <<< "$answer")")
    text="not healthy"
    if [ "$code" = 0 ]; then text=healthy color=$green; fi
    text=$(printf '%-14s primary %-8s this node: %s' "$text" "$primary" "$node")
  fi
  printf '\n%s╭─ psql-cluster ─────────────────────────────────────────╮%s\n' "$blue" "$reset"
  printf '%s│%s  %s●%s %-52s%s│%s\n' "$blue" "$reset" "$color" "$reset" "$text" "$blue" "$reset"
  printf '%s╰────────────────────────────────────────────────────────╯%s\n' "$blue" "$reset"
}

heading() { printf '%s%s%s%s %s%s%s\n' "$bold" "$blue" "$1" "$reset" "$dim" "${2:-}" "$reset"; }
choice() { printf '  %s%s%s  %-35s %s%s%s\n' "$bold" "$1" "$reset" "$2" "${4:-$dim}" "$3" "$reset"; }

choices() {
  heading "THIS NODE" "${COMPOSE_ENV_FILES:-.env}"
  choice 1 "Cluster status" "any node"
  choice 2 "Test the access rules" "the primary's node"
  choice 3 "Update this node" "one at a time, the primary last"
  heading "SETUP"
  choice 4 "Create secrets and certificates" "one machine, after .env is filled in"
  heading "MAJOR UPGRADE" "PostgreSQL 14 to 18"
  choice 5 "Check the old server" "read-only; PGHOST, PGUSER, PGPASSWORD"
  choice 6 "Rehearse it in throwaway containers" "needs the image of compose.yaml"
  heading "LAB ONLY"
  choice 7 "Create secrets and certificates" "three nodes on this machine"
  choice 8 "Test a failover" "⚠ kills the primary of the lab" "$red"
  choice q "Quit" ""
}

status() {
  local code=0
  ask_db patronictl list main 2>&1 | printable || code=$?
  ask_db cluster.py healthy 2>&1 | printable || code=$?
  return "$code"
}

run() {
  local code=0
  "$@" || code=$?
  if [ "$code" = 0 ]; then echo "$green✓ Done.$reset"; else echo "$red✗ Failed: exit code $code.$reset" >&2; fi
}

confirm() {
  local answer=""
  drop_typed
  read -r -p "$1 [y/N] " answer || true
  [ "$answer" = y ] || { echo "Nothing was done."; return 1; }
}

secrets_question="Create what is missing of .env and certs/ for the addresses in"

# The result stays on the screen until it was read.
pause() {
  [ "$terminal" = yes ] || return 0
  # Enter pressed while the script was running would clear its result unread.
  drop_typed
  read -r -p "${dim}Enter: back to the menu$reset" || { echo; exit 0; }
  printf '\e[H\e[2J'
  if logo_fits; then logo; fi
}

if logo_fits; then logo; fi
while true; do
  frame
  choices
  read -r -p "${bold}Choice ›$reset " choice || { echo; exit 0; }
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
  pause
done
