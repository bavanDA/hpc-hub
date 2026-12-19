"""Asking real Slurm for a node the way the card's Get one does (connect/nodes.py, compute/salloc.py): what reaches
salloc, which group is billed, which priority is named, what stops before Slurm, and what Slurm refuses."""

import threading
import time
from dataclasses import replace

import pytest

from hpc_hub.compute import limits
from hpc_hub.connect.session import State

from .signin import SMALL, limits_read, node, wait


def test_a_node_is_granted_with_what_was_asked(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    a = node(s, rec, replace(SMALL, cpus=2, time="00:20:00", partition="general"))
    assert a and a.owned and a.node in ("c1", "c2"), rec.text()
    job = cluster.job(a.job_id)
    assert (job["JobName"], job["Partition"], job["NumCPUs"], job["TimeLimit"]) == ("hpc-hub", "general", "2",
                                                                                   "00:20:00")
    assert job["Account"] == "lab" and job["UserId"].startswith("jdoe(")
    assert job["QOS"] == "standard"  # the group has no default priority: HPC Hub names one, never Slurm's "normal"
    assert "mem=1G" in job.get("ReqTRES", job.get("TRES", ""))


RACE = ("bug: with no limits kept from before (a first sign-in on this computer), they are read on a thread of their "
        "own, and a node asked for before that read ends (a node on connect, an agent's extra node) is fitted without "
        "them: no QoS is named, and on a cluster whose groups have no default QoS (Wulver) Slurm refuses it with "
        "'Invalid qos specification'")


@pytest.fixture
def slow_limits(monkeypatch):
    """sinfo and sacctmgr slow to answer (a busy login node): the limits come 8 s after sign-in."""
    fetch = limits.fetch

    def slow(*args, **kwargs):
        time.sleep(8)
        return fetch(*args, **kwargs)
    monkeypatch.setattr(limits, "fetch", slow)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=RACE)
def test_the_first_connect_that_asks_a_node_gets_one(cluster, sessions, slow_limits):
    s, rec = sessions.connect(request_node_on_connect=True)
    wait(s, rec, lambda x: x.state == State.CONNECTED and not (x._thread and x._thread.is_alive()))
    assert s.allocation, f"{s.detail}\n{rec.text()}"
    assert cluster.job(s.allocation.job_id)["QOS"] == "standard"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=RACE)
def test_an_extra_node_asked_for_right_after_sign_in_gets_one(cluster, sessions, slow_limits):
    s, rec = sessions.connect()
    got, done = [], threading.Event()
    s.extra_node("hpc-hub-claude", lambda a, why: (got.append((a, why)), done.set()))
    assert done.wait(120)
    assert got[0][0], got[0][1]


def test_a_node_on_connect_once_the_limits_are_kept_gets_one(cluster, sessions):
    """The usual sign-in: the limits kept from the last one are there at once, and the QoS is named from them."""
    s, rec = sessions.connect()
    limits_read(s, rec)
    gone = threading.Event()
    s.disconnect(gone.set)
    assert gone.wait(60)
    again, rec = sessions.connect(cid=s.cfg.id, request_node_on_connect=True)
    assert again.limits and again.limits.partitions  # from limits.cached, before any read
    wait(again, rec, lambda x: x.state == State.CONNECTED and not (x._thread and x._thread.is_alive()))
    assert again.allocation, f"{again.detail}\n{rec.text()}"
    assert cluster.job(again.allocation.job_id)["QOS"] == "standard"


