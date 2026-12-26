#!/bin/sh
set -eu
[ $# -eq 1 ] || [ $# -eq 2 ] || { echo "usage, in a fresh container of ubuntu:22.04: ubuntu.sh <folder for the packages> [results of blood/build.sh]" >&2; exit 2; }
desktop=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
mkdir -p "$1"
out=$(CDPATH= cd -- "$1" && pwd -P)
blood=$(realpath -m "${2:-$desktop/../blood/out}")
(cd "$blood" && sha256sum -c SHA256SUMS) || { echo "ubuntu.sh: no whole results of blood/build.sh in $blood; it needs a newer system than this one, so run it before" >&2; exit 1; }
tools=$(mktemp -d)

fetch() {
  curl -fsSL --proto '=https' --retry 3 -o "$tools/$2" "$1/$2"
  echo "$3  $tools/$2" | sha256sum -c -
}

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -qy --no-install-recommends ca-certificates curl g++ make pkg-config python3 xz-utils \
  libfontconfig-dev libfreetype-dev libwayland-dev libxkbcommon-dev libxkbcommon-x11-dev

fetch https://static.rust-lang.org/dist rust-1.101.0-x86_64-unknown-linux-gnu.tar.xz \
  1ca5a637c974ee38f38baf6d2bc697d87dc9c221579982d00b44a179f67a8858
fetch https://github.com/goreleaser/nfpm/releases/download/v2.49.2 nfpm_2.49.2_Linux_x86_64.tar.gz \
  494554fc9105c0bcea5c5e8e6cb9b4ac155ff5b22f27501c9e9e8d8803ca1c15

mkdir "$tools/rust" "$tools/bin"
tar -C "$tools/rust" --strip-components=1 -xf "$tools"/rust-*.tar.xz
"$tools/rust/install.sh" --prefix="$tools" --disable-ldconfig --components=rustc,cargo,rust-std-x86_64-unknown-linux-gnu
tar -C "$tools/bin" -xf "$tools"/nfpm_*.tar.gz nfpm
rm -rf "$tools/rust" "$tools"/*.tar.*

export PATH="$tools/bin:$PATH" CARGO_HOME="$tools/cargo" CARGO_TARGET_DIR="$tools/target" CARGO_INCREMENTAL=0 ORK_PAINT_DIR="$blood"
cd "$desktop"
cargo build --release --locked
"$desktop/package/build.sh" "$CARGO_TARGET_DIR/release/orkestra-desktop" "$out" "$blood"
