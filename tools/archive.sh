#!/bin/sh
set -eu
[ $# -eq 2 ] || [ $# -eq 3 ] || { echo "usage: archive.sh <tag> <file.tar.gz> [folder with the results of blood/build.sh]
packs the commit HEAD for a release, with the reader of agent sessions in cli/bin" >&2; exit 2; }
top=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
if [ $# -eq 3 ]; then "$top/blood/package.sh" "$work" "$3"; else "$top/blood/package.sh" "$work"; fi
out=$(realpath "$2")
cd "$top"
git -c tar.umask=0022 archive --format=tar.gz --prefix="orkestra-$1/cli/bin/" --add-file="$work/ork-read" --add-file="$work/ork-read.rules.json" \
  --add-file="$work/ork-read.licences.txt" --prefix="orkestra-$1/" -o "$out" HEAD
