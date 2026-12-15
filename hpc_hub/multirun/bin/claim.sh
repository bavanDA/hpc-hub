#!/bin/sh
# claim.sh <run> <job> <cluster> <rank>: the first thing a job of a run on several clusters does (HPC Hub).
# GitHub takes only one push of a claim, so only one cluster runs each job:
#   claimed    exit 0: this cluster has the job
#   lost       exit 3: another cluster started it first, or it is already done
#   unreached  exit 4: GitHub didn't answer for 10 minutes. The job must not run: nobody could stop a second one
#   outdated   exit 5: the job was fixed after this copy was sent, and needs other Slurm options
set -u
if [ $# -ne 4 ]; then echo "usage: claim.sh <run> <job> <cluster> <rank>" >&2; exit 2; fi
RUN=$1
JOB=$2
CL=$3
RANK=$4
R=$(cd -- "$(dirname -- "$0")/.." && pwd -P) || { echo unreached; exit 4; }
# shellcheck source=common.sh
. "$R/bin/common.sh"
BASE=${HPCHUB_BASE:-$HOME/.hpc-hub/runs/$RUN}
end=$(( $(date +%s) + ${HPCHUB_CLAIM_WAIT:-600} ))

answer() {  # answer <word> <exit code>
  unlock
  echo "$1"
  exit "$2"
}

while :; do
  if lock; then
    if pull; then
      who=$(owner "$JOB")
      if [ -n "$who" ] && [ "$who" != "$CL" ]; then answer lost 3; fi
      if settled "$JOB"; then answer lost 3; fi
      if ! same_opts "$JOB"; then answer outdated 5; fi
      mkdir -p "$R/claims"
      echo "$CL $(now) $RANK $(fixes "$JOB")" > "$R/claims/$JOB"
      event claimed "$JOB" first
      if ! commit "claim $JOB $CL"; then
        say "claim of $JOB: git commit failed"
        g reset -q --hard
      elif push_or_drop; then
        answer claimed 0
      fi  # someone else pushed first: look again
    else
      say "claim of $JOB: GitHub didn't answer"
    fi
    unlock
  else
    say "claim of $JOB: the sync clone is busy"
  fi
  if [ "$(date +%s)" -ge "$end" ]; then echo unreached; exit 4; fi
  pause
done
