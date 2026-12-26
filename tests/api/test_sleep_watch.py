"""2026-12-01: while the laptop slept, Claude's output kept going down the SSH login with nobody answering, and the
cluster gave up on the login after about 15 minutes, so waking meant Duo. Just before the sleep (logind's
PrepareForSleep, held a moment with a delay inhibitor) the window now stops showing the terminals; after waking they
attach again once the login answers."""

import os
import sys
import threading
import time
import types

import pytest

from hpc_hub.api import sleep_watch
from hpc_hub.api.health import Health
from hpc_hub.api.hub import Hub
from hpc_hub.connect.state import State
from hpc_hub.core import config


def test_nothing_on_other_systems(monkeypatch):
    """Windows and macOS have watches of their own (test_sleep_watch_win.py, test_sleep_watch_mac.py)."""
    monkeypatch.setattr(sys, "platform", "freebsd14")
    assert sleep_watch.start(lambda: None, lambda: None) is False


@pytest.fixture
def bus(monkeypatch):
    """A make-believe system bus: logind's signals in order, its inhibitor a real fd (so closing it can be seen)."""
    monkeypatch.setattr(sys, "platform", "linux")
    log: list = []
    signals: list[bool] = []
    fds: list[int] = []

    class Fd:
        def __init__(self):
            r, w = os.pipe()
            os.close(w)
            fds.append(r)
            self.fd = r

        def to_raw_fd(self):
            return self.fd

    class Conn:
        def send_and_get_reply(self, msg, timeout=None):
            log.append(("inhibit", msg))
            return types.SimpleNamespace(body=[Fd()])

        def filter(self, rule):
            class Q:
                def __enter__(self_):
                    return []

                def __exit__(self_, *a):
                    return False
            return Q()

        def recv_until_filtered(self, queue):
            if not signals:
                raise OSError("the bus went away")
            return types.SimpleNamespace(body=[signals.pop(0)])

    class Proxy:
        def __init__(self, *a):
            pass

        def AddMatch(self, rule):  # noqa: N802 - D-Bus's name
            log.append("match")

    jeepney = types.ModuleType("jeepney")
    jeepney.DBusAddress = lambda *a, **k: "login1"
    jeepney.MatchRule = lambda **k: k
    jeepney.message_bus = object()
    jeepney.new_method_call = lambda address, method, sig, body: (method, body[0], body[3])
    io = types.ModuleType("jeepney.io")
    blocking = types.ModuleType("jeepney.io.blocking")
    blocking.Proxy = Proxy
    blocking.open_dbus_connection = lambda bus, enable_fds: Conn()
    monkeypatch.setitem(sys.modules, "jeepney", jeepney)
    monkeypatch.setitem(sys.modules, "jeepney.io", io)
    monkeypatch.setitem(sys.modules, "jeepney.io.blocking", blocking)
    real_close = os.close

    def close(fd):  # os is everyone's: another thread, one of an earlier test say, closes files of its own meanwhile
        if fd in fds:
            log.append(("closed", fd))
        real_close(fd)
    monkeypatch.setattr(sleep_watch.os, "close", close)
    return log, signals, fds


def let_go(log: list, fd: int) -> bool:
    return ("closed", fd) in log


def test_holds_the_sleep_until_the_terminals_are_paused_then_lets_go(bus):
    log, signals, fds = bus
    signals += [True, False]  # going to sleep, then awake
    order: list = []
    done = threading.Event()
    sleep_watch.start(lambda: order.append(("before", let_go(log, fds[0]))),
                      lambda: (order.append(("after", let_go(log, fds[0]))), done.set()))
    assert done.wait(30)
    assert log[0] == "match" and log[1] == ("inhibit", ("Inhibit", "sleep", "delay"))
    assert order == [("before", False), ("after", True)]  # held while the terminals paused, then let go
    assert len(fds) == 2  # and taken again after waking, for the next sleep


