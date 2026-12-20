#!/usr/bin/env bash
# openconnect for the macOS app: Homebrew's, made self-contained with dylibbundler (its libraries in lib/,
# loaded from @executable_path/lib), plus vpnc-script, our wrapper and the licenses, in
# app/src-tauri/vpn/openconnect/. See docs/design/vpn-helper.md.
#
# Homebrew installs only its current bottles, so the formulae are held to packaging/vpn/openconnect-macos.lock
# instead: each must be the locked version, poured from the bottle with the locked SHA-256 (Homebrew checks the
# download against the SHA-256 in its signed API; openconnect_pins.py check-brew holds that to the lock), and
# need only locked formulae. When Homebrew moves on this stops: run python packaging/openconnect_pins.py lock
# macos and review the change.
#
#     packaging/fetch_openconnect_macos.sh      (CI: macos-15, arm64)
set -euo pipefail

OC_VERSION=9.21  # the lock's; tests/packaging/test_openconnect_pins.py keeps them the same
VPNC_SCRIPTS_COMMIT=ce9e961bd0f6b867e1c7c35f78f6fb973f6ff101
VPNC_SCRIPT_SHA256=f0c4d936a382f07711263242699b5e2d85d1ace37136bb78785d352997c17742
VPNC_SCRIPTS_COPYING_SHA256=8177f97513213526df2cf6184d8ff986c675afb514d4e68a404010521b880643

ROOT=$(cd "$(dirname "$0")/.." && pwd)
OUT=$ROOT/app/src-tauri/vpn/openconnect
LOCK=$ROOT/packaging/vpn/openconnect-macos.lock
PINS=$ROOT/packaging/openconnect_pins.py

die() {
	echo "error: $*" >&2
	exit 1
}

# fetch <url> <sha256> <file>
fetch() {
	curl -fsSL --retry 3 -o "$3" "$1" || die "could not download $1"
	echo "$2  $3" | shasum -a 256 -c - >/dev/null || die "$1 does not have the expected SHA256 ($2)"
}

[ "$(uname -s)" = Darwin ] || die "this is for macOS"
command -v brew >/dev/null || die "Homebrew is needed (https://brew.sh)"
# the lock has the bottles of macOS 15 on Apple silicon (build.yml's macos-15)
case "$(uname -m)/$(sw_vers -productVersion | cut -d. -f1)" in
arm64/15) TAG=arm64_sequoia ;;
*) die "the lock is for macOS 15 on Apple silicon; this is $(uname -m) macOS $(sw_vers -productVersion)" ;;
esac

# Homebrew updates its formula list first (not the runner image's old one, which would never match the lock)
export HOMEBREW_NO_INSTALL_CLEANUP=1 HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK=1
export HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_ENV_HINTS=1
brew install openconnect dylibbundler ca-certificates
# shellcheck disable=SC2046 # one formula a line, no spaces
brew info --json=v2 $(python3 -I "$PINS" names "$LOCK") | python3 -I "$PINS" check-brew "$LOCK" "$TAG" ||
	die "Homebrew's formulae are not the locked ones (above)"

BREW=$(brew --prefix)
KEG=$(brew --prefix openconnect)
version=$(basename "$(cd "$KEG" && pwd -P)")
[ "$version" = "$OC_VERSION" ] || die "Homebrew's openconnect is $version, not $OC_VERSION"
src=$KEG/bin/openconnect
[ -x "$src" ] || src=$KEG/sbin/openconnect
[ -x "$src" ] || die "no openconnect program in $KEG"

rm -rf "$OUT"
mkdir -p "$OUT/lib" "$OUT/licenses"
cp "$src" "$OUT/openconnect"
chmod 755 "$OUT/openconnect"

