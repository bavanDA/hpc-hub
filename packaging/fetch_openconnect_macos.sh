#!/usr/bin/env bash
# openconnect for the macOS app: Homebrew's build, made self-contained with dylibbundler (its libraries in lib/,
# loaded from @executable_path/lib), plus vpnc-script, our wrapper, Mozilla's CA list and the licenses, in
# app/src-tauri/vpn/openconnect/. See docs/design/vpn-helper.md.
#
# No Homebrew command runs (no brew update, install or post-install code): the bottles of
# packaging/vpn/openconnect-macos.json, openconnect, dylibbundler and all they need, are fetched from ghcr.io by
# their locked SHA-256 and unpacked into build/openconnect-macos/Cellar (fetch_openconnect_bottles.sh); here their
# @@HOMEBREW_PREFIX@@ and @@HOMEBREW_CELLAR@@ load paths are pointed at that folder, as Homebrew would at its own.
# The CA list is the lock's dated curl.se extract of Mozilla's, by SHA-256. A newer version of any of them comes in
# only by running python packaging/openconnect_pins.py lock macos and reviewing the change.
#
#     packaging/fetch_openconnect_macos.sh      (CI: macos-15, arm64)
set -euo pipefail

OC_VERSION=9.21  # the lock's; tests/packaging/test_openconnect_pins.py keeps them the same
VPNC_SCRIPTS_COMMIT=ce9e961bd0f6b867e1c7c35f78f6fb973f6ff101
VPNC_SCRIPT_SHA256=f0c4d936a382f07711263242699b5e2d85d1ace37136bb78785d352997c17742
VPNC_SCRIPTS_COPYING_SHA256=8177f97513213526df2cf6184d8ff986c675afb514d4e68a404010521b880643

ROOT=$(cd "$(dirname "$0")/.." && pwd)
OUT=$ROOT/app/src-tauri/vpn/openconnect
WORK=$ROOT/build/openconnect-macos
CELLAR=$WORK/Cellar
LOCK=$ROOT/packaging/vpn/openconnect-macos.json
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
# the lock has the bottles of macOS 15 on Apple silicon (build.yml's macos-15)
tag=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["tag"])' "$LOCK")
case "$(uname -m)/$(sw_vers -productVersion | cut -d. -f1)/$tag" in
arm64/15/arm64_sequoia) ;;
*) die "the lock is for $tag; this is $(uname -m) macOS $(sw_vers -productVersion)" ;;
esac
read -r CA_URL CA_SHA256 < <(python3 -I "$PINS" ca "$LOCK")

rm -rf "$WORK" "$CELLAR.bottles" "$OUT"
bash "$ROOT/packaging/fetch_openconnect_bottles.sh" "$LOCK" "$CELLAR"

