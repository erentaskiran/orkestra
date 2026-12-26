#!/bin/sh
set -eu
fail() { echo "try.sh: $1" >&2; exit 1; }
case $#:${2:-} in 2:package|2:archive) ;; *) fail "usage, as root in a fresh container: try.sh <folder with the packages> package|archive" ;; esac
packages=$(CDPATH= cd -- "$1" && pwd -P)
hello=$(CDPATH= cd -- "$(dirname -- "$0")/../../blood/tests" && pwd -P)/hello.py
export HOME=/tmp/try-home XDG_STATE_HOME=/tmp/try-state DEBIAN_FRONTEND=noninteractive
mkdir "$HOME"

quiet() { "$@" > /tmp/try-log 2>&1 || { tail -n 20 /tmp/try-log; fail "failed: $*"; }; }
look() {
  if ldd "$1/orkestra-desktop" 2>&1 | grep 'not found'; then fail "a library is missing"; fi
  "$1/orkestra-desktop" --version
  code=0
  said=$(env -u DISPLAY -u WAYLAND_DISPLAY timeout 20 "$1/orkestra-desktop" 2>&1) || code=$?
  echo "$said" | head -n 5
  case $code:$said in 1:*"needs a display"*) ;; *) fail "it ends with $code, and not for want of a display" ;; esac
  env -u DISPLAY -u WAYLAND_DISPLAY "$1/orkestra-desktop" --help > /dev/null
  said=$(env -u WAYLAND_DISPLAY DISPLAY=:77 "$1/orkestra-desktop" 2>&1) && fail "it runs on a display that is not there"
  case $said in "orkestra-desktop needs a display: "*) echo "$said" ;; *) fail "a dead display gives: $said" ;; esac
  for text in LICENSE OFL-Iosevka.txt OFL-Literata.txt rust-library.html \
    third-party.txt blood.txt blood-third-party.md musl.txt unicode.txt; do
    [ -s "$1/licenses/$text" ] || fail "no licenses/$text"
  done
  grep -q '^gpui-kit [0-9]' "$1/licenses/third-party.txt" && grep -q '^Mozilla Public License Version 2.0' "$1/licenses/third-party.txt" ||
    fail "third-party.txt does not have the crates and their texts"
  [ -s "$1/ork/LICENSE" ] || fail "ork has no LICENSE"
  python3 "$1/ork/cli/ork.py" --help > /dev/null
  python3 "$1/ork/skills/orkestra/scripts/ork.py" --help > /dev/null
  python3 -I "$hello" "$1/ork/cli/bin"
  copies=$HOME/.local/share/orkestra-cli
  python3 "$1/ork/cli/ork.py" install
  python3 -I "$hello" "$copies/current/cli/bin"
  rm -r "$copies" "$HOME/.local/bin/ork"
  [ ! -e "$1/ork/cli/tests" ] || fail "the tests of ork are in the package"
}
tools() {
  for tool in git python3 bwrap socat curl; do command -v "$tool" > /dev/null || fail "$1 does not bring $tool, which the setup in the window needs"; done
}
left() { find / -xdev -iname '*orkestra*' -not -path "$packages/*" -not -path "$packages" -not -path '/proc/*' 2>/dev/null; }

before=$(left)
if command -v apt-get > /dev/null; then
  quiet apt-get update
  install="apt-get install -y --no-install-recommends" remove="apt-get purge -y" file=$(ls "$packages"/orkestra-desktop_*_amd64.deb)
else
  install="dnf install -y --setopt=install_weak_deps=False" remove="dnf remove -y" file=$(ls "$packages"/orkestra-desktop-*.x86_64.rpm)
fi

if [ "$2" = package ]; then
  quiet $install "$file"
  tools "the package"
  look /usr/lib/orkestra-desktop
  [ "$(orkestra-desktop --version)" = "$(/usr/lib/orkestra-desktop/orkestra-desktop --version)" ] || fail "orkestra-desktop is not on PATH"
  if command -v dpkg > /dev/null; then dpkg -L orkestra-desktop | grep -qx /usr/share/doc/orkestra-desktop/copyright || fail "no copyright file"; fi
  quiet $remove orkestra-desktop
else
  mkdir /tmp/try-tar
  tar -C /tmp/try-tar -xf "$packages"/orkestra-desktop-*-linux-x86_64.tar.gz
  /tmp/try-tar/*/install | tee /tmp/try-said
  advice=$(sed -n 's/^  sudo \([a-z]*\) install /\1 install -y /p' /tmp/try-said)
  [ -z "$advice" ] || quiet $advice
  /tmp/try-tar/*/install | tee /tmp/try-said
  if grep -q '^Still missing' /tmp/try-said; then fail "the command above does not bring all"; fi
  tools "the command above"
  rm -r /tmp/try-tar
  look "$HOME/.local/lib/orkestra-desktop"
  "$HOME/.local/lib/orkestra-desktop/install" --remove
fi
[ "$(left)" = "$before" ] || fail "it leaves $(left)"
echo "all well"
