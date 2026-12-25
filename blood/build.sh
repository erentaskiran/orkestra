#!/bin/sh
set -eu
[ $# -le 2 ] || { echo "usage: build.sh [folder for the results] [folder for the compiler]" >&2; exit 2; }
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
mkdir -p "${1:-$here/out}/licences" "${2:-$here/cache}/home"
out=$(CDPATH= cd -- "${1:-$here/out}" && pwd -P)
cache=$(CDPATH= cd -- "${2:-$here/cache}" && pwd -P)

fetch() {
  file=$cache/${2##*/}
  echo "$1  $file" | sha256sum -c --status 2>/dev/null && return
  curl -fsSL --proto '=https' --retry 3 -o "$file" "${BLOOD_FILES:-${2%/*}}/${2##*/}"
  echo "$1  $file" | sha256sum -c -
}

while read -r sum url; do fetch "$sum" "$url"; done < "$here/pins"
rm -rf "$cache/tools" "$cache/musl" "$cache/build" "$cache/tests"
mkdir "$cache/tools" "$cache/musl"
tar -xzf "$cache"/blood-*.tar.gz -C "$cache/tools"
for package in "$cache"/musl-*.apk; do tar -xzf "$package" -C "$cache/musl" --exclude '.*' 2>/dev/null; done
[ -f "$cache/musl/usr/lib/libc.a" ] || { echo "build.sh: the packages of musl have no usr/lib/libc.a" >&2; exit 1; }

export HOME="$cache/home" XDG_CACHE_HOME="$cache/home" BLOOD_HOME="$cache/home" BLOOD_TOOLCHAIN=local BLOOD_CALLS=off
export BLOOD_CPU=generic BLOOD_MUSL_SYSROOT="$cache/musl"
blood=$cache/tools/blood
want=$(sed -n 's/.*toolchain: "\(.*\)".*/\1/p' "$here/workspace.blood")
case $("$blood" --version) in "blood $want "*) ;; *) echo "build.sh: pins and workspace.blood name different compilers" >&2; exit 1 ;; esac

cd "$here"
"$blood" --db "$cache/tests" test reader &
reader=$!
"$blood" --db "$cache/build" test painter
wait $reader
"$blood" --db "$cache/build" build orkread.main --opt 3 --target x86_64-unknown-linux-musl -o "$out/ork-read"
"$blood" --db "$cache/build" build orkpaint --emit staticlib --emit-header "$out/orkpaint.h" --opt 3 --rt-prefix orkpaint -o "$out/liborkpaint.a"
cp "$cache/tools/LICENSE" "$out/licences/blood.txt"
cp "$cache/tools/THIRD-PARTY-NOTICES.md" "$out/licences/blood-third-party.md"
cp "$cache/tools/UNICODE-LICENSE.txt" "$out/licences/unicode.txt"
cp "$here/rules.json" "$out/"
cd "$out"
sha256sum ork-read liborkpaint.a rules.json > SHA256SUMS
cat SHA256SUMS
