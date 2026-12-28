"""Listing, inspecting and cancelling Slurm jobs."""

import re
import secrets
import shlex
import time
from dataclasses import dataclass

from ..core.ssh import SshMaster
from ..core.text import t
from . import job_ids
from .sizing.size_measure import records
from .slurm import SlurmError, normalize_start

MINE, HISTORY, ALL, GROUP = "mine", "history", "all", "group"
SCOPES = (MINE, GROUP, HISTORY, ALL)
# %A: array job's single id, as -O JobID says it; %S: actual or estimated start time
SQUEUE_FORMAT = "%i|%j|%u|%P|%T|%M|%l|%C|%m|%R|%q|%A|%S"
SACCT_FIELDS = "JobID,JobName,User,Partition,State,Elapsed,Timelimit,AllocCPUS,ReqMem,NodeList,QOS,AllocTRES"
MAX_ROWS = 5000
# squeue and sacct cut an array's list of waiting tasks at 64 characters; 0: all of it (squeue(1), Environment)
WHOLE_IDS = "SLURM_BITSTR_LEN=0"
BILLING, QOS_LIST, TZ_MARK = "HPCHUB_BILLING", "HPCHUB_QOS", "HPCHUB_TZ"
# squeue or sacct failed: the parts after it still run, so the exit code is theirs (Slurm busy after a wake)
FAILED = "HPCHUB_FAILED"
# what each QoS charges
QOS_PART = f"echo {QOS_LIST}; sacctmgr -n -P show qos format=name,usagefactor 2>/dev/null"


@dataclass
class JobInfo:
    job_id: str
    name: str
    user: str
    partition: str
    state: str
    elapsed: str
    limit: str
    cpus: str
    mem: str
    where: str  # node list, or pending reason
    qos: str = ""
    tres: str = ""  # what Slurm counts for it: "cpu=4,mem=16G,node=1,billing=4,gres/gpu=1,gres/gpu:a100=1"
    billing: float = 0  # SU charged per hour (Slurm's billing TRES); 0 = unknown
    factor: float = 1.0  # the QoS usage factor: 0 means free
    start_time: str = ""  # estimated or actual start time (ISO-8601 with cluster offset when known)

    @property
    def from_app(self) -> bool:
        return self.name.startswith("hpc-hub")

    def su_rate(self) -> float:
        """SU charged per second."""
        return (self.billing or (int(self.cpus) if self.cpus.isdigit() else 0)) * self.factor / 3600

    @property
    def su_spent(self) -> float:
        return self.su_rate() * seconds(self.elapsed)

    @property
    def su_max(self) -> float:
        """What the job costs if it runs to its time limit."""
        return self.su_rate() * seconds(self.limit)


DURATION = re.compile(r"(?:(\d+)-)?(\d+)(?::(\d+))?(?::(\d+))?")


def seconds(text: str) -> int:
    """Slurm durations: 1-02:03:04, 02:03:04, 03:04 (min:sec). Anything else is 0."""
    m = DURATION.fullmatch(text.strip())
    if not m:
        return 0
    days, a, b, c = (int(x) if x else 0 for x in m.groups())
    if m.group(4) is not None:
        return days * 86400 + a * 3600 + b * 60 + c
    if m.group(3) is not None:
        return days * 86400 + (a * 3600 + b * 60 if m.group(1) else a * 60 + b)
    return days * 86400 + (a * 3600 if m.group(1) else a * 60)


# The Slurm accounts you're in, comma separated: "My group" shows every job charged to them
MY_ACCOUNTS = 'a=$(sacctmgr -n -P show assoc user="$USER" format=account 2>/dev/null | sort -u | paste -sd, -); '


def _marked(tag: str) -> tuple[str, str, str, str]:
    """FAILED, BILLING, QOS_LIST and TZ_MARK as one listing writes them. With a tag (list_jobs makes a new one each
    time) nobody else can write them: in the group and all scopes the output holds other people's job names, which
    Slurm keeps as given, newlines and all."""
    failed, billing, qos_list, tz_mark = (f"{m}-{tag}" if tag else m for m in (FAILED, BILLING, QOS_LIST, TZ_MARK))
    return failed, billing, qos_list, tz_mark


def _between(tag: str) -> str:
    """sacct's --delimiter: a job name or command can hold any character, | and newlines too, but not this."""
    return f"@{tag}@"