def test_the_default_group_is_billed_when_none_is_named(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    a = node(s, rec)
    assert a, rec.text()
    assert cluster.job(a.job_id)["Account"] == "lab"


def test_a_course_group_as_the_default_is_never_billed_on_its_own(cluster, sessions):
    s, rec = sessions.connect(user="kdoe")
    limits_read(s, rec)
    a = node(s, rec)
    assert a, rec.text()
    assert cluster.job(a.job_id)["Account"] == "lab"
    assert "Your default group 2099-fall-cs-200-kdoe is a course group or hidden: billing lab" in rec.text()


def test_only_an_ended_course_group_says_to_pick_one(cluster, sessions):
    s, rec = sessions.connect(user="cdoe")
    limits_read(s, rec)
    assert node(s, rec) is None
    assert "2025-spring-cs-100-cdoe is a course group" in s.detail, s.detail
    assert cluster.queue("cdoe") == []


def test_a_noalloc_default_says_so_before_slurm(cluster, sessions):
    s, rec = sessions.connect(user="mdoe")
    limits_read(s, rec)
    assert node(s, rec) is None
    assert "Your default group noalloc can't run jobs" in s.detail, s.detail
    assert cluster.queue("mdoe") == []


def test_no_slurm_account_gets_slurms_own_refusal(cluster, sessions):
    s, rec = sessions.connect(user="ndoe")
    assert node(s, rec) is None
    assert s.detail.startswith("No compute node:"), s.detail
    assert "invalid account" in s.detail.lower() or "association" in s.detail.lower(), s.detail
    assert cluster.queue("ndoe") == []


def test_an_account_you_are_not_in_is_refused_by_slurm(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    assert node(s, rec, replace(SMALL, account="otherlab", qos="standard")) is None
    assert "invalid account" in s.detail.lower(), s.detail


def test_a_gpu_queue_without_a_gpu_stops_before_slurm(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    assert s.limits.gpu_only == ["gpu"]
    assert node(s, rec, replace(SMALL, partition="gpu")) is None
    assert "The gpu queue is for GPU jobs" in s.detail, s.detail
    assert "Asking Slurm for" not in rec.text()


def test_a_gpu_node_gets_the_gpu_type_asked_for(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    a = node(s, rec, replace(SMALL, partition="gpu", gpus=1, gpu_type="a100"))
    assert a and a.node == "g1", f"{s.detail}\n{rec.text()}"
    tres = cluster.job(a.job_id).get("AllocTRES", "")
    assert "gres/gpu:a100=1" in tres, tres


def test_the_debug_queue_cuts_the_time_and_names_its_priority(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    a = node(s, rec, replace(SMALL, partition="debug", time="02:00:00"))
    assert a and a.node == "c1", f"{s.detail}\n{rec.text()}"
    job = cluster.job(a.job_id)
    assert (job["TimeLimit"], job["QOS"]) == ("00:30:00", "debug")
    assert "Time cut from 2 h to 30 min" in rec.text()


def test_a_priority_the_queue_refuses_stops_before_slurm(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    assert node(s, rec, replace(SMALL, partition="debug", qos="standard")) is None
    assert "The debug queue takes priority debug, not standard." in s.detail, s.detail
    assert cluster.queue("jdoe") == []


def test_the_course_queue_takes_a_course_group_named_by_hand(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    a = node(s, rec, replace(SMALL, partition="course", account="2025-spring-cs-100-jdoe", qos="course"))
    assert a and a.node == "c2", f"{s.detail}\n{rec.text()}"
    assert cluster.job(a.job_id)["Account"] == "2025-spring-cs-100-jdoe"


def test_more_memory_than_any_node_has_is_refused(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    assert node(s, rec, replace(SMALL, mem_gb=64, partition="general")) is None
    assert s.detail.startswith("No compute node:") and "memory" in s.detail.lower(), s.detail
    assert cluster.queue("jdoe") == []  # nothing left waiting for good


def fill(cluster, *nodes: str) -> list[str]:
    """Someone else's jobs on every core of these nodes."""
    cores = {"c1": 2, "c2": 4, "c3": 2, "g1": 2}
    jobs = [cluster.sbatch("asmith", f"--nodelist={n}", f"--cpus-per-task={cores[n]}", "--mem=500M", "-p",
                           "gpu" if n == "g1" else "general", "-q", "standard", "--time=00:30:00") for n in nodes]
    for j in jobs:
        cluster.wait_state(j, "RUNNING")
    return jobs


def test_a_request_that_waits_says_why_and_stop_waiting_cancels_it(cluster, sessions):
    fill(cluster, "c1", "c2")
    s, rec = sessions.connect()
    limits_read(s, rec)
    s.request_node(replace(SMALL, partition="general"))
    wait(s, rec, lambda x: x.state == State.ALLOCATING and x.waiting_job)
    job = s.waiting_job
    assert cluster.state(job) == "PENDING"
    wait(s, rec, lambda x: bool(x.waiting_reason), seconds=60)
    assert s.waiting_reason in ("Waiting: not enough free nodes yet", "Waiting: higher-priority jobs go first")
    s.cancel()
    s.stopped_waiting()
    assert s.state == State.CONNECTED and s.allocation is None
    assert cluster.wait_state(job, "", "CANCELLED", seconds=30) in ("", "CANCELLED")


def test_a_waiting_request_gets_its_node_once_one_frees_up(cluster, sessions):
    theirs = fill(cluster, "c1", "c2")
    s, rec = sessions.connect()
    limits_read(s, rec)
    s.request_node(replace(SMALL, partition="general"))
    wait(s, rec, lambda x: x.state == State.ALLOCATING and x.waiting_job)
    job = s.waiting_job
    cluster.sh(f"scancel {theirs[0]}")
    wait(s, rec, lambda x: x.state == State.CONNECTED and x.allocation is not None, seconds=90)
    assert (s.allocation.job_id, s.allocation.node) == (job, "c1")


def test_an_earlier_request_still_queued_is_followed_not_asked_again(cluster, sessions):
    theirs = fill(cluster, "c1", "c2")
    earlier = cluster.sbatch("jdoe", "--job-name=hpc-hub", "-p", "general", "-q", "standard", "--mem=1G",
                             "--time=00:10:00")  # asked before the app restarted
    assert cluster.state(earlier) == "PENDING"
    s, rec = sessions.connect(request_node_on_connect=True, wait_for=(State.ALLOCATING, State.ERROR))
    wait(s, rec, lambda x: x.waiting_job == earlier)
    cluster.sh(f"scancel {theirs[1]}")
    wait(s, rec, lambda x: x.state == State.CONNECTED and x.allocation is not None, seconds=90)
    assert s.allocation.job_id == earlier
    assert cluster.queue("jdoe") == [earlier]  # never a second request


def test_release_node_ends_the_job(cluster, sessions):
    s, rec = sessions.connect()
    a = node(s, rec)
    assert a, rec.text()
    s.release_node()
    assert s.allocation is None
    assert cluster.wait_state(a.job_id, "", "CANCELLED", "COMPLETING", seconds=30) != "RUNNING"


def test_disconnect_leaves_the_node_and_the_next_sign_in_reuses_it(cluster, sessions):
    s, rec = sessions.connect()
    a = node(s, rec)
    assert a, rec.text()
    done = threading.Event()
    s.disconnect(done.set)
    assert done.wait(60)
    assert cluster.state(a.job_id) == "RUNNING"
    again, rec2 = sessions.connect(request_node_on_connect=True)
    assert again.allocation and again.allocation.job_id == a.job_id, rec2.text()
    assert f"Reusing running job {a.job_id} (hpc-hub)" in rec2.text()


def test_a_job_you_started_yourself_is_never_reused(cluster, sessions):
    mine = cluster.sbatch("jdoe", "--job-name=benchmark", "-q", "standard", "--mem=500M", "--time=00:10:00")
    cluster.wait_state(mine, "RUNNING")
    s, rec = sessions.connect(request_node_on_connect=True)
    assert s.allocation and s.allocation.job_id != mine, rec.text()
    assert cluster.job(s.allocation.job_id)["JobName"] == "hpc-hub"


def test_an_agents_node_of_the_app_is_borrowed_never_ended(cluster, sessions):
    agent = cluster.sbatch("jdoe", "--job-name=hpc-hub-claude", "-q", "standard", "--mem=500M", "--time=00:10:00")
    cluster.wait_state(agent, "RUNNING")
    s, rec = sessions.connect(request_node_on_connect=True)
    assert s.allocation and s.allocation.job_id == agent and not s.allocation.owned, rec.text()
    s.release_node()
    assert cluster.state(agent) == "RUNNING"


def test_a_node_whose_job_was_ended_elsewhere_is_noticed(cluster, sessions):
    s, rec = sessions.connect()
    a = node(s, rec)
    assert a, rec.text()
    cluster.as_user("jdoe", f"scancel {a.job_id}")  # from a terminal, or the time limit
    cluster.wait_state(a.job_id, "", "CANCELLED", "COMPLETING")
    s.check_node()
    assert s.allocation is None
    assert f"Job {a.job_id} on {a.node} has ended" in rec.text()


def test_an_extra_node_is_a_job_of_its_own_kept_apart(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    got = []
    done = threading.Event()
    s.extra_node("hpc-hub-claude", lambda a, why: (got.append((a, why)), done.set()))
    assert done.wait(120)
    a, why = got[0]
    assert a and not a.owned and why == "", why
    assert cluster.job(a.job_id)["JobName"] == "hpc-hub-claude"


def test_commands_reach_the_jobs_node_by_srun_and_by_ssh(cluster, sessions):
    s, rec = sessions.connect()
    a = node(s, rec)
    assert a, rec.text()
    assert s.ssh.run_on_node(a.job_id, "hostname -s", timeout=60).stdout.strip() == a.node
    res = s.ssh.run_on_host(a.node, "hostname -s; echo $SLURM_JOB_ID", timeout=30)
    assert res is not None and res.stdout.split()[0] == a.node, rec.text()
    assert s.ssh.read("hostname -s").stdout.strip() == a.node  # reads go to the work node


@pytest.mark.slow_cluster
def test_a_node_that_reaches_its_time_limit_is_let_go(cluster, sessions):
    s, rec = sessions.connect()
    a = node(s, rec, replace(SMALL, time="00:01:00"))
    assert a, rec.text()
    cluster.wait_state(a.job_id, "", "TIMEOUT", "COMPLETING", seconds=150)
    s.check_node()
    assert s.allocation is None
    assert cluster.sacct_state(a.job_id) == "TIMEOUT"
