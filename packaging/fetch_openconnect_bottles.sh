#!/usr/bin/env bash
# The Homebrew bottles of a lock (packaging/vpn/openconnect-macos.json, made by packaging/openconnect_pins.py),
# without Homebrew: each fetched from ghcr.io by its locked SHA-256 (the registry's blobs are content-addressed, so
# an old bottle stays there), checked again here, and its listing checked to hold only <formula>/<version>/; only
# when every one passes are they unpacked into CELLAR. Nothing of a bottle runs, and no Homebrew code does.
# The downloads stay in CELLAR.bottles.
#
#     bash packaging/fetch_openconnect_bottles.sh LOCK CELLAR      (fetch_openconnect_macos.sh)
set -euo pipefail

[ $# -eq 2 ] || { echo "usage: $0 LOCK CELLAR" >&2; exit 2; }
LOCK=$1
CELLAR=$2
PINS=$(cd "$(dirname "$0")" && pwd)/openconnect_pins.py
GHCR=https://ghcr.io/v2/homebrew/core
DL=$CELLAR.bottles

die() {
	echo "error: $*" >&2
	exit 1
}

sha256() {
	if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1
}

# formula version sha256 name-on-ghcr, each checked to be plainly that (it goes into a URL and a path)
rows=$(python3 -I "$PINS" bottles "$LOCK") || die "$LOCK is not a lock of bottles"

mkdir -p "$DL"
while read -r name version sha repo; do
	file=$DL/$name-$version.tar.gz
	# ghcr.io wants a token even for public images; the anonymous one is QQ== (as Homebrew sends)
	curl -fsSL --retry 3 -H "Authorization: Bearer QQ==" -o "$file" "$GHCR/$repo/blobs/sha256:$sha" ||
		die "could not download the locked bottle of $name $version ($GHCR/$repo/blobs/sha256:$sha)"
	[ "$(sha256 "$file")" = "$sha" ] || die "$name $version: the bottle does not have the locked SHA-256 ($sha)"
	list=$(tar -tzf "$file") || die "$name $version: the bottle is not a .tar.gz"
	# (here-strings: a pipe into grep -q fails under pipefail when grep stops reading early)
	# . and + as themselves in the regexes below
	f=${name//./\\.} v=${version//./\\.}
	f=${f//+/\\+} v=${v//+/\\+}
	grep -Eq "^$f/$v/" <<<"$list" || die "$name's bottle holds no $name/$version"
	outside=$(grep -Ev "^$f/($v(/|\$)|\$)" <<<"$list" || true)
	[ -z "$outside" ] || die "$name's bottle has files outside $name/$version: $(echo "$outside" | head -n 3)"
	! grep -Eq '(^|/)\.\.(/|$)' <<<"$list" || die "$name's bottle has a .. path"
done <<<"$rows"

mkdir -p "$CELLAR"
while read -r name version _; do
	tar -xzf "$DL/$name-$version.tar.gz" -C "$CELLAR"
done <<<"$rows"
echo "Unpacked the $(echo "$rows" | wc -l | tr -d ' ') locked bottles of $LOCK into $CELLAR"
