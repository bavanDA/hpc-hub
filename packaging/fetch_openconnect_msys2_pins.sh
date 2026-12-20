#!/usr/bin/env bash
# The MSYS2 packages of a lock (packaging/vpn/openconnect-windows.lock, made by packaging/openconnect_pins.py):
# each file downloaded from MSYS2's repository, or a mirror when that fails, and checked against its locked
# SHA-256; all installed with pacman -U; then each must be installed at its locked version, and so must each
# 'base' line, which the base install of MSYS2 already has. Nothing comes from the repository's current package
# list, so the compiler, the build tools and every library a shipped DLL comes from are the reviewed ones.
#
#     bash packaging/fetch_openconnect_msys2_pins.sh LOCK DIR      (fetch_openconnect_windows.sh)
set -euo pipefail

[ $# -eq 2 ] || { echo "usage: $0 LOCK DIR" >&2; exit 2; }
LOCK=$1
DIR=$2
# openconnect_pins.py's MSYS2_MIRRORS: any of them will do, as each file must have the locked SHA-256
MIRRORS=(https://repo.msys2.org https://mirrors.dotsrc.org/msys2)
PREFIX=mingw-w64-ucrt-x86_64-

die() {
	echo "error: $*" >&2
	exit 1
}

# the lock's lines without comments: name version file sha256, or name version base
pins() {
	sed -e 's/\r$//' -e 's/#.*//' -e '/^[[:space:]]*$/d' "$LOCK"
}

# every line is checked before anything is downloaded
while read -r name version file sha extra; do
	[ -z "${extra:-}" ] || die "a line of $LOCK has more than 'name version file sha256': $name"
	if [ -z "${sha:-}" ]; then
		[ "${file:-}" = base ] || die "a line of $LOCK is not 'name version file sha256' or 'name version base': $name"
		continue
	fi
	[[ $sha =~ ^[0-9a-f]{64}$ ]] || die "$name: '$sha' is not a SHA-256"
	# the file name goes into a URL and a path: MSYS2's own form only, never ../ or /
	[[ $file =~ ^[A-Za-z0-9][A-Za-z0-9._+~-]*\.pkg\.tar\.(zst|xz)$ && $file == "$name-$version-"* ]] ||
		die "$name: '$file' is not the file of $name $version"
done < <(pins)

mkdir -p "$DIR"
files=()
while read -r name version file sha; do
	[ -n "${sha:-}" ] || continue
	case $name in "$PREFIX"*) path=mingw/ucrt64 ;; *) path=msys/x86_64 ;; esac
	got=''
	for mirror in "${MIRRORS[@]}"; do
		url=$mirror/$path/$file
		if ! curl -fsSL --retry 3 -o "$DIR/$file" "$url"; then
			echo "warning: could not download $url" >&2
		elif ! echo "$sha  $DIR/$file" | sha256sum -c - >/dev/null 2>&1; then
			echo "warning: $url does not have the locked SHA-256 ($sha)" >&2
		else
			got=1
			break
		fi
	done
	[ -n "$got" ] || die "$file: from no mirror with the locked SHA-256 ($sha)"
	files+=("$DIR/$file")
done < <(pins)
[ ${#files[@]} -gt 0 ] || die "$LOCK pins nothing"

pacman -U --needed --noconfirm --noprogressbar "${files[@]}"

while read -r name version _; do
	got=$(pacman -Q "$name" 2>/dev/null) || die "$name is not installed"
	[ "$got" = "$name $version" ] || die "$name is ${got#* }, not the locked $version"
done < <(pins)
echo "Installed the ${#files[@]} locked MSYS2 packages of $LOCK, and found the base ones it locks"
