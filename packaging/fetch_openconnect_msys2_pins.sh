#!/usr/bin/env bash
# The MSYS2 packages of a lock (packaging/vpn/openconnect-windows.lock, made by packaging/openconnect_pins.py):
# each file downloaded from MSYS2's repository and checked against its locked SHA-256, all installed with
# pacman -U, then each must be installed at its locked version. Nothing comes from the repository's current
# package list, so the compiler and every library a shipped DLL comes from are the reviewed ones.
#
#     bash packaging/fetch_openconnect_msys2_pins.sh LOCK DIR      (fetch_openconnect_windows.sh)
set -euo pipefail

[ $# -eq 2 ] || { echo "usage: $0 LOCK DIR" >&2; exit 2; }
LOCK=$1
DIR=$2
REPO=https://repo.msys2.org/mingw/ucrt64

die() {
	echo "error: $*" >&2
	exit 1
}

# the lock's lines without comments: name version file sha256
pins() {
	sed -e 's/\r$//' -e 's/#.*//' -e '/^[[:space:]]*$/d' "$LOCK"
}

mkdir -p "$DIR"
files=()
while read -r name version file sha extra; do
	[ -z "${extra:-}" ] && [ -n "${sha:-}" ] || die "a line of $LOCK is not 'name version file sha256': $name"
	[[ $sha =~ ^[0-9a-f]{64}$ ]] || die "$name: '$sha' is not a SHA-256"
	# the file name goes into a URL and a path: MSYS2's own form only, never ../ or /
	[[ $file =~ ^[A-Za-z0-9][A-Za-z0-9._+~-]*\.pkg\.tar\.(zst|xz)$ && $file == "$name-$version-"* ]] ||
		die "$name: '$file' is not the file of $name $version"
	curl -fsSL --retry 3 -o "$DIR/$file" "$REPO/$file" || die "could not download $REPO/$file"
	echo "$sha  $DIR/$file" | sha256sum -c - >/dev/null || die "$REPO/$file does not have the locked SHA-256 ($sha)"
	files+=("$DIR/$file")
done < <(pins)
[ ${#files[@]} -gt 0 ] || die "$LOCK pins nothing"

pacman -U --needed --noconfirm --noprogressbar "${files[@]}"

while read -r name version _; do
	got=$(pacman -Q "$name" 2>/dev/null) || die "$name is not installed"
	[ "$got" = "$name $version" ] || die "$name is ${got#* }, not the locked $version"
done < <(pins)
echo "Installed the ${#files[@]} locked MSYS2 packages of $LOCK"
