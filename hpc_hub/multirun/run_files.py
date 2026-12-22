"""The files of a run on several clusters, as text. ops.py puts them on the clusters.

In the project's repo, on the branch hpc-hub-runs (BRANCH), .hpchub/runs/<run>/ (shared through GitHub):
    run.json            the run: clusters with their rank and folder, the agent on one of them; jobs; fix_tries...
    order/<cluster>     the jobs in the order that cluster starts them, "<job> <nice>" a line (plan.py). None for a
                        cluster with Jobs here off ("jobs": false in run.json): the scripts send nothing there
    minutes             "<job> <its time limit in minutes>" a line
    claims/<job>        "<cluster> <epoch> <rank> <round>": made by the job that started first (bin/claim.sh). It holds
                        until the job is fixed, which starts its next round
    opts/<job>          sbatch options a fix changed (more memory), for every cluster
    reports/            the end of each failed job's output, <job>-<cluster>-<slurm id>.txt, so the agent can read it
                        from another cluster. Only there when the repo is private on GitHub (ops.py)
    notes.md            the agent's notes: "## <ISO time> <agent> on <cluster>", then the text
    events.log          "<epoch> <cluster> <kind> <job> <text>" a line
    .gitattributes      events.log and notes.md merge as a union: clusters adding lines never conflict
    bin/*.sh            claim, job-wrap, tidy, watch, send, stop (POSIX sh: git, coreutils, grep, sed, Slurm)

One cluster has the agent (its "agent" in run.json; the others' is ""). Nothing keeps running on the others: their
jobs do the housekeeping there as they end (bin/tidy.sh), and so does HPC Hub while it is open (visits.py). A run
made by an older HPC Hub has an agent on every cluster, and its own copy of the scripts that work that way.

On each cluster, ~/.hpc-hub/runs/<run>/ (that cluster's own):
    sync/               a clone of that branch only, which only the scripts change (never your working folder)
    conf                PROJECT, AGENT and WATCHER (scrontab, job, or none: the agent is elsewhere) for the scripts
    job.sh              the batch script: job-wrap.sh, then your script, in the project folder
    submit.sh           sbatch of a job, once, with its size, nice and the cluster's account and queue
    agent.sh            the agent (Claude or Codex) on one prompt, non-interactive; on its cluster only
    watch-job.sh        its watcher as a 1-core job, where scrontab is off
    ids/, sent/, round/, known/, sending/, opts-sent/, handled/, opts/, logs/, last-look, stopped: the scripts' own
                        state (known: every Slurm id a job had; sending: marks of an sbatch that may be at work)"""

import io
import json
import re
import secrets
import shlex
import tarfile
import time
from dataclasses import replace
from pathlib import Path

from ..agents.ask_all import headless, shell_path
from ..agents.catalog import BY_ID, CLAUDE, CODEX, CODEX_NOTE, CODEX_NOTE_SET, Agent
from ..compute import limits, slurm_args
from ..core.config import AgentSettings, ComputeProfile
from ..core.text import t
from ..files.remote_fs import WHOLE_SH
from .mailbox import PRIVATE_HOME
from .picks import flag, su_cap
from .plan import make_plan, memory_gb

BIN = Path(__file__).parent / "bin"
SCRIPTS = ("common.sh", "claim.sh", "job-wrap.sh", "tidy.sh", "watch.sh", "send.sh", "stop.sh", "cap.sh")
# The runs live on a branch of their own in the project's repo, holding nothing else: the clusters' many small
# commits (claims, events, notes) never mix into your branch, so your pushes and the agents' fixes to your code are
# never turned down for them, and each cluster's sync clone is small.
BRANCH = "hpc-hub-runs"
RUNS = ".hpchub/runs"  # on that branch
HOME_RUNS = ".hpc-hub/runs"  # under $HOME on each cluster
JOB_PREFIX = "hpc-hub-run-"  # never a node to reuse (connect/nodes.py NOT_REUSED)
FIX_TRIES = 2
# A run's id goes into shell lines and file names on every cluster of the run, and HPC Hub reads it from run.json on
# GitHub, which the agent can write: one that isn't like this never reaches a shell (new_run_id makes them)
RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
SIZES = ("max_node_mem_gb", "max_node_cores")  # a cluster's biggest node, kept in run.json for its plan
BILLING = ("partition", "account", "qos")  # the queue, group and priority picked for a cluster; none: its settings'

