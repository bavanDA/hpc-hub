"""Stopping a job of HPC Hub's own whose scancel doesn't go through (the connection dropped, Slurm busy) says so,
and the card never looks stopped (2026-12-07: the screen said stopped while the job ran on, using the person's SUs).
Release node, Stop waiting and its Try again."""

import subprocess
import threading

import pytest

from hpc_hub.compute.slurm import Allocation, StopFailed
from hpc_hub.connect import nodes
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.core.config import ClusterConfig
from tests.helpers import until

TIMED_OUT = "scancel: error: Kill job error on job id 12345: Socket timed out on send/recv operation\n"
WORDS = "Couldn't stop job 12345. It may still be running."


class Listener:
    def __init__(self):
        self.states, self.lines = [], []

    def state_changed(self, s):
        self.states.append((s.state, str(s.detail)))

    def log(self, s, line):
        self.lines.append(line)


class Ssh:
    """The login node: scancel fails while busy is set, every other command answers nothing."""

    def __init__(self, busy=True):
        self.busy, self.ran, self.lines = busy, [], []
        self.work_node = ""

    def log(self, line):
        self.lines.append(line)

    def run(self, command, timeout=60, fast=None):
        self.ran.append(command)
        if command.startswith("scancel") and self.busy:
            return subprocess.CompletedProcess(command, 1, "", TIMED_OUT)
        return subprocess.CompletedProcess(command, 0, "", "")
    on_login = read = run


def session(ssh, allocation=None):
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), None, Listener())
    s.ssh, s.allocation, s.state = ssh, allocation, State.CONNECTED
    return s


def test_release_node_that_fails_keeps_the_node_and_says_so():
    s = session(Ssh(), Allocation("12345", "n0042", owned=True))
    with pytest.raises(StopFailed) as got:
        s.release_node()
    assert str(got.value) == WORDS and got.value.kind == "stop-failed" and got.value.details == {"job": "12345"}
    assert s.allocation and s.allocation.job_id == "12345", "the card would show the node as released"
    assert "scancel 12345" in s.ssh.ran


def test_release_node_again_after_the_failure_releases_it():
    s = session(Ssh(), Allocation("12345", "n0042", owned=True))
    with pytest.raises(StopFailed):
        s.release_node()
    s.ssh.busy = False  # Try again, once Slurm answers
    s.release_node()
    assert s.allocation is None and s.state == State.CONNECTED
    assert s.ssh.ran.count("scancel 12345") == 2


def test_a_borrowed_job_is_never_cancelled():
    s = session(Ssh(), Allocation("12345", "n0042", owned=False))
    s.release_node()
    assert s.allocation is None and not any(r.startswith("scancel") for r in s.ssh.ran)


class Waiting:
    """salloc waiting in the queue for job 12345: its output goes on until it is stopped."""

    def __init__(self):
        self.ended = threading.Event()

    @property
    def stdout(self):
        yield "salloc: Pending job allocation 12345\n"
        self.ended.wait(10)

    def poll(self):
        return 0 if self.ended.is_set() else None

    def wait(self):
        return 1

    def terminate(self):
        self.ended.set()


class SallocSsh(Ssh):
    def popen(self, command, **kw):
        return Waiting()

    def wrap(self, command):
        return command


def waiting_session(monkeypatch):
    s = session(SallocSsh())
    monkeypatch.setattr(s, "fit", lambda profile: profile)
    monkeypatch.setattr(s, "_reuse_running_job", lambda quiet=False: False)
    monkeypatch.setattr(nodes.slurm, "waiting_job", lambda ssh: None)  # no earlier request in the queue
    s.request_node()
    until(lambda: s.state == State.ALLOCATING and "12345" in str(s.detail))  # Slurm named the job
    assert s.state == State.ALLOCATING
    return s


def test_stop_waiting_that_fails_says_so_on_the_card_and_to_the_caller(monkeypatch):
    s = waiting_session(monkeypatch)
    s.cancel()
    with pytest.raises(StopFailed, match="Couldn't stop job 12345. It may still be running."):
        s.stopped_waiting(seconds=10)
    assert s.state == State.CONNECTED and s.detail == WORDS, "the card went back to Get one as if it had stopped"
    assert s.unstopped == {"12345"}


def test_try_again_after_stop_waiting_cancels_that_job_once_more(monkeypatch):
    s = waiting_session(monkeypatch)
    s.cancel()
    with pytest.raises(StopFailed):
        s.stopped_waiting(seconds=10)
    with pytest.raises(StopFailed, match=WORDS):  # Slurm still busy: said again
        s.stop_again("12345")
    s.ssh.busy = False
    s.stop_again("12345")
    assert s.unstopped == set() and s.detail == "" and s.ssh.ran.count("scancel 12345") == 3


def test_try_again_never_cancels_a_job_whose_stop_did_not_fail():
    s = session(Ssh(busy=False))
    s.stop_again("777")  # say, a job you started yourself
    assert not any(r.startswith("scancel") for r in s.ssh.ran)


def test_stop_waiting_that_works_answers_quietly(monkeypatch):
    s = waiting_session(monkeypatch)
    s.ssh.busy = False
    s.cancel()
    s.stopped_waiting(seconds=10)
    assert s.state == State.CONNECTED and s.detail == "" and s.unstopped == set()


class QueueSsh(Ssh):
    """An earlier node request, job 12345, still waiting in the queue."""

    def run(self, command, timeout=60, fast=None):
        if command.startswith("squeue"):
            self.ran.append(command)
            return subprocess.CompletedProcess(command, 0, "PENDING\n", "")
        return super().run(command, timeout, fast)
    on_login = read = run


def test_stop_waiting_for_an_earlier_request_that_fails_says_so(monkeypatch):
    s = session(QueueSsh())
    monkeypatch.setattr(s, "_reuse_running_job", lambda quiet=False: False)
    monkeypatch.setattr(nodes.slurm, "waiting_job", lambda ssh: nodes.slurm.Waiting("12345", "Priority"))
    s.request_node()
    until(lambda: s.state == State.ALLOCATING)
    s.cancel()
    with pytest.raises(StopFailed, match=WORDS):
        s.stopped_waiting(seconds=10)
    assert s.state == State.CONNECTED and s.detail == WORDS and s.unstopped == {"12345"}
