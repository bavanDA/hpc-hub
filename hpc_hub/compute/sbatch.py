"""Batch jobs: sbatch a script, and ask Slurm how long one would wait."""

import re
import shlex
import subprocess
import time
from datetime import datetime

from ..core import hub_dir
from ..core.config import ComputeProfile
from ..core.ssh import SshMaster
from ..core.text import t
from .slurm import SlurmError
from .slurm_args import checked, directive, sbatch_lines

BATCH_DIR = ".hpc-hub"  # under $HOME on the cluster


def batch_script(p: ComputeProfile, job_name: str, body: str) -> str:
    """Script for sbatch; the log lands in ~/.hpc-hub/<name>-<job>.out."""
    lines = ["#!/bin/bash -l", f"#SBATCH {directive('--job-name=' + job_name)}",
             f"#SBATCH {directive('--output=' + job_name + '-%j.out')}"]
    lines += sbatch_lines(p)
    return "\n".join(lines + ["", body, ""])


LOOKS = (0, 5)  # seconds before each look for a job whose sbatch gave no answer: a busy Slurm may list it a bit later
SKEW = 5  # seconds that the clocks of Slurm and the login node may differ


def _sbatch(ssh: SshMaster, command: str, folder: str, script: str = "", name: str = "") -> \
        subprocess.CompletedProcess | str:
    """What command (an sbatch, run once) says; when no answer came, the id of the job it submitted, looked up in the
    queue. folder: shell text that goes to where it was submitted; script: its file there, or name: the job's name when
    the script came on stdin. SlurmError when the queue doesn't tell: look there before submitting again."""
    began = time.monotonic()
    try:
        res = ssh.run(command, timeout=60)
        if res.returncode != 255 or " broke: " not in res.stderr:
            return res
    except subprocess.TimeoutExpired:  # quiet: looked up below
        pass
    look = (f'{folder} && pwd -P && date +%FT%T && SLURM_TIME_FORMAT=standard squeue -h -u "$USER" -t all '
            "-o '%F\x1f%V\x1f%o\x1f%Z\x1f%j'")
    for wait in LOOKS:
        time.sleep(wait)
        try:
            res = ssh.run(look, timeout=20)
        except (OSError, subprocess.SubprocessError):  # quiet: the error below says what to do
            continue
        if res.returncode == 0 and (found := _submitted(res.stdout, time.monotonic() - began + SKEW, script, name)):
            if len(found) == 1:
                return found.pop()
            break  # two of them: which one is it?
    raise SlurmError(t("backend.jobs.maybeSubmitted"))


def _submitted(out: str, seconds: float, script: str, name: str) -> set[str]:
    """The jobs of _sbatch's look that were submitted in the last seconds, by its script or name."""
    where, now, *rows = out.split("\n")
    found = set()
    for row in rows:
        job, at, file, folder, called = (row.split("\x1f", 4) + [""] * 4)[:5]
        try:
            age = (datetime.fromisoformat(now) - datetime.fromisoformat(at)).total_seconds()
        except ValueError:  # quiet: no job's line
            continue
        same = file == f"{where}/{script}" if script else (file, folder, called) == ("(null)", where, name)
        if job.isdigit() and same and age <= seconds:
            found.add(job)
    return found


def submit(ssh: SshMaster, p: ComputeProfile, job_name: str, body: str) -> str:
    """sbatch the script (sent on stdin, no temp file), return the job id."""
    checked(p)
    script = batch_script(p, job_name, body)
    # private before the job's log lands there, and the log itself only yours (Slurm makes it with this umask)
    cmd = (f'{hub_dir.PRIVATE} && cd "$HOME/{BATCH_DIR}" && umask 077 && '
           f"printf %s {shlex.quote(script)} | sbatch --parsable")
    res = _sbatch(ssh, cmd, f'cd "$HOME/{BATCH_DIR}"', name=job_name)
    if isinstance(res, str):
        return res
    job_id = res.stdout.strip().split(";")[0]
    if res.returncode != 0 or not job_id.isdigit():
        raise SlurmError(res.stderr.strip() or res.stdout.strip()
                         or t("backend.compute.commandFailed", command="sbatch"))
    return job_id


SUBMITTED = re.compile(r"Submitted batch job (\d+)")


def submit_file(ssh: SshMaster, path: str) -> str:
    """sbatch a script that is on the cluster, from its own folder (so its relative paths work). The job id."""
    path = path.strip()
    if not path:
        raise SlurmError(t("backend.jobs.openScript"))
    word = f'"$HOME"/{shlex.quote(path[2:])}' if path.startswith("~/") else shlex.quote(path)
    folder = f'f={word}; cd "$(dirname -- "$f")"'
    res = _sbatch(ssh, f'{folder} && sbatch -- "$(basename -- "$f")"', folder,
                  script=path.rsplit("/", 1)[-1])
    if isinstance(res, str):
        return res
    m = SUBMITTED.search(res.stdout)
    if res.returncode != 0 or not m:
        raise SlurmError(res.stderr.strip() or res.stdout.strip()
                         or t("backend.compute.commandFailed", command="sbatch"))
    return m.group(1)
