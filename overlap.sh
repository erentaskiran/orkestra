#!/usr/bin/env bash
# Fails when two briefs claim the same file.
# Usage, from REPO:  overlap.sh <brief> <brief> [...]
#
# Reads the EDIT: and CREATE: lines of each brief (comma separated; a trailing
# :lines range is dropped; "none" is skipped) and matches every entry the way
# git matches a pathspec: a file, a directory, or a glob in which * also
# crosses "/". A path that does not exist yet counts as a file, so
# "CREATE: src/x/New.ts" in one brief collides with "EDIT: src/x/*" in another.
#
# Blind spots: two globs that meet only in a file neither brief names, and
# files a command rewrites by itself (a lockfile after an install).
#
# Exit 0 = disjoint, 1 = overlap (pairs and paths printed), 2 = bad input.
# Touches neither the real index nor HEAD.
set -euo pipefail

[ "$#" -ge 2 ] || { echo "usage: overlap.sh <brief> <brief> [...]" >&2; exit 2; }

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

idx=$(git rev-parse --git-path index)
prefix=$(git rev-parse --show-prefix)
export GIT_INDEX_FILE="$tmp/index"
if [ -f "$idx" ]; then cp "$idx" "$GIT_INDEX_FILE"; fi
git add -A
empty=$(git hash-object -w --stdin </dev/null)

entries() {
  { grep -E '^(EDIT|CREATE):' "$1" || true; } |
    sed -E 's/^(EDIT|CREATE):[[:space:]]*//' |
    tr ',' '\n' |
    sed -E 's/^[[:space:]`]+//; s/[[:space:]`]+$//; s/:[0-9]+(-[0-9]+)?$//' |
    { grep -vxE '|none' || true; }
}

rc=0
n=0
for brief in "$@"; do
  [ -f "$brief" ] || { echo "overlap.sh: no such brief: $brief" >&2; exit 2; }
  n=$((n + 1))
  entries "$brief" >"$tmp/e.$n"
  [ -s "$tmp/e.$n" ] || { echo "overlap.sh: no EDIT or CREATE path in $brief" >&2; exit 2; }
  while IFS= read -r e; do
    case $e in
      /* | ../* | */../*) echo "overlap.sh: path must be relative to REPO: $e ($brief)" >&2; exit 2 ;;
      *'*'* | *'?'*) continue ;;
    esac
    # A path no file matches yet is registered as an empty file, so the
    # other briefs' directories and globs can match it.
    if [ -z "$(git ls-files -- "$e" | head -n 1)" ]; then
      case $e in */) p="${e}.orkestra-new" ;; *) p=$e ;; esac
      if ! git update-index --add --cacheinfo "100644,$empty,$prefix$p" 2>/dev/null; then
        echo "OVERLAP $(basename "$brief"): $e is a file in one brief and a directory in another"
        rc=1
      fi
    fi
  done <"$tmp/e.$n"
done

i=0
for brief in "$@"; do
  i=$((i + 1))
  specs=()
  while IFS= read -r line; do specs+=("$line"); done <"$tmp/e.$i"  # bash 3.2 (macOS) has no mapfile
  git ls-files -- "${specs[@]}" | sort -u >"$tmp/f.$i"
done

i=0
for a in "$@"; do
  i=$((i + 1))
  j=0
  for b in "$@"; do
    j=$((j + 1))
    [ "$j" -gt "$i" ] || continue
    shared=$(comm -12 "$tmp/f.$i" "$tmp/f.$j")
    if [ -n "$shared" ]; then
      echo "OVERLAP $(basename "$a") $(basename "$b")"
      printf '%s\n' "$shared" | sed 's/^/  /'
      rc=1
    fi
  done
done

[ "$rc" -eq 0 ] && echo "OK: $n briefs, no shared path"
exit "$rc"
