#!/bin/sh
# Prints a git tree id for the working tree as it is right now:
# tracked and untracked files, .gitignore respected.
# Touches neither the real index nor HEAD. Works in a repo with no commits.
# Usage:  BEFORE=$(snap.sh) ... AFTER=$(snap.sh); git diff --stat "$BEFORE" "$AFTER"
set -eu
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
idx=$(git rev-parse --git-path index)
if [ -f "$idx" ]; then cp "$idx" "$tmp"; else rm -f "$tmp"; fi
GIT_INDEX_FILE="$tmp" git add -A
GIT_INDEX_FILE="$tmp" git write-tree
