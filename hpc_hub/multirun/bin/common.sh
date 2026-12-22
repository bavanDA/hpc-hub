# shellcheck shell=sh
# Shared by claim.sh, job-wrap.sh, tidy.sh, watch.sh, send.sh and stop.sh of a run on several clusters (HPC Hub). Sourced, after the
# caller set R: the run's folder (.hpchub/runs/<run>) in this cluster's own clone of the project's hpc-hub-runs
# branch, the "sync clone" under ~/.hpc-hub/runs/<run>/sync, which only these scripts change (never your working
# folder), and CL: this cluster's id. POSIX sh; needs git, coreutils, grep and sed.
#
# Rules that keep every clone able to pull: events.log and notes.md only ever get lines added (.gitattributes merges
# them as a union), and a change to claims/ is pushed at once or dropped (push_or_drop), never left behind.
#
# A fix opens a job again: a claim holds only for the round it was made in, and a job's round is how many times it was
# fixed (its "fixed" lines in events.log, which no merge can lose). So nobody has to take an old claim away.

TOP=$(git -C "$R" rev-parse --show-toplevel 2>/dev/null) || TOP=""
LOCK="$TOP/.git/hpchub.lock"
export GIT_TERMINAL_PROMPT=0  # nobody is there to type a password

now() {  # epoch seconds; tests give the time with HPCHUB_NOW
  if [ -n "${HPCHUB_NOW:-}" ]; then echo "$HPCHUB_NOW"; else date +%s; fi
}

pause() {  # a short random wait between tries, so clusters that collided don't collide again
  if [ -n "${HPCHUB_PAUSE:-}" ]; then sleep "$HPCHUB_PAUSE"; return; fi
  n=$(od -An -N1 -tu1 /dev/urandom 2>/dev/null | tr -dc 0-9)
  sleep $(( ${n:-0} % 3 + 1 ))
}

say() {  # a line in the job's or the watcher's log
  echo "$(date '+%F %T') hpc-hub: $*" >&2
}

setting() {  # setting <key> <default>: a number or true/false from run.json, which HPC Hub writes one key a line
  v=$(sed -n "s/^  \"$1\": *\([0-9a-z][0-9a-z]*\).*/\1/p" "$R/run.json" 2>/dev/null | head -n 1)
  echo "${v:-$2}"
}

lock() {  # every job of this run on this cluster shares the sync clone: one git command at a time
  [ -n "$TOP" ] || return 1
  i=0
  while ! mkdir "$LOCK" 2>/dev/null; do
    # a holder that died (its node failed) leaves the lock: older than 10 minutes is taken over
    if [ -d "$LOCK" ] && [ $(( $(date +%s) - $(stat -c %Y "$LOCK" 2>/dev/null || date +%s) )) -gt 600 ]; then
      say "taking over a lock left for over 10 minutes"
      rmdir "$LOCK" 2>/dev/null
      continue
    fi
    i=$((i + 1))
    [ "$i" -lt "${HPCHUB_LOCK_WAIT:-240}" ] || return 1
    sleep 0.5
  done
  LOCKED=1
  # a git that was killed leaves its own lock, and only the holder of ours runs git here
  if [ -f "$TOP/.git/index.lock" ]; then find "$TOP/.git/index.lock" -mmin +10 -exec rm -f {} + 2>/dev/null; fi
  return 0
}

unlock() {
  if [ "${LOCKED:-}" = 1 ]; then rmdir "$LOCK" 2>/dev/null; LOCKED=""; fi
}

no_hooks() (  # no_hooks <folder> <git's arguments>: git there with your settings but no hook of yours. They are for
  # your work: one that fails or asks would stop the run, and one can run a file of the project. core.hooksPath turns
  # off those in a folder; those named in git's settings (git 2.54 and later) are turned off by name, in the
  # environment of this git alone (the ( ) of this function). A node that can't reach GitHub must not hang a job
  dir=$1
  shift
  n=${GIT_CONFIG_COUNT:-0}
  while IFS= read -r k; do
    [ -n "$k" ] || continue
    k="${k%.*}.enabled"
    export "GIT_CONFIG_KEY_$n=$k" "GIT_CONFIG_VALUE_$n=false"
    n=$((n + 1))
  done <<HOOKS
$(git -C "$dir" config --name-only --get-regexp '^hook\..*\.(command|event)$' 2>/dev/null)
HOOKS
  if [ "$n" -gt 0 ]; then export GIT_CONFIG_COUNT="$n"; fi
  if ! git -C "$dir" config user.email >/dev/null 2>&1; then
    set -- -c user.name="HPC Hub" -c user.email="hpc-hub@localhost" "$@"
  fi
  timeout "${HPCHUB_GIT_TIME:-120}" git -C "$dir" -c core.hooksPath=/dev/null "$@"
)

