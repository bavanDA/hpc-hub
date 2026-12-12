#!/bin/sh
# job-wrap.sh <run> <job> <cluster> <rank> <command...>: a job of a run on several clusters (HPC Hub). Claims the
# job first (claim.sh); when another cluster has it, this copy stops without running your command. Logs started,
# finished or failed, keeps the end of a failed job's output in reports/, and exits with your command's exit code (so
# Slurm marks a failed job FAILED). On a cluster without the run's agent it also does that cluster's housekeeping
# (tidy.sh) before it ends, so nothing has to stay running there.
set -u
if [ $# -lt 5 ]; then echo "usage: job-wrap.sh <run> <job> <cluster> <rank> <command...>" >&2; exit 2; fi
RUN=$1
JOB=$2
CL=$3
RANK=$4
shift 4
R=$(cd -- "$(dirname -- "$0")/.." && pwd -P) || exit 1
# shellcheck source=common.sh
. "$R/bin/common.sh"
BASE=${HPCHUB_BASE:-$HOME/.hpc-hub/runs/$RUN}
WATCHER=""
# shellcheck disable=SC1091 # written by HPC Hub
[ -f "$BASE/conf" ] && . "$BASE/conf"
ID=${SLURM_JOB_ID:-0}

tidy() { if [ "$WATCHER" = none ]; then sh "$R/bin/tidy.sh" "$RUN" "$CL" >> "$BASE/tidy.log" 2>&1; fi; }

forget() {  # this copy is gone, as if it was never sent: tidy.sh sends another
  if [ "$(cat "$BASE/ids/$JOB" 2>/dev/null)" = "$ID" ]; then rm -f "$BASE/ids/$JOB" "$BASE/sent/$JOB"; fi
}

log_event() {  # log_event <kind> <text> [push]: best effort, the job never waits long for git
  if lock; then
    event "$1" "$JOB" "$2"
    commit "$1 $JOB $CL" >/dev/null 2>&1
    if [ "${3:-}" = push ]; then push_hard || say "could not push the $1 event now"; fi
    unlock
  else
    say "could not log $1: the sync clone stayed busy"
  fi
}

failed() {  # failed <exit code>
  if ! lock; then say "could not log the failure: the sync clone stayed busy"; return; fi
  pull || say "git pull failed: going by what this clone has"
  if [ "$(owner "$JOB")" = "$CL" ]; then
    event failed "$JOB" "job $ID exit $1"
    report "$JOB" "$ID" "exit code $1"
  else
    event lost "$JOB" "job $ID exit $1, after the job went elsewhere"
  fi
  commit "failed $JOB $CL" >/dev/null 2>&1
  push_hard || say "could not push the failure now"
  unlock
}

got=$(sh "$R/bin/claim.sh" "$RUN" "$JOB" "$CL" "$RANK")
case $? in
  0) ;;
  3)
    say "job $JOB already runs on another cluster: this copy stops"
    log_event lost "job $ID" push
    tidy
    exit 0 ;;
  5)
    say "job $JOB was fixed and needs other Slurm options: it is sent again with them"
    forget
    if lock; then
      send resubmitted "$JOB" >&2 || say "could not send $JOB again now"
      commit "$JOB sent again on $CL" >/dev/null 2>&1
      push_hard || say "could not push now"
      unlock
    fi
    exit 0 ;;
  *)
    say "claim of $JOB: $got. GitHub could not be reached from this node, so this copy does not run"
    forget
    log_event noclaim "job $ID"
    exit 75 ;;
esac
say "claim of $JOB: $got"
log_event started "job $ID on ${SLURMD_NODENAME:-?}"
if [ -n "$(grep ' fixed ' "$R/events.log")" ] && lock; then  # a fix is a commit of the project: get it
  if ! out=$(timeout "${HPCHUB_GIT_TIME:-120}" git pull -q --ff-only 2>&1 </dev/null); then
    say "the project here could not be updated: $out"
    event note "$JOB" "ran with the older project files on $CL: git pull failed"
  fi
  unlock
fi

"$@"
code=$?
if [ "$code" -eq 0 ]; then log_event finished "job $ID" push; else failed "$code"; fi
tidy
exit "$code"
