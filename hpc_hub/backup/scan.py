"""The scan job: one gentle walk of scratch's metadata, summed up by summarize.py into ~/.hpc-hub/backup/<id>/.
Nothing in scratch is written, moved or opened. The agent, when there is one, writes in agent/ in there only."""

import json
import re
import secrets
import shlex
import time
from dataclasses import replace
from pathlib import Path

from .. import clusters
from ..agents import schedules
from ..agents.ask_all import ANSWERS, whole
from ..compute import limits, slurm_args
from ..core import applog, hub_dir, noted
from ..core.config import ComputeProfile
from ..core.text import t, tn
from .model import Purge

ROOT = ".hpc-hub/backup"  # under $HOME
JOB_PREFIX = "hpc-hub-backup-scan-"
ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
STATES = ("starting", "waiting_for_node", "scanning", "thinking", "done", "failed", "cancelled")
SCAN_MINUTES = 90
MAX_PLAN = 4 * 1024 * 1024  # bytes of the agent's answer
NO_LIST = 91  # walk_command's own exit code: lfs find or sort failed
LFS_CANDIDATES = 3_000_000  # more files than this on Lustre: lfs find picks candidates instead of a full walk
# the link's target and the path each end in NUL: either can hold \037, never a NUL (summarize.py pairs them)
FIELDS = r"%A@\037%T@\037%C@\037%B@\037%s\037%b\037%n\037%y\037%l\000%P\000"
HERE = Path(__file__).parent
LOCAL_IMPORT = re.compile(r"^from hpc_hub\.backup\.\w+ import .*# local only.*\n", re.M)


def new_id(now: float | None = None) -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + secrets.token_hex(2)


def check_id(scan_id: str) -> str:
    if not ID.fullmatch(scan_id or ""):
        raise ValueError(f"Not a backup id: {scan_id!r}")
    return scan_id


def folder(scan_id: str) -> str:
    return f'"$HOME"/{ROOT}/{check_id(scan_id)}'


def remote_source(*names: str) -> str:
    """Modules pasted into one script for the cluster, the local-only imports between them dropped."""
    return "\n".join(LOCAL_IMPORT.sub("", (HERE / f"{n}.py").read_text(encoding="utf-8")) for n in names)


def job_profile(base: ComputeProfile, cluster_id: str, minutes: int = SCAN_MINUTES) -> ComputeProfile:
    """1 core, 2 GB on the queue the cluster's node settings use, with what its file adds (scan_args, such as
    nodes that see its scratch file system)."""
    extra, more = base.extra_args, clusters.site(cluster_id).scan_args
    if more and more not in extra:
        extra = f"{extra} {more}".strip()
    return replace(base, cpus=1, mem_gb=2, gpus=0, time=limits.slurm_time(minutes), extra_args=extra)


def walk_command(scratch: str, group: bool, purge: Purge, horizon: int, expected: int, seconds: int) -> str:
    """find over scratch (or lfs find's candidates on big Lustre scratch), records on stdout. Its exit code and what it
    says tell whether it went through all of it (summarize.judge, which reads the C locale's words). "$S/": scratch
    may be a link. env: with LC_ALL=C before a command, bash itself complains there of an LC_ALL that the node lacks."""
    user = "" if group else ' -user "$USER"'
    find = (f'env LC_ALL=C timeout {int(seconds)} find -P "$S/" -xdev{user} \\( -type f -o -type l \\) '
            f'-printf {shlex.quote(FIELDS)}')
    if purge.days <= 0 or expected <= LFS_CANDIDATES:
        return find
    # anything one of its dates says could go within the horizon; one pass per date, merged
    age = max(purge.days - horizon - 1, 0)
    lfs_user = "" if group else ' --user "$USER"'
    picks = " ".join(f'lfs find "$S/" --type f{lfs_user} --{d} +{age} -0 || r=1;'
                     for d in ("atime", "mtime", "ctime"))
    printf = shlex.quote(FIELDS.replace("%P", "%p"))
    return (f'if command -v lfs >/dev/null && findmnt -n -t lustre -T "$S" >/dev/null 2>&1; then '
            f': > "$DIR/find.old"; '  # what it lists isn't all of scratch, also when it lists nothing
            f"{{ r=0; {picks} exit $r; }} | env LC_ALL=C sort -zu | "
            f"env LC_ALL=C timeout {int(seconds)} xargs -0 -r sh -c "
            f"'find -P \"$@\" -maxdepth 0 -printf \"$0\"' {printf}; "
            # xargs says 123 when find couldn't look at one of them. No list, or not all of it: a code find never has
            'ends="${PIPESTATUS[*]}"; case $ends in "0 0 123") (exit 1);; "0 0 "*) (exit "${ends##* }");; '
            f'*" 124") (exit 124);; *) (exit {NO_LIST});; esac; else {find}; fi')