WATCH_EVERY = 5  # minutes between looks
WATCH_MEM_GB = 4  # the agent's command line tool needs a little room
WATCH_TIME = "1-00:00:00"  # the watcher job's time when the cluster's longest isn't known; it sends itself again
SCRON_TIME = "01:30:00"  # one look from scrontab: an agent's fix may take up to an hour (watch.sh)
# what the watcher's Claude may do without asking (nobody is there to answer): commands that take no file to read or
# write, to look at jobs. Reading and changing files it does with Claude's accept-edits mode, which reaches only the
# folder it runs in (its own copy of the project) and its own folder ($OUT, given with
# --add-dir). It commits nothing: watch.sh commits what it leaves and proposes that to you. Left out, as each reads or
# writes a path it is given: Read, Edit and Write listed bare (every path), cat, head, tail, ls and grep, git add
# (--pathspec-from-file), git commit (-F, --template), git log and git diff (--output), and sacct (--file). No git
# status: Claude runs that unasked, but the copy has no repository and it can make none (CLAUDE_DENIED). No git pull or
# push, no sbatch or scancel: the watcher does those.
CLAUDE_TOOLS = "Bash(scontrol show:*),Bash(squeue:*)"
# what it may never change, even where it may edit: git's own files, there and in any folder below (hooks run on the
# next commit), the settings and instructions an agent loads in that folder, and what makes a code host or an editor
# run something (the same list as NEVER_PROPOSED in bin/watch.sh). An Edit rule keeps Write out too
AGENT_FILES = (".claude/**", ".mcp.json", "CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "AGENTS.override.md",
               ".codex/**", ".agents/**", ".cursor/**", ".cursorrules", ".gemini/**", "GEMINI.md")
CONTROL_FILES = (".github/**", ".gitlab-ci.yml", ".gitlab/**", ".circleci/**", ".travis.yml", ".buildkite/**",
                 ".drone.yml", ".woodpecker/**", ".woodpecker.yml", ".gitea/**", ".forgejo/**", ".cirrus.yml",
                 "azure-pipelines.yml", ".azure-pipelines/**", "bitbucket-pipelines.yml", "appveyor.yml",
                 ".appveyor.yml", "Jenkinsfile", ".pre-commit-config.yaml", ".husky/**", ".vscode/**",
                 ".devcontainer/**", ".gitmodules")
CLAUDE_DENIED = ",".join(f"Edit(./{path})" for path in (".git", ".git/**", "**/.git", "**/.git/**", *AGENT_FILES,
                                                        *CONTROL_FILES))
# and only HPC Hub's own settings: none of yours (~/.claude/settings.json allow rules would widen the list above),
# none of the project's, and no MCP servers
# and only these of its tools: to read and change files, and the commands above. No worktrees, scheduled or remote
# runs, workflows, subagents or web
CLAUDE_ALONE = "--setting-sources '' --strict-mcp-config --tools Bash,Read,Edit,Write,Glob,Grep"
# Codex's own workspace-write sandbox reads every file you can read, and writes in /tmp. The watcher's Codex gets a
# permissions profile (Codex's [permissions]) instead: it reads the system's own folders, its copy of the project and
# $OUT, writes in the last two only, and has no network. None of your Codex settings apply (a sandbox_mode there would
# turn the profile off, a rule there lets a command run outside it, and MCP servers run outside it), its commands get
# none of your variables but the basic ones, and it has no web search, apps, plugins or hooks.
CODEX_OFF = ("apps", "plugins", "remote_plugin", "hooks", "shell_snapshot", "browser_use", "computer_use")
# Before Codex starts, one command in that sandbox tries to read the prompt file, which is outside it: Codex starts
# only when that was refused and $OUT could be written. A node where the sandbox can't work, or a Codex without
# permissions profiles, says so in the log, and Codex never runs with more than this.
CODEX_SANDBOX = r"""no_codex() { echo "HPC Hub did not start Codex: $1" >&2; exit 1; }
copy=$(pwd -P) && out=$(cd -- "${OUT:?}" && pwd -P) && mkdir -p "$out/tmp" || no_codex "its folders are not there"
# Codex's sandbox starts Codex's own program again inside it, so that one file is readable too
bin=$(@CODEX@ sandbox -P :read-only -- sh -c 'readlink -f "$(command -v codex-linux-sandbox)"' </dev/null) || bin=""
case "$bin" in
  /*) ;; *) no_codex "its sandbox does not work on this node (it needs a Codex with permissions profiles)" ;;
esac
case "$copy$out$bin" in *[\\\'\"]*) no_codex "a quote or backslash in the name of a folder it needs" ;; esac
if grep -qs sandbox_mode /etc/codex/*.toml; then no_codex "the cluster's /etc/codex settings set sandbox_mode"; fi
files="\":minimal\"=\"read\",\"$bin\"=\"read\",\"$out\"=\"write\""
files="$files,\":workspace_roots\"={\".\"=\"write\",\".git\"=\"read\",\".codex\"=\"read\"}"
set -- "$1" -c "permissions.hpchub={filesystem={$files},network={enabled=false}}" -c 'default_permissions="hpchub"' \
  -c "shell_environment_policy={inherit=\"core\",set={OUT=\"$out\",TMPDIR=\"$out/tmp\"}}"
prompt=$1
shift
look=$(@CODEX@ sandbox "$@" -P hpchub -- sh -c \
  'if cat "$1" >/dev/null 2>&1; then echo open; elif : > "$2/tmp/look"; then echo closed; fi' \
  sh "$prompt" "$out" </dev/null)
[ "$look" = closed ] || no_codex "its sandbox does not keep it in its folders on this node"
"""


