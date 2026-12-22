"""Agents that run a task on their own, e.g. every night at 02:00.

Wulver has scrontab off, so each schedule is a batch job that waits (sbatch --begin) and first queues its
next run. Files: ~/.hpc-hub/schedules/<name>/{schedule.json, task.md, run.sbatch, enabled, runs/}, and for each run a
new agent.XXXXXX/, the one folder there its agent may write in. An older HPC Hub kept the answers in logs/, where the
agent could write: they are still listed, and nothing is written there any more."""

import base64
import json
import re
import shlex
import subprocess
from dataclasses import asdict, dataclass, field, fields, replace

from ..compute import limits, slurm_args
from ..compute.job_text import joined
from ..core import applog, hub_dir, ssh_bridge
from ..core.config import AgentSettings, ComputeProfile
from ..core.paths import no_window
from ..core.ssh import SshMaster
from ..core.text import t
from .ask_all import NO_FSMONITOR, OWN_FOLDER, headless, shell_path, whole
from .catalog import BY_ID, Agent
from .permissions import locked

ROOT = ".hpc-hub/schedules"  # under $HOME
MARK = "# hpc-hub script 5"  # in run.sbatch; raised when a saved schedule must get the new script (renew)
LOCK = ".hpc-hub/schedules.lock"  # one save at a time: the phone and the computer may both be open
JOB_PREFIX = "hpc-hub-sched-"
ONCE_PREFIX = "hpc-hub-once-"  # Run now: a job that queues no next run, so it must not count as the one that waits
DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")  # their words: backend.schedules.day.*

BRANCH_RULES = ("Work on a new git branch named agent/{role}-<today's date> (if the folder is a git repository), "
                "make small commits with short messages, and do not push. If tests exist, run them before you "
                "commit. Finish with a short summary of what you changed and why.")
# ready-made tasks by role (their names: backend.schedules.preset.<role>); the task goes to the agent as it is
PRESETS = [
    (
        "cleanup",
        "Clean up the code in this folder without changing what it does: remove dead code and duplication, "
        "split files that are too long into small modules that each do one thing, and simplify where it "
        "clearly helps. Follow CODING_STANDARDS.md or similar docs if the repository has them. "
        + BRANCH_RULES.format(role="cleanup")),
    (
        "bugs",
        "Look for bugs in this folder. Read the code, run the tests, and add tests for important logic that "
        "has none. For every real bug you find, first write a test that fails because of it, then fix it. "
        + BRANCH_RULES.format(role="bugs")),
    (
        "jobs",
        "Make my Slurm jobs faster and cheaper. Look at my jobs from the last 7 days with "
        "sacct -u $USER -S now-7days -X -o JobID,JobName,Partition,QOS,AllocCPUS,ReqMem,MaxRSS,Elapsed,"
        "TotalCPU,Timelimit,State and at the job scripts in this folder. Find waste (low CPU use, much more "
        "memory or time than needed, work that could be a job array or run in parallel, slow I/O) and change "
        "the scripts to fix it. " + BRANCH_RULES.format(role="jobs")),
    ("task", ""),
]


@dataclass
class Schedule:
    name: str  # folder and job name: letters, digits, - and _
    agent: str = "claude"
    folder: str = "~"
    task: str = ""
    time: str = "02:00"  # HH:MM, cluster time
    days: list[int] = field(default_factory=list)  # 1 = Monday ... 7 = Sunday; empty = every day
    minutes: int = 120  # time limit of each run
    enabled: bool = True
    compute: dict = field(default_factory=dict)  # cores, memory, GPUs, queue; empty = the cluster's node settings
    runner: str = "agent"  # agent: the task above; backup: the backup agent's scratch check (backup/remind.py)

    @property
    def job_name(self) -> str:
        return JOB_PREFIX + self.name

    @property
    def once_name(self) -> str:
        return ONCE_PREFIX + self.name

    @property
    def when(self) -> str:
        if not self.days or len(self.days) == 7:
            return t("backend.schedules.everyDay", time=self.time)
        if sorted(self.days) == [1, 2, 3, 4, 5]:
            return t("backend.schedules.weekdays", time=self.time)
        days = [t(f"backend.schedules.day.{DAY_KEYS[d - 1]}") for d in sorted(self.days)]
        return t("backend.schedules.onDays", days=joined("backend.schedules.joinComma", days), time=self.time)


@dataclass
class Status:
    schedule: Schedule
    job_id: str = ""  # the queued or running job
    state: str = ""  # PENDING (waiting for its time) or RUNNING
    start: str = ""  # when the queued job will start
    last_log: str = ""  # newest answer file in runs/ (or an older HPC Hub's logs/)
    last_run: int = 0
    old: bool = False  # its run.sbatch is from an older HPC Hub, without the checks this one makes
    problem: str = ""  # why it couldn't be given the new one (api/methods/schedules.py)


def slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", name.strip()).strip("-")[:40] or "agent"


def folder_of(name: str) -> str:
    return f'"$HOME"/{ROOT}/{shlex.quote(name)}'


