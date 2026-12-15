#!/bin/sh
# cap.sh <run> <cluster> [<SU>|none]: the SU cap of a run on this cluster (HPC Hub). Given a whole number of SU or
# "none", it is set first (caps/<cluster>, pushed for the board on the other clusters). Prints "cap=<SU>" (empty: no
# cap) and "spent=<SU>" (empty: sacct didn't answer). tidy.sh acts on a new cap: run it next.
set -u
if [ $# -lt 2 ] || [ $# -gt 3 ]; then echo "usage: cap.sh <run> <cluster> [<SU>|none]" >&2; exit 2; fi
RUN=$1
CL=$2
R=$(cd -- "$(dirname -- "$0")/.." && pwd -P) || exit 1
# shellcheck source=common.sh
. "$R/bin/common.sh"
BASE=${HPCHUB_BASE:-$HOME/.hpc-hub/runs/$RUN}
if [ $# -eq 3 ]; then
  case "$3" in
    none) new="" ;;
    ""|*[!0-9]*) echo "usage: cap.sh <run> <cluster> [<SU>|none]" >&2; exit 2 ;;
    *) new=$3 ;;
  esac
  lock || { echo "error=busy"; exit 1; }
  trap 'unlock' EXIT
  pull || say "git pull failed: going by what this clone has"
  mkdir -p "$R/caps"
  if [ -n "$new" ]; then echo "$new" > "$R/caps/$CL"; else rm -f "$R/caps/$CL"; fi
  event cap - "SU cap ${new:-none}"
  commit "SU cap on $CL: ${new:-none}" >/dev/null
  sync_push || say "could not push: next time"
fi
echo "cap=$(su_cap)"
if spent=$(su_spent); then echo "spent=$spent"; else echo "spent="; fi
