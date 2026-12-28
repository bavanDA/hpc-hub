"""Your Slurm jobs: find them, read their state and node, cancel them."""

import re
import shlex
import subprocess
import time
from dataclasses import dataclass

from ..core import applog
from ..core.ssh import SshError, SshMaster
from ..core.text import t

MAIN_JOB = "hpc-hub"  # the node the app asks for on connect
# A job still in the queue (squeue's JOB STATE CODES), as app/src/components/jobs/states.ts has it. sacct saying
# one of these while squeue says nothing means squeue failed, not that the job ended.
STILL_ON = ("PENDING", "REQUEUED", "REQUEUE_FED", "REQUEUE_HOLD", "RESV_DEL_HOLD", "SPECIAL_EXIT", "RUNNING",
            "CONFIGURING", "COMPLETING", "SUSPENDED", "STOPPED", "RESIZING", "SIGNALING", "STAGE_OUT")
# those of them not over yet: there is still something to cancel, and no end or exit code to tell
NOT_OVER = tuple(s for s in STILL_ON if s not in ("COMPLETING", "STAGE_OUT"))


class SlurmError(Exception):
    pass


@dataclass
class Allocation:
    job_id: str
    node: str
    owned: bool = True  # False: your own job we borrowed; never scancel it


@dataclass
class Job:
    job_id: str
    name: str
    node: str
    partition: str


JOBS_FORMAT = "%i|%j|%N|%P"


def find_job(ssh: SshMaster, names: list[str]) -> Job | None:
    """Your newest job with one of these names. Also one whose node still powers up (CONFIGURING, which can take
    minutes) or that is paused: without them the app asked for a second one."""
    res = ssh.run(f'squeue -h -u "$USER" -t PENDING,CONFIGURING,RUNNING,SUSPENDED -n {shlex.quote(",".join(names))} '
                  f"-o {shlex.quote(JOBS_FORMAT)}")
    if res.returncode != 0:  # Slurm busy (Socket timed out): not "none", or a second one gets submitted
        raise SlurmError(t("backend.jobs.queueUnread", why=_last(res.stderr) or f"exit code {res.returncode}"))
    jobs = [Job(*parts) for line in res.stdout.splitlines()
            if len(parts := line.strip().split("|")) == 4 and parts[0].isdigit()]
    return max(jobs, key=lambda j: int(j.job_id), default=None)


