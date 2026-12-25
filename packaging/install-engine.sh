#!/bin/sh
# Installs or updates HPC Hub's server engine (hpc-hub-engine) on a Linux server (x86_64, Ubuntu or Debian), as you:
#   curl -fsSL https://github.com/bavanDA/hpc-hub/releases/latest/download/install-engine.sh | sh
# or the newest beta, with the copy of this script in the beta release (packaging/release.py sets beta in it):
#   curl -fsSL https://github.com/bavanDA/hpc-hub/releases/download/beta/install-engine.sh | sh
# It checks the release's .deb against SHA256SUMS.txt and takes two programs out of it, into your home folder. The
# .deb itself isn't installed (it is the desktop app and asks for its libraries), and nothing here uses sudo.
# For testing: HPCHUB_TAG=v0.2.0 picks a release, HPCHUB_BETA=1 the beta, HPCHUB_DEB=file a .deb you built.
set -eu
umask 077

# all of it is one function, called on the last line: a download that was cut off does nothing
install_engine() {
REPO=bavanDA/hpc-hub
say() { printf '%s\n' "$*"; }
fail() { printf '%s\n' "$*" >&2; exit 1; }

case "$(uname -s) $(uname -m)" in
  "Linux x86_64") ;;
  *) fail "The engine is built for Linux on x86_64 only, not $(uname -s) on $(uname -m)." ;;
esac
[ "$(id -u)" != 0 ] || fail "Run this as the user who will connect, not as root."
for tool in curl dpkg-deb tar sha256sum timeout; do
  command -v "$tool" >/dev/null 2>&1 || fail "This needs $tool. On Ubuntu and Debian: sudo apt install curl dpkg tar coreutils"
done

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
beta=${HPCHUB_BETA:-}
if [ -n "${HPCHUB_DEB:-}" ]; then
  cp "$HPCHUB_DEB" "$tmp/hpc-hub.deb" || fail "Could not read $HPCHUB_DEB."
  say "Using $HPCHUB_DEB, which is not checked against a release."
else
  if [ -n "${HPCHUB_TAG:-}" ]; then api="https://api.github.com/repos/$REPO/releases/tags/$HPCHUB_TAG"
  elif [ -n "$beta" ]; then api="https://api.github.com/repos/$REPO/releases/tags/beta"
  else api="https://api.github.com/repos/$REPO/releases/latest"; fi
  json=$(curl -fsSL -H "User-Agent: hpc-hub-install" "$api") || fail "Could not reach GitHub."
  tag=$(printf '%s' "$json" | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -n 1)
  name=$(printf '%s' "$json" | sed -n 's/.*"name": *"\(HPC-Hub_[^"/]*_linux_amd64\.deb\)".*/\1/p' | head -n 1)
  [ -n "$tag" ] && [ -n "$name" ] || fail "That release has no .deb for this system."
  base="https://github.com/$REPO/releases/download/$tag"
  say "Downloading $name..."
  curl -fsSL -o "$tmp/hpc-hub.deb" "$base/$name" || fail "The download failed."
  curl -fsSL -o "$tmp/SHA256SUMS.txt" "$base/SHA256SUMS.txt" || fail "Could not get the release's checksums."
  want=$(awk -v name="$name" '$2 == name { print $1 }' "$tmp/SHA256SUMS.txt")
  [ -n "$want" ] || fail "The release lists no checksum for $name."
  got=$(sha256sum "$tmp/hpc-hub.deb" | cut -d' ' -f1)
  [ "$got" = "$want" ] || fail "The download doesn't match the release's checksum, so it was not installed."
  say "Checked: the download matches the release."
fi

