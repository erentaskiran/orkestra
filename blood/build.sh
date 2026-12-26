#!/bin/sh
set -eu
[ $# -le 2 ] || { echo "usage: build.sh [folder for the results] [folder for the compiler]" >&2; exit 2; }
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
has_clang() {
  for name in clang $(seq 16 40 | sed 's/^/clang-/'); do
    version=$("$name" --version 2>/dev/null | sed -n 's/.*clang version \([0-9][0-9]*\)\..*/\1/p')
    [ "${version:-0}" -lt 16 ] || return 0
  done
  return 1
}
has_clang || { echo "build.sh: this build needs Clang 16 or newer: install the packages clang and lld (from https://apt.llvm.org where the system has an older one), or take the archive of a release, which brings ork-read" >&2; exit 1; }

cache=${2:-${XDG_CACHE_HOME:-$HOME/.cache}/orkestra/blood}
mkdir -p "${1:-$here/out}/licences" "$cache"
out=$(CDPATH= cd -- "${1:-$here/out}" && pwd -P)
cache=$(CDPATH= cd -- "$cache" && pwd -P)

ours=https://github.com/erentaskiran/orkestra/releases/download/blood-files-1

fetch() {
  file=$cache/${2##*/}
  echo "$1  $file" | sha256sum -c --status 2>/dev/null && return
  for place in "${BLOOD_FILES:-$ours}" "${2%/*}"; do
    if curl -fsSL --proto '=https' --retry 3 -o "$file" "$place/${2##*/}" && echo "$1  $file" | sha256sum -c -; then return; fi
    echo "build.sh: $place does not give the pinned ${2##*/}" >&2
  done
  exit 1
}

work=$(mktemp -d "$cache/work.XXXXXX")
mkdir "$work/home" "$work/tools" "$work/musl"
while read -r sum url; do
  fetch "$sum" "$url"
  case ${file##*/} in
    blood-*.tar.gz) tar -xzf "$file" -C "$work/tools" ;;
    musl-*.apk) tar -xzf "$file" -C "$work/musl" --exclude '.*' 2>/dev/null ;;
    *) echo "build.sh: pins names ${file##*/}, which has no use here" >&2; exit 1 ;;
  esac
done < "$here/pins"
[ -f "$work/musl/usr/lib/libc.a" ] || { echo "build.sh: the packages of musl have no usr/lib/libc.a" >&2; exit 1; }

for name in $(env | sed -n 's/^\(BLOOD_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$name"; done
export HOME="$work/home" XDG_CACHE_HOME="$work/home" BLOOD_HOME="$work/home" BLOOD_TOOLCHAIN=local BLOOD_CALLS=off
export BLOOD_CPU=generic BLOOD_MUSL_SYSROOT="$work/musl"
blood=$work/tools/blood
want=$(sed -n 's/.*toolchain: "\(.*\)".*/\1/p' "$here/workspace.blood")
case $("$blood" --version) in "blood $want "*) ;; *) echo "build.sh: pins and workspace.blood name different compilers" >&2; exit 1 ;; esac

cd "$here"
"$blood" --db "$work/tests" test reader &
reader=$!
"$blood" --db "$work/build" test painter
wait $reader
"$blood" --db "$work/build" build orkread.main --opt 3 --target x86_64-unknown-linux-musl -o "$out/ork-read"
"$blood" --db "$work/build" build orkpaint --emit staticlib --emit-header "$out/orkpaint.h" --opt 3 --rt-prefix orkpaint -o "$out/liborkpaint.a"
cp "$work/tools/LICENSE" "$out/licences/blood.txt"
cp "$work/tools/THIRD-PARTY-NOTICES.md" "$out/licences/blood-third-party.md"
cp "$work/tools/UNICODE-LICENSE.txt" "$out/licences/unicode.txt"
cp "$here/licences/musl.txt" "$out/licences/musl.txt"
cp "$here/rules.json" "$out/"
cd "$out"
sha256sum ork-read liborkpaint.a rules.json > SHA256SUMS
cat SHA256SUMS
