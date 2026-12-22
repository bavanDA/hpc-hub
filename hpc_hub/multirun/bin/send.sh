#!/bin/sh
# send.sh <run> <cluster> [<job...>]: sbatch the jobs of a run on this cluster (these, or all), in its order (HPC Hub's
# submit). Run again, it goes on from where the last one ended: a job that is in the queue, runs or ran here stays.
# Prints "ok <job> <slurm id>" for each that Slurm has, "off <job>" for one another cluster has or that is done, and
# what common.sh's send says of the others. "busy": other scripts of the run are at work here, and nothing was sent.
# HPCHUB_SEND_UNTIL (epoch seconds): no sbatch from then on, tidy.sh sends the rest. Without it, 200 seconds.
set -u
if [ $# -lt 2 ]; then echo "usage: send.sh <run> <cluster> [<job...>]" >&2; exit 2; fi
RUN=$1
CL=$2
shift 2
R=$(cd -- "$(dirname -- "$0")/.." && pwd -P) || exit 1
# shellcheck source=common.sh
. "$R/bin/common.sh"
BASE=${HPCHUB_BASE:-$HOME/.hpc-hub/runs/$RUN}
HPCHUB_SEND_UNTIL=${HPCHUB_SEND_UNTIL:-$(( $(date +%s) + 200 ))}
export HPCHUB_SEND_UNTIL
set -f  # lists are split on spaces, never globbed
mkdir -p "$BASE/ids" "$BASE/sent" "$BASE/logs" "$BASE/opts"
# a connection that broke, or a stop signal (submit.sh ends then): what was sent is still logged and pushed, and the
# lock let go
trap ':' HUP INT TERM PIPE
trap 'unlock' EXIT
if [ ! -f "$R/order/$CL" ]; then echo "fail ${1:--} not a job of $CL in this run"; exit 1; fi
busy=0
if lock; then
  rm -f "$BASE/stopped"
  pull || say "git pull failed: going by what this clone has"
  settle
else
  busy=1
fi
if queue; then QOK=1; else QOK=0; fi
names=" $* "
go=""
gone=""
while read -r JOB rnd over who _ was wasr st _ _ <&3; do
  [ -n "$JOB" ] || continue
  if [ $# -gt 0 ]; then case "$names" in *" $JOB "*) ;; *) continue ;; esac; fi
  if [ "$over" = 1 ] || { [ "$who" != - ] && [ "$who" != "$CL" ]; }; then echo "off $JOB"
  elif [ "$st" != - ]; then echo "ok $JOB $was"
  elif [ "$was" = - ] || [ "$wasr" -lt "$rnd" ]; then go="$go $JOB"
  elif [ "$who" = "$CL" ] || [ "$QOK" = 0 ]; then echo "ok $JOB $was"
  else gone="$gone $JOB|$was"
  fi
done 3<<EOF_C
$(copies)
EOF_C
if [ -n "$gone" ]; then  # sent, not in the queue, and never claimed: it goes again only when Slurm says that it ended
  since=$(date -d "@$(setting created 0)" +%Y-%m-%dT%H:%M:%S 2>/dev/null) || since=now-30days
  S=$(sacct -n -X -P -u "${USER:-$(id -un)}" -S "$since" -o JobIDRaw,JobName,State </dev/null 2>/dev/null) || S=""
  # shellcheck disable=SC2086
  G=$({ printf '%s\n' "$S"; echo @@; printf '%s\n' $gone; } | awk -F'|' '
    $0 == "@@" {jobs = 1; next}
    !jobs {if ($3 != "" && $3 !~ /^(PENDING|RUNNING|REQUEUED|RESIZING|SUSPENDED|CONFIGURING|COMPLETING)/) ended[$1] = 1
           next}
    {print (($2 in ended) ? "go" : "ok"), $1, $2}')
  while read -r word JOB was <&3; do
    if [ "$word" = go ]; then go="$go $JOB"; else echo "ok $JOB $was"; fi
  done 3<<EOF_G
$G
EOF_G
fi
if [ "$busy" = 1 ]; then echo busy; exit 1; fi
for JOB in "$@"; do  # a name that is no job here is said so (send)
  awk -v j="$JOB" '$1 "" == j "" {f = 1} END {exit !f}' "$R/order/$CL" || go="$go $JOB"
done
code=0
if [ -n "$go" ]; then
  # shellcheck disable=SC2086
  send auto $go
  code=$?
fi
commit "sent jobs on $CL" >/dev/null
sync_push || say "could not push: next time"
unlock
exit "$code"
