# shellcheck shell=bash
# Sourced. Text of the cluster, etcd or Docker must not control the terminal.
output_limit=20000
# For sed in the C locale, on valid UTF-8: removes what turns the reading direction, breaks a line or is invisible. That is
# U+2028, U+2029 and what Unicode calls Default_Ignorable_Code_Point.
unseen='s/\xc2\xad|\xcd\x8f|\xd8\x9c|\xe1(\x85[\x9f\xa0]|\x9e[\xb4\xb5]|\xa0[\x8b-\x8f])|\xe2\x80[\x8b-\x8f\xa8-\xae]|\xe2\x81[\xa0-\xaf]|\xe3\x85\xa4'
unseen+='|\xef(\xb8[\x80-\x8f]|\xbb\xbf|\xbe\xa0|\xbf[\xb0-\xbb])|\xf0(\x9b\xb2[\xa0-\xa3]|\x9d\x85[\xb3-\xba])|\xf3\xa0..//g'
# cleaned COMMAND...
# Its output and errors, at most output_limit bytes, line by line as they come, without control characters. Keeps its exit code.
# Nor what turns the reading direction, breaks a line or is invisible: a log line could look like another one.
# One pass keeps whole UTF-8 characters and drops every other byte: removing bytes first could join two halves of a C1 one.
cleaned() {
  "$@" 2>&1 | stdbuf -o0 head -c "$output_limit" | LC_ALL=C sed -uE \
    -e 's/([\t -~]|\xc2[\xa0-\xbf]|[\xc3-\xdf][\x80-\xbf]|\xe0[\xa0-\xbf][\x80-\xbf]|[\xe1-\xef][\x80-\xbf]{2}|\xf0[\x90-\xbf][\x80-\xbf]{2}|[\xf1-\xf3][\x80-\xbf]{3}|\xf4[\x80-\x8f][\x80-\xbf]{2})|./\1/g' \
    -e "$unseen"
}