# Homebrew's own prefix, in WORK: opt/<formula> for each keg, lib/ with each keg's libraries
mkdir -p "$WORK/opt" "$WORK/lib"
for keg in "$CELLAR"/*/*; do
	ln -s "$keg" "$WORK/opt/$(basename "$(dirname "$keg")")"
	for lib in "$keg"/lib/*.dylib; do
		[ ! -e "$lib" ] || ln -sf "$lib" "$WORK/lib/"
	done
done
fill() { # <path with Homebrew's placeholders>
	local p=${1//@@HOMEBREW_PREFIX@@/$WORK}
	echo "${p//@@HOMEBREW_CELLAR@@/$CELLAR}"
}
relocate() { # <Mach-O file>: its id, the libraries it loads and its rpaths, at WORK; then signed again (ad hoc)
	local args=() id dep rp
	id=$(otool -D "$1" | sed -n 2p)
	case $id in @@HOMEBREW_*) args+=(-id "$(fill "$id")") ;; esac
	for dep in $(otool -L "$1" | awk 'NR > 1 && $1 ~ /^@@HOMEBREW_/ {print $1}'); do
		args+=(-change "$dep" "$(fill "$dep")")
	done
	for rp in $(otool -l "$1" | awk '$2 == "LC_RPATH" {getline; getline; print $2}' | grep '^@@HOMEBREW_' || true); do
		args+=(-rpath "$rp" "$(fill "$rp")")
	done
	[ ${#args[@]} -gt 0 ] || return 0
	chmod u+w "$1"
	install_name_tool "${args[@]}" "$1" 2>/dev/null || die "could not point $1 at $WORK"
	codesign --force --sign - "$1" 2>/dev/null || die "could not sign $1"
}
while IFS= read -r -d '' f; do
	case $(file -b "$f") in Mach-O*) relocate "$f" ;; esac
done < <(find "$CELLAR" -type f -print0)

KEG=$CELLAR/openconnect/$OC_VERSION
[ -d "$KEG" ] || die "the lock's openconnect is not $OC_VERSION"
src=$KEG/bin/openconnect
[ -x "$src" ] || src=$KEG/sbin/openconnect
[ -x "$src" ] || die "no openconnect program in $KEG"

mkdir -p "$OUT/lib" "$OUT/licenses"
cp "$src" "$OUT/openconnect"
chmod 755 "$OUT/openconnect"

# Copies the libraries it needs into lib/ and points it and them there. </dev/null: if it can't find a library
# it asks for a path, and with no answer the step times out instead of guessing.
"$WORK/opt/dylibbundler/bin/dylibbundler" -of -b -x "$OUT/openconnect" -d "$OUT/lib" -p @executable_path/lib/ \
	-s "$WORK/lib" </dev/null
# The changed files need a new (ad hoc) signature to run on Apple silicon
codesign --force --sign - "$OUT/openconnect" "$OUT"/lib/*.dylib

# Nothing may load from the bottles any more: only the system's libraries and ours
bad=$(otool -L "$OUT/openconnect" "$OUT"/lib/*.dylib | awk '/^\t/ {print $1}' |
	grep -Ev '^(/usr/lib/|/System/Library/|@executable_path/lib/)' || true)
[ -z "$bad" ] || die "still linked outside the bundle: $bad"
for lib in $(otool -L "$OUT/openconnect" "$OUT"/lib/*.dylib | awk '/^\t@executable_path\/lib\// {print $1}'); do
	[ -f "$OUT/lib/${lib#@executable_path/lib/}" ] || die "missing from lib/: $lib"
done
if otool -l "$OUT/openconnect" "$OUT"/lib/*.dylib | grep -A2 LC_RPATH | grep -E "$WORK|@@HOMEBREW|/opt/homebrew|/usr/local"; then
	die "an rpath still points into the bottles"
fi
echo "Linked libraries:"
otool -L "$OUT/openconnect"

fetch "https://gitlab.com/openconnect/vpnc-scripts/-/raw/$VPNC_SCRIPTS_COMMIT/vpnc-script" \
	"$VPNC_SCRIPT_SHA256" "$OUT/vpnc-script"
cp "$ROOT/packaging/vpn/hpchub-script.sh" "$OUT/hpchub-script.sh"
chmod 755 "$OUT/vpnc-script" "$OUT/hpchub-script.sh"

# Licenses: openconnect (LGPL-2.1), vpnc-scripts (GPL-2), the bottle of each library, and the CA list's
copy_licenses() { # <keg dir> <dest dir>
	mkdir -p "$2"
	find "$1" -maxdepth 1 -type f \( -iname 'COPYING*' -o -iname 'LICEN[CS]E*' -o -iname 'COPYRIGHT*' \
		-o -iname 'NOTICE*' -o -iname 'AUTHORS*' \) -exec cp {} "$2/" \;
}
copy_licenses "$KEG" "$OUT/licenses/openconnect"
python3 -I "$PINS" package "$LOCK" openconnect >"$OUT/licenses/openconnect/PACKAGE.txt"
mkdir -p "$OUT/licenses/vpnc-scripts"
fetch "https://gitlab.com/openconnect/vpnc-scripts/-/raw/$VPNC_SCRIPTS_COMMIT/COPYING" \
	"$VPNC_SCRIPTS_COPYING_SHA256" "$OUT/licenses/vpnc-scripts/COPYING"
for lib in "$OUT"/lib/*.dylib; do
	name=$(basename "$lib")
	real=$(realpath "$WORK/lib/$name" 2>/dev/null || true)
	case $real in "$CELLAR"/*/*/*) ;; *) die "$name is in no locked bottle" ;; esac
	rest=${real#"$CELLAR"/}
	formula=${rest%%/*}
	rest=${rest#*/}
	keg=$CELLAR/$formula/${rest%%/*}
	[ -d "$OUT/licenses/$formula" ] && continue
	copy_licenses "$keg" "$OUT/licenses/$formula"
	python3 -I "$PINS" package "$LOCK" "$formula" >"$OUT/licenses/$formula/PACKAGE.txt" ||
		die "$name is in no locked bottle"
	[ "$(head -n 1 "$OUT/licenses/$formula/PACKAGE.txt")" = "$formula ${rest%%/*}" ] ||
		die "$name comes from $formula ${rest%%/*}, not the locked one"
	[ -n "$(find "$OUT/licenses/$formula" -type f ! -name PACKAGE.txt)" ] ||
		echo "::warning::no license file in $keg ($name)"
done

# Homebrew's GnuTLS trusts only its own CA file, not the macOS keychain, so a Mac without Homebrew has no CA
# list: ship Mozilla's, for openconnect --cafile when signing in. The lock's dated extract, checked by SHA-256.
fetch "$CA_URL" "$CA_SHA256" "$OUT/cert.pem"
mkdir -p "$OUT/licenses/ca-certificates"
printf '%s\n' "Mozilla's CA certificates, as curl.se extracts them: $CA_URL" "SHA-256: $CA_SHA256" \
	"License: MPL-2.0 (see the head of cert.pem)" "Homepage: https://curl.se/docs/caextract.html" \
	>"$OUT/licenses/ca-certificates/PACKAGE.txt"
echo "GnuTLS's own CA list path(s):"
strings "$OUT"/lib/libgnutls*.dylib | grep -E '/(cert|ca-bundle|ca-certificates)[^ ]*\.(pem|crt)$' || echo "  (none)"

"$OUT/openconnect" --version
# what ships is the pinned CA list
[ "$(shasum -a 256 "$OUT/cert.pem" | cut -d' ' -f1)" = "$CA_SHA256" ] || die "cert.pem is not the locked CA list"
echo "openconnect is in $OUT:"
find "$OUT" -type f | sed "s|^$OUT/|  |" | sort