def new_run_id() -> str:
    return "r" + secrets.token_hex(3)


def checked(run_id: str) -> str:
    """The run id, when it is one (RUN_ID); else ValueError."""
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise ValueError(t("backend.multirun.badRunId", run=str(run_id)[:80]))
    return run_id


def job_name(run_id: str, job: str) -> str:
    return f"{JOB_PREFIX}{run_id}-{job}"


def watcher_name(run_id: str) -> str:
    return f"{JOB_PREFIX}{run_id}-watch"


def folder(run_id: str) -> str:
    return f"{RUNS}/{checked(run_id)}"


def base(run_id: str) -> str:
    """The run's folder on a cluster, as a shell word."""
    return f'"$HOME"/{HOME_RUNS}/{checked(run_id)}'


def sync_bin(run_id: str) -> str:
    """The scripts in the cluster's sync clone, as a shell word."""
    return f'"$HOME"/{HOME_RUNS}/{checked(run_id)}/sync/{RUNS}/{run_id}/bin'


def normalized(run: dict) -> dict:
    """run.json's content: the fields the scripts read, with their defaults."""
    return {"id": run["id"], "project": run.get("project", ""), "created": run.get("created") or int(time.time()),
            "clusters": [{**{k: c.get(k, "") for k in ("id", "name", "rank", "agent", "folder")},
                          **{k: str(c[k]) for k in BILLING if c.get(k)},
                          **{k: c[k] for k in SIZES if c.get(k)},
                          # the SU cap there (caps/<cluster> holds it for the scripts), and its billing for 1 SU an hour
                          **({"su_cap": su_cap(c["su_cap"])} if su_cap(c.get("su_cap")) is not None else {}),
                          **({"su_per": int(c["su_per"])} if int(c.get("su_per") or 1) != 1 else {}),
                          # Jobs here off: in the run, but no order/<cluster>, so no job is ever sent there
                          **({"jobs": False} if c.get("jobs") is False else {})}
                         for c in run["clusters"]],
            "jobs": [{k: j.get(k, "") for k in ("name", "script", "args", "mem", "cores", "time")}
                     for j in run["jobs"]],
            "fix_tries": int(run.get("fix_tries", FIX_TRIES)),
            "apply_fixes_to_waiting": flag(run.get("apply_fixes_to_waiting"), True, "apply_fixes_to_waiting")}


def plan_of(run: dict) -> dict:
    """The run's plan, the same at setup, at submit and on every look: each cluster's biggest node, as HPC Hub read
    it when the run was set up, is kept in run.json (SIZES), so a job too big for a cluster never goes there."""
    return make_plan(run["jobs"], run["clusters"], {c["id"]: {k: c.get(k) for k in SIZES} for c in run["clusters"]})


def run_json(run: dict) -> str:
    # one key a line at the top: common.sh's setting() reads fix_tries and the others with sed
    return json.dumps(normalized(run), indent=2) + "\n"


def _minutes(run: dict) -> str:
    """Each job's time limit, for the agent to know when a job elsewhere has been silent for too long."""
    found = ((j["name"], limits.minutes(str(j.get("time") or ""))) for j in run["jobs"])
    return "".join(f"{name} {m}\n" for name, m in found if m)


def repo_files(run: dict, plan: dict) -> dict[str, str]:
    """Path inside the repo -> content, for the run's shared folder."""
    d = folder(run["id"])
    files = {f"{d}/run.json": run_json(run),
             f"{d}/.gitattributes": "events.log merge=union\nnotes.md merge=union\n",
             f"{d}/notes.md": f"# {t('backend.multirun.notesTitle', run=run['id'])}\n",
             f"{d}/events.log": "", f"{d}/minutes": _minutes(run)}
    for c in plan["clusters"]:
        if c["eligible"]:
            files[f"{d}/order/{c['id']}"] = "".join(f"{j} {c['nice'][j]}\n" for j in c["order"])
    for c in normalized(run)["clusters"]:  # changed later with ops.set_cap: a file of its own, not run.json
        if "su_cap" in c:
            files[f"{d}/caps/{c['id']}"] = f"{c['su_cap']}\n"
    for name in SCRIPTS:
        files[f"{d}/bin/{name}"] = (BIN / name).read_text(encoding="utf-8")
    return files


def _cluster(run: dict, cluster_id: str) -> dict:
    return next(c for c in run["clusters"] if c["id"] == cluster_id)