def _queued(who: str, tag: str = "") -> str:
    """The queued jobs of who (squeue's options), then what Slurm counts for each: its billing and its GPUs, which
    squeue -o has no field for. For the same jobs: yours only left the GPU jobs of your group without their GPUs.
    With a tag, each job's line starts with it: a line without it is the rest of a name with a newline."""
    failed, billing, qos_list, tz_mark = _marked(tag)
    fmt = f"{tag}|{SQUEUE_FORMAT}" if tag else SQUEUE_FORMAT
    qos = QOS_PART.replace(QOS_LIST, qos_list, 1)
    return (f"{{ {WHOLE_IDS} squeue -h{who} -o {shlex.quote(fmt)} || echo {failed}; }} | head -n {MAX_ROWS}; "
            f"echo {billing}; "
            f"squeue -h{who} -O 'JobID:|,tres-alloc:|' 2>/dev/null | head -n {MAX_ROWS}; {qos}; "
            f"echo {tz_mark}; date +%z 2>/dev/null")


def jobs_command(scope: str, days: int = 7, account: str = "", tag: str = "") -> str:
    """account: with the group scope, only that group's jobs. tag: see _marked (parse_jobs needs the same one)."""
    if scope == HISTORY:  # sacct can't start a line with the tag: it goes between the fields, and ends each row
        failed, _, qos_list, _ = _marked(tag)
        fields = f"-p --delimiter={_between(tag)}" if tag else "-P"
        return (f'{{ {WHOLE_IDS} sacct -n {fields} -X -u "$USER" -S now-{int(days)}days '
                f"-o {SACCT_FIELDS} || echo {failed}; }} | tail -n {MAX_ROWS}; "
                f"{QOS_PART.replace(QOS_LIST, qos_list, 1)}")
    if scope == GROUP and account:
        return _queued(f" -A {shlex.quote(account)}", tag)
    if scope == GROUP:  # no accounts found: just yours
        return MY_ACCOUNTS + _queued(' $([ -n "$a" ] && echo "-A $a" || echo "-u $USER")', tag)
    return _queued("" if scope == ALL else ' -u "$USER"', tag)


def _billing(tres: str) -> int:
    m = re.search(r"billing=(\d+)", tres)
    return int(m.group(1)) if m else 0


# every state squeue and sacct name (squeue's JOB STATE CODES): where one is tells where a job's name ends
SLURM_STATES = {"BOOT_FAIL", "CANCELLED", "COMPLETED", "CONFIGURING", "COMPLETING", "DEADLINE", "FAILED", "NODE_FAIL",
                "OUT_OF_MEMORY", "PENDING", "PREEMPTED", "RUNNING", "RESV_DEL_HOLD", "REQUEUE_FED", "REQUEUE_HOLD",
                "REQUEUED", "RESIZING", "REVOKED", "SIGNALING", "SPECIAL_EXIT", "STAGE_OUT", "STOPPED", "SUSPENDED",
                "TIMEOUT"}


def _whole_name(parts: list[str]) -> list[str]:
    """A job named a|b (sbatch -J takes it) splits into more pieces. Its name is what comes before the user and
    partition, whose state is the third field after it: squeue's lines have 11 fields after the name, sacct's 10."""
    for after in (11, 10):
        k = len(parts) - 1 - after  # pieces of the name
        if k > 1 and (parts[k + 3].split() or [""])[0] in SLURM_STATES:
            return [parts[0], "|".join(parts[1:k + 1]), *parts[k + 1:]]
    return parts


def _tagged(text: str, tag: str, rows: bool) -> list[str]:
    """jobs_command's output with a tag, as the lines parse_jobs reads without one: its markers plain and, where
    rows (squeue's), each job's line without the tag, and the rest of a name with a newline joined back to its line
    with a space. The history's rows (sacct's) have the tag between their fields instead. No other line before the
    first marker is a row or a marker of its own."""
    marks = dict(zip(_marked(tag), (FAILED, BILLING, QOS_LIST, TZ_MARK)))
    out: list[str] = []
    in_rows, open_row = rows, False
    history: list[str] | None = None if rows else []

    def end_history() -> None:
        nonlocal history
        for cells in records("\n".join(history or []), _between(tag), len(SACCT_FIELDS.split(","))):
            out.append("|".join(" ".join(c.split()) for c in cells))
        history = None

    for line in text.splitlines():
        plain = marks.get(line.strip())
        if plain:
            end_history()
            out.append(plain)
            in_rows = open_row = False
        elif history is not None:
            history.append(line)
        elif not in_rows:
            out.append(line)
        elif line.startswith(f"{tag}|"):
            out.append(line[len(tag) + 1:])
            open_row = True
        elif open_row:
            out[-1] += " " + line
    end_history()
    return out


