import threading
import time

import pytest

from hpc_hub.api import health
from hpc_hub.api.health import Health
from hpc_hub.connect.state import State
from hpc_hub.core import config
from hpc_hub.core.ssh import EXCUSED
from tests.helpers import until


class FakeSession:
    ssh = None

    def __init__(self, cfg, state=State.CONNECTED, ok=True, slow=0.0):
        self.cfg, self.state, self.ok, self.slow, self.calls = cfg, state, ok, slow, []

    def healthy(self):
        self.calls.append("healthy")
        time.sleep(self.slow)
        if self.ok is None:
            raise OSError("ssh broke")
        return self.ok

    def mark_lost(self, ssh):
        self.calls.append("lost")
        self.state = State.ERROR

    def check_node(self):
        self.calls.append("node")


def sessions(**kw):
    c = config.default_clusters()
    return [FakeSession(c[0], **kw), FakeSession(c[1], state=State.DISCONNECTED), FakeSession(c[2], ok=False)]


def settle(h):
    end = time.monotonic() + 20
    while h._busy and time.monotonic() < end:
        time.sleep(0.01)


def test_check_all_marks_lost_and_checks_nodes():
    a, b, c = sessions()
    h = Health(lambda: [a, b, c])
    h.check_all()
    settle(h)
    assert a.calls == ["healthy", "node"] and b.calls == [] and c.calls == ["healthy", "lost"]
    assert c.state == State.ERROR


def test_a_slow_check_is_not_started_twice_and_errors_are_quiet():
    a, _, _ = sessions(slow=0.2)
    h = Health(lambda: [a])
    h.check_all()
    h.check_all()
    settle(h)
    assert a.calls == ["healthy", "node"]
    a.ok = None  # healthy() raising: nothing marked, the next check tries again
    h.check_all()
    settle(h)
    assert a.calls[-1] == "healthy" and a.state == State.CONNECTED


def test_after_a_check_that_no_command_answered_the_node_and_the_terminals_wait():
    """squeue would wait for a cluster that doesn't answer, and no other check starts until it gives up."""
    a, _, _ = sessions()
    awake = []
    h = Health(lambda: [a], on_awake=awake.append)
    a.ok = EXCUSED
    h._check_one(a, woke=True)
    assert a.calls == ["healthy"] and awake == []
    a.ok = True
    for _ in range(2):  # the next check, a usual one, does what waking up left to do, once
        h._check_one(a)
    assert a.calls == ["healthy", "healthy", "node", "healthy", "node"] and awake == [a.cfg.id]


def test_what_waking_up_left_to_do_ends_with_the_login():
    """The login was lost before a check was answered: the next one's terminals attach by themselves."""
    a, _, _ = sessions()
    awake = []
    h = Health(lambda: [a], on_awake=awake.append)
    for a.ok, woke in ((EXCUSED, True), (False, False)):
        h._check_one(a, woke)
    a.state, a.ok = State.CONNECTED, True
    h._check_one(a)
    assert a.calls == ["healthy", "healthy", "lost", "healthy", "node"] and awake == []


def run(h):
    t = threading.Thread(target=h.run, daemon=True)
    t.start()
    return t


def test_runs_every_interval_and_after_waking():
    a, _, _ = sessions()
    h = Health(lambda: [a], every=0.1, tick=0.02, after_wake=0.05)
    start = time.monotonic()
    t = run(h)
    while a.calls.count("healthy") < 2 and time.monotonic() < start + 3:  # waited for: a busy CI machine is late
        time.sleep(0.02)
    regular = a.calls.count("healthy")
    assert 2 <= regular <= (time.monotonic() - start) / h.every + 1  # one per interval, not one per tick
    h.every = 100
    time.sleep(0.15)  # a check that was already due runs before the counting starts
    a.calls.clear()
    h.resumed()
    deadline = time.monotonic() + 20  # waited for, not slept: a busy CI machine (macOS) runs the loop late
    while a.calls != ["healthy", "node"] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert a.calls == ["healthy", "node"]
    h.stop.set()
    t.join(20)
    assert not t.is_alive()


def test_wall_clock_jump_counts_as_waking(monkeypatch):
    a, _, _ = sessions()
    h = Health(lambda: [a], every=100, tick=0.02, after_wake=0.01)
    jump, read = [0.0], []
    real = time.time
    monkeypatch.setattr(health.time, "time", lambda: read.append(1) or real() + jump[0])
    t = run(h)
    assert until(lambda: len(read) > 3)  # it knows the time from before the jump
    assert a.calls == []
    jump[0] = 3600  # an hour asleep: the monotonic clock did not move
    deadline = time.monotonic() + 20  # waited for, not slept: a busy CI machine runs the loop late
    while a.calls != ["healthy", "node"] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert a.calls == ["healthy", "node"]
    h.jumps = False  # logind tells us instead: jumps alone do nothing
    a.calls.clear()
    jump[0] = 7200
    time.sleep(0.15)
    assert a.calls == []
    h.stop.set()
    t.join(20)


