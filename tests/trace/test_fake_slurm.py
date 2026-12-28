"""The fake scheduler and the recorder, checked on their own: sbatch's jobs are accepted for the test's intent, each
squeue is one poll with what it told about each job, and a removal with no poll is inconclusive, never a pass."""

import subprocess

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import jobs as m
from hpc_hub.compute import slurm as real
from tests.helpers import on_linux_cluster
from tests.trace.recorder import TraceRecorder
from tests.trace.slurm import BUSY, TIMEOUT, FakeSlurm

pytestmark = on_linux_cluster


class Hub:
    def __init__(self, ssh):
        self.s = type("Session", (), {"ssh": ssh})()

    def connected(self, cluster):
        return self.s


@pytest.fixture
def slurm(tmp_path, trace, monkeypatch):
    fake = FakeSlurm(tmp_path / "cluster", trace)
    (tmp_path / "cluster" / "home" / "run.slurm").write_text("#!/bin/bash\n#SBATCH --job-name=genes\necho hi\n")
    monkeypatch.setattr(hub_mod, "_hub", Hub(fake))
    return fake


def test_each_deliberate_submit_is_its_own_job(slurm, trace):
    for intent in ("i1", "i2"):
        with slurm.intent_of(intent):
            m.submit("t", "~/run.slurm")
    assert set(slurm.jobs) == {"812001", "812002"} and slurm.jobs["812001"]["name"] == "genes"
    assert real.job_state(slurm, "812001") == "PENDING"


def test_a_second_job_for_one_intent_is_caught(tmp_path):
    """The control: without it, a quiet recorder could pass every test."""
    trace = TraceRecorder(tmp_path / "own.jsonl")
    fake = FakeSlurm(tmp_path / "cluster", trace)
    (tmp_path / "cluster" / "home" / "run.slurm").write_text("echo hi\n")
    with fake.intent_of("i1"):
        for _ in range(2):  # a retry after a lost answer would do this
            fake.run('cd "$HOME" && sbatch -- run.slurm')
    assert trace.findings() == ["lines 1,2: distinct jobs for one intent"]


@pytest.mark.parametrize("state, found", [("PENDING", True), ("CONFIGURING", True), ("RUNNING", False)])
def test_a_node_asked_for_is_waited_for_also_while_it_powers_up(slurm, state, found):
    slurm.start("812100", state=state)
    slurm.jobs["812100"]["name"] = real.MAIN_JOB
    assert (real.waiting_job(slurm) is not None) is found


def test_a_poll_says_what_it_told_about_each_job(slurm, trace):
    slurm.start("812100")
    slurm.start("812200", state="PENDING")
    assert [j.job_id for j in real.running_jobs(slurm)] == ["812100"]
    slurm.end("812100")
    assert real.job_state(slurm, "812100") == ""
    slurm.next_polls(TIMEOUT, BUSY)
    with pytest.raises(subprocess.TimeoutExpired):
        real.job_state(slurm, "812200")
    with pytest.raises(subprocess.CalledProcessError):
        real.running_jobs(slurm)
    refreshes = [line for line in trace.lines if '"refresh"' in line]
    assert refreshes == [
        '{"event": "refresh", "poll": "p1", "job": "812100", "result": "active"}',
        '{"event": "refresh", "poll": "p1", "job": "812200", "result": "active"}',
        '{"event": "refresh", "poll": "p2", "job": "812100", "result": "ended"}',
        '{"event": "refresh", "poll": "p3", "job": "812200", "result": "unknown"}',
        '{"event": "refresh", "poll": "p4", "job": "812100", "result": "unknown"}',
        '{"event": "refresh", "poll": "p4", "job": "812200", "result": "unknown"}',
    ]


def test_a_removal_with_no_poll_is_inconclusive(tmp_path):
    trace = TraceRecorder(tmp_path / "own.jsonl")
    trace.accepted("i1", "812001")
    trace.remove("812001")
    with pytest.raises(AssertionError, match="inconclusive"):
        trace.verify()


def test_what_the_person_does_is_theirs(tmp_path):
    trace = TraceRecorder(tmp_path / "own.jsonl")
    with trace.user_action():
        trace.push()
        trace.remove("812001")  # Release node: not a removal on a poll
    trace.push()
    assert trace.lines == ['{"event": "push", "origin": "user"}', '{"event": "push", "origin": "auto"}']
    assert trace.findings() == ["line 2: automatic authentication push"]
