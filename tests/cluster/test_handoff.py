"""A job's end as HPC Hub sees it: squeue has it, then sacct does, a moment apart, and squeue keeps an ended job for
MinJobAge (Wulver: 300 s, here 60). The gap is measured, and what the app reads in it is checked."""

import time

import pytest

from hpc_hub.compute import jobs, slurm
from hpc_hub.connect.session import State

from .signin import SMALL, wait

STD = ("-q", "standard", "--mem=500M", "--time=00:10:00")
TERMINAL = ("COMPLETED", "FAILED", "CANCELLED", "TIMEOUT")


def test_sacct_has_the_end_soon_after_squeue_and_the_job_is_never_in_neither_list(cluster, sessions):
    s, _ = sessions.connect()
    job = cluster.sbatch("jdoe", *STD, wrap="sleep 4")
    cluster.wait_state(job, "RUNNING")
    ended = in_sacct = None
    start = time.monotonic()
    while time.monotonic() - start < 60:
        mine = {j.job_id: j for j in jobs.list_jobs(s.ssh, jobs.MINE)}
        history = {j.job_id: j for j in jobs.list_jobs(s.ssh, jobs.HISTORY)}
        assert job in mine or job in history, "the job was in neither the queue nor the history"
        if ended is None and job not in mine:
            ended = time.monotonic()
        if ended is not None and history.get(job) and history[job].state in TERMINAL:
            in_sacct = time.monotonic()
            break
        time.sleep(0.25)
    assert ended is not None and in_sacct is not None
    lag = in_sacct - ended
    cluster.note("sacct_after_squeue", lag)
    assert lag < 15, f"sacct had the job's end {lag:.1f} s after it left the queue"


def test_an_ended_job_stays_in_squeue_for_a_while_and_the_app_reads_it_as_not_running(cluster, sessions):
    s, _ = sessions.connect()
    job = cluster.sbatch("jdoe", *STD, wrap="true")
    cluster.wait_state(job, "COMPLETED", seconds=60)
    plain = cluster.sh(f"squeue -h -j {job} -o %T").stdout.strip()  # what HPC Hub's own command gets
    cluster.note("squeue_j_of_an_ended_job", plain or "(nothing)")
    assert slurm.job_state(s.ssh, job) == plain and plain != "RUNNING"  # never an error, and not running
    assert slurm.job_status(s.ssh, job)[0] == plain
    assert job not in {j.job_id for j in slurm.running_jobs(s.ssh)}
    assert job not in {j.job_id for j in jobs.list_jobs(s.ssh, jobs.MINE)}


@pytest.mark.slow_cluster
def test_after_min_job_age_squeue_forgets_it_and_details_come_from_sacct(cluster, sessions):
    s, _ = sessions.connect()
    job = cluster.sbatch("jdoe", *STD, wrap="true")
    cluster.wait_state(job, "COMPLETED", seconds=60)
    done = time.monotonic()
    while cluster.state(job) and time.monotonic() - done < 240:
        time.sleep(2)
    cluster.note("squeue_keeps_ended_job", time.monotonic() - done)
    assert cluster.state(job) == ""
    assert slurm.job_state(s.ssh, job) == ""  # squeue's "Invalid job id": gone, not an error
    assert slurm.job_status(s.ssh, job) == ("", "", "")
    fields = jobs.parse_details(jobs.job_details(s.ssh, job))
    assert fields.get("State") == "COMPLETED" and fields.get("JobID") == job, fields


def test_a_request_cancelled_elsewhere_while_followed_is_asked_again(cluster, sessions):
    """Get one, with an earlier request of the app still queued: it is followed, and when it leaves the queue without
    a node (ended in a terminal) the app asks for one of its own, once."""
    fill_all(cluster)
    s, rec = sessions.connect()
    earlier = cluster.sbatch("jdoe", "--job-name=hpc-hub", "-q", "standard", "--mem=1G", "--time=00:10:00")
    s.request_node(SMALL)
    wait(s, rec, lambda x: x.waiting_job == earlier)
    cluster.as_user("jdoe", f"scancel {earlier}")  # from a terminal, while the card waits on it
    wait(s, rec, lambda x: x.waiting_job not in ("", earlier), seconds=60)
    assert f"Job {earlier} left the queue without a node" in rec.text()
    assert cluster.queue("jdoe") == [s.waiting_job]  # one new request, never two
    s.cancel()
    wait(s, rec, lambda x: x.state == State.CONNECTED and not x.waiting_job, seconds=60)


def test_at_sign_in_a_request_ended_elsewhere_leaves_the_card_on_get_one(cluster, sessions):
    """Signing in with "a node on connect" while a request of the app waits: it is followed; ended in a terminal, the
    card goes back to Get one and asks for no other (you ended it: the app doesn't overrule that)."""
    fill_all(cluster)
    earlier = cluster.sbatch("jdoe", "--job-name=hpc-hub", "-q", "standard", "--mem=1G", "--time=00:10:00")
    s, rec = sessions.connect(request_node_on_connect=True, wait_for=(State.ALLOCATING, State.ERROR))
    wait(s, rec, lambda x: x.waiting_job == earlier)
    cluster.as_user("jdoe", f"scancel {earlier}")
    wait(s, rec, lambda x: x.state == State.CONNECTED, seconds=60)
    assert f"Job {earlier} left the queue without a node" in rec.text()
    time.sleep(3)
    assert cluster.queue("jdoe") == [] and s.allocation is None


def fill_all(cluster) -> None:
    """asmith's jobs on every node that is up, so a request waits."""
    for n, c in (("c1", 2), ("c2", 4)):
        job = cluster.sbatch("asmith", f"--nodelist={n}", f"-c{c}", "--mem=500M", "-q", "standard", "--time=00:30:00")
        cluster.wait_state(job, "RUNNING")