def _rank(c: dict) -> int:
    return int(c.get("rank") or 0)


def job_command(job: dict) -> str:
    """What a job runs, as job.sh has it: bash, its script and its arguments, each a shell word."""
    words = ["bash", shlex.quote(str(job.get("script") or ""))]
    return " ".join(words + [shlex.quote(a) for a in shlex.split(str(job.get("args") or ""))])


def job_script(run: dict, cluster_id: str) -> str:
    """job.sh <job>: what sbatch runs. Your script runs with bash in the project folder; its own #SBATCH lines
    are not read (the job's size comes from run.json, on sbatch's command line)."""
    c = _cluster(run, cluster_id)
    rid = run["id"]
    lines = ["#!/bin/sh", f"# HPC Hub: a job of run {rid} on {cluster_id}. Claims the job, then runs it.", "set -u",
             'JOB=${1:-}', f"cd {shell_path(c.get('folder') or '~')} || exit 1", 'case "$JOB" in']
    for j in run["jobs"]:
        lines.append(f"  {j['name']}) set -- {job_command(j)} ;;")
    lines += ['  *) echo "no job $JOB in this run" >&2; exit 2 ;;', "esac",
              f'exec sh {sync_bin(rid)}/job-wrap.sh {rid} "$JOB" {shlex.quote(cluster_id)} {_rank(c)} "$@"', ""]
    return "\n".join(lines)


def cluster_profile(run: dict, cluster_id: str, profile: ComputeProfile) -> ComputeProfile:
    """The cluster's compute settings with the queue, group and priority picked for it in the run, where one was:
    every job and resubmit (submit.sh) of that cluster, and the watcher on the agent's, use them."""
    c = _cluster(run, cluster_id)
    return replace(profile, **{k: str(c[k]) for k in BILLING if c.get(k)})


def watch_profile(run: dict, cluster_id: str, profile: ComputeProfile, whole_nodes: bool) -> ComputeProfile:
    """Where the watcher's 1-core job goes: with the run's jobs, but never to a queue that bills whole nodes
    (Expanse's compute: 128 cores for it), where the cluster's compute settings count instead."""
    picked = cluster_profile(run, cluster_id, profile)
    return replace(profile, account=picked.account) if whole_nodes else picked


def job_profile(job: dict, profile: ComputeProfile) -> ComputeProfile:
    """The cluster's queue, group and priority with the job's own size; no GPUs (a job asks in its script)."""
    return replace(profile, cpus=int(job.get("cores") or 1), mem_gb=memory_gb(job.get("mem", "")) or 1,
                   time=str(job.get("time") or profile.time), gpus=0, gpu_type="")


