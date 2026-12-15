"""macOS says when it sleeps and wakes (IOKit's IORegisterForSystemPower). What its notices lead to is tested here,
on any system; the calls into macOS itself are checked on a Mac (sleep_watch_mac._listen)."""

import sys

import pytest

from hpc_hub.api import sleep_watch, sleep_watch_mac
from hpc_hub.api.sleep_watch_mac import CAN_SLEEP, HAS_POWERED_ON, WILL_SLEEP


class Heard:
    def __init__(self, log):
        self.log = log

    def sleeping(self):
        self.log.append("sleeping")

    def woke(self):
        self.log.append("woke")


def routed():
    log: list = []
    return sleep_watch_mac.route(Heard(log), lambda token: log.append(("allow", token))), log


def test_going_to_sleep_pauses_first_then_lets_the_mac_sleep():
    on_notice, log = routed()
    on_notice(WILL_SLEEP, 41)
    assert log == ["sleeping", ("allow", 41)]  # in that order: the Mac waits for the terminals, not 30 seconds
    on_notice(HAS_POWERED_ON, 0)
    assert log[-1] == "woke"


def test_asked_whether_it_may_sleep_it_may_at_once():
    """An idle Mac asks first. No answer would hold its sleep for 30 seconds; the pause comes with the next notice."""
    on_notice, log = routed()
    on_notice(CAN_SLEEP, 7)
    assert log == [("allow", 7)]


def test_the_mac_may_sleep_even_when_pausing_breaks():
    log: list = []

    class Broken(Heard):
        def sleeping(self):
            raise RuntimeError("no window")

    on_notice = sleep_watch_mac.route(Broken(log), lambda token: log.append(("allow", token)))
    with pytest.raises(RuntimeError):
        on_notice(WILL_SLEEP, 3)
    assert log == [("allow", 3)]


def test_other_notices_mean_nothing():
    on_notice, log = routed()
    for kind in (0xE0000320, 0xE0000290, 0):  # will power on, won't sleep after all, none
        on_notice(kind, 1)
    assert log == []


def test_on_a_mac_the_sleep_watch_is_this_one(monkeypatch):
    seen: list[str] = []
    got: list = []

    def listen(events, ready):
        got.append(events)
        ready(None)

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sleep_watch_mac, "_listen", listen)
    monkeypatch.setattr(sleep_watch_mac.start, "__defaults__", (listen,))
    assert sleep_watch.start(lambda: seen.append("before"), lambda: seen.append("after")) is True
    got[0].sleeping()
    got[0].woke()
    assert seen == ["before", "after"]


@pytest.mark.parametrize("listen, why", [
    (lambda events, ready: ready(OSError("IORegisterForSystemPower gave no connection")), "gave no connection"),
    (lambda events, ready: (_ for _ in ()).throw(AttributeError("no IOKit")), "no IOKit"),
])
def test_a_mac_that_wont_tell_says_so_and_nothing_pauses(listen, why, capsys):
    assert sleep_watch_mac.start(lambda: None, lambda: None, listen=listen) is False
    err = capsys.readouterr().err
    assert "macOS won't say when it sleeps" in err and why in err


def test_a_mac_that_never_answers_is_not_waited_for(monkeypatch, capsys):
    monkeypatch.setattr(sleep_watch_mac, "READY", 0.05)
    assert sleep_watch_mac.start(lambda: None, lambda: None, listen=lambda events, ready: None) is False
    assert "no answer" in capsys.readouterr().err
