"""Waiting for a node asked for earlier goes on when Slurm doesn't answer a look.

2026-12-08 report: one squeue took over 60 s and the card said "Unexpected error: Command 'squeue ...' timed out after
60 seconds", with the job still in the queue."""

import subprocess

import pytest

from hpc_hub.compute import slurm
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.core.config import ClusterConfig

JOB = "812345"


class Listener:
    def __getattr__(self, name):
        return lambda *a, **k: None


class Ssh:
    """squeue's answers in order: text, an exit code, or an exception to raise."""

    def __init__(self, *states, node="n0042"):
        self.states, self.node, self.asked = list(states), node, 0

    def run(self, command, timeout=60, fast=None):
        if "%N" in command:
            return subprocess.CompletedProcess(command, 0, f"{self.node}\n", "")
        self.asked += 1
        got = self.states.pop(0)
        if isinstance(got, Exception):
            raise got
        if isinstance(got, tuple):
            return subprocess.CompletedProcess(command, got[0], "", got[1])
        return subprocess.CompletedProcess(command, 0, f"{got}\n", "")


SLOW = subprocess.TimeoutExpired("squeue", 60)


@pytest.fixture
def wait(monkeypatch):
    def follow(ssh, each_wait=lambda s: None):
        s = ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), None, Listener())
        s.lines = []
        monkeypatch.setattr(s, "_log", s.lines.append)
        monkeypatch.setattr(s._cancel, "wait", lambda seconds: each_wait(s))
        s.state, s.ssh = State.CONNECTED, ssh
        return s, s._follow_waiting(JOB)
    return follow


def test_a_squeue_that_takes_too_long_is_asked_again(wait):
    s, got = wait(Ssh("PENDING", SLOW, "PENDING", "RUNNING"))
    assert got == "granted"
    assert (s.allocation.job_id, s.allocation.node) == (JOB, "n0042")


@pytest.mark.parametrize("error", [SLOW, OSError("Connection reset by peer")])
def test_the_card_never_calls_it_an_unexpected_error(wait, error):
    s, got = wait(Ssh(error, error, "RUNNING"))
    assert got == "granted" and s.state == State.ALLOCATING
    assert len([x for x in s.lines if "so it is asked again" in x]) == 1  # said once, not every 5 s


def test_a_slow_answer_about_the_node_doesnt_ask_for_a_second_one(wait, monkeypatch):
    real, tries = slurm.node_of, []

    def node_of(ssh, job):
        tries.append(job)
        if len(tries) == 1:
            raise SLOW
        return real(ssh, job)
    monkeypatch.setattr(slurm, "node_of", node_of)
    s, got = wait(Ssh("RUNNING", "RUNNING"))
    assert got == "granted" and s.allocation.node == "n0042"


def test_stop_waiting_still_works_while_slurm_is_silent(wait, monkeypatch):
    stopped = []
    monkeypatch.setattr(slurm, "cancel", lambda ssh, job: stopped.append(job))
    s, got = wait(Ssh(SLOW, SLOW), each_wait=lambda s: s._cancel.set())
    assert got == "stopped" and stopped == [JOB]


def test_the_login_ending_while_slurm_is_silent_ends_the_wait(wait):
    s, got = wait(Ssh(SLOW, SLOW), each_wait=lambda s: setattr(s, "ssh", None))
    assert got == "lost" and s.allocation is None


def test_a_job_slurm_no_longer_knows_has_left_the_queue(wait):
    s, got = wait(Ssh("PENDING", (1, "slurm_load_jobs error: Invalid job id specified")))
    assert got == "gone"


def test_files_stay_usable_while_waiting_and_switch_to_compute_node(wait):
    seen = []

    def check(s):
        seen.append((s.state, s.connected, getattr(s.ssh, "work_node", "")))

    ssh = Ssh("PENDING", "RUNNING")
    ssh.work_node = ""
    s, got = wait(ssh, each_wait=check)
    assert got == "granted"
    assert seen == [(State.ALLOCATING, True, "")]
    assert s.connected and s.ssh.work_node == "n0042"