def test_waking_says_how_long_the_computer_slept(monkeypatch):
    """For measuring how long the VPN's gateway keeps a session (connect/vpn_sleeps.py): with logind telling of the
    wake too, where the clocks alone no longer count."""
    a, _, _ = sessions()
    slept: list[float] = []
    h = Health(lambda: [a], every=100, tick=0.02, after_wake=0.01, on_woke=slept.append)
    h.jumps = False
    jump, read = [0.0], []
    real = time.time
    monkeypatch.setattr(health.time, "time", lambda: read.append(1) or real() + jump[0])
    t = run(h)
    assert until(lambda: len(read) > 3)  # it knows the time from before the jump
    jump[0] = 5400  # an hour and a half asleep, then logind says so
    h.resumed()
    assert until(lambda: slept)
    time.sleep(0.15)  # and only once
    h.stop.set()
    t.join(20)
    assert len(slept) == 1 and 5399 < slept[0] < 5410


@pytest.mark.parametrize(("platform", "clocks"), [("win32", True), ("darwin", True), ("linux", False)])
def test_windows_and_macos_keep_the_clock_check_while_their_sleep_notices_are_new(monkeypatch, platform, clocks):
    from hpc_hub.api import hub as hub_mod
    from hpc_hub.api import sleep_watch

    class FakeHub:
        sessions: dict = {}

        def before_sleep(self) -> None: ...

        def emit(self, *a) -> None: ...

    monkeypatch.setattr(hub_mod, "hub", lambda: FakeHub())
    monkeypatch.setattr(sleep_watch, "start", lambda *a, **k: True)  # the system said it will tell us
    monkeypatch.setattr(health.threading, "Thread", lambda *a, **k: type("T", (), {"start": lambda self: None})())
    monkeypatch.setattr("sys.platform", platform)
    assert health.start().jumps is clocks


def test_windows_sleep_pauses_checks_and_waits_for_network_after_wake(monkeypatch):
    """During sleep / Modern Standby periodic checks and SSH keepalives pause; on wake the loop waits for the
    network before resuming keepalives and probing SSH, and aborts if the laptop sleeps again mid-wait."""
    a, _, _ = sessions()
    sleep_calls: list[bool] = []
    monkeypatch.setattr(health, "_set_ssh_sleeping", sleep_calls.append)
    net_up = [False]
    h = Health(lambda: [a], every=0.05, tick=0.01, after_wake=0.02,
               network_back=lambda cfg: net_up[0], wake_net_wait=20)
    monkeypatch.setattr(health, "WAKE_NET_POLL", 0.02)
    t = run(h)
    h.sleeping()
    assert sleep_calls == [True]
    time.sleep(0.15)
    assert a.calls == []  # no periodic checks while asleep / in Modern Standby

    h.resumed()
    time.sleep(0.08)
    assert a.calls == []  # still waiting for Wi-Fi / VPN before probing
    net_up[0] = True
    deadline = time.monotonic() + 20
    while len(a.calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    # the wake's probe comes first; the periodic checks (every 0.05 s) go on after it, so on a slow runner more
    # calls may already be there when this thread looks
    assert a.calls[:2] == ["healthy", "node"]
    assert sleep_calls == [True, False]
    h.stop.set()
    t.join(20)


def test_brief_standby_tick_that_sleeps_again_skips_probe(monkeypatch):
    a, _, _ = sessions()
    monkeypatch.setattr(health, "_set_ssh_sleeping", lambda _: None)
    h = Health(lambda: [a], every=100, tick=0.01, after_wake=1.0,  # far longer than the first sleep below
               network_back=lambda cfg: False, wake_net_wait=0.1)
    t = run(h)
    h.sleeping()
    h.resumed()
    time.sleep(0.02)
    h.sleeping()  # back to Modern Standby before after_wake finished
    time.sleep(1.3)
    assert a.calls == []
    h.stop.set()
    t.join(20)


def test_awake_clock_detects_sleep_even_when_monotonic_advances(monkeypatch):
    """On Windows time.monotonic() advances during sleep; health.py uses awake_time() (QueryUnbiasedInterruptTime)
    so wall - awake still measures the sleep and periodic checks don't fire immediately at t=0 on wake."""
    a, _, _ = sessions()
    wall_t, awake_t = [1000.0], [500.0]
    read = []
    monkeypatch.setattr(health.time, "time", lambda: read.append(1) or wall_t[0])
    monkeypatch.setattr(health, "awake_time", lambda: awake_t[0])
    slept: list[float] = []
    h = Health(lambda: [a], every=100, tick=0.01, after_wake=0.02, on_woke=slept.append)
    t = run(h)
    assert until(lambda: len(read) > 3)
    assert a.calls == []
    wall_t[0] += 1800.0  # 30 minutes asleep: wall clock jumped, awake clock paused
    deadline = time.monotonic() + 20
    while a.calls != ["healthy", "node"] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert a.calls == ["healthy", "node"]
    assert len(slept) == 1 and 1799 < slept[0] < 1801
    h.stop.set()
    t.join(20)
