#!/bin/sh
# tidy.sh <run> <cluster>: one round of housekeeping of a run on this cluster (HPC Hub). No agent, a few seconds. The
# jobs call it as they end, HPC Hub calls it over SSH while it is open, and watch.sh calls it on the agent's cluster:
#  1. cancel this cluster's waiting copies of jobs another cluster has, or that are done
#  2. a copy that failed without a word (out of time, its node died, stopped for another job): log it and keep the end of its output
#  3. send the jobs that never went here (the queue was full) and the ones the agent fixed, while nobody has them
# Once this cluster reached its SU cap (caps/<cluster>), its waiting copies are cancelled and none go; running ones
# finish. A cap raised later lets them go again.
# Prints state=open, state=done (nothing left to do here) or state=stopped.
# Never touches a job that isn't this run's copy on this cluster.
set -u
if [ $# -ne 2 ]; then echo "usage: tidy.sh <run> <cluster>" >&2; exit 2; fi
RUN=$1
CL=$2
R=$(cd -- "$(dirname -- "$0")/.." && pwd -P) || exit 1
# shellcheck source=common.sh
. "$R/bin/common.sh"
BASE=${HPCHUB_BASE:-$HOME/.hpc-hub/runs/$RUN}
ORDER="$R/order/$CL"
TRIES=3  # copies that could not reach GitHub, before no more are sent here
set -f  # lists are split on spaces, never globbed
mkdir -p "$BASE/ids" "$BASE/sent" "$BASE/round" "$BASE/logs"
if [ -f "$BASE/stopped" ]; then echo state=stopped; exit 0; fi
if [ ! -f "$ORDER" ]; then say "no jobs for $CL in this run"; echo state=done; exit 0; fi
trap 'unlock' EXIT

in_queue() {  # in_queue <slurm id> <job>: its state while in the queue under that job's name, "" once it left
  printf '%s\n' "$Q" | grep -F "$1|hpc-hub-run-$RUN-$2|" | grep "^$1|" | sed 's/.*|//' | head -n 1
}

ended() {  # ended <slurm id>: how it ended, from sacct ("" when sacct doesn't know yet)
  sacct -n -X -P -j "$1" -o State </dev/null 2>/dev/null | head -n 1 | sed 's/ .*//'
}

round() { r=$(cat "$BASE/round/$1" 2>/dev/null); echo "${r:-0}"; }  # the round its last copy here was sent in

wanted() {  # wanted <job>: a copy should go from here: nobody has it, and none went in this round
  [ -z "$(owner "$1")" ] || return 1
  [ ! -f "$BASE/sent/$1" ] || [ "$(round "$1")" -lt "$(fixes "$1")" ] || return 1
  [ "$(grep -cF " $CL noclaim $1 " "$R/events.log")" -lt "$TRIES" ]
}

lock || { say "the sync clone is busy: next time"; echo state=open; exit 0; }
fresh=1
pull || { fresh=0; say "git pull failed: going by what this clone has"; }
capped || :  # worked out once, before the copies are looked at
if Q=$(squeue -h -u "${USER:-$(id -un)}" -o '%i|%j|%T' </dev/null 2>/dev/null); then QOK=1; else QOK=0; fi
go=""
open=0
while read -r JOB _ <&3; do
  [ -n "$JOB" ] || continue
  id=$(cat "$BASE/ids/$JOB" 2>/dev/null)
  who=$(owner "$JOB")
  over=0
  settled "$JOB" && over=1
  if [ -n "$id" ] && [ "$QOK" = 1 ]; then  # Slurm didn't answer: nothing is cancelled on a guess
    st=$(in_queue "$id" "$JOB")
    if [ -n "$st" ]; then
      why=""
      if [ "$st" != RUNNING ]; then  # one that just started finds the claim on its own
        if [ -n "$who" ] && [ "$who" != "$CL" ]; then why="$who has it"
        elif [ "$over" = 1 ]; then why="it is done"
        elif [ "$st" = PENDING ] && ! same_opts "$JOB"; then why="fixed: it goes again with other options"
        elif [ "$st" = PENDING ] && [ "$CAPPED" = yes ]; then why="the SU cap on $CL is reached"
        fi
      fi
      if [ -n "$why" ] && scancel "$id" </dev/null; then
        event cancelled "$JOB" "job $id: $why"
        rm -f "$BASE/ids/$JOB"
        case "$why" in fixed*|*"SU cap"*) rm -f "$BASE/sent/$JOB" ;; esac  # it may go again
        id=""
      fi
    else
      end=$(ended "$id")
      case "$end" in
        FAILED|OUT_OF_MEMORY|TIMEOUT|NODE_FAIL|BOOT_FAIL|DEADLINE|PREEMPTED)
          # a copy of an earlier round, or of a job another cluster has: nobody needs to look at it
          if [ "$over" = 0 ] && { [ -z "$who" ] || [ "$who" = "$CL" ]; } && [ "$(round "$JOB")" -ge "$(fixes "$JOB")" ] &&
             ! grep -qF " $CL failed $JOB job $id " "$R/events.log"; then
            event failed "$JOB" "job $id $end"
            report "$JOB" "$id" "$end"
          fi
          rm -f "$BASE/ids/$JOB"
          id="" ;;
        "") ;;  # sacct doesn't know it yet: next time
        *)  # finished, or cancelled by you
          rm -f "$BASE/ids/$JOB"
          id="" ;;
      esac
    fi
  fi
  if [ -z "$id" ] && [ "$over" = 0 ] && wanted "$JOB"; then go="$go $JOB"; fi
  if [ -n "$id" ] || [ "$over" = 0 ]; then open=1; fi
done 3< "$ORDER"
if [ -n "$go" ] && [ "$fresh" = 1 ] && [ "$CAPPED" != yes ]; then  # only when sure that nobody has them
  # a fixed job can go again: its project files are brought up to date as it starts (job-wrap.sh)
  for JOB in $go; do
    kind=submitted
    [ "$(fixes "$JOB")" -eq 0 ] || kind=resubmitted
    send "$kind" "$JOB" >/dev/null || { say "Slurm didn't take $JOB: next time"; break; }
  done
fi
commit "housekeeping on $CL" >/dev/null
sync_push || say "could not push: next time"
unlock
if [ "$open" = 1 ]; then echo state=open; else echo state=done; fi
exit 0