g() {  # git in the sync clone; your own name on its commits when git knows it, else HPC Hub's. It keeps the lock's time
  # up to date, so a script still at work is never taken for one that died
  if [ "${LOCKED:-}" = 1 ]; then touch -c "$LOCK" 2>/dev/null; fi
  no_hooks "$TOP" "$@"
}

event() {  # event <kind> <job> <text>: one line in events.log (committed with the next commit)
  printf '%s %s %s %s %s\n' "$(now)" "$CL" "$1" "${2:--}" "${3:-}" >> "$R/events.log"
}

commit() {  # commit <message>: what changed in the run's folder; nothing changed is fine
  g add -A -- "$R" || return 1
  g diff --cached --quiet && return 0
  g -c commit.gpgsign=false commit -q --no-verify -m "$1"  # nobody is there to unlock a signing key
}

pull() {  # the others' claims, events and notes. 1 when git didn't answer
  g pull -q --rebase >/dev/null 2>&1 && return 0
  if [ -d "$TOP/.git/rebase-merge" ] || [ -d "$TOP/.git/rebase-apply" ]; then
    g rebase --abort >/dev/null 2>&1
    # it can't merge (it never should): take theirs, keep our events lines
    if g fetch -q >/dev/null 2>&1; then
      say "pull did not merge: taking the shared copy, keeping this cluster's events"
      cp "$R/events.log" "$TOP/.git/hpchub-ours" 2>/dev/null
      g reset -q --hard "@{u}" || return 1
      if [ -f "$TOP/.git/hpchub-ours" ]; then
        cp "$R/events.log" "$TOP/.git/hpchub-theirs" 2>/dev/null || : > "$TOP/.git/hpchub-theirs"
        grep -vxF -f "$TOP/.git/hpchub-theirs" "$TOP/.git/hpchub-ours" >> "$R/events.log"
        rm -f "$TOP/.git/hpchub-ours" "$TOP/.git/hpchub-theirs"
        commit "events of $CL"
      fi
      return 0
    fi
  elif [ -n "$(g status --porcelain 2>/dev/null)" ]; then
    # a script that was cut off left lines it didn't commit, and git pulls into a clean folder only. A claim is pushed
    # at once or dropped, so one left like that is dropped
    g checkout -q HEAD -- "$R/claims" 2>/dev/null
    g clean -fdq -- "$R/claims" 2>/dev/null
    commit "left over on $CL" >/dev/null && [ -z "$(g status --porcelain 2>/dev/null)" ] && pull && return 0
  fi
  return 1
}

sync_push() {  # push this clone's commits, pulling first when someone else pushed. 1 when it couldn't
  i=0
  while [ "$i" -lt 5 ]; do
    i=$((i + 1))
    g push -q --no-verify >/dev/null 2>&1 && return 0
    pull || return 1
    pause
  done
  return 1
}

push_or_drop() {  # the last commit (a claim) goes out now, or it is taken back: 0 pushed, 1 taken back
  g push -q --no-verify >/dev/null 2>&1 && return 0
  g reset -q --hard HEAD~1
  return 1
}

fixes() {  # fixes <job>: how many times it was fixed, which is its round
  awk -v j="$1" '$3 == "fixed" && $4 "" == j "" && !seen[$0]++ {n++} END {print n + 0}' "$R/events.log" 2>/dev/null
}

owner() {  # owner <job>: the cluster that has it, "" when none does or the job was fixed since
  o_cl=""
  o_round=""
  [ -f "$R/claims/$1" ] && read -r o_cl _ _ o_round < "$R/claims/$1"
  case "$o_round" in *[!0-9]*) o_round="" ;; esac
  if [ -n "$o_cl" ] && [ "${o_round:-0}" -ge "$(fixes "$1")" ]; then echo "$o_cl"; fi
}

same_opts() {  # same_opts <job>: this cluster's copy was sent with the sbatch options the job has now
  [ "$(cat "$R/opts/$1" 2>/dev/null)" = "$(cat "$BASE/opts-sent/$1" 2>/dev/null)" ]
}

push_hard() {  # what a job says as it ends must get out: without it the job looks lost. Up to 5 minutes
  p_end=$(( $(date +%s) + ${HPCHUB_END_WAIT:-300} ))
  until sync_push; do
    [ "$(date +%s)" -lt "$p_end" ] || return 1
    sleep "${HPCHUB_PAUSE:-20}"
  done
}

