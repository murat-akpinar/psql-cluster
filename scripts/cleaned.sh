# shellcheck shell=bash
# Sourced. Text of the cluster, etcd or Docker must not control the terminal.
output_limit=20000
# cleaned COMMAND...
# Its output and errors, at most output_limit bytes, line by line as they come, without control characters. Keeps its exit code.
# Nor what turns the reading direction, breaks a line or is invisible: a log line could look like another one.
# One pass keeps whole UTF-8 characters and drops every other byte: removing bytes first could join two halves of a C1 one.
cleaned() {
  "$@" 2>&1 | stdbuf -o0 head -c "$output_limit" | LC_ALL=C sed -uE \
    -e 's/([\t -~]|\xc2[\xa0-\xbf]|[\xc3-\xdf][\x80-\xbf]|\xe0[\xa0-\xbf][\x80-\xbf]|[\xe1-\xef][\x80-\xbf]{2}|\xf0[\x90-\xbf][\x80-\xbf]{2}|[\xf1-\xf3][\x80-\xbf]{3}|\xf4[\x80-\x8f][\x80-\xbf]{2})|./\1/g' \
    -e 's/\xd8\x9c|\xe2\x80[\x8b-\x8f\xa8-\xae]|\xe2\x81[\xa0-\xaf]|\xef\xbb\xbf//g'
}