def script(scan_id: str, scratch: str, purge: Purge, horizon: int, profile: ComputeProfile, *, group: bool = False,
           expected: int = 0, agent_cmd: str = "") -> str:
    """The batch script. agent_cmd: the agent once, headless, run in agent/context/ (agent.py builds both)."""
    head = ["#!/bin/bash -l", f"#SBATCH --job-name={JOB_PREFIX}{scan_id}", "#SBATCH --output=slurm.out",
            *slurm_args.sbatch_lines(profile), ""]
    return "\n".join(head) + "\n" + whole("\n".join([
        f"ID={shlex.quote(check_id(scan_id))}", f"DIR={folder(scan_id)}",
        *body(scratch, purge, horizon, group=group, expected=expected, agent_cmd=agent_cmd)]))


def body(scratch: str, purge: Purge, horizon: int, *, group: bool = False, expected: int = 0,
         agent_cmd: str = "") -> list[str]:
    """The scan itself, for a job script that has set ID and DIR (the folder exists, summarize.py is in it)."""
    seconds = SCAN_MINUTES * 60 - 600  # leave time to sum up and for the agent
    summarize = (f'python3 -I "$DIR/summarize.py" --now "$NOW" --days {int(purge.days)} '
                 f'--basis {shlex.quote(purge.basis)} --horizon {int(horizon)} --depth 3 --scratch "$S" '
                 f'--busy "$DIR/busy.txt" --expected {int(expected)} --out "$DIR" --id "$ID"')
    lines = [
        f"S={shlex.quote(scratch)}",
        "renice -n 19 $$ >/dev/null 2>&1; ionice -c3 -p $$ >/dev/null 2>&1",
        'state() { echo "$1" > "$DIR/state.tmp" && mv -f "$DIR/state.tmp" "$DIR/state"; }',
        'trap \'state cancelled; exit 1\' TERM',
        "state scanning",
        "NOW=`date +%s`",
        'squeue -u "$USER" -h -t R -o %Z > "$DIR/busy.txt" 2>/dev/null',
        'whole() {', f'  {walk_command(scratch, group, purge, horizon, expected, seconds)}', "}",
        '{ echo running > "$DIR/find.rc"; whole 2> "$DIR/find.err"; '
        f'echo $? > "$DIR/find.rc"; }} | {summarize} || {{ state failed; exit 1; }}',
    ]
    if agent_cmd:
        from .agent import PROMPT
        lines += [
            "state thinking",
            f'printf %s {shlex.quote(_b64(remote_source("context")))} | base64 -d > "$DIR/context.py"',
            'python3 -I "$DIR/context.py" "$S" "$DIR" > "$DIR/context.log" 2>&1',
            # the agent works on a copy, in the one folder it may write in; its plan is taken from there
            ANSWERS,
            'export OUT="$DIR/agent"',
            'mkdir "$OUT" && cp -r "$DIR/context" "$OUT/context"',
            # `...`: with bash 5.2.21 a Stop that comes while it reads a $(...) is not heard (place.REPLACE_SH)
            f'P=`printf %s {shlex.quote(_b64(PROMPT))} | base64 -d`',
            r'P=${P//\$OUT/"$OUT"}',  # not inside "...": there bash 3.2 leaves the quotes in the text
            r'printf "%s\n" "$P" > "$DIR/prompt.md"',
            f'(cd "$OUT/context" && {agent_cmd}) > "$DIR/agent.log" 2>&1',
            f'hpchub_answers take "$OUT" plan.agent.json "$DIR/plan.agent.json" {MAX_PLAN} 2>> "$DIR/agent.log"',
        ]
    return lines + ["state done", ""]


