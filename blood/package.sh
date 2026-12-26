#!/bin/sh
set -eu
fail() { echo "package.sh: $1" >&2; exit 1; }
[ $# -eq 1 ] || [ $# -eq 2 ] || fail "usage: package.sh <folder for the reader> [folder with the results of build.sh]
puts ork-read, ork-read.rules.json and ork-read.licences.txt there, as they stand in cli/bin of a package"
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
built=${2:-$here/out}
[ -f "$built/SHA256SUMS" ] || fail "no reader in $built: run blood/build.sh first"
(cd "$built" && sha256sum -c --quiet SHA256SUMS) || fail "$built is damaged: build it again"
cmp -s "$built/rules.json" "$here/rules.json" || fail "$built was built with other rules than blood/rules.json: build it again"
for text in blood.txt blood-third-party.md musl.txt unicode.txt; do
  [ -s "$built/licences/$text" ] || fail "no licences/$text in $built: build it again"
done
umask 022
mkdir -p "$1"
cp "$built/ork-read" "$1/ork-read"
cp "$built/rules.json" "$1/ork-read.rules.json"
{
  echo "ork-read belongs to orkestra and is under its LICENSE. It contains parts of the library of Blood, the C library musl and"
  echo "tables of Unicode. Their texts:"
  for text in blood.txt blood-third-party.md musl.txt unicode.txt; do
    printf '\n%s\n%s\n\n' "==== $text" "===="
    cat "$built/licences/$text"
  done
} > "$1/ork-read.licences.txt"
chmod 755 "$1/ork-read"
chmod 644 "$1/ork-read.rules.json" "$1/ork-read.licences.txt"
