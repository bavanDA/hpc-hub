"""Listing, inspecting and cancelling Slurm jobs."""

import re
import secrets
import shlex
import time
from dataclasses import dataclass

from ..core.ssh import SshMaster
from ..core.text import t
from .slurm import SlurmError, normalize_start

MINE, HISTORY, ALL, GROUP = "mine", "history", "all", "group"
SCOPES = (MINE, GROUP, HISTORY, ALL)
# %A: array job's single id, as -O JobID says it; %S: actual or estimated start time
SQUEUE_FORMAT = "%i|%j|%u|%P|%T|%M|%l|%C|%m|%R|%q|%A|%S"
SACCT_FIELDS = "JobID,JobName,User,Partition,State,Elapsed,Timelimit,AllocCPUS,ReqMem,NodeList,QOS,AllocTRES"
MAX_ROWS = 5000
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
    Slurm keeps as given, newlines and all (L07, VA-p15)."""
    failed, billing, qos_list, tz_mark = (f"{m}-{tag}" if tag else m for m in (FAILED, BILLING, QOS_LIST, TZ_MARK))
    return failed, billing, qos_list, tz_mark


def _queued(who: str, tag: str = "") -> str:
    """The queued jobs of who (squeue's options), then what Slurm counts for each: its billing and its GPUs, which
    squeue -o has no field for. For the same jobs: yours only left the GPU jobs of your group without their GPUs.
    With a tag, each job's line starts with it: a line without it is the rest of a name with a newline."""
    failed, billing, qos_list, tz_mark = _marked(tag)
    fmt = f"{tag}|{SQUEUE_FORMAT}" if tag else SQUEUE_FORMAT
    qos = QOS_PART.replace(QOS_LIST, qos_list, 1)
    return (f"{{ squeue -h{who} -o {shlex.quote(fmt)} || echo {failed}; }} | head -n {MAX_ROWS}; "
            f"echo {billing}; "
            f"squeue -h{who} -O 'JobID:|,tres-alloc:|' 2>/dev/null | head -n {MAX_ROWS}; {qos}; "
            f"echo {tz_mark}; date +%z 2>/dev/null")


def jobs_command(scope: str, days: int = 7, account: str = "", tag: str = "") -> str:
    """account: with the group scope, only that group's jobs. tag: see _marked (parse_jobs needs the same one)."""
    if scope == HISTORY:  # your own jobs only: their lines carry no tag (sacct can't write one), its markers do
        failed, _, qos_list, _ = _marked(tag)
        return (f'{{ sacct -n -P -X -u "$USER" -S now-{int(days)}days '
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
    rows (not the history, yours only), each job's line without the tag, and the rest of a name with a newline joined
    back to its line with a space. No other line before the first marker is a row or a marker of its own."""
    marks = dict(zip(_marked(tag), (FAILED, BILLING, QOS_LIST, TZ_MARK)))
    out: list[str] = []
    in_rows, open_row = rows, False
    for line in text.splitlines():
        plain = marks.get(line.strip())
        if plain:
            out.append(plain)
            in_rows = open_row = False
        elif not in_rows:
            out.append(line)
        elif line.startswith(f"{tag}|"):
            out.append(line[len(tag) + 1:])
            open_row = True
        elif open_row:
            out[-1] += " " + line
    return out


def parse_jobs(text: str, per_su: int = 1, tag: str = "", rows_tagged: bool = True) -> list[JobInfo]:
    """per_su: Slurm's billing number for 1 SU an hour on this cluster. tag: the one jobs_command was given;
    rows_tagged: False for the history, whose rows carry none."""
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
    """A new one for each listing: no job name can hold it (L07, VA-p15)."""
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


def _check_id(job_id: str) -> None:
    if not re.fullmatch(r"[\d_\[\]-]+", job_id):
        raise SlurmError(t("backend.jobs.badId"))


def job_details(ssh: SshMaster, job_id: str) -> str:
    _check_id(job_id)
    res = ssh.read(f"scontrol show job {job_id} 2>/dev/null || sacct -P -j {job_id} -o ALL", timeout=30)
    return res.stdout.strip() or res.stderr.strip()


FIELD_RE = re.compile(r"([\w/:]+)=(.*?)(?=\s+[\w/:]+=|$)")


def parse_details(text: str) -> dict[str, str]:
    """scontrol show job (Key=Value ...) or sacct -P (header row, value row) into one dict."""
    lines = [x for x in text.splitlines() if x.strip()]
    if len(lines) >= 2 and "|" in lines[0] and "=" not in lines[0]:
        return dict(zip(lines[0].split("|"), lines[1].split("|")))
    out = {}
    for line in lines:
        for key, value in FIELD_RE.findall(line.strip()):
            out[key] = value.strip()
    return out


def wait_gone(ssh: SshMaster, job_id: str, seconds: float = 15) -> bool:
    """After scancel: True once the job no longer runs or waits."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        res = ssh.run(f"squeue -h -j {shlex.quote(job_id)} -o %T")
        state = res.stdout.strip()
        if res.returncode != 0:  # gone, or Slurm busy (Socket timed out): that one isn't gone yet
            if "invalid job id" in res.stderr.lower():
                return True
        elif state in ("", "CANCELLED", "COMPLETED"):
            return True
        time.sleep(1.5)
    return False


def cancel_job(ssh: SshMaster, job_id: str) -> None:
    _check_id(job_id)
    res = ssh.on_login(f"scancel {job_id}")  # it may be the job this shell lives in
    if res.returncode != 0:
        raise SlurmError(res.stderr.strip() or t("backend.compute.commandFailed", command="scancel"))