report() {  # report <job> <slurm id> <how it ended>: the end of its output into reports/, for the agent on another
  # cluster. Only where HPC Hub made that folder: it does so when the repo on GitHub is private.
  [ -d "$R/reports" ] || return 0
  { echo "Job $1 on $CL, Slurm job $2: $3"
    echo
    if [ -f "$BASE/logs/$1-$2.out" ]; then tail -n 80 "$BASE/logs/$1-$2.out" | tail -c 20000; else echo "(no output)"; fi
  } > "$R/reports/$1-$CL-$2.txt"
}

settled() {  # settled <job>: finished somewhere, or its fixes ran out
  grep -qF " finished $1 " "$R/events.log" || grep -qF " failed $1 gave up" "$R/events.log"
}

su_spent() {  # SU this run's jobs used on this cluster so far, running ones too, as Slurm bills them (the billing
  # number by the time run, by the priority's usage factor, over SU_PER: conf's billing for 1 SU an hour). 1 when sacct
  # didn't answer
  per=$(sed -n 's/^SU_PER=\([0-9][0-9]*\)$/\1/p' "$BASE/conf" 2>/dev/null | head -n 1)
  since=$(date -d "@$(setting created 0)" +%Y-%m-%dT%H:%M:%S 2>/dev/null) || since=now-30days
  fac=$(sacctmgr -n -P show qos format=name,usagefactor </dev/null 2>/dev/null)
  out=$(sacct -X -n -P -u "${USER:-$(id -un)}" -S "$since" -E now -o JobName,QOS,ElapsedRaw,AllocTRES \
        </dev/null 2>/dev/null) || return 1
  printf '%s\n@@\n%s\n' "$fac" "$out" | awk -F'|' -v pre="hpc-hub-run-$RUN-" -v per="${per:-1}" '
    $0 == "@@" {jobs = 1; next}
    !jobs {if ($1 != "") f[$1] = ($2 == "" ? 1 : $2); next}
    index($1, pre) == 1 {b = 0; if (match($4, /billing=[0-9]+/)) b = substr($4, RSTART + 8, RLENGTH - 8)
                         s += b * $3 / 3600 * (($2 in f) ? f[$2] : 1) / (per > 0 ? per : 1)}
    END {printf "%d\n", s}'
}

su_cap() {  # the SU cap on this cluster (caps/<cluster>, whole SU), "" for none
  { tr -dc 0-9 < "$R/caps/$CL"; } 2>/dev/null
}

capped() {  # 0 when this cluster reached its SU cap: no new job starts here. Worked out once a script run (CAPPED)
  if [ -z "${CAPPED:-}" ]; then
    CAPPED=no
    cap=$(su_cap)
    if [ -n "$cap" ]; then
      if spent=$(su_spent); then
        if [ "$spent" -ge "$cap" ]; then
          CAPPED=yes
          # said once for each cap: a cap raised later and reached again is said again
          if [ "$(cat "$BASE/capped" 2>/dev/null)" != "$cap" ]; then
            event capped - "$spent of $cap SU"
            echo "$cap" > "$BASE/capped"
          fi
        fi
      else
        say "sacct didn't answer: the SU used here are not known, so jobs still go"
      fi
    fi
  fi
  [ "$CAPPED" = yes ]
}

settle() {  # what an earlier send that was cut off didn't note: noted now, when Slurm took the job. The caller holds the
  # lock
  if [ -n "$(ls "$BASE/sending/$CL" 2>/dev/null)" ]; then sh "$BASE/submit.sh" settle </dev/null; fi
}

times_sent() { (cd "$BASE" && grep -rc '' known 2>/dev/null); }

queue() {  # your queue on this cluster into Q, "<id>|<name>|<state>" a line; 1 when Slurm didn't answer. First how
  # often each job was sent by now, for send: before the look that finds which are missing, not after it
  TIMES=$(times_sent)
  Q=$(squeue -h -u "${USER:-$(id -un)}" -o '%i|%j|%T' </dev/null 2>/dev/null)
}

