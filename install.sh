#!/usr/bin/env bash
# Install orkestra as an agent skill by linking this checkout into skill directories.
#
#   ./install.sh                 link into ~/.claude/skills (Claude Code, T3 Code)
#   ./install.sh --all           also ~/.agents/skills and ~/.codex/skills when they exist
#   ./install.sh --dir <path>    link into a skill directory of your choice (repeatable)
#   ./install.sh --check         only check requirements, change nothing
#   ./install.sh --uninstall     remove the links this script made
#
# A link, not a copy: `git pull` in this checkout updates the installed skill.
# An existing real directory named orkestra is never replaced.
set -euo pipefail

SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
dirs=()
mode=install

while [ $# -gt 0 ]; do
  case $1 in
    --all) dirs+=("$HOME/.claude/skills")
           for d in "$HOME/.agents/skills" "$HOME/.codex/skills"; do [ -d "$d" ] && dirs+=("$d"); done ;;
    --dir) shift; dirs+=("${1:?--dir needs a path}") ;;
    --check) mode=check ;;
    --uninstall) mode=uninstall ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
[ ${#dirs[@]} -gt 0 ] || dirs=("$HOME/.claude/skills")

fail=0
need() { # name, command, required?
  if eval "$2" >/dev/null 2>&1; then echo "ok    $1"
  elif [ "$3" = yes ]; then echo "MISS  $1 (required)"; fail=1
  else echo "warn  $1 (optional: $4)"; fi
}
if [ "$mode" != uninstall ]; then
need "python3 >= 3.10" 'python3 -c "import sys; assert sys.version_info >= (3, 10)"' yes
need "git >= 2.17 (worktree remove)" 'out=$(git worktree remove -h 2>&1 || true); printf "%s\n" "$out" | grep -q "worktree remove"' yes
need "sqlite3 module" 'python3 -c "import sqlite3"' yes
need "gh, logged in" 'gh auth status' no "without it ork merges locally instead of through GitHub PRs"
[ "$mode" = check ] && exit $fail
[ $fail -eq 0 ] || { echo "fix the required items above first" >&2; exit 1; }
fi

for d in "${dirs[@]}"; do
  target="$d/orkestra"
  if [ "$mode" = uninstall ]; then
    if [ -L "$target" ] && [ "$(readlink "$target")" = "$SRC" ]; then rm "$target"; echo "removed $target"; fi
    continue
  fi
  mkdir -p "$d"
  if [ -L "$target" ]; then
    [ "$(readlink "$target")" = "$SRC" ] && { echo "already linked $target"; continue; }
    echo "skip  $target is a link to $(readlink "$target"); remove it first" >&2; continue
  fi
  if [ -e "$target" ]; then echo "skip  $target exists and is not a link; move it away first" >&2; continue; fi
  ln -s "$SRC" "$target"
  echo "linked $target -> $SRC"
done
for d in "${dirs[@]}"; do  # the setup skill, next to orkestra
  target="$d/orkestra-setup"
  if [ "$mode" = uninstall ]; then
    if [ -L "$target" ] && [ "$(readlink "$target")" = "$SRC/orkestra-setup" ]; then rm "$target"; echo "removed $target"; fi
    continue
  fi
  if [ -L "$target" ] && [ "$(readlink "$target")" = "$SRC/orkestra-setup" ]; then continue; fi
  if [ -e "$target" ] || [ -L "$target" ]; then echo "skip  $target exists; move it away first" >&2; continue; fi
  ln -s "$SRC/orkestra-setup" "$target"
  echo "linked $target -> $SRC/orkestra-setup"
done
[ "$mode" = install ] && echo "done. Run /orkestra-setup once to pick your models, then /orkestra in your project"