mkdir "$tmp/out" "$tmp/home" "$tmp/unpack"
dpkg-deb --fsys-tarfile "$tmp/hpc-hub.deb" > "$tmp/files.tar" || fail "Could not open the .deb."
backend=usr/bin/hpc-hub-backend
tunnel="usr/lib/HPC Hub/vpn/hpc-hub-vpn-tunnel"
case $(tar -tf "$tmp/files.tar" | head -n 1) in ./*) dot=./ ;; *) dot="" ;; esac  # dpkg-deb's names, or Tauri's
tar -xf "$tmp/files.tar" -C "$tmp/out" --no-same-owner "$dot$backend" "$dot$tunnel" || fail "The .deb lacks the engine's programs."
for program in "$backend" "$tunnel"; do
  if [ -L "$tmp/out/$program" ] || [ ! -f "$tmp/out/$program" ]; then fail "The .deb lacks the engine's programs."; fi
  chmod 700 "$tmp/out/$program"
done
# a release from before the engine would start the app's backend instead: in a home of its own that touches nothing
version=$(cd "$tmp" && env -i PATH="$PATH" HOME="$tmp/home" XDG_RUNTIME_DIR="$tmp/home" TMPDIR="$tmp/unpack" LANG=C.UTF-8 \
  timeout 60 "$tmp/out/$backend" --engine --version </dev/null 2>/dev/null) || version=""
case $version in
  "hpc-hub-engine "*) ;;
  *) fail "This release of HPC Hub has no server engine yet, or it can't run on this system. Nothing was installed." ;;
esac

lib="$HOME/.local/lib/hpc-hub-engine"
bin="$HOME/.local/bin"
units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$lib/vpn" "$lib/tmp" "$bin" "$units"
put() {  # in one step: an engine that runs keeps its old program
  cp "$1" "$2.new" && chmod "$3" "$2.new" && mv -f "$2.new" "$2"
}
put "$tmp/out/$backend" "$lib/hpc-hub-backend" 700
put "$tmp/out/$tunnel" "$lib/vpn/hpc-hub-vpn-tunnel" 700
# TMPDIR: the program unpacks itself, and a server's cleaning of /tmp would take its files away while it runs
cat > "$tmp/command" <<'EOF'
#!/bin/sh
lib="$HOME/.local/lib/hpc-hub-engine"
export HPC_HUB_RESOURCES="$lib" TMPDIR="$lib/tmp"
exec "$lib/hpc-hub-backend" --engine "$@"
EOF
put "$tmp/command" "$bin/hpc-hub-engine" 700
cat > "$tmp/unit" <<'EOF'
[Unit]
Description=HPC Hub server engine (cluster connections)

[Service]
ExecStart=%h/.local/bin/hpc-hub-engine serve
# after it ends nothing is connected, and only a person can sign in again
Restart=no
TimeoutStopSec=40
KillMode=mixed
UMask=0077
LimitCORE=0
NoNewPrivileges=yes
EOF
put "$tmp/unit" "$units/hpc-hub-engine.service" 600
say "$version is installed: $bin/hpc-hub-engine"

if [ -d /run/systemd/system ]; then
  systemctl --user daemon-reload >/dev/null 2>&1 || true  # no login session here: the next one reads it
  if [ -e "/var/lib/systemd/linger/$(id -un)" ]; then :
  elif loginctl enable-linger >/dev/null 2>&1; then
    say "Turned on lingering for $(id -un), so that the connection stays when you log out. Your other user services"
    say "now go on without a login too. To turn it off: loginctl disable-linger"
  else
    say "So that the connection stays when you log out, type once: sudo loginctl enable-linger $(id -un)"
    say "Your other user services then go on without a login too."
  fi
fi
if ! command -v openconnect >/dev/null 2>&1 && [ ! -x /usr/sbin/openconnect ]; then
  say "For a cluster with a VPN, also type: sudo apt install openconnect"
fi
case ":$PATH:" in
  *":$bin:"*) ;;
  *) say "$bin isn't in your PATH yet. Log in again, or type the command's whole path." ;;
esac
say "To update an engine that runs: hpc-hub-engine stop, then connect again."
say "To begin: hpc-hub-engine connect CLUSTER"
}

install_engine
