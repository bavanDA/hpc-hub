#!/bin/sh
# send.sh <run> <cluster> <job...>: sbatch these jobs of a run on this cluster, in this order (HPC Hub's submit).
# Prints "ok <job> <slurm id>" for each sent, and "fail <job> <why>" for the first Slurm turned down (a full queue:
# tidy.sh sends the rest later). Logs them as submitted and pushes.
set -u
if [ $# -lt 3 ]; then echo "usage: send.sh <run> <cluster> <job...>" >&2; exit 2; fi
RUN=$1
CL=$2
shift 2
R=$(cd -- "$(dirname -- "$0")/.." && pwd -P) || exit 1
# shellcheck source=common.sh
. "$R/bin/common.sh"
BASE=${HPCHUB_BASE:-$HOME/.hpc-hub/runs/$RUN}
mkdir -p "$BASE/ids" "$BASE/sent" "$BASE/logs" "$BASE/opts"
rm -f "$BASE/stopped"
locked=0
if lock; then locked=1; else say "the sync clone is busy: the jobs go without their events"; fi
send submitted "$@"
code=$?
if [ "$locked" = 1 ]; then
  commit "sent jobs on $CL" >/dev/null
  sync_push || say "could not push: next time"
  unlock
fi
exit "$code"
