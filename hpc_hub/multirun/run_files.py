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
    submit.sh           sbatch of one job with its size, nice and the cluster's account and queue
    agent.sh            the agent (Claude or Codex) on one prompt, non-interactive; on its cluster only
    watch-job.sh        its watcher as a 1-core job, where scrontab is off
    ids/, sent/, round/, opts-sent/, handled/, opts/, logs/, last-look, stopped: the scripts' own state"""

import base64
import json
import re
import secrets
import shlex
import time
from dataclasses import replace
from pathlib import Path

from ..agents.ask_all import headless, shell_path
from ..agents.catalog import BY_ID, CLAUDE, CODEX
from ..compute import limits, slurm_args
from ..core.config import AgentSettings, ComputeProfile
from ..core.text import t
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
# what the watcher's Claude may do without asking (nobody is there to answer): commands that take no path, to commit
# its change in its own copy of the project and to look at jobs. Reading and changing files it does with Claude's
# accept-edits mode, which reaches only the folder it runs in (that copy, a git worktree on a fix branch: watch.sh
# proposes the change to you) and its own folder ($OUT, given with --add-dir). No Read, Edit or Write here: listed
# bare they reach every path, the run's conf and scripts and your project folder too. No cat, head, tail, ls or grep:
# they read any path. Never sbatch or scancel: the watcher does that. No git pull or push: what it commits stays on
# its branch. No git log or git diff: both write a file of any name with --output.
CLAUDE_TOOLS = ("Bash(git status:*),Bash(git add:*),Bash(git commit:*),Bash(scontrol show:*),Bash(squeue:*),"
                "Bash(sacct:*)")
# what it may never change, even where it may edit: git's own files (hooks run on the next commit) and the project's
# agent settings and instructions, which the next agent in that folder would load. An Edit rule keeps Write out too
CLAUDE_DENIED = ",".join(f"Edit(./{path})" for path in (".git", ".git/**", ".claude/**", ".mcp.json", "CLAUDE.md",
                                                       "AGENTS.md"))
# and only HPC Hub's own settings: none of yours (~/.claude/settings.json allow rules would widen the list above),
# none of the project's, and no MCP servers
CLAUDE_ALONE = "--setting-sources '' --strict-mcp-config"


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


def submit_script(run: dict, plan: dict, cluster_id: str, profile: ComputeProfile) -> str:
    """submit.sh <job>: sbatch one copy, keep its id in ids/ and sent/, print it. Raises ValueError for a size
    Slurm would refuse."""
    rid = run["id"]
    entry = next(c for c in plan["clusters"] if c["id"] == cluster_id)
    lines = ["#!/bin/sh", f"# HPC Hub: sends one job of run {rid} on {cluster_id} (submit.sh <job>), prints its id.",
             "set -u", "set -f", f"BASE={base(rid)}", f'R="$BASE/sync/{folder(rid)}"', 'JOB=${1:-}',
             # a job sends jobs too (bin/job-wrap.sh): its own size must not reach theirs
             "for v in $(env | sed -n 's/^\\(SLURM_[A-Z0-9_]*\\)=.*/\\1/p'); do "
             'case "$v" in SLURM_CONF) ;; *) unset "$v" ;; esac; done',
             'case "$JOB" in']
    by_name = {j["name"]: j for j in run["jobs"]}
    for name in entry["order"]:
        p = job_profile(by_name[name], profile)
        if errors := slurm_args.validate(p):
            raise ValueError("; ".join(errors))
        args = [f"--nice={entry['nice'][name]}", *slurm_args.resource_args(p)]
        lines.append(f"  {name}) set -- {' '.join(shlex.quote(a) for a in args)} ;;")
    lines += [
        '  *) echo "no job $JOB in this run on this cluster" >&2; exit 2 ;;', "esac",
        'opts=$(cat "$R/opts/$JOB" 2>/dev/null) || opts=""  # what the agent changed: later options win',
        'mkdir -p "$BASE/ids" "$BASE/sent" "$BASE/opts-sent" "$BASE/logs"',
        "# shellcheck disable=SC2086",
        f'out=$(sbatch --parsable --job-name={JOB_PREFIX}{rid}-"$JOB" --output="$BASE/logs/$JOB-%j.out" "$@" $opts '
        '"$BASE/job.sh" "$JOB" </dev/null 2>"$BASE/sbatch.err")',
        'id=${out%%;*}',
        'case "$id" in ""|*[!0-9]*) cat "$BASE/sbatch.err" >&2; echo "$out" >&2; exit 1 ;; esac',
        'echo "$id" > "$BASE/ids/$JOB"', 'echo "$id" > "$BASE/sent/$JOB"', 'echo "$opts" > "$BASE/opts-sent/$JOB"',
        'echo "$id"', ""]
    return "\n".join(lines)


def agent_script(agent_id: str, settings: AgentSettings) -> str:
    """agent.sh <prompt file>: the agent answers one prompt with no one there (as a schedule's agent does,
    agents/schedules.py), in the folder it is started in (watch.sh: its own copy of the project), and may write in
    $OUT (watch.sh: the run's agent-out folder). Claude edits files on its own and runs only the commands listed;
    Codex writes in the folder only."""
    agent = BY_ID.get(agent_id, CLAUDE)
    if agent not in (CLAUDE, CODEX):
        agent = CLAUDE
    s = replace(settings, mode="acceptEdits") if agent is CLAUDE else settings
    if agent is CLAUDE:
        s = replace(s, command=f"{(s.command or 'claude').strip()} {CLAUDE_ALONE} --allowedTools "
                               f"{shlex.quote(CLAUDE_TOOLS)} --disallowedTools {shlex.quote(CLAUDE_DENIED)}")
    return "\n".join(["#!/bin/sh", "# HPC Hub: the run's watcher agent on one prompt (agent.sh <prompt file>).",
                      'export PATH="$HOME/.local/bin:$PATH"', headless(agent, s, '"$1"'), ""])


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


def write_command(where: str, files: dict[str, str]) -> str:
    """One shell command that writes files (relative name -> content) under where (a shell word), each through
    base64 so any content survives the shell, and makes the .sh ones executable. ~/.hpc-hub is made yours only first:
    these may be the first files there."""
    steps = [PRIVATE_HOME, f"mkdir -p {where}"]
    for name, content in files.items():
        path = f"{where}/{shlex.quote(name)}"
        parent = name.rpartition("/")[0]
        if parent:
            steps.append(f"mkdir -p {where}/{shlex.quote(parent)}")
        steps.append(f"printf %s {base64.b64encode(content.encode()).decode()} | base64 -d > {path}")
        if name.endswith(".sh"):
            steps.append(f"chmod +x {path}")
    return " && ".join(steps)
