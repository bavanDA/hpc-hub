#!/bin/bash
# linux.sh TEST: app/e2e/TEST.mjs on Linux in CI (.github/workflows/e2e-desktop.yml), on a desktop's session of its
# own: a screen, a session bus and an unlocked keyring (the backend keeps logins there), and a home of its own, so
# each test is a first start and has nothing of the runner's (cluster.mjs and pages.mjs refuse to run without). Its
# picture and steps go to e2e-out/TEST.
set -euo pipefail
test=$1
driver="$HOME/tauri-driver/bin/tauri-driver"
python=$(command -v python)
home="$RUNNER_TEMP/$test"
export E2E_HOME="$home" DOCKER_CONFIG="$HOME/.docker" HOME="$home" XDG_CONFIG_HOME="$home/.config" XDG_CACHE_HOME="$home/.cache" \
  XDG_DATA_HOME="$home/.local/share" XDG_RUNTIME_DIR="$home/run" HPC_HUB_PYTHON="$python"
mkdir -p "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"
# shellcheck disable=SC2016  # $0 and $1 are the inner bash's
xvfb-run -a --server-args="-screen 0 1280x800x24" dbus-run-session -- bash -c '
  echo -n e2e | gnome-keyring-daemon --unlock --components=secrets >/dev/null
  exec node "app/e2e/$1.mjs" --app app/src-tauri/target/debug/hpc-hub --driver "$0" --out "e2e-out/$1"' "$driver" "$test"