NEXT_RUN = r"""next_run() {  # first matching day and time still ahead, as YYYY-MM-DDTHH:MM:00
  local now i d
  now=$(date +%s)
  for i in 0 1 2 3 4 5 6 7; do
    d=$(date -d "+$i day" +%F)
    case " $DAYS " in *" $(date -d "$d" +%u) "*) ;; *) continue ;; esac
    [ "$(date -d "$d $TIME" +%s)" -gt "$now" ] && { echo "${d}T${TIME}:00"; return; }
  done
}"""


def script(s: Schedule, agent: Agent, settings: AgentSettings, profile: ComputeProfile) -> str:
    """The batch script: queue the next run, then run the agent on the task once (or the scratch check)."""
    if s.runner == "backup":
        from ..backup import remind
        return remind.scheduled_script(s, profile)
    days = " ".join(str(d) for d in (s.days or range(1, 8)))
    body = "\n".join([
        MARK,
        f"DIR={folder_of(s.name)}",
        f"DAYS={shlex.quote(days)}",
        f"TIME={shlex.quote(s.time)}",
        NEXT_RUN,
        # one waiting job is enough: one there queues the next run itself
        f'WAITING=$(squeue -h -u "$USER" -n {shlex.quote(s.job_name)} -t PENDING -o %i 2>/dev/null)',
        'if [ -z "$WAITING" ] && [ -f "$DIR/enabled" ]; then',
        '  sbatch --quiet --begin="$(next_run)" "$DIR/run.sbatch"',
        "fi",
        f'{hub_dir.PRIVATE} && mkdir -p "$DIR/runs"',  # ~/.hpc-hub only yours, even if something made it open before
        'find "$DIR" -mindepth 1 -maxdepth 1 -type d -name "agent.??????" -mtime +30 -exec rm -rf {} + 2>/dev/null',
        'OUT=$(mktemp -d "$DIR/agent.XXXXXX") && export OUT || exit 1',
        f"cd {shell_path(s.folder)} || exit 1",
        NO_FSMONITOR,
        'LOG="$DIR/runs/$(date +%F-%H%M).md"',
        OWN_FOLDER,
        'hpchub_own_folder > "$LOG" 2>&1 || exit 1  # its agent files are yours alone: the log says why not',
        f'{headless(agent, settings, chr(34) + "$DIR/task.md" + chr(34))} > "$LOG" 2>&1',
        'rc=$?; rmdir "$OUT" 2>/dev/null; exit $rc',
    ])
    lines = ["#!/bin/bash -l", f"#SBATCH --job-name={s.job_name}", '#SBATCH --output=runs/slurm-%j.out']
    lines += slurm_args.sbatch_lines(replace(profile, time=limits.slurm_time(s.minutes)))
    return "\n".join(lines + ["", whole(body)])


COMPUTE_INTS = ("cpus", "mem_gb", "gpus")
COMPUTE_TEXT = ("partition", "account", "qos", "gpu_type")


def profile_for(s: Schedule, base: ComputeProfile) -> ComputeProfile:
    """The cluster's node settings with the schedule's own resources on top. Raises ValueError if they are bad."""
    c = s.compute if isinstance(s.compute, dict) else {}
    changes: dict = {}
    for k in COMPUTE_INTS:
        if k in c:
            if isinstance(c[k], bool) or not isinstance(c[k], int) or c[k] < 0:
                raise ValueError(t("backend.schedules.wholeNumber", field=k))
            changes[k] = c[k]
    changes.update({k: str(c[k]).strip() for k in COMPUTE_TEXT if k in c})
    p = replace(base, **changes)
    errors = slurm_args.validate(p)
    if errors:
        raise ValueError(joined("backend.schedules.joinSentences", errors))
    return p


def save_input(s: Schedule, settings: AgentSettings, profile: ComputeProfile) -> str:
    """What save_command reads on stdin: schedule.json, task.md and run.sbatch, one base64 line each. They hold the
    task, which stays off the command line, and the script, which is too long for one."""
    text = script(s, BY_ID[s.agent], settings, profile_for(s, profile))
    return "\n".join(base64.b64encode(x.encode()).decode() for x in (json.dumps(asdict(s)), s.task, text)) + "\n"


def save_command(s: Schedule) -> str:
    """Write the schedule's files (save_input on stdin) and (re)queue it, one save at a time. The new job is
    queued first; only when that worked do the new files count and is the old waiting job cancelled, so a schedule that
    worked goes on as it was when Slurm says no. The folder is only yours: its task is."""
    d = folder_of(s.name)
    steps = [
        "{ IFS= read -r meta && IFS= read -r task && IFS= read -r run; }",
        f"cd {d}",
        "printf %s \"$meta\" | base64 -d > schedule.json.new",
        "printf %s \"$task\" | base64 -d > task.md.new",
        "printf %s \"$run\" | base64 -d > run.sbatch.new",
        f'old=$(squeue -h -u "$USER" -n {shlex.quote(s.job_name)} -t PENDING -o %i)',
    ]
    if s.enabled:
        days = " ".join(str(x) for x in (s.days or range(1, 8)))
        steps += [f"DAYS={shlex.quote(days)} && TIME={shlex.quote(s.time)}", NEXT_RUN,
                  'job=$(sbatch --parsable --begin="$(next_run)" run.sbatch.new)']
    steps += [f"mv -f {x}.new {x}" for x in ("schedule.json", "task.md", "run.sbatch")]
    steps += ["touch enabled" if s.enabled else "rm -f enabled",
              # it may have started meanwhile: only one that still waits is a failure
              '{ [ -z "$old" ] || scancel --quiet $old || '
              '! squeue -h -j "$(echo $old | tr " " ,)" -t PENDING -o %i 2>/dev/null | grep -q .; }',
              'printf "%s\\n" "${job:-}"']
    return (f"umask 077 && {hub_dir.PRIVATE} && mkdir -p {d}/runs && chmod 700 {d} && "
            + locked(" && ".join(steps), LOCK, "bash"))