def test_a_mistake_before_sleeping_never_keeps_the_laptop_awake(bus):
    log, signals, fds = bus
    signals += [True, False]
    seen: list[bool] = []
    done = threading.Event()

    def broken():
        raise RuntimeError("no window")

    sleep_watch.start(broken, lambda: (seen.append(let_go(log, fds[0])), done.set()))
    assert done.wait(30)  # it went on to waking up
    assert seen == [True]  # and the hold was let go when it slept


def test_the_hub_waits_for_the_window_but_not_long(monkeypatch):
    events: list = []
    answers = [threading.Timer(0.05, lambda: h.ready_to_sleep())]  # once, after it was asked
    h = Hub(lambda name, data: (events.append(name), answers and answers.pop().start()))
    monkeypatch.setattr(sleep_watch, "HOLD", 120)
    began = time.monotonic()
    h.before_sleep()
    assert events == ["sleeping"] and time.monotonic() - began < 40  # the window said it was ready
    waited = []
    monkeypatch.setattr(h._ready_to_sleep, "wait", waited.append)
    monkeypatch.setattr(sleep_watch, "HOLD", 0.1)
    h.before_sleep()  # no window answers: the laptop sleeps anyway
    assert waited == [0.1]


class Session:
    ssh, check_excused = None, False

    def __init__(self, cfg, ok):
        self.cfg, self.ok, self.state = cfg, ok, State.CONNECTED

    def healthy(self):
        return self.ok

    def mark_lost(self, ssh):
        self.state = State.ERROR

    def check_node(self):
        pass


def test_after_waking_only_clusters_whose_login_answered_attach_their_terminals():
    c = config.default_clusters()
    awake: list[str] = []
    h = Health(lambda: [Session(c[0], True), Session(c[1], False)], on_awake=awake.append)
    h.check_all(woke=True)
    end = time.monotonic() + 30
    while h._busy and time.monotonic() < end:
        time.sleep(0.01)
    assert awake == [c[0].id]  # the other one signs in again, and its terminals attach then
    h.check_all()  # an ordinary check says nothing
    while h._busy and time.monotonic() < end:
        time.sleep(0.01)
    assert awake == [c[0].id]


def test_a_bus_that_goes_away_says_so_and_the_clocks_take_over(bus, capsys):
    """2026-12-06: when logind's bus went away, nothing said so, and nothing noticed waking up any more (the clocks
    were off, since logind was meant to tell)."""
    lost = threading.Event()
    sleep_watch.start(lambda: None, lambda: None, lost=lost.set)
    assert lost.wait(30)
    assert "Sleep watch: logind's bus went away (OSError: the bus went away)" in capsys.readouterr().err


def test_a_mistake_before_sleeping_is_in_the_log(bus, capsys):
    _, signals, _ = bus
    signals += [True]
    lost = threading.Event()

    def broken():
        raise RuntimeError("no window")

    sleep_watch.start(broken, lambda: None, lost=lost.set)
    assert lost.wait(30)
    err = capsys.readouterr().err
    assert "Before sleeping:" in err and "RuntimeError: no window" in err


def test_a_watch_that_breaks_where_nothing_expected_it_says_so_and_the_clocks_take_over(bus, monkeypatch, capsys):
    """2026-12-06: an error outside the bus's own read (asking for the inhibitor, opening the filter) ended the
    thread without a word, and the clocks stayed off: nothing noticed waking up any more."""
    def broken(*a):
        raise RuntimeError("no fd passing on this bus")

    monkeypatch.setattr(sleep_watch, "_inhibit", broken)
    lost = threading.Event()
    sleep_watch.start(lambda: None, lambda: None, lost=lost.set)
    assert lost.wait(30)
    err = capsys.readouterr().err
    assert "Sleep watch stopped; waking up is noticed by the clocks from now on" in err
    assert "no fd passing on this bus" in err
