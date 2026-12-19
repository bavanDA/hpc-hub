"""After a wake, does the cluster card keep its node? The same start each time: job 812345 runs on n0042 as the
session's node, then the health check after waking polls Slurm (check_node). Which world it is only the fake
scheduler knows: the job really ended, or the poll got no answer while the job ran on. The trace tells them apart,
and a removal on a poll that said nothing is a contradiction the fixture fails on."""

import threading
import time

import pytest

from hpc_hub.api.health import Health
from hpc_hub.compute.slurm import Allocation
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.core.config import ClusterConfig
from tests.helpers import on_linux_cluster
from tests.trace.slurm import ANSWER, BUSY, CUT, TIMEOUT, FakeSlurm

pytestmark = on_linux_cluster
JOB = "812345"


class Listener:
    def __init__(self):
        self.lines, self.states = [], []

    def state_changed(self, s):
        self.states.append(s.state)

    def log(self, s, line):
        self.lines.append(line)


@pytest.fixture
def card(tmp_path, trace):
    slurm = FakeSlurm(tmp_path / "cluster", trace)
    slurm.start(JOB, node="n0042")
    rec = Listener()
    cfg = ClusterConfig(id="t", name="Test", host="login.example.edu", request_node_on_connect=False)
    s = ClusterSession(cfg, None, rec)
    trace.watch_allocation(s)
    s.ssh = slurm
    s.allocation = Allocation(JOB, "n0042")
    s.state = State.CONNECTED
    return s, slurm, rec


def wake(s) -> Health:
    h = Health(lambda: [s])
    h.resumed()
    h.check_all(woke=True)
    return h


def settled(h: Health) -> None:
    end = time.monotonic() + 20
    while h._busy and time.monotonic() < end:
        time.sleep(0.01)
    assert not h._busy, "the check after waking never finished"


def test_genuine_end_lets_the_node_go(card):
    s, slurm, rec = card
    slurm.end(JOB)
    settled(wake(s))
    assert s.allocation is None and f"Job {JOB} on n0042 has ended" in rec.lines


@pytest.mark.parametrize("outcome", [TIMEOUT, BUSY, CUT])
def test_no_answer_after_waking_keeps_the_node(card, outcome):
    s, slurm, rec = card
    slurm.next_polls(outcome)
    settled(wake(s))
    assert s.allocation and s.allocation.job_id == JOB
    assert any(f"Couldn't check that job {JOB} still runs, so it is kept" in line for line in rec.lines)


def test_first_poll_times_out_then_the_next_says_active(card):
    """Held at a barrier until the test times it out; the next poll is answered."""
    s, slurm, rec = card
    first = slurm.hold(1)
    h = wake(s)
    first.wait_reached()
    first.release(TIMEOUT)
    settled(h)
    s.check_node()
    assert s.allocation and s.allocation.job_id == JOB and not any("has ended" in line for line in rec.lines)


def test_a_late_timeout_cannot_undo_a_newer_answer(card):
    """Reordered: the newer poll says active first, then the older one times out."""
    s, slurm, rec = card
    first = slurm.hold(1)
    h = wake(s)
    first.wait_reached()
    s.check_node()  # a terminal opening: poll 2, answered
    first.release(TIMEOUT)
    settled(h)
    assert s.allocation and s.allocation.job_id == JOB


def test_a_late_answer_from_before_the_end_cannot_bring_the_node_back(card):
    """Held poll 1 saw the job running; it ends, poll 2 says so, then poll 1's stale answer arrives."""
    s, slurm, rec = card
    first = slurm.hold(1)
    h = wake(s)
    first.wait_reached()
    slurm.end(JOB)
    s.check_node()
    assert s.allocation is None
    first.release(ANSWER)
    settled(h)
    assert s.allocation is None


def test_signing_in_again_with_no_answer_keeps_the_node(card, monkeypatch):
    """The other way back from a sleep: the login dropped and the session signs in again (_after_login)."""
    s, slurm, rec = card
    monkeypatch.setattr(s, "_read_limits", lambda: None)
    slurm.next_polls(TIMEOUT)
    s._after_login()
    assert s.allocation and s.allocation.job_id == JOB and s.state == State.CONNECTED


def test_signing_in_again_after_a_genuine_end_lets_the_node_go(card, monkeypatch):
    s, slurm, rec = card
    monkeypatch.setattr(s, "_read_limits", lambda: None)
    slurm.end(JOB)
    s._after_login()
    assert s.allocation is None and s.state == State.CONNECTED


def test_the_barrier_really_holds_the_poll(card):
    """The control for the barrier itself: while held, nothing is decided."""
    s, slurm, rec = card
    slurm.end(JOB)
    first = slurm.hold(1)
    t = threading.Thread(target=s.check_node)
    t.start()
    first.wait_reached()
    assert s.allocation is not None  # still waiting for the answer
    first.release(ANSWER)
    t.join(20)
    assert s.allocation is None
