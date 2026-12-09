"""2026-12-09 report (a Windows laptop): Duo after every sleep. The pause before a sleep, which lets the cluster keep
the login (tests/api/test_sleep_watch.py), was Linux's only. Windows now says when it sleeps and wakes
(PowerRegisterSuspendResumeNotification); what each word leads to is tested here, on any system."""

import sys

from hpc_hub.api import sleep_watch, sleep_watch_win
from hpc_hub.api.sleep_watch_win import RESUME_AUTOMATIC, RESUME_SUSPEND, SUSPEND, Watch


class Timer:
    """threading.Timer that runs out only when the test says so."""
    made: list = []

    def __init__(self, after, call):
        self.after, self.call, self.started = after, call, False
        Timer.made.append(self)

    def start(self):
        self.started = True


def watch():
    Timer.made = []
    seen: list[str] = []
    return Watch(lambda: seen.append("before"), lambda: seen.append("after"), timer=Timer), seen


def test_sleeping_pauses_first_and_waking_is_said_once():
    w, seen = watch()
    w.event(SUSPEND)
    assert seen == ["before"]
    w.event(RESUME_AUTOMATIC)
    w.event(RESUME_SUSPEND)  # Windows says it again when somebody is there
    assert seen == ["before", "after"]
    w.event(SUSPEND)
    w.event(RESUME_AUTOMATIC)
    assert seen == ["before", "after", "before", "after"]  # and the next sleep is heard like the first


def test_waking_that_windows_never_says_is_said_by_the_timer():
    """Otherwise the paused terminals would stay paused: they come back only when waking is heard."""
    w, seen = watch()
    w.event(SUSPEND)
    timer = Timer.made[0]
    assert timer.started and timer.daemon and timer.after == sleep_watch_win.LATE
    timer.call()  # timers stand still during the sleep: it runs out a moment after waking
    assert seen == ["before", "after"]
    w.event(RESUME_AUTOMATIC)  # Windows says so late after all: not twice
    assert seen == ["before", "after"]


def test_the_timer_says_nothing_when_windows_already_did():
    w, seen = watch()
    w.event(SUSPEND)
    w.event(RESUME_AUTOMATIC)
    Timer.made[0].call()
    assert seen == ["before", "after"]


def test_waking_without_a_sleep_and_other_power_events_do_nothing():
    w, seen = watch()
    w.event(RESUME_AUTOMATIC)  # a wake nobody paused for (the watch began meanwhile)
    w.event(10)  # PBT_APMPOWERSTATUSCHANGE: the charger
    assert seen == [] and Timer.made == []


def test_a_mistake_before_sleeping_or_after_waking_is_in_the_log_and_stops_nothing(capsys):
    Timer.made = []
    seen: list[str] = []

    def broken():
        raise RuntimeError("no window")

    w = Watch(broken, lambda: seen.append("after"), timer=Timer)
    w.event(SUSPEND)  # never raises into Windows' thread
    w.event(RESUME_AUTOMATIC)
    assert seen == ["after"] and "no window" in capsys.readouterr().err
    w = Watch(lambda: None, broken, timer=Timer)
    w.event(SUSPEND)
    w.event(RESUME_AUTOMATIC)
    w.event(SUSPEND)
    assert len(Timer.made) == 3  # still listening after the mistake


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
    assert "won't say when it sleeps" in capsys.readouterr().err


def test_windows_gets_a_shorter_hold_than_it_waits_for(monkeypatch):
    """Windows sleeps about two seconds after it says so, whatever a program is doing."""
    import importlib
    monkeypatch.setattr(sys, "platform", "win32")
    try:
        assert importlib.reload(sleep_watch).HOLD < 2
    finally:
        monkeypatch.undo()
        assert importlib.reload(sleep_watch).HOLD == 3.0