def parse_jobs(text: str, per_su: int = 1, tag: str = "", rows_tagged: bool = True) -> list[JobInfo]:
    """per_su: Slurm's billing number for 1 SU an hour on this cluster. tag: the one jobs_command was given;
    rows_tagged: False for the history, which has it between the fields."""
    jobs, tres, ids, factors, part, tz = [], {}, {}, {}, "", ""
    for line in _tagged(text, tag, rows_tagged) if tag else text.splitlines():
        line = line.strip()
        if line in (BILLING, QOS_LIST, TZ_MARK):
            part = line
            continue
        if part == TZ_MARK:
            if line and not tz:
                tz = line
            continue
        parts = line.split("|") if part else _whole_name(line.split("|"))
        if part == BILLING and len(parts) >= 2:
            tres[parts[0].strip()] = parts[1].strip()
        elif part == QOS_LIST and len(parts) >= 2:
            try:
                factors[parts[0]] = float(parts[1])
            except ValueError:  # quiet: a QOS without a number counts as 1
                pass
        elif not part and len(parts) in (10, 11, 12, 13) and parts[0]:
            parts[4] = parts[4].split()[0] if parts[4] else ""  # "CANCELLED by 123" -> CANCELLED
            job = JobInfo(*parts[:11])
            if len(parts) == 12 and "=" in parts[11]:  # sacct's AllocTRES
                job.tres = parts[11]
            elif len(parts) >= 12:  # squeue's %A (and optional %S)
                ids[job.job_id] = parts[11]
                if len(parts) == 13:
                    job.start_time = parts[12]
            jobs.append(job)
    for j in jobs:
        # a job of an array is 812345_7 in the list and a number of its own in the second part
        j.tres = j.tres or tres.get(ids.get(j.job_id, ""), "") or tres.get(j.job_id, "")
        j.billing = _billing(j.tres) / per_su
        j.factor = factors.get(j.qos, 1.0)
        j.start_time = normalize_start(j.start_time, tz)
    return jobs


def new_tag() -> str:
    """A new one for each listing: no job name can hold it."""
    return secrets.token_hex(8)


def list_jobs(ssh: SshMaster, scope: str, days: int = 7, account: str = "", per_su: int = 1) -> list[JobInfo]:
    tag = new_tag()
    res = ssh.read(jobs_command(scope, days, account, tag), timeout=60)
    failed = _marked(tag)[0]
    if (res.returncode != 0 and not res.stdout.strip()) or any(ln.strip() == failed for ln in res.stdout.splitlines()):
        raise SlurmError(res.stderr.strip() or t("backend.jobs.listFailed"))
    jobs = parse_jobs(res.stdout, per_su, tag, rows_tagged=scope != HISTORY)
    return sorted(jobs, key=lambda j: _id_key(j.job_id), reverse=True)


def _id_key(job_id: str) -> tuple[int, str]:
    head = re.match(r"\d+", job_id)
    return (int(head.group()) if head else 0, job_id)


def job_details(ssh: SshMaster, job_id: str) -> str:
    """scontrol show job, or for a job Slurm forgot what sacct has of it: a Key=Value line for each field. Of a list
    of waiting tasks, the last one: they are alike, and the others may have started since."""
    one, sep = shlex.quote(job_ids.parse(job_id).last), _between(new_tag())
    sacct = f"sacct -p --delimiter={sep} -j {one} -o ALL"
    # --expand-patterns: the output file's name, not slurm-%j.out. An older sacct doesn't know it
    res = ssh.read(f"scontrol show job {one} 2>/dev/null || {sacct} --expand-patterns 2>/dev/null || {sacct}",
                   timeout=30)
    if sep in res.stdout:
        return _accounted(res.stdout, sep)
    return res.stdout.strip() or res.stderr.strip()


def _accounted(text: str, sep: str) -> str:
    """The first job of sacct -p with a header, a line for each field it has; "" when there is only the header."""
    names = text.split("\n", 1)[0].split(sep)[:-1]
    first = records(text.partition("\n")[2], sep, len(names))[:1]
    return "\n".join(f"{k}={' '.join(v.split())}" for row in first for k, v in zip(names, row) if v.strip())


# (the two lookbehinds: a long word and a long run of spaces are read once, not once from each of their characters)
FIELD_RE = re.compile(r"(?<![\w/:])([\w/:]+)=(.*?)(?=(?<!\s)\s+[\w/:]+=|$)")
# what a person typed, or a path: scontrol prints each to the end of its line, with whatever looks like a field in it
FREE_TEXT = {"JobName", "Command", "SubmitLine", "WorkDir", "StdErr", "StdIn", "StdOut", "Comment", "AdminComment",
             "SystemComment", "Extra"}
