# shellcheck shell=bash
# Sourced. What was typed before a question was on the screen must not answer it, e.g. a y during a build.
# Only a terminal is emptied: an answer from a pipe or a file is meant for the question. Takes the descriptor, 0 if none.
drop_typed() {
  local from=${1:-0}
  [ -t "$from" ] || return 0
  # Half a second, so that a busy machine does not take a full terminal for an empty one.
  while read -r -s -t 0.5 -n 1000 -u "$from" _; do :; done
}