# Copies the Homebrew libraries it needs into lib/ and points it and them there. </dev/null: if it can't
# find a library it asks for a path, and with no answer the step times out instead of guessing.
dylibbundler -of -b -x "$OUT/openconnect" -d "$OUT/lib" -p @executable_path/lib/ -s "$BREW/lib" </dev/null
# The changed files need a new (ad hoc) signature to run on Apple silicon
codesign --force --sign - "$OUT/openconnect" "$OUT"/lib/*.dylib

# Nothing may load from Homebrew any more: only the system's libraries and ours
bad=$(otool -L "$OUT/openconnect" "$OUT"/lib/*.dylib | awk '/^\t/ {print $1}' |
	grep -Ev '^(/usr/lib/|/System/Library/|@executable_path/lib/)' || true)
[ -z "$bad" ] || die "still linked outside the bundle: $bad"
for lib in $(otool -L "$OUT/openconnect" "$OUT"/lib/*.dylib | awk '/^\t@executable_path\/lib\// {print $1}'); do
	[ -f "$OUT/lib/${lib#@executable_path/lib/}" ] || die "missing from lib/: $lib"
done
if otool -l "$OUT/openconnect" "$OUT"/lib/*.dylib | grep -A2 LC_RPATH | grep -E "$BREW|/usr/local"; then
	die "an rpath still points into Homebrew"
fi
echo "Linked libraries:"
otool -L "$OUT/openconnect"

fetch "https://gitlab.com/openconnect/vpnc-scripts/-/raw/$VPNC_SCRIPTS_COMMIT/vpnc-script" \
	"$VPNC_SCRIPT_SHA256" "$OUT/vpnc-script"
cp "$ROOT/packaging/vpn/hpchub-script.sh" "$OUT/hpchub-script.sh"
chmod 755 "$OUT/vpnc-script" "$OUT/hpchub-script.sh"

# Licenses: openconnect (LGPL-2.1), vpnc-scripts (GPL-2), and the Homebrew package of each library
copy_licenses() { # <keg dir> <dest dir>
	mkdir -p "$2"
	find "$1" -maxdepth 1 -type f \( -iname 'COPYING*' -o -iname 'LICEN[CS]E*' -o -iname 'COPYRIGHT*' \
		-o -iname 'NOTICE*' -o -iname 'AUTHORS*' \) -exec cp {} "$2/" \;
}
formula_info() { # <formula> <dest dir>
	brew info --json=v2 "$1" | python3 -c "import json, sys
f = json.load(sys.stdin)['formulae'][0]
print(f['name'], f['versions']['stable'])
print('License:', f['license'])
print('Homepage:', f['homepage'])" >"$2/PACKAGE.txt"
}
copy_licenses "$(cd "$KEG" && pwd -P)" "$OUT/licenses/openconnect"
formula_info openconnect "$OUT/licenses/openconnect"
mkdir -p "$OUT/licenses/vpnc-scripts"
fetch "https://gitlab.com/openconnect/vpnc-scripts/-/raw/$VPNC_SCRIPTS_COMMIT/COPYING" \
	"$VPNC_SCRIPTS_COPYING_SHA256" "$OUT/licenses/vpnc-scripts/COPYING"
for lib in "$OUT"/lib/*.dylib; do
	name=$(basename "$lib")
	real=$(realpath "$BREW/lib/$name" 2>/dev/null || true)
	if [ ! -f "$real" ]; then
		real=$(find "$BREW/Cellar" -name "$name" -path '*/lib/*' 2>/dev/null | head -n 1)
	fi
	case $real in "$BREW"/Cellar/*) ;; *) die "can't tell which Homebrew package has $name" ;; esac
	rest=${real#"$BREW"/Cellar/}
	formula=${rest%%/*}
	rest=${rest#*/}
	keg=$BREW/Cellar/$formula/${rest%%/*}
	want=$(awk -v f="$formula" '$1 == f {print $2}' "$LOCK")
	[ "$want" = "${rest%%/*}" ] || die "$name comes from $formula ${rest%%/*}, the lock says ${want:-nothing}"
	[ -d "$OUT/licenses/$formula" ] && continue
	copy_licenses "$keg" "$OUT/licenses/$formula"
	formula_info "$formula" "$OUT/licenses/$formula"
	[ -n "$(find "$OUT/licenses/$formula" -type f ! -name PACKAGE.txt)" ] ||
		echo "::warning::no license file in $keg ($name)"
done

# Homebrew's GnuTLS trusts only $BREW/etc/gnutls/cert.pem, not the macOS keychain, so a Mac without
# Homebrew has no CA list: ship Homebrew's (Mozilla's), for openconnect --cafile when signing in.
cp "$BREW/etc/ca-certificates/cert.pem" "$OUT/cert.pem" || die "no CA list at $BREW/etc/ca-certificates/cert.pem"
copy_licenses "$(cd "$(brew --prefix ca-certificates)" && pwd -P)" "$OUT/licenses/ca-certificates"
formula_info ca-certificates "$OUT/licenses/ca-certificates"
echo "GnuTLS's own CA list path(s):"
strings "$OUT"/lib/libgnutls*.dylib | grep -E '/(cert|ca-bundle|ca-certificates)[^ ]*\.(pem|crt)$' || echo "  (none)"

"$OUT/openconnect" --version
echo "openconnect is in $OUT:"
find "$OUT" -type f | sed "s|^$OUT/|  |" | sort