# submit.sh, after the lines that name the run. A job is marked in sending/ before sbatch starts, and the mark goes only
# once its id is kept: whatever is cut off in between (a time limit, the connection, HPC Hub, the login node), the next
# try finds the mark and asks Slurm for the job, whose name no other job has, before it sends it again.
SUBMIT_SH = r"""
UNTIL=${HPCHUB_SEND_UNTIL:-}
unset HPCHUB_SEND_UNTIL
# a job sends jobs too (bin/job-wrap.sh): its own size must not reach theirs, nor when this sending ends
for v in $(env | sed -n 's/^\(SLURM_[A-Z0-9_]*\)=.*/\1/p'); do case "$v" in SLURM_CONF) ;; *) unset "$v" ;; esac; done
ME=${USER:-$(id -un)}
MOST=${HPCHUB_SBATCH_TIME:-120}  # seconds one sbatch may take
mkdir -p "$BASE/ids" "$BASE/sent" "$BASE/round" "$BASE/known" "$BASE/opts-sent" "$BASE/logs" "$BASE/sending/$CL"
cut=""
trap 'cut=1' HUP INT TERM  # the job being sent is noted first
trap ':' PIPE  # nobody reads what this prints any more: what is sent is noted all the same
LINE='
'

known() {  # the ids this job had: how many ($n) and the last ($last)
  n=0
  last=""
  [ -f "$BASE/known/$JOB" ] || return 0
  while read -r k_id _; do n=$((n + 1)); last=$k_id; done < "$BASE/known/$JOB"
}

note() {  # note <round> <kind> <options> <time> [again]: Slurm has the job as $id. sent/ and the mark come last: a job
  # is in sent/ only when all the rest is noted
  if [ "$last" != "$id" ]; then echo "$id $CL" >> "$BASE/known/$JOB" || return 1; fi
  echo "$id" > "$BASE/ids/$JOB" && echo "$3" > "$BASE/opts-sent/$JOB" || return 1
  if [ "$1" != - ]; then echo "$1" > "$BASE/round/$JOB" || return 1; fi
  if [ "$2" != - ] && ! { [ -n "${5:-}" ] && grep -q " $CL $2 $JOB job $id\$" "$R/events.log"; }; then
    printf '%s %s %s %s job %s\n' "${HPCHUB_NOW:-$4}" "$CL" "$2" "$JOB" "$id" >> "$R/events.log" || return 1
  fi
  echo "$id" > "$BASE/sent/$JOB" && rm -f "$mark"
}

unwritten() { echo "hpc-hub: Slurm has $JOB as $id, but that could not be written in $BASE" >&2; }

asked() {  # asked <since>: "<id>|<name>|<state>" of your jobs, as Slurm knows them now. 1 when it didn't answer
  if command -v sacct >/dev/null 2>&1; then
    timeout 60 sacct -n -X -P -u "$ME" -S "$1" -o JobIDRaw,JobName,State </dev/null 2>"$BASE/sacct.err" ||
      grep -qi "storage is disabled" "$BASE/sacct.err" || return 1
  fi
  timeout 60 squeue -h -t all -u "$ME" -o '%i|%j|%T' </dev/null 2>/dev/null
}

taken() {  # an earlier try to send this job was cut off. 0: Slurm took it, as $id. 1: it didn't. 2: not known yet, $why
  t_opts=""
  t_end=""
  if [ ! -s "$mark" ]; then sleep 1; fi  # one that is being written this moment
  { IFS= read -r t_opts; read -r t_at t_n t_round t_kind t_end; } < "$mark"
  if [ "$t_end" != sbatch ]; then rm -f "$mark"; return 1; fi  # cut off before sbatch was started
  known
  t_since=$(date -d "@$((t_at - 600))" +%Y-%m-%dT%H:%M:%S 2>/dev/null) || t_since=now-2days
  if ! t_all=$(asked "$t_since"); then why="Slurm does not say whether it took an earlier try"; return 2; fi
  if [ "$n" -gt "$t_n" ]; then
    id=$last
    if [ "$(cat "$BASE/sent/$JOB" 2>/dev/null)" = "$id" ]; then rm -f "$mark"; return 1; fi  # only the mark was left
    t_state=$(printf '%s\n' "$t_all" | sed -n "s/^$id|[^|]*|//p" | tail -n 1)
  else  # the one with this name that nothing here knows
    t_old=$({ cat "$BASE/known/$JOB" "$BASE/sent/$JOB" "$BASE/ids/$JOB" 2>/dev/null
              sed -n "s/^[0-9]* $CL [a-z]*submitted $JOB job \([0-9]*\)\$/\1/p" "$R/events.log" 2>/dev/null
            } | sed 's/ .*//' | tr '\n' ' ')
    t_new=$(printf '%s\n' "$t_all" | awk -F'|' -v name=@PREFIX@"$JOB" -v old=" $t_old" '
      $2 == name && index(old, " " $1 " ") == 0 {i = $1; s = $3} END {print i "|" s}')
    id=${t_new%%|*}
    t_state=${t_new#*|}
  fi
  if [ -n "$id" ]; then
    case "$t_state" in CANCELLED*) rm -f "$mark"; return 1 ;; esac
    note "$t_round" "$t_kind" "$t_opts" "$t_at" again || unwritten
    return 0
  fi
  if [ $(( $(date +%s) - t_at )) -lt $((MOST + MOST / 2)) ]; then  # its sbatch may still be at work
    why="an earlier try was cut off a moment ago: HPC Hub looks again before it sends it"
    return 2
  fi
  rm -f "$mark"
  return 1
}

one() {  # one <job> <round> <kind> [<times sent>]: 0 when Slurm has it, as $id. Else $why, and 3 when nobody knows yet
  # whether it does
  JOB=$1
  ROUND=${2:--}
  KIND=${3:--}
  sent_before=${4:-}  # how often, when this job was found to be missing
  id=""
  why=""
  case "$JOB" in
@SIZES@  *) why="no job $JOB in this run on this cluster"; return 1 ;;
  esac
  mark="$BASE/sending/$CL/$JOB"
  if [ -e "$mark" ]; then
    taken
    case $? in 0) return 0 ;; 2) return 3 ;; esac
  fi
  opts=""  # what the agent changed: later options win
  if [ -f "$R/opts/$JOB" ]; then opts=$(cat "$R/opts/$JOB"); fi
  known
  sent_before=${sent_before:-$n}
  at=$(date +%s)
  if ! (set -C; printf '%s\n%s\n' "${opts%%"$LINE"*}" "$at $n $ROUND $KIND sbatch" > "$mark") 2>/dev/null; then
    if [ -s "$mark" ]; then why="another script of the run is sending it"; return 3; fi
    why="could not write in $BASE"
    return 1
  fi
  known
  if [ "$n" -gt "$sent_before" ]; then id=$last; return 0; fi  # another script sent it since (settle clears the mark)
  # shellcheck disable=SC2086
  out=$(timeout "$MOST" sbatch --parsable --job-name=@PREFIX@"$JOB" --output="$BASE/logs/$JOB-%j.out" "$@" $opts \
        "$BASE/job.sh" "$JOB" </dev/null 2>"$BASE/sbatch.err")
  code=$?
  id=${out%%;*}
  case "$id" in
    ""|*[!0-9]*) id="" ;;
    *) note "$ROUND" "$KIND" "$opts" "$at" || unwritten
       return 0 ;;
  esac
  why=$({ cat "$BASE/sbatch.err"; echo "$out"; } | tr '\n' ' ')
  # no answer is not a no: Slurm may have the job. Then the mark stays, and the next try asks for it
  lost='timed out|zero bytes|communication|receive failure|unexpected message|connection (reset|closed|shut)'
  if [ "$code" -eq 0 ] || [ "$code" -eq 124 ] || [ "$code" -ge 128 ] || printf '%s' "$why" | grep -qiE "$lost"; then
    why="Slurm did not say whether it took it: $why"
  else
    rm -f "$mark"
  fi
  return 1
}

if ! command -v sbatch >/dev/null 2>&1; then echo "sbatch: command not found" >&2; exit 127; fi
if [ "${1:-}" = settle ]; then
  ls "$BASE/sending/$CL" | while read -r JOB; do
    mark="$BASE/sending/$CL/$JOB"
    id=""
    taken || :
  done
  exit 0
fi
if [ "${1:-}" != - ]; then
  if [ -n "$UNTIL" ] && [ "$(date +%s)" -ge "$UNTIL" ]; then echo "the time for this round is up" >&2; exit 1; fi
  if one "${1:-}" "" ""; then echo "$id"; exit 0; fi
  echo "$why" >&2
  exit 1
fi
end=0
fresh=0
while read -r j round kind times; do
  t=$(date +%s)
  if [ -f "$BASE/stopped" ] || [ -n "$cut" ] || { [ -n "$UNTIL" ] && [ "$t" -ge "$UNTIL" ]; }; then
    echo "later $j"
    exit 1
  fi
  # the lock's time: whoever holds it is still at work
  if [ $((t - fresh)) -ge 30 ]; then touch -c "$BASE/sync/.git/hpchub.lock" 2>/dev/null; fresh=$t; fi
  if [ "$round" = none ]; then echo "fail $j not a job of $CL in this run"; exit 1; fi
  one "$j" "$round" "$kind" "$times"
  case $? in
    0) echo "ok $j $id" ;;
    3) echo "wait $j $why"; end=1 ;;
    *) echo "fail $j $why"; exit 1 ;;
  esac
done
exit "$end"
"""