def _b64(text: str) -> str:
    import base64
    return base64.b64encode(text.encode()).decode()


def start_command(scan_id: str, meta: dict, job: str, on_node: bool = False) -> str:
    """Write the scan's folder (meta, summarize.py, the job) and submit it; prints the job id. on_node: run it right
    here on the running job's node instead, apart from this shell so it goes on without the app; prints its note
    (core/noted.py)."""
    d = folder(scan_id)
    return " && ".join([
        hub_dir.PRIVATE,
        f"mkdir -p {d}",
        f"cd {d}",
        f"printf %s {shlex.quote(_b64(json.dumps(meta)))} | base64 -d > meta.json",
        f"printf %s {shlex.quote(_b64(remote_source('classify', 'summarize')))} | base64 -d > summarize.py",
        f"printf %s {shlex.quote(_b64(job))} | base64 -d > scan.sbatch",
        "echo starting > state",
        f"{{ {noted.SH}\nsetsid nohup bash -l scan.sbatch > slurm.out 2>&1 < /dev/null & hh_note $! | tee pid; }}"
        if on_node else "sbatch --parsable scan.sbatch | tee job_id",
    ])


SHOW = 'show() { if [ -f "$1" ] && [ ! -L "$1" ]; then cat "$1"; fi; }; '  # a plain file, or nothing


def job_cancel_line(id_file: str, name: str) -> str:
    """scancel of the job whose id is in id_file, only while that id is still your job with this name. Its exit code is
    124 when Slurm doesn't answer."""
    return (f'j=$([ ! -f {id_file} ] || cat {id_file} 2>/dev/null); j=${{j%%;*}}; [ -n "$j" ] && '
            f'timeout 10 scancel --name={shlex.quote(name)} --user="$(id -un)" "$j" 2>/dev/null')


def _cancelled_line(scan_id: str) -> str:
    d = folder(scan_id)
    return (f'[ -d {d}/state ] || {{ new=$(mktemp {d}/state.XXXXXX) && echo cancelled > "$new" && '
            f'mv -f "$new" {d}/state; }}')


# Slurm lists a job for some minutes after its end. A job in any other state, also one that HPC Hub doesn't know, is
# still there: Slurm refuses a question for a state that its version doesn't have, so all are asked for
ENDED = ("BOOT_FAIL", "CANCELLED", "COMPLETED", "DEADLINE", "FAILED", "NODE_FAIL", "OUT_OF_MEMORY", "PREEMPTED",
         "REVOKED", "TIMEOUT")
WEEKLY = "backup-check"  # the weekly check's name among the scheduled agents (remind.py)
UNASKED, NO_NUMBER = "unasked", "no-number"  # what wasn't stopped, and why: Slurm doesn't say; no number was noted
# weekly NUMBER: end that run of the weekly check, only while Slurm says that this number is your job with its name (a
# number is given again). The one that waits for next week has the same name and another number: it stays. hh_is:
# stopped, gone, unasked (Slurm doesn't say) or no-number (one that an earlier version set up noted none, and one runs)
# note WORD: what became of your Stop, as the last line of the check's file "stop": you need no notice of what you did
STOP_WEEKLY = r'''weekly() {
  me=$(id -un)
  case "$1" in ''|*[!0-9]*)
    q=$(timeout 10 squeue -h -u "$me" -n @SCHED@,@ONCE@ -t all -o "%i %T" 2>/dev/null) &&
      q=$(printf '%s\n' "$q" | awk 'NF && $2 !~ /^(PENDING|@ENDED@)$/') || { hh_is=unasked; return; }
    [ -n "$q" ] && hh_is=no-number || hh_is=gone
    return ;;
  esac
  if q=$(timeout 10 squeue -h -j "$1" -u "$me" -o %j 2>/dev/null); then
    hh_is=gone
    case "$q" in @SCHED@|@ONCE@)
      hh_is=unasked
      note asked  # first: the job writes its own end as it is stopped
      if timeout 10 scancel --name="$q" --user="$me" "$1" 2>/dev/null; then hh_is=stopped; else note refused; fi ;;
    esac
  else
    case "$(timeout 10 squeue -h -j "$1" -u "$me" -o %j 2>&1)" in
      *"nvalid job id"*) hh_is=gone ;;
      *) hh_is=unasked ;;
    esac
  fi
}
'''.replace("@SCHED@", schedules.JOB_PREFIX + WEEKLY).replace("@ONCE@", schedules.ONCE_PREFIX + WEEKLY) \
    .replace("@ENDED@", "|".join(ENDED))


