#!/usr/bin/env bash
set -u
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/ork-live.XXXXXX") || exit 2
export ORK_LIVE_TMP="$tmp"
cleanup() {
    python3 -I "$here/scenarios.py" --cleanup "$tmp"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
python3 -I "$here/scenarios.py" "$@"