def submit_script(run: dict, plan: dict, cluster_id: str, profile: ComputeProfile) -> str:
    """submit.sh <job>: sbatch one copy, keep its id in ids/ and sent/, print it. submit.sh -: those on its input, one
    "<job> <round> <kind> <times sent>" a line, for send in bin/common.sh, which says what it prints. submit.sh settle:
    sends none, and notes what Slurm took of the tries that were cut off. Raises ValueError for a size Slurm would
    refuse."""
    rid = run["id"]
    entry = next(c for c in plan["clusters"] if c["id"] == cluster_id)
    head = ["#!/bin/sh", f"# HPC Hub: sends jobs of run {rid} on {cluster_id}, each once (submit.sh <job>, or - and a "
            "list on its input).", "set -u", "set -f", f"BASE={base(rid)}", f'R="$BASE/sync/{folder(rid)}"',
            f"CL={shlex.quote(cluster_id)}"]
    by_name = {j["name"]: j for j in run["jobs"]}
    sizes = ""
    for name in entry["order"]:
        p = job_profile(by_name[name], profile)
        if errors := slurm_args.validate(p):
            raise ValueError("; ".join(errors))
        args = [f"--nice={entry['nice'][name]}", *slurm_args.resource_args(p)]
        sizes += f"  {name}) set -- {' '.join(shlex.quote(a) for a in args)} ;;\n"
    return "\n".join(head) + SUBMIT_SH.replace("@PREFIX@", f"{JOB_PREFIX}{rid}-").replace("@SIZES@", sizes)


AGENT_HEAD = ("#!/bin/sh", "# HPC Hub: the run's watcher agent on one prompt (agent.sh <prompt file>).",
              'export PATH="$HOME/.local/bin:$PATH"')


