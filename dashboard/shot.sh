#!/bin/bash
# Screenshot a dashboard with a one-shot headless run of Chrome (separate temp profile, no window, exits at once;
# never touches a browser you have open).
#   dashboard/shot.sh <file-url> <out.png> [W,H]      CHROME=/path/to/chrome overrides the binary
set -euo pipefail
umask 077  # screenshots of the work log are owner-only
BIN="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
[ $# -ge 2 ] || { sed -n '2,5p' "$0"; exit 2; }
D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
"$BIN" --headless=new --disable-gpu --hide-scrollbars --user-data-dir="$D" \
  --window-size="${3:-1440,2400}" --virtual-time-budget=4000 --screenshot="$2" "$1" >/dev/null 2>&1
ls -la "$2"
