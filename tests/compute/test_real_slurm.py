"""A smoke test on a real cluster, run by hand from one of its nodes (never in CI): HPC Hub submits one tiny job,
reads it back from squeue, scontrol and sacct, and cancels it, that job only (its name carries a tag of its own, which
is checked before scancel). The commands run in the local shell, as they would over SSH.

    HPCHUB_REAL_SLURM=1 HPCHUB_REAL_ACCOUNT=<group> HPCHUB_REAL_QOS=<low|standard> \\
        python -m pytest tests/compute/test_real_slurm.py -v -s

HPCHUB_REAL_PARTITION picks the queue (general). Pick the QoS by how busy the queue is (low when it has idle cores)."""

import os
import secrets
import shutil
import subprocess
import time

import pytest

from hpc_hub.compute import job_text, jobs, sbatch, slurm
from hpc_hub.core.config import ComputeProfile
from tests.helpers import LocalShell

pytestmark = pytest.mark.skipif(
    os.environ.get("HPCHUB_REAL_SLURM") != "1" or not shutil.which("sbatch"),
    reason="a real cluster's smoke test: HPCHUB_REAL_SLURM=1 on a node with Slurm (see the module's text)")

WAIT_RUNNING = 300  # a busy queue may keep it waiting: then it is read as a waiting job and cancelled


class Shell(LocalShell):
    username = os.environ.get("USER", "")

    def log(self, line: str) -> None:
        print(f"  hpc-hub: {line}")


@pytest.fixture
def job():
    """One tiny job, cancelled at the end whatever happened, after checking its name is ours."""
    shell = Shell()
    name = f"hpc-hub-smoke-{secrets.token_hex(4)}"
    profile = ComputeProfile(cpus=1, mem_gb=1, time="00:10:00", partition=os.environ.get("HPCHUB_REAL_PARTITION",
                                                                                          "general"),
                             account=os.environ.get("HPCHUB_REAL_ACCOUNT", ""),
                             qos=os.environ.get("HPCHUB_REAL_QOS", ""))
    job_id = sbatch.submit(shell, profile, name, "echo hpc-hub smoke on $(hostname -s); sleep 240")
    print(f"\nsubmitted job {job_id} ({name}): {profile}")
    yield shell, job_id, name, profile
    named = subprocess.run(["squeue", "-h", "-j", job_id, "-o", "%j"], capture_output=True, text=True).stdout.strip()
    if named == name:
        subprocess.run(["scancel", job_id], check=False)


def test_hpc_hub_reads_a_real_job_and_cancels_only_it(job):
    shell, job_id, name, profile = job
    state, reason, start = slurm.job_status(shell, job_id)
    assert state in ("PENDING", "RUNNING", "CONFIGURING"), state
    print(f"state {state}, reason {reason or '-'}, estimated start {start or '-'}")

    end = time.monotonic() + WAIT_RUNNING
    while state == "PENDING" and time.monotonic() < end:
        time.sleep(5)
        state, reason, start = slurm.job_status(shell, job_id)
    mine = {j.job_id: j for j in jobs.list_jobs(shell, jobs.MINE)}
    row = mine[job_id]
    assert (row.name, row.partition, row.cpus, row.limit) == (name, profile.partition, "1", "10:00"), row
    assert row.qos == (profile.qos or row.qos) and row.mem in ("1G", "1024M"), row
    if row.state == "PENDING":
        print(f"still waiting after {WAIT_RUNNING} s: {job_text.reason_text(row.where)}")
        assert job_text.reason_text(row.where)
    else:
        assert row.state == "RUNNING" and row.where and not row.where.startswith("("), row
        assert job_id in {j.job_id for j in slurm.running_jobs(shell)}
        print(f"running on {row.where}, {slurm.resources(shell, job_id)}")

    fields = jobs.parse_details(jobs.job_details(shell, job_id))
    assert fields["JobName"] == name and fields["Partition"] == profile.partition
    rows = {r["id"]: r["value"] for g in job_text.detail_groups(fields) for r in g["rows"]}
    assert rows["queue"] == profile.partition and rows["cores"] == "1"
    if profile.account:
        assert rows["chargedTo"] == profile.account

    assert subprocess.run(["squeue", "-h", "-j", job_id, "-o", "%j"], capture_output=True,
                          text=True).stdout.strip() == name  # ours, by its tag, before it is cancelled
    slurm.cancel(shell, job_id)
    assert jobs.wait_gone(shell, job_id, seconds=60)
    history = {}
    for _ in range(30):  # sacct has the end a moment after squeue
        history = {j.job_id: j for j in jobs.list_jobs(shell, jobs.HISTORY, days=1)}
        if history.get(job_id) and history[job_id].state == "CANCELLED":
            break
        time.sleep(2)
    assert history[job_id].state == "CANCELLED" and history[job_id].name == name, history.get(job_id)
    print(f"sacct: {history[job_id]}")