def save(ssh: SshMaster, s: Schedule, settings: AgentSettings, profile: ComputeProfile, failed: str) -> str:
    """save_command with save_input on its stdin. Its output (the job id); ValueError with the cluster's words."""
    argv = ssh.node_argv(save_command(s))
    res = subprocess.run(argv, input=save_input(s, settings, profile), capture_output=True, text=True, timeout=60,
                         env=ssh_bridge.env_for(argv), **no_window())
    if res.returncode != 0:
        raise ValueError(res.stderr.strip() or failed)
    return res.stdout.strip()


def run_now_command(name: str) -> str:
    return (f"cd {folder_of(name)} && sbatch --parsable --job-name={shlex.quote(ONCE_PREFIX + name)} "
            "--export=ALL,HPCHUB_ONCE=1 run.sbatch")


def delete_command(s: Schedule) -> str:
    names = shlex.quote(f"{s.job_name},{s.once_name}")
    return f"scancel --quiet --name={names} 2>/dev/null; rm -rf {folder_of(s.name)}"


# Shell: f = the newest answer in the schedule's folder $d; a plain file (the agent could write in an older logs/)
NEWEST = ('f=$(ls -t "$d"/runs/*.md "$d"/logs/*.md 2>/dev/null | while IFS= read -r x; do '
          'if [ -f "$x" ] && [ ! -L "$x" ]; then echo "$x"; break; fi; done)')
LIST = (f'for d in "$HOME"/{ROOT}/*/; do d=${{d%/}}; [ -f "$d/schedule.json" ] || continue; '
        'echo "@@SCHED"; cat "$d/schedule.json"; echo; '
        f'grep -qsxF "{MARK}" "$d/run.sbatch" || echo "@@OLD"; '
        f'{NEWEST}; ' '[ -n "$f" ] && echo "@@LAST $(stat -c %Y "$f") $f"; '
        "done; echo @@JOBS; "
        f'squeue -h -u "$USER" -o "%j|%i|%T|%S" 2>/dev/null | grep -e "^{JOB_PREFIX}" -e "^{ONCE_PREFIX}"; true')


def parse_list(text: str) -> list[Status]:
    names = {f.name for f in fields(Schedule)}
    out: list[Status] = []
    jobs: dict[str, tuple[str, str, str]] = {}
    lines = iter(text.splitlines())
    in_jobs = False
    for line in lines:
        if line == "@@SCHED":
            try:
                raw = json.loads(next(lines, ""))
            except ValueError as e:
                applog.note(f"Schedules: a schedule.json on the cluster isn't valid JSON ({e}): it isn't listed")
                continue
            if not isinstance(raw, dict):  # 2026-12-06: one like that failed the whole list
                applog.note("Schedules: a schedule.json on the cluster isn't a JSON object: it isn't listed")
                continue
            if isinstance(raw.get("hours"), int):  # saved before minutes
                raw.setdefault("minutes", raw["hours"] * 60)
            sched = Schedule(**{k: v for k, v in raw.items() if k in names})
            sched.name = slug(str(sched.name))  # names go into job names and paths: only safe characters
            out.append(Status(sched))
        elif line == "@@OLD" and out:
            out[-1].old = out[-1].schedule.runner == "agent"  # the scratch check's script has no agent
        elif line.startswith("@@LAST ") and out:
            _, stamp, path = line.split(" ", 2)
            out[-1].last_run, out[-1].last_log = int(stamp) if stamp.isdigit() else 0, path
        elif line == "@@JOBS":
            in_jobs = True
        elif in_jobs and line.count("|") == 3:
            name, job_id, state, start = line.split("|")
            if state == "RUNNING" or name not in jobs:
                jobs[name] = (job_id, state, start)
    for st in out:
        st.job_id, st.state, st.start = jobs.get(st.schedule.job_name, ("", "", ""))
        once = jobs.get(st.schedule.once_name, ("", "", ""))
        if once[1] == "RUNNING" and st.state != "RUNNING":
            st.job_id, st.state, st.start = once  # a waiting Run now is no next run: "Not queued" stays to be seen
    return out


def list_schedules(ssh: SshMaster) -> list[Status]:
    return parse_list(ssh.run(LIST, timeout=30).stdout)