def cancel_command(scan_id: str) -> str:
    """Stop the scan: its job, or its program where the note says it runs. Prints hh=, and marks the scan cancelled
    unless its program runs on (here or on another machine), or the note can't tell (core/noted.py;
    api/methods/backup_copy.py asks there), or Slurm didn't stop it, or it ended meanwhile. Its files are read as
    plain files only."""
    d = folder(scan_id)
    return (f'{noted.SH}\n{STOP_WEEKLY}{SHOW}'
            f'wk=; case "$(show {d}/state)" in done|failed) hh_is=ended ;; '
            f"*) if show {d}/meta.json | grep -q '\"scheduled\": true'; then "
            f'note() {{ [ -L {d}/stop ] || echo "$1" >> {d}/stop; }}; '
            f'wk=1; j=$(show {d}/job_id); weekly "${{j%%;*}}"; '
            f'else {job_cancel_line(f"{d}/job_id", JOB_PREFIX + scan_id)}; '
            f'if [ $? = 124 ]; then hh_is={UNASKED}; else hh_end "$(show {d}/pid)" scan.sbatch; fi; fi; '
            f'case "$hh_is $(show {d}/state)" in *" done"|"gone failed"|"none failed") hh_is=ended ;; '
            "esac ;; esac; "  # it ended meanwhile
            'case "$wk$hh_is" in 1gone|1stopped) note stopped ;; esac; '
            f'case $hh_is in elsewhere*|old|running|ended|{UNASKED}|{NO_NUMBER}) ;; '
            f'*) {_cancelled_line(scan_id)} ;; esac; echo "hh=$hh_is"')


def give_up_command(scan_id: str) -> str:
    """Mark a scan cancelled whose program can't be looked at any more. Nothing is stopped."""
    return _cancelled_line(scan_id)


SEP = "\x1e"
RUNNING = STATES[:4]
# asked FOLDER: sets w, whether that scan's job is still in the queue: queued, gone, unknown (Slurm can't be asked,
# or an earlier version noted no job). Your jobs are asked for once; a scan on a job's own node (pid: its note) went
# with your last job there. When Slurm doesn't answer once, it isn't asked again.
ASKED = r'''asked() {
  w=unknown
  j=$(show "$1/job_id"); j=${j%%;*}
  h=; [ -n "$j" ] || h=$(show "$1/pid"); h=${h%% *}; h=${h%%.*}
  [ -z "$mute" ] && [ -n "$j$h" ] || return 0
  if [ -n "$j" ]; then
    if [ -z "$mine" ]; then
      q=$(timeout 10 squeue -h -u "$(id -un)" -t all -o "%A %T" 2>/dev/null) || { mute=1; return 0; }
      mine=" $(printf '%s\n' "$q" | awk '$2 !~ /^(@ENDED@)$/ {printf "%s ", $1}')" || { mine=; mute=1; return 0; }
    fi
    case "$mine" in *" $j "*) w=queued ;; *) w=gone ;; esac
  else
    q=$(timeout 10 squeue -h -u "$(id -un)" -w "$h" -o %i 2>/dev/null) || { mute=1; return 0; }
    [ -n "$q" ] && w=queued || w=gone
  fi
}
mute=; mine=
'''.replace("@ENDED@", "|".join(ENDED))


