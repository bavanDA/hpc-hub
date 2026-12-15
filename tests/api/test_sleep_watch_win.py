"""Windows says when it sleeps and wakes (PowerRegisterSuspendResumeNotification). What its words lead to is tested
here, on any system; the call into Windows itself is checked on a Windows laptop (sleep_watch_win._register)."""

import importlib
import sys

from hpc_hub.api import sleep_watch, sleep_watch_win
from hpc_hub.api.sleep_watch_win import RESUME_AUTOMATIC, RESUME_SUSPEND, SUSPEND


class Heard:
    def __init__(self):
        self.seen: list[str] = []

    def sleeping(self):
        self.seen.append("sleeping")

    def woke(self):
        self.seen.append("woke")


def test_windows_power_events_mean_sleeping_and_waking():
    heard = Heard()
    on_event = sleep_watch_win.route(heard)
    on_event(SUSPEND)
    on_event(RESUME_AUTOMATIC)
    on_event(RESUME_SUSPEND)  # said again when somebody is there: sleep_events.py takes it once
    assert heard.seen == ["sleeping", "woke", "woke"]


def test_other_power_events_mean_nothing():
    heard = Heard()
    on_event = sleep_watch_win.route(heard)
    for kind in (10, 32787, 0):  # the charger, a power setting, a sleep query
        on_event(kind)
    assert heard.seen == []


def test_on_windows_the_sleep_watch_is_this_one(monkeypatch):
    got: list = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sleep_watch_win, "_register", got.append)
    seen: list[str] = []
    assert sleep_watch.start(lambda: seen.append("before"), lambda: seen.append("after")) is True
    got[0](SUSPEND)
    got[0](RESUME_AUTOMATIC)
    assert seen == ["before", "after"]


def test_a_windows_that_wont_tell_says_so_and_nothing_pauses(monkeypatch, capsys):
    def refuse(on_event):
        raise OSError("PowerRegisterSuspendResumeNotification failed with error 5")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sleep_watch_win, "_register", refuse)
    assert sleep_watch.start(lambda: None, lambda: None) is False
    assert "Windows won't say when it sleeps" in capsys.readouterr().err


def test_windows_gets_a_shorter_hold_than_it_waits_for(monkeypatch):
    """Windows sleeps about two seconds after it says so, whatever a program is doing."""
    monkeypatch.setattr(sys, "platform", "win32")
    try:
        assert importlib.reload(sleep_watch).HOLD < 2
    finally:
        monkeypatch.undo()  # back to this machine's own: on a Windows one that is the shorter hold
        assert importlib.reload(sleep_watch).HOLD == (1.5 if sys.platform == "win32" else 3.0)
