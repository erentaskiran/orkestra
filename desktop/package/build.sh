#!/bin/sh
set -eu
fail() { echo "build.sh: $1" >&2; exit 1; }
[ $# -eq 2 ] || [ $# -eq 3 ] || fail "usage: build.sh <finished orkestra-desktop> <folder for the .deb, the .rpm and the .tar.gz> [results of blood/build.sh]
needs nfpm, cargo and python3 on PATH; ubuntu.sh builds the program too, for older systems than yours"

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
top=$(CDPATH= cd -- "$here/../.." && pwd -P)
program=$(realpath "$1")
blood=$(realpath "${3:-$top/blood/out}")
mkdir -p "$2"
out=$(CDPATH= cd -- "$2" && pwd -P)
VERSION=$(tr -d '[:space:]' < "$top/VERSION")
[ "$("$program" --version)" = "orkestra-desktop $VERSION" ] || fail "$1 is not version $VERSION, build it again"
GLIBC=$(LC_ALL=C grep -aoE 'GLIBC_2\.[0-9]+' "$program" | sort -uV | tail -n 1 | cut -d_ -f2)
[ -n "$GLIBC" ] || fail "no version of glibc in $1"
export VERSION GLIBC

umask 022
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
app=$work/app
mkdir -p "$app/ork" "$app/licenses"
cp "$program" "$app/orkestra-desktop"
cp "$here/../assets/fonts/"OFL-*.txt "$top/LICENSE" "$app/licenses/"
python3 -I "$here/licences.py" "$app/licenses" "$blood/licences"
tar -C "$top" -cf "$work/ork.tar" --exclude=cli/tests --exclude=cli/bin --exclude=__pycache__ \
  VERSION LICENSE README.md install.sh cli docs skills scripts/ork.py
tar -C "$app/ork" -xf "$work/ork.tar"
"$top/blood/package.sh" "$app/ork/cli/bin" "$blood"
chmod -R u=rwX,go=rX "$app"
cp "$here/nfpm.yaml" "$here/before-remove.sh" "$here/copyright" "$here/orkestra.desktop" "$here/orkestra.svg" "$work/"

cd "$work"
nfpm package -f nfpm.yaml -p deb -t "$out/"
nfpm package -f nfpm.yaml -p rpm -t "$out/"
cp "$here/install" orkestra.desktop orkestra.svg "$app/"
tar --owner=0 --group=0 --sort=name --transform="flags=r;s,^app,orkestra-desktop-$VERSION," \
  -czf "$out/orkestra-desktop-$VERSION-linux-x86_64.tar.gz" app
echo "needs glibc $GLIBC or newer"