def _program(command: str, agent: Agent) -> tuple[str, list[str]]:
    """The agent's program from the command in its settings, a shell word, and the line of agent.sh that says in the
    watcher's log what of the command is not used. Only the program: an argument there (a sandbox flag, more allowed
    tools) is for the chats you watch, and could undo what holds the watcher's agent. When it isn't the agent's own
    program by its name or path (env, npx, a shell, a variable other than $HOME), the agent's usual name."""
    try:
        words = shlex.split(command) or [agent.id]
    except ValueError:  # quiet: a quote left open: no program can be read from it (said in the log)
        words = [""]
    first = re.sub(r"^\$(HOME|\{HOME\})/", "~/", words[0])
    if re.search(r"[=$`]|^~(?!/)", first) or agent.id not in first.rpartition("/")[2]:
        return agent.id, _said(f"the {agent.name} command in your settings cannot be used by the watcher of a run "
                               f"(it is not the name or path of {agent.id}): it starts {agent.id}")
    word = shell_path(first) if first.startswith("~/") else shlex.quote(first)
    return word, _said(f"the watcher of a run uses the program of the {agent.name} command in your settings, "
                       "not its arguments") if len(words) > 1 else []


def _said(text: str) -> list[str]:
    return [f"echo {shlex.quote(f'HPC Hub: {text}')} >&2"]


def _watcher_codex(s: AgentSettings) -> str:
    """Codex on the prompt in "$1" (on its stdin), in CODEX_SANDBOX. Not ask_all.headless: that one works in your
    folders with your settings, and its -s workspace-write would turn the profile off."""
    base, said = _program(s.command, CODEX)
    args = [base, "--no-daemon", "exec", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", '"$@"',
            "-c", shlex.quote('web_search="disabled"')]
    for name in CODEX_OFF:
        args += ["-c", f"features.{name}=false"]
    if s.effort:
        args += ["-c", shlex.quote(f"model_reasoning_effort={s.effort}")]
    line = " ".join([*args, *CODEX_NOTE, "-", '< "$prompt"'])
    return "\n".join([*said, CODEX_SANDBOX.replace("@CODEX@", base), CODEX_NOTE_SET + line])


def agent_script(agent_id: str, settings: AgentSettings) -> str:
    """agent.sh <prompt file>: the agent answers one prompt with no one there (as a schedule's agent does,
    agents/schedules.py), in the folder it is started in (watch.sh: its own copy of the project), and may write in
    $OUT (watch.sh: the run's agent-out folder). Claude edits files on its own and runs only the commands listed;
    Codex runs any command, in a sandbox that holds those two folders and the system's own (CODEX_SANDBOX)."""
    agent = BY_ID.get(agent_id, CLAUDE)
    if agent not in (CLAUDE, CODEX):
        agent = CLAUDE
    if agent is CODEX:
        return "\n".join([*AGENT_HEAD, _watcher_codex(settings), ""])
    base, said = _program(settings.command, CLAUDE)
    s = replace(settings, mode="acceptEdits",
                command=f"{base} {CLAUDE_ALONE} --allowedTools {shlex.quote(CLAUDE_TOOLS)} "
                        f"--disallowedTools {shlex.quote(CLAUDE_DENIED)}")
    return "\n".join([*AGENT_HEAD, *said, headless(agent, s, '"$1"'), ""])


def conf(run: dict, cluster_id: str, watcher: str) -> str:
    c = _cluster(run, cluster_id)
    agent = BY_ID.get(c.get("agent") or "claude", CLAUDE)
    return "\n".join([f"PROJECT={shell_path(c.get('folder') or '~')}", f"AGENT={shlex.quote(agent.name)}",
                      f"WATCHER={shlex.quote(watcher)}", f"SU_PER={int(c.get('su_per') or 1)}", ""])


def watch_command(run_id: str, cluster_id: str, home: str) -> str:
    """One look of the watcher (bin/watch.sh), with the cluster's home written out (scrontab, sbatch lines)."""
    b = f"{home.rstrip('/')}/{HOME_RUNS}/{run_id}"
    return (f"sh {shlex.quote(f'{b}/sync/{RUNS}/{run_id}/bin/watch.sh')} {run_id} {shlex.quote(cluster_id)} "
            f">> {shlex.quote(b + '/watch.log')} 2>&1")


def _watch_args(run_id: str, profile: ComputeProfile, time_text: str, home: str) -> list[str]:
    p = replace(profile, cpus=1, mem_gb=WATCH_MEM_GB, time=time_text, gpus=0, gpu_type="", extra_args="")
    b = f"{home.rstrip('/')}/{HOME_RUNS}/{run_id}"
    args = [f"--job-name={watcher_name(run_id)}", f"--output={b}/logs/watch-%j.out", *slurm_args.resource_args(p)]
    # each is one line of scrontab or of the job's #SBATCH head, so it may not hold a line break
    for a in args:
        if re.search(r"[\x00-\x1f\x7f]", a):
            raise ValueError(t("backend.multirun.error.optionOneLine", option=a.split("=", 1)[0]))
    return args