def list_command(limit: int = 10, ask: bool = False, weekly: bool = False) -> str:
    """The newest scans: meta, state, progress, find's exit code, with ask, of one that runs, what Slurm says of its
    job (asked before its files are read), when it began, and what became of your Stop. Each record is ended by SEP.
    weekly: only those of the weekly check."""
    # json.dumps wrote a weekly one's meta.json
    which = "grep -ls -D skip '\"scheduled\": true' */meta.json | sed 's,/meta.json$,,'" if weekly else "ls -1d */"
    asks = f'case "$(show "$d/state")" in ""|{"|".join(RUNNING)}) asked "$d" ;; esac; ' if ask else ""
    # plain files only
    return (f'cd "$HOME"/{ROOT} 2>/dev/null || exit 0; '
            f"{SHOW}{ASKED if ask else ''}"
            f"for d in $({which} 2>/dev/null | sort -r | head -n {int(limit)}); do "
            f'[ -f "$d/meta.json" ] && [ -f "$d/scan.sbatch" ] || continue; w=; '
            f"{asks}"
            "show \"$d/meta.json\"; printf '\\037'; show \"$d/state\"; printf '\\037'; "
            "show \"$d/progress.json\"; printf '\\037'; show \"$d/find.rc\"; "
            f"printf '\\037%s\\037%s\\037%s{SEP}' \"$w\" \"$(date -r \"$d/scan.sbatch\" +%s)\" "
            '"$(show "$d/stop" | tail -n 1)"; done')


def parse_list(text: str) -> list[dict]:
    out = []
    for rec in text.split(SEP):
        parts = rec.split("\x1f")
        if len(parts) != 7:
            continue
        try:
            meta = json.loads(parts[0])
        except ValueError as e:  # this scan is left out of the list: say so
            applog.note(f"backup: a scan's details can't be read, so it isn't listed: {e}")
            continue
        if not isinstance(meta, dict):
            applog.note(f"backup: a scan's details are a {type(meta).__name__}, not an object, so it isn't listed")
            continue
        try:
            progress = json.loads(parts[2]) if parts[2].strip() else {}
        except ValueError:  # quiet: caught mid-write; the next look reads it whole
            progress = {}
        progress = progress if isinstance(progress, dict) else {}
        state = parts[1].strip() or "starting"
        out.append({**meta, "state": state if state in STATES else "failed", "progress": progress,
                    "partial": state == "done" and partial(progress, parts[3].strip()),
                    "detail": detail(state, progress, parts[3].strip()), "gone": parts[4].strip() == "gone",
                    "began": int(parts[5]) if parts[5].strip().isdigit() else 0,
                    "by_you": state != "done" and parts[6].strip() in ("asked", "stopped")})
    return out


def no_word(row: dict) -> dict:
    """A scan whose job was killed: it couldn't write its end."""
    return {**row, "state": "failed", "detail": t("backend.backup.scanStopped")}


def partial(progress: dict, code: str) -> bool:
    """Whether a scan that ended didn't see all of scratch, or that isn't known. code: find.rc, for a scan of an earlier
    version, which noted nothing else."""
    return bool(progress["unseen"]) if "unseen" in progress else code not in ("0", "1")


def detail(state: str, progress: dict, code: str = "0") -> str:
    if state == "starting":
        return t("backend.backup.waitingForNode")
    if state == "scanning":
        n, e = progress.get("checked", 0), progress.get("expected", 0)
        return tn("backend.backup.checkedOfAbout", e, checked=f"{n:,}") if e else tn("backend.backup.checked", n)
    if state == "thinking":
        return t("backend.backup.agentReading")
    if state == "done":
        return t("backend.backup.donePart" if partial(progress, code) else "backend.backup.done")
    if state == "cancelled":
        return t("backend.backup.stopped")
    return t("backend.backup.scanDidNotFinish")


def fetch_command(scan_id: str, name: str) -> str:
    """One of the scan's small result files (summary.json, plan.agent.json, context/index.json), or how its search
    ended."""
    if name not in ("summary.json", "plan.agent.json", "progress.json", "context/index.json", "dry.json",
                    "result.json", "copy.state", "find.rc", "find.err"):
        raise ValueError(f"No file {name}")
    return (f'f={folder(scan_id)}/{name}; [ -f "$f" ] && [ ! -L "$f" ] && '
            f'{"head -c 1000000" if name == "find.err" else "cat"} "$f" 2>/dev/null')
