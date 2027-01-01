# shellcheck shell=bash
# Sourced. What was typed before a question was on the screen must not answer it, e.g. a y during a build.
# Only a terminal is emptied: an answer from a pipe or a file is meant for the question. Takes the descriptor, 0 if none.
drop_typed() {
  local from=${1:-0}
  [ -t "$from" ] || return 0
  # Half a second, so that a busy machine does not take a full terminal for an empty one.
  while read -r -s -t 0.5 -n 1000 -u "$from" _; do :; done
}

# Set here, so that a variable of the environment answers nothing: only the --yes of a script changes it.
assume_yes=no

# confirm QUESTION [DESCRIPTOR]: returns 0 only for y, or if assume_yes is yes. What a no means, the caller says.
confirm() {
  local from=${2:-0} answer="" prompt=""
  [ "$assume_yes" != yes ] || return 0
  drop_typed "$from"
  # Who reads line by line from a pipe, like the menu, would hold back a prompt without a line end.
  if [ -t 2 ]; then prompt="$1 [y/N] "; else echo "$1 [y/N]" >&2; fi
  read -r -u "$from" -p "$prompt" answer || true
  [ "$answer" = y ]
}