copies() {  # after queue: how each job of this cluster stands, in its order, all read at once (a run may have
  # thousands): "<job> <round> <over 0|1> <owner> <id> <id sent> <round sent> <state in the queue> <same options 0|1>
  # <noclaims>", "-" for none. The same answers as fixes, settled, owner and same_opts give for one job
  { sed 's/^/O /' "$R/order/$CL"
    sed 's/^/E /' "$R/events.log"
    (cd "$R" && grep -r '' claims opts) | sed 's/^/F /'
    (cd "$BASE" && grep -r '' ids sent round known opts-sent) | sed 's/^/F /'
    printf '%s\n' "$Q" | sed 's/^/Q /'
  } 2>/dev/null | awk -v cl="$CL" '
    function or_none(x) {return x == "" ? "-" : x}
    $1 == "O" {if (NF > 1) job[++n] = $2; next}
    $1 == "E" {
      if ($4 == "fixed" && !seen[$0]++) fixed[$5]++
      if ($4 == "finished" || ($4 == "failed" && $6 == "gave" && $7 == "up")) over[$5] = 1
      if ($4 == "noclaim" && $3 == cl) noclaim[$5]++
      next}
    $1 == "Q" {split(substr($0, 3), q, "|"); state[q[1]] = q[3]; next}
    {s = substr($0, 3); p = index(s, ":"); v = substr(s, p + 1); s = substr(s, 1, p - 1)
     p = index(s, "/"); d = substr(s, 1, p - 1); j = substr(s, p + 1)
     if (d == "known") last[j] = v
     else if (d == "opts" || d == "opts-sent") opts[d, j] = opts[d, j] v "\n"
     else if (!((d, j) in val)) val[d, j] = v}
    END {
      for (i = 1; i <= n; i++) {
        j = job[i]; r = fixed[j] + 0
        split(val["claims", j], c, " "); own = c[1]
        if ((c[4] ~ /[^0-9]/ ? 0 : c[4] + 0) < r) own = ""
        id = val["ids", j]; was = val["sent", j]
        split(last[j], k, " "); if (k[2] != "" && k[2] != cl) id = was = ""  # of a cluster with the same home folder
        a = opts["opts", j]; b = opts["opts-sent", j]; sub(/\n+$/, "", a); sub(/\n+$/, "", b)
        print j, r, over[j] + 0, or_none(own), or_none(id), or_none(was), val["round", j] + 0, \
              or_none(state[id != "" ? id : was]), (a == b) + 0, noclaim[j] + 0
      }}'
}

send() {  # send <kind> <job...>: sbatch each through this cluster's submit.sh (made by HPC Hub), in this cluster's
  # order. It logs <kind> (submitted, resubmitted; auto: resubmitted when the job was fixed), and sends none twice
  # wherever an earlier try was cut off. Prints "ok <job> <id>" for each, or "wait <job> <why>" when Slurm doesn't say
  # yet whether it took an earlier try. It ends at the first with "fail <job> <why>" (a full queue: tidy.sh sends the
  # rest later), "later <job>" (HPCHUB_SEND_UNTIL is past, or the run was stopped), or "capped <job>" when this cluster
  # reached its SU cap (2: none went). A job not in order/<cluster> never goes: none there with Jobs here off. The
  # caller holds the lock and commits.
  kind=$1
  shift
  if capped; then echo "capped $1"; return 2; fi
  if [ ! -f "$R/order/$CL" ]; then echo "fail $1 not a job of $CL in this run"; return 1; fi
  touch "$R/events.log"
  # with how often each had been sent when it was looked at (queue): submit.sh sends none that went since, by another
  # script that took the lock over
  { printf '%s\n' "${TIMES-$(times_sent)}"; echo @@; printf '%s\n' "$@"; } | awk -v kind="$kind" '
    f == 1 {if (NF) {job[++n] = $1; here[$1] = 1}; next}
    f == 2 {if ($3 == "fixed" && !seen[$0]++) fixed[$4]++; next}
    $0 == "@@" {jobs = 1; next}
    !jobs {p = index($0, ":"); times[substr($0, 7, p - 7)] = substr($0, p + 1); next}
    {go[$1] = 1; if (!($1 in here)) other[++m] = $1}
    END {
      for (i = 1; i <= n; i++) if ((j = job[i]) in go)
        print j, fixed[j] + 0, (kind != "auto" ? kind : fixed[j] ? "resubmitted" : "submitted"), times[j] + 0
      for (i = 1; i <= m; i++) print other[i], "none", kind, 0
    }' f=1 "$R/order/$CL" f=2 "$R/events.log" f=3 - | sh "$BASE/submit.sh" -
}

unschedule() {  # take this run's watcher out of scrontab
  command -v scrontab >/dev/null 2>&1 || return 0
  cur=$(scrontab -l 2>/dev/null) || return 0
  case "$cur" in *"# hpc-hub-run-$RUN begin"*) ;; *) return 0 ;; esac
  printf '%s\n' "$cur" | sed "/^# hpc-hub-run-$RUN begin\$/,/^# hpc-hub-run-$RUN end\$/d" > "$BASE/scrontab.new"
  scrontab "$BASE/scrontab.new" </dev/null && rm -f "$BASE/scrontab.new"
}
