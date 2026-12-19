"""Batch jobs: sbatch a script, and ask Slurm how long one would wait."""

import re
import shlex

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


def submit(ssh: SshMaster, p: ComputeProfile, job_name: str, body: str) -> str:
    """sbatch the script (sent on stdin, no temp file), return the job id."""
    checked(p)
    script = batch_script(p, job_name, body)
    # private before the job's log lands there (TM-C09), and the log itself only yours (Slurm makes it with this umask)
    cmd = (f'{hub_dir.PRIVATE} && cd "$HOME/{BATCH_DIR}" && umask 077 && '
           f"printf %s {shlex.quote(script)} | sbatch --parsable")
    res = ssh.run(cmd, timeout=60)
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
    res = ssh.run(f'f={word}; cd "$(dirname -- "$f")" && sbatch -- "$(basename -- "$f")"', timeout=60)
    m = SUBMITTED.search(res.stdout)
    if res.returncode != 0 or not m:
        raise SlurmError(res.stderr.strip() or res.stdout.strip()
                         or t("backend.compute.commandFailed", command="sbatch"))
    return m.group(1)
