#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Install orkestra as an agent skill by linking this checkout into skill directories.

  ./install.sh                 link into ~/.claude/skills (Claude Code, T3 Code)
  ./install.sh --all           also ~/.agents/skills and ~/.codex/skills when they exist
  ./install.sh --dir <path>    link into a skill directory of your choice (repeatable)
  ./install.sh --check         only check requirements, change nothing
  ./install.sh --uninstall     remove the links this script made; print what stays and how to remove it

A link, not a copy: `git pull` in this checkout updates the installed skill.
When blood/build.sh has made the reader of agent sessions, links in cli/bin lead to it.
An existing real directory named orkestra is never replaced.
USAGE
}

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
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
[ ${#dirs[@]} -gt 0 ] || dirs=("$HOME/.claude/skills")

fail=0
need() {
  if eval "$2" >/dev/null 2>&1; then echo "ok    $1"
  elif [ "$3" = yes ]; then echo "MISS  $1 (required)"; fail=1
  else echo "warn  $1 (optional: $4)"; fi
}
if [ "$mode" != uninstall ]; then
need "python3 >= 3.10" 'python3 -c "import sys; assert sys.version_info >= (3, 10)"' yes
need "git >= 2.31 (rev-parse --path-format)" '[[ $(git --version) =~ ([0-9]+)\.([0-9]+) ]] && ((BASH_REMATCH[1] * 1000 + BASH_REMATCH[2] >= 2031))' yes
need "sqlite3 module" 'python3 -c "import sqlite3"' yes
loop_need() { need "$1" "PATH=\"\$PATH:\$HOME/.local/bin\" command -v $1" no "$2; ork loop needs it, the chat skill does not"; }
loop_need claude "the agent CLI"
loop_need bwrap "the sandbox, package bubblewrap"
loop_need socat "the sandbox"
loop_need systemctl "every step runs as a unit of systemd"
loop_need loginctl "work goes on while you are logged out"
need "gh, logged in" 'gh auth status' no "without it ork merges locally instead of through GitHub PRs"
[ "$mode" = check ] && exit $fail
[ $fail -eq 0 ] || { echo "fix the required items above first" >&2; exit 1; }
fi

BASE=$SRC
versions=$HOME/.local/share/orkestra-cli
name=${SRC##*/}
if [[ $name =~ ^[0-9]+(\.[0-9]+)*$ ]] && [ ! -L "$versions/$name" ] && [ "$SRC" -ef "$versions/$name" ]; then
  BASE=$versions/current
fi

old_place() { [ -L "$1" ] && case $(readlink "$1") in "$SRC"|"$SRC/orkestra-setup") true ;; *) false ;; esac; }
new_place() { [ -L "$1" ] && case $(readlink "$1") in "$BASE/skills/orkestra"|"$BASE/skills/orkestra-setup") true ;; *) false ;; esac; }
for d in "${dirs[@]}"; do
  target="$d/orkestra"
  if [ "$mode" = uninstall ]; then
    if old_place "$target" || new_place "$target"; then rm "$target"; echo "removed $target"; fi
    continue
  fi
  mkdir -p "$d"
  if old_place "$target"; then rm "$target"; fi
  if [ -L "$target" ]; then
    new_place "$target" && { echo "already linked $target"; continue; }
    echo "skip  $target is a link to $(readlink "$target"); remove it first" >&2; continue
  fi
  if [ -e "$target" ]; then echo "skip  $target exists and is not a link; move it away first" >&2; continue; fi
  ln -s "$BASE/skills/orkestra" "$target"
  echo "linked $target -> $BASE/skills/orkestra"
