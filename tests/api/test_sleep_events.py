"""What follows a computer saying it is about to sleep, and that it woke (Windows and macOS: sleep_watch_win.py,
sleep_watch_mac.py). 2026-12-09 report: Duo after every sleep on a Windows laptop, as only Linux paused its
terminals before sleeping."""

from hpc_hub.api import sleep_events
from hpc_hub.api.sleep_events import Events


class Timer:
    """threading.Timer that runs out only when the test says so."""
    made: list = []

    def __init__(self, after, call):
        self.after, self.call, self.started = after, call, False
        Timer.made.append(self)

    def start(self):
        self.started = True


def events():
    Timer.made = []
    seen: list[str] = []
    return Events(lambda: seen.append("before"), lambda: seen.append("after"), timer=Timer), seen


def test_sleeping_pauses_first_and_waking_is_said_once():
    e, seen = events()
    e.sleeping()
    assert seen == ["before"]
    e.woke()
    e.woke()  # Windows says it again when somebody is there
    assert seen == ["before", "after"]
    e.sleeping()
    e.woke()
    assert seen == ["before", "after", "before", "after"]  # and the next sleep is heard like the first


def test_waking_the_system_never_says_is_said_by_the_timer():
    """Otherwise the paused terminals would stay paused: they come back only when waking is heard."""
    e, seen = events()
    e.sleeping()
    timer = Timer.made[0]
    assert timer.started and timer.daemon and timer.after == sleep_events.LATE
    timer.call()  # timers stand still during the sleep: it runs out a moment after waking
    assert seen == ["before", "after"]
    e.woke()  # the system says so late after all: not twice
    assert seen == ["before", "after"]


def test_the_timer_says_nothing_when_the_system_already_did():
    e, seen = events()
    e.sleeping()
    e.woke()
    Timer.made[0].call()
    assert seen == ["before", "after"]


def test_waking_without_a_sleep_does_nothing():
    e, seen = events()
    e.woke()  # a wake nobody paused for (the watch began meanwhile)
    assert seen == [] and Timer.made == []


def test_a_mistake_before_sleeping_or_after_waking_is_in_the_log_and_stops_nothing(capsys):
    Timer.made = []
    seen: list[str] = []

    def broken():
        raise RuntimeError("no window")

    e = Events(broken, lambda: seen.append("after"), timer=Timer)
    e.sleeping()  # never raises into the system's own thread
    e.woke()
    assert seen == ["after"] and "no window" in capsys.readouterr().err
    e = Events(lambda: None, broken, timer=Timer)
    e.sleeping()
    e.woke()
    e.sleeping()
    assert len(Timer.made) == 3  # still listening after the mistake


def test_the_timer_of_an_earlier_sleep_says_nothing_about_the_next_one():
    """Asleep again before the first sleep's timer ran out (a Mac's Power Nap wakes, or a lid shut again soon): that
    old timer must not say the computer woke while it goes to sleep, nor make the real wake after it go unheard."""
    e, seen = events()
    e.sleeping()
    e.woke()
    e.sleeping()
    Timer.made[0].call()  # the first sleep's timer, running out just as the computer sleeps again
    assert seen == ["before", "after", "before"]
    e.woke()  # the real wake after the second sleep
    assert seen == ["before", "after", "before", "after"]
    Timer.made[1].call()
    assert seen == ["before", "after", "before", "after"]


def test_awake_timer_waits_for_awake_time_not_sleep_time(monkeypatch):
    """On Windows threading.Timer counts sleep/Modern Standby time; _AwakeTimer counts awake_time() so it does
    not fire while the laptop is still asleep."""
    import time

    from hpc_hub.api import health

    clock = [100.0]
    monkeypatch.setattr(health, "awake_time", lambda: clock[0])
    seen: list[str] = []
    e = Events(lambda: seen.append("before"), lambda: seen.append("after"), late=0.05)
    e.sleeping()
    time.sleep(0.12)
    assert seen == ["before"]  # awake clock stood still: did not fire during sleep
    clock[0] += 0.1
    deadline = time.monotonic() + 20
    while seen != ["before", "after"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert seen == ["before", "after"]