def scrontab_entry(run_id: str, cluster_id: str, profile: ComputeProfile, home: str) -> str:
    """The watcher's lines in scrontab, between markers that stop.sh and watch.sh take out again."""
    lines = [f"# {JOB_PREFIX}{run_id} begin"]
    lines += [f"#SCRON {a}" for a in _watch_args(run_id, profile, SCRON_TIME, home)]
    lines += [f"*/{WATCH_EVERY} * * * * {watch_command(run_id, cluster_id, home)}", f"# {JOB_PREFIX}{run_id} end", ""]
    return "\n".join(lines)


def watch_job_script(run_id: str, cluster_id: str, profile: ComputeProfile, minutes: int | None, home: str) -> str:
    """The watcher as one small job that looks every few minutes until every job is done. A while before its time
    runs out it sends itself again. minutes: the longest a job may run there (None: not known)."""
    from ..compute.limits import slurm_time
    time_text = slurm_time(minutes) if minutes else WATCH_TIME
    seconds = minutes * 60 if minutes else 24 * 3600
    b = f"{home.rstrip('/')}/{HOME_RUNS}/{run_id}"
    args = _watch_args(run_id, profile, time_text, home)
    lines = ["#!/bin/sh"] + [f"#SBATCH {slurm_args.directive(a)}" for a in args]  # quoted as sbatch reads them
    lines += [f"# HPC Hub: the watcher of run {run_id} on {cluster_id}, a look every {WATCH_EVERY} minutes.",
              "set -u", f"BASE={shlex.quote(b)}",
              f"end=$(( $(date +%s) + {max(seconds - 900, 300)} ))",
              'while [ ! -f "$BASE/stopped" ]; do',
              f"  {watch_command(run_id, cluster_id, home)}",
              '  [ -f "$BASE/stopped" ] && break',
              '  if [ "$(date +%s)" -ge "$end" ]; then',
              '    id=$(sbatch --parsable "$BASE/watch-job.sh" </dev/null) && echo "job:${id%%;*}" > "$BASE/watcher"',
              "    break", "  fi",
              f'  sleep "${{HPCHUB_EVERY:-{WATCH_EVERY * 60}}}"', "done", ""]
    return "\n".join(lines)


def cluster_files(run: dict, plan: dict, cluster_id: str, profile: ComputeProfile, settings: AgentSettings,
                  watcher: str) -> dict[str, str]:
    """Name inside ~/.hpc-hub/runs/<run>/ -> content, for one cluster. watcher: scrontab, job or none."""
    agent = _cluster(run, cluster_id).get("agent")
    return {"conf": conf(run, cluster_id, watcher), "job.sh": job_script(run, cluster_id),
            "submit.sh": submit_script(run, plan, cluster_id, profile),
            **({"agent.sh": agent_script(agent, settings)} if agent else {})}


def packed(files: dict[str, str]) -> bytes:
    """files (relative name -> content) as a .tar.gz for RECEIVE_SH, the .sh ones executable."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755 if name.endswith(".sh") else 0o644
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


# Shell: `receive_files BYTES` takes a packed() of that size from stdin, then `put_files FOLDER` puts its files there.
# Nothing in FOLDER changes until all of them are on its disk, and each takes its place whole: a job may start while
# they are written. ~/.hpc-hub is made yours only first: these may be the first files there.
RECEIVE_SH = WHOLE_SH + r"""
got=
trap '[ -z "$got" ] || rm -f -- "$got"' EXIT
trap 'exit 1' HUP INT TERM
receive_files() {
  # what one that was killed left there, a day ago or more
  find "$HOME/.hpc-hub" -maxdepth 1 -type f -name 'files-??????' -mmin +1440 -exec rm -f -- {} + 2>/dev/null
  @PRIVATE_HOME@ && got=$(mktemp "$HOME/.hpc-hub/files-XXXXXX") && whole "$got" "$1" || return 1
  exec < /dev/null  # nothing after this reads what is left
}
put_files() (
  new=
  trap '[ -z "$new" ] || rm -rf -- "$new"' EXIT
  trap 'exit 1' HUP INT TERM
  find "$1" -maxdepth 1 -type d -name '.files-??????' -mmin +1440 -exec rm -rf -- {} + 2>/dev/null
  mkdir -p -- "$1" && new=$(mktemp -d "$1/.files-XXXXXX") && mkdir "$new/all" &&
    tar -xzmf "$got" -C "$new/all" && (cd "$new/all" && find . -type f) > "$new/names" || exit 1
  trap '' HUP INT TERM
  while IFS= read -r f; do
    # who may read or change a file, as you set it by hand, stays
    [ ! -f "$1/$f" ] || cp --attributes-only --preserve=mode -- "$1/$f" "$new/all/$f" 2>/dev/null
    mkdir -p -- "$1/${f%/*}" && mv -f -- "$new/all/$f" "$1/$f" || exit 1
  done < "$new/names"
)
""".replace("@PRIVATE_HOME@", PRIVATE_HOME)