done
for d in "${dirs[@]}"; do
  target="$d/orkestra-setup"
  if [ "$mode" = uninstall ]; then
    if old_place "$target" || new_place "$target"; then rm "$target"; echo "removed $target"; fi
    continue
  fi
  if old_place "$target"; then rm "$target"; fi
  if new_place "$target"; then continue; fi
  if [ -e "$target" ] || [ -L "$target" ]; then echo "skip  $target exists; move it away first" >&2; continue; fi
  ln -s "$BASE/skills/orkestra-setup" "$target"
  echo "linked $target -> $BASE/skills/orkestra-setup"
done
bin=$SRC/cli/bin
built=$SRC/blood/out
for pair in ork-read:ork-read ork-read.rules.json:rules.json; do
  link=$bin/${pair%:*}
  to=../../blood/out/${pair#*:}
  if [ -L "$link" ] && [ "$(readlink "$link")" = "$to" ]; then
    [ "$mode" = uninstall ] || continue
    rm "$link"
    echo "removed $link"
  elif [ "$mode" = install ] && [ -f "$built/ork-read" ] && [ -f "$built/rules.json" ] && [ ! -e "$link" ] && [ ! -L "$link" ]; then
    mkdir -p "$bin"
    ln -s "$to" "$link"
    echo "linked $link -> $to"
  fi
done
if [ "$mode" = install ]; then
  echo "done. Next, for ork loop: the token, under \"Quick start\" in $BASE/README.md"
  echo "      or, for the chat skill: /orkestra-setup once to pick your models, then /orkestra in your project"
  exit 0
fi

left() {
  if [ -e "$2" ] || [ -L "$2" ]; then echo "left  $2 ($1)"; echo "      $3 $(printf %q "$2")"; fi
}
units=$HOME/.config/systemd/user
echo "Nothing else is removed. Still there, each with the command that removes it for good:"
for link in "$HOME"/.{claude,agents,codex}/skills/orkestra{,-setup}; do
  if old_place "$link" || new_place "$link"; then left "a link that --all or --dir made" "$link" "rm"; fi
done
for unit in "$units"/ork-*loop-runner.service; do
  left "the runner service; stop it first" "$unit" "systemctl --user disable --now ${unit##*/}; rm"
done
for unit in "$units"/ork-*notify@.service; do left "its notification" "$unit" "rm"; done
for copy in "$units"/ork-*{loop-runner,notify@}.service.old; do left "the old text of a unit" "$copy" "rm"; done
left "the agent token and other logins" "$HOME/.config/orkestra" "rm -r"
left "the database: all jobs, loops and decisions" "$HOME/.local/state/orkestra" "rm -r"
left "worktrees, briefs and memory" "$HOME/.local/share/orkestra" "rm -rf"
left "sessions of the agents" "$HOME/.local/share/orkestra-sessions" "rm -r"
left "hidden tests" "$HOME/.local/share/orkestra-hidden" "rm -r"
left "caches" "$HOME/.cache/orkestra" "rm -rf"
left "this checkout" "$SRC" "rm -rf"
left "the versions that ork install made" "$versions" "rm -rf"
wrapper=$HOME/.local/bin/ork
if [ -f "$wrapper" ] && [ ! -L "$wrapper" ] && [ -r "$wrapper" ]; then
  text=
  IFS= read -r -d '' text < "$wrapper" || true
  current=${HOME%/}/.local/share/orkestra-cli/current
  (LC_ALL=C; [[ $current =~ ^[a-zA-Z0-9_@%+=:,./-]+$ ]]) || current="'$current'"
  printf -v made '#!/bin/sh\nexec python3 "$(readlink -f %s)/cli/ork.py" "$@"\n' "$current"
  [ "$text" != "$made" ] || left "the wrapper that ork install wrote" "$wrapper" "rm"
fi
left "theme and unsent answers of the desktop window" "$HOME/.local/state/orkestra-desktop" "rm -r"
echo "Not looked for: other links that --dir made, folders that ORK_* variables name, ork/ branches in your repositories (there also run git worktree prune),"
echo "the alias ork in ~/.bashrc, and lingering (loginctl disable-linger)."