def _last(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[-1].strip() if lines else ""


def default_account(ssh: SshMaster) -> str:
    """Your default Slurm account (some clusters, like Expanse, still want it named on every job)."""
    out = ssh.run('sacctmgr -nP show user "$USER" format=defaultaccount 2>/dev/null').stdout.split()
    return out[0] if out else ""


def resources(ssh: SshMaster, job_id: str) -> str:
    """What the job has, e.g. "16 cores · 64G · 1:23:45 of 12:00:00"."""
    out = ssh.run(f"squeue -h -j {int(job_id)} -o '%C|%m|%M|%l'").stdout.strip().split("|")
    if len(out) != 4:
        return ""
    cores, mem, used, limit = out
    return f"{cores} cores · {mem} · {used} of {limit}"


# scancel's words for a job that has already left the queue, or is ending: stopped, nothing more to do
GONE = ("invalid job id", "already completing or completed")


class StopFailed(SlurmError):
    """scancel of one of HPC Hub's own jobs didn't go through (the connection dropped, Slurm busy: "Socket timed
    out"): the job may still run, on your SUs. kind: the app says so with Try again, which stops it once more."""

    kind = "stop-failed"

    def __init__(self, job_id: str):
        super().__init__(t("backend.jobs.stopFailed", job=job_id))
        self.job = str(job_id)
        self.details = {"job": self.job}


def cancel(ssh: SshMaster, job_id: str) -> None:
    """scancel. StopFailed when it didn't go through: never a stop that only looks done (2026-12-07: the screen
    said stopped while the job ran on, using SUs). A job already gone counts as stopped."""
    job = int(job_id)
    log = getattr(ssh, "log", applog.note)
    try:
        res = ssh.on_login(f"scancel {job}")  # it may be the job this shell lives in
    except (OSError, subprocess.SubprocessError, SshError) as e:
        log(f"slurm: scancel {job} failed: {type(e).__name__}: {e}")
        raise StopFailed(str(job)) from e
    said = (res.stderr or res.stdout or "").strip()
    if res.returncode == 0 or any(g in said.lower() for g in GONE):
        if said:
            log(f"slurm: scancel {job}: {said.splitlines()[-1]}")
        return
    log(f"slurm: scancel {job} failed (exit code {res.returncode})" + (f": {said.splitlines()[-1]}" if said else ""))
    raise StopFailed(str(job))


EMPTY_START = ("", "N/A", "Unknown", "None", "(null)")
TZ_RE = re.compile(r"^[+-]\d{4}$")
TZ_PREFIX = "TZ|"


def normalize_start(start: str, tz: str = "") -> str:
    """Slurm's %S ("2026-12-16T21:15:00" or "N/A") -> ISO-8601 with the cluster's offset when known, else ""."""
    s = start.strip()
    if s in EMPTY_START or len(s) < 16 or "T" not in s:
        return ""
    z = tz.strip()
    if TZ_RE.match(z) and not re.search(r"(?:Z|[+-]\d{2}:?\d{2})$", s):
        return f"{s}{z[:3]}:{z[3:]}"
    return s


def _split_tz(stdout: str) -> tuple[list[str], str]:
    """Separate data lines from the trailing TZ|<offset> line."""
    lines, tz = [], ""
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(TZ_PREFIX):
            tz = line[len(TZ_PREFIX):].strip()
        else:
            lines.append(line)
    return lines, tz


def job_state(ssh: SshMaster, job_id: str) -> str:
    """RUNNING, PENDING…; "" for a job no longer in the queue. Raises when squeue gave no answer (the connection
    dropped, Slurm busy): that is not "ended" (2026-11-23: after a laptop's sleep the node was let go)."""
    res = ssh.run(f"squeue -h -j {int(job_id)} -o %T")
    if res.returncode == 0:
        return res.stdout.strip()
    if "invalid job id" in (res.stderr + res.stdout).lower():  # squeue's answer for a job that has left the queue
        return ""
    raise subprocess.CalledProcessError(res.returncode, "squeue", res.stdout, res.stderr)


def job_status(ssh: SshMaster, job_id: str) -> tuple[str, str, str]:
    """(state, reason, estimated_start) for one job; ("", "", "") once it leaves the queue. Raises like job_state."""
    # && keeps squeue's exit code: a squeue with no answer must raise, never read as "left the queue"
    res = ssh.run(f'squeue -h -j {int(job_id)} -o "%T|%r|%S" && printf "{TZ_PREFIX}%s\\n" "$(date +%z 2>/dev/null)"')
    if res.returncode != 0:
        if "invalid job id" in (res.stderr + res.stdout).lower():
            return "", "", ""
        raise subprocess.CalledProcessError(res.returncode, "squeue", res.stdout, res.stderr)
    lines, tz = _split_tz(res.stdout)
    if not lines:
        return "", "", ""
    parts = (lines[0].split("|") + ["", "", ""])[:3]
    state = parts[0].strip()
    reason = "" if parts[1].strip() in ("", "None", "(null)") else parts[1].strip()
    start = normalize_start(parts[2], tz) if state in ("PENDING", "REQUEUED") else ""
    return state, reason, start


def node_of(ssh: SshMaster, job_id: str) -> str:
    for _ in range(10):
        node = ssh.run(f"squeue -h -j {int(job_id)} -o %N").stdout.strip()
        if node:
            return node.split(",")[0]
        time.sleep(1)
    raise SlurmError(t("backend.jobs.noNode", job=job_id))


@dataclass
class Waiting:
    job_id: str
    reason: str  # Slurm's: Priority, Resources...
    start: str = ""  # ISO-8601 estimated start time (with cluster offset when known), or ""


def waiting_job(ssh: SshMaster, name: str = MAIN_JOB) -> Waiting | None:
    """Your newest job of this name still waiting in the queue, or for its node to power up: asked for earlier, maybe
    over a connection that dropped since (salloc on the login node doesn't notice while it waits, so the job stays
    queued)."""
    res = ssh.run(f'squeue -h -u "$USER" -t PENDING,CONFIGURING -n {shlex.quote(name)} '
                  '-o "%i|%r|%S" && '  # && as in job_status
                  f'printf "{TZ_PREFIX}%s\\n" "$(date +%z 2>/dev/null)"')
    if res.returncode != 0:
        raise subprocess.CalledProcessError(res.returncode, "squeue", res.stdout, res.stderr)
    lines, tz = _split_tz(res.stdout)
    found = []
    for line in lines:
        parts = line.split("|")
        if len(parts) in (2, 3) and parts[0].isdigit():
            start = normalize_start(parts[2], tz) if len(parts) == 3 else ""
            found.append(Waiting(parts[0], parts[1], start))
    return max(found, key=lambda w: int(w.job_id), default=None)


def running_jobs(ssh: SshMaster) -> list[Job]:
    res = ssh.run(f'squeue -h -u "$USER" -t RUNNING -o {shlex.quote(JOBS_FORMAT)}')
    if res.returncode != 0:  # an empty answer must mean "no jobs", not "squeue failed"
        raise subprocess.CalledProcessError(res.returncode, "squeue", res.stdout, res.stderr)
    jobs = []
    for line in res.stdout.splitlines():
        parts = line.strip().split("|")
        if len(parts) == 4 and parts[0].isdigit() and parts[2]:
            jobs.append(Job(parts[0], parts[1], parts[2].split(",")[0], parts[3]))
    return jobs


def is_ours(name: str) -> bool:
    """A job HPC Hub started (hpc-hub, hpc-hub-claude…): the only ones it may use. One you started yourself, a
    benchmark say, is never touched."""
    return name == MAIN_JOB or name.startswith(MAIN_JOB + "-")


def pick_reusable(jobs: list[Job], partition: str = "") -> Job | None:
    """Prefer a Claude job, then one on our partition, then one we started, then newest."""
    def score(j: Job):
        name = j.name.lower()
        return ("claude" in name, bool(partition) and j.partition == partition,
                name.startswith("hpc-hub"), int(j.job_id))
    return max(jobs, key=score, default=None)
