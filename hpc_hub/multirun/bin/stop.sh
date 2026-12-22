#!/bin/sh
# stop.sh <run> <cluster>: stop a run on this cluster (HPC Hub): cancel its copies still waiting and its agent
# (scrontab entry or job). Copies already running go on. Prints "cancelled <job> <slurm id>" for each.
set -u
if [ $# -ne 2 ]; then echo "usage: stop.sh <run> <cluster>" >&2; exit 2; fi
RUN=$1
CL=$2
R=$(cd -- "$(dirname -- "$0")/.." && pwd -P) || exit 1
# shellcheck source=common.sh
. "$R/bin/common.sh"
BASE=${HPCHUB_BASE:-$HOME/.hpc-hub/runs/$RUN}
PREFIX="hpc-hub-run-$RUN-"
mkdir -p "$BASE"
touch "$BASE/stopped"  # a send still at work ends at its next job (submit.sh)
trap 'unlock' EXIT
trap 'exit 1' HUP INT TERM
trap ':' PIPE
locked=0
if lock; then locked=1; pull || say "git pull failed"; fi
code=0
Q=$(squeue -h -u "${USER:-$(id -un)}" -o '%i|%j|%T' </dev/null 2>/dev/null) || { say "squeue failed"; code=1; Q=""; }
while IFS= read -r line; do
  [ -n "$line" ] || continue
  id=${line%%|*}
  rest=${line#*|}
  name=${rest%|*}
  st=${rest##*|}
  case "$name" in "$PREFIX"*) ;; *) continue ;; esac
  job=${name#"$PREFIX"}
  if [ "$job" = watch ]; then
    scancel "$id" </dev/null || code=1
  elif [ "$st" = PENDING ]; then
    if scancel "$id" </dev/null; then
      echo "cancelled $job $id"
      [ "$locked" = 1 ] && event cancelled "$job" "job $id: stopped"
      rm -f "$BASE/ids/$job" "$BASE/sent/$job"  # submitted again, it goes again
    else
      code=1
    fi
  fi
done <<EOF_Q
$Q
EOF_Q
unschedule || code=1
if [ "$locked" = 1 ]; then
  event note - "stopped on $CL"
  commit "stopped on $CL" >/dev/null
  sync_push || say "could not push"
  unlock
fi
exit "$code"