NAME_RE = re.compile(r"(.*?\s)JobName=(.*)")


def parse_details(text: str) -> dict[str, str]:
    """job_details as a dict. scontrol's lines are "   Key=Value Key=Value", sacct's (_accounted) one field each."""
    out: dict[str, str] = {}
    lines = [x for x in text.split("\n") if x.strip()]
    if lines and re.match(r"(?!JobId=)\w+=", lines[0]):
        return {k: v.strip() for k, eq, v in (x.partition("=") for x in lines) if eq}
    typed = False  # past Command=, the first of them: a field in it isn't one of the job's
    for i, line in enumerate(lines):
        named = NAME_RE.fullmatch(line) if i == 0 else None
        if named:
            line, out["JobName"] = named.group(1), named.group(2).strip()
        elif i and not line.startswith("   "):  # the rest of a name or a command with a newline
            continue
        key, eq, value = line.strip().partition("=")
        if eq and key in FREE_TEXT:
            out[key] = value.strip()
            typed = True
            continue
        for key, value in FIELD_RE.findall(line.strip()):
            if not typed or key not in out:
                out[key] = value.strip()
    return out


def wait_gone(ssh: SshMaster, job_id: str, seconds: float = 15) -> bool:
    """After scancel: True once the job no longer runs or waits; for tasks of an array, once none of them does."""
    job = job_ids.parse(job_id)
    # squeue -j takes no list of tasks, and drops the +1 of a part: the whole job, a line for each task (-r) or part,
    # and here only those asked about
    asked = f"-r -j {job.base} -o '%K|%T'" if job.tasks else f"-j {job.base} -o '{'%i' if job.part else ''}|%T'"
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        res = ssh.run(f"squeue -h {asked}")
        if res.returncode != 0:  # gone, or Slurm busy (Socket timed out): that one isn't gone yet
            if "invalid job id" in res.stderr.lower():
                return True
        elif not any(_still(line, job) for line in res.stdout.splitlines()):
            return True
        time.sleep(1.5)
    return False


def _still(line: str, job: job_ids.JobId) -> bool:
    """Whether squeue's "task|state" or "part|state" is of a job asked about that hasn't left yet."""
    task, _, state = line.strip().rpartition("|")
    if state in ("", "CANCELLED", "COMPLETED"):
        return False
    if job.part:
        return task == str(job)
    return not job.tasks or not task.isdecimal() or any(a <= int(task) <= b for a, b in job.tasks)


# scancel's words for a job or task that has ended. Not "Invalid job id 7_[1": an id it couldn't read, nothing done
ENDED = ("invalid job id specified", "already completing or completed")


# where this is in slurm.conf's SchedulerParameters, a cancel of one part of a job goes to all its parts
WHOLE_JOB = "*whole_hetjob*|*whole_pack*"
WHOLE_IS_SET, UNREAD = "HPCHUB_WHOLE", "HPCHUB_UNREAD"
PART_ALONE = "not permitted on individual component"  # scancel's words while the job waits


def cancel_job(ssh: SshMaster, job_id: str) -> None:
    """scancel this job, or exactly these tasks of an array, or only this part (123+1) of a job of several: never the
    other parts with it. 123 and 123+0 are all parts."""
    job = job_ids.parse(job_id)
    command = f"scancel {shlex.quote(str(job))}"
    if job.part:
        command = ("p=$(scontrol show config 2>/dev/null | grep -i '^SchedulerParameters' | tr A-Z a-z); "
                   f'case "$p" in "") echo {UNREAD};; {WHOLE_JOB}) echo {WHOLE_IS_SET};; *) {command};; esac')
    res = ssh.on_login(command)  # it may be the job this shell lives in
    if job.part and WHOLE_IS_SET in res.stdout:
        raise SlurmError(t("backend.jobs.partsTogether", first=f"{job.base}+0"))
    if job.part and UNREAD in res.stdout:
        raise SlurmError(t("backend.jobs.partsUnread"))
    if res.returncode == 0:
        return
    if job.part and PART_ALONE in res.stderr:
        raise SlurmError(t("backend.jobs.partWaits"))
    said = [x for x in res.stderr.splitlines() if x.strip()]
    if said and all(any(e in x.lower() for e in ENDED) for x in said):  # it, or some of the tasks, ended meanwhile
        return
    raise SlurmError(res.stderr.strip() or t("backend.compute.commandFailed", command="scancel"))