def test_follow_waiting_tracks_estimated_start_and_reason(wait):
    seen = []

    def record(s):
        seen.append((s.waiting_job, s.waiting_start, s.waiting_reason))

    s, got = wait(Ssh(
        "PENDING|Resources|2026-12-16T21:15:00\nTZ|-0500",
        "PENDING|Priority|2026-12-16T21:20:00\nTZ|-0500",
        "RUNNING|None|2026-12-16T21:16:00\nTZ|-0500",
    ), each_wait=record)
    assert got == "granted"
    assert seen == [
        (JOB, "2026-12-16T21:15:00-05:00", "Waiting: not enough free nodes yet"),
        (JOB, "2026-12-16T21:20:00-05:00", "Waiting: higher-priority jobs go first"),
    ]
    s._set(State.CONNECTED)
    assert (s.waiting_job, s.waiting_start, s.waiting_reason) == ("", "", "")


@pytest.mark.parametrize("how", ["stopped", "refused", "granted"])
def test_an_agent_that_joins_a_wait_never_asks_for_a_second_node(monkeypatch, how):
    """An agent started while the card waits for a node waits for that same request. You pressing Stop waiting, or
    Slurm refusing it, is its answer too: no new node request right after (review of #11)."""
    import threading

    from hpc_hub.compute.slurm import Allocation

    s = ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), None, Listener())
    s.lines = []
    monkeypatch.setattr(s, "_log", s.lines.append)
    monkeypatch.setattr(s, "check_node", lambda: None)
    asked = []
    monkeypatch.setattr(s, "_allocate_guarded", lambda profile=None: asked.append(profile))
    s.ssh = Ssh()
    go = threading.Event()

    def card_waits():  # the card's own request, ended by Stop waiting, a refusal or a node
        go.wait(60)
        if how == "granted":
            s.allocation = Allocation(JOB, "n0042", owned=True)
        s._set(State.CONNECTED, "" if how != "refused" else "No node: Invalid account")

    s.state = State.ALLOCATING
    s._thread = threading.Thread(target=card_waits, daemon=True)
    s._thread.start()
    got, done = [], threading.Event()
    s.ensure_node(lambda a: (got.append(a), done.set()))
    if how == "stopped":
        s.cancel()
    go.set()
    assert done.wait(30)
    assert asked == []
    assert got == ([s.allocation] if how == "granted" else [None])


def test_fresh_request_node_allocates_even_when_a_node_already_runs(monkeypatch):
    from hpc_hub.compute import salloc
    from hpc_hub.compute.salloc import Allocation

    s = ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), None, Listener())
    s.state, s.ssh = State.CONNECTED, Ssh()
    old = Allocation("100", "n0042", owned=True)
    new = Allocation("200", "n0043", owned=True)
    s.allocation = old
    reused = []
    monkeypatch.setattr(s, "_log", lambda *a: None)
    monkeypatch.setattr(s, "fit", lambda p: p)
    monkeypatch.setattr(s, "_reuse_running_job", lambda *a, **k: reused.append(1) or True)
    monkeypatch.setattr(slurm, "waiting_job", lambda ssh: None)
    monkeypatch.setattr(salloc, "allocate", lambda *a, **k: new)

    # Without fresh: does nothing while an allocation is active
    s.request_node()
    assert s._thread is None and s.allocation is old

    # With fresh=True: skips reuse and allocates a brand-new node
    s.request_node(fresh=True)
    assert s._thread is not None
    s._thread.join(timeout=30)
    assert reused == []
    assert s.allocation is new
    assert s.state == State.CONNECTED


def test_while_salloc_waits_the_card_gets_the_estimate_and_a_failed_look_is_skipped():
    """_watch_pending: one squeue per tick while salloc waits; a look with no answer changes nothing, and the watch
    ends once the job runs (salloc then says so itself)."""
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), None, Listener())
    s.state, s.ssh = State.ALLOCATING, Ssh(
        "PENDING|Resources|2026-12-16T21:15:00\nTZ|-0500", SLOW, "RUNNING|None|N/A\nTZ|-0500", "PENDING|x|y")
    ticks = []

    class Done:
        def wait(self, seconds):
            ticks.append(seconds)
            return False
    s._watch_pending(JOB, Done())
    assert s.ssh.asked == 3 and s.ssh.states == ["PENDING|x|y"]  # stopped at RUNNING
    assert (s.waiting_job, s.waiting_start, s.waiting_reason) == (
        JOB, "2026-12-16T21:15:00-05:00", "Waiting: not enough free nodes yet")
    assert ticks[1:] == [30.0, 30.0]  # no faster than Slurm's backfill makes a new estimate
