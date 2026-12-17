"""What follows when a computer says it is about to sleep, and that it woke: the same on Windows
(sleep_watch_win.py) and macOS (sleep_watch_mac.py), whatever the system's own words for it. Apart from both, so it
is tested anywhere.

The paused terminals come back only when waking is heard. So if the system says nothing about waking, a timer
started before the sleep says it instead: timers stand still while the computer sleeps, so it runs out a moment
after waking."""

import threading
import traceback
from collections.abc import Callable

from ..core import applog

LATE = 30.0  # seconds awake after which waking is taken as said


class _AwakeTimer:
    """Fires fn after `delay` seconds of awake time (QueryUnbiasedInterruptTime on Windows): Python's
    threading.Timer uses GetTickCount64 on Windows, which keeps counting during sleep and Modern Standby and fired
    prematurely while the laptop was still asleep."""

    def __init__(self, delay: float, fn: Callable[[], None]):
        self.delay, self.fn, self.daemon = delay, fn, True
        self._cancel = threading.Event()

    def start(self) -> None:
        from .health import awake_time
        start = awake_time()

        def run() -> None:
            while not self._cancel.is_set():
                left = self.delay - (awake_time() - start)
                if left <= 0:
                    self.fn()
                    return
                self._cancel.wait(min(left, 1.0))

        threading.Thread(target=run, name="sleep-late", daemon=self.daemon).start()

    def cancel(self) -> None:
        self._cancel.set()


class Events:
    def __init__(self, before: Callable[[], None], after: Callable[[], None], late: float = LATE,
                 timer: Callable | None = None):
        self.before, self.after, self.late = before, after, late
        self.timer = _AwakeTimer if timer is None else timer
        self._lock = threading.Lock()
        self._asleep = False
        self._sleeps = 0  # which sleep a timer was started for: an earlier one's timer says nothing about this one
        self._waiting = None

    def sleeping(self) -> None:
        """About to sleep: before() may take a moment (sleep_watch.HOLD), and the system waits for this to return."""
        with self._lock:
            prev, self._waiting = self._waiting, None
            self._asleep = True
            self._sleeps += 1
            this = self._sleeps
        if prev is not None and hasattr(prev, "cancel"):
            prev.cancel()
        try:
            self.before()
        except Exception:  # noqa: BLE001 - sleeping must never wait on a mistake here
            applog.note(f"Before sleeping:\n{traceback.format_exc().rstrip()}")
        waiting = self.timer(self.late, lambda: self.woke(this))
        waiting.daemon = True
        with self._lock:
            if self._asleep and self._sleeps == this:
                self._waiting = waiting
        waiting.start()

    def woke(self, sleep: int | None = None) -> None:
        """sleep: the timer's, for that sleep only (the computer may be going to sleep again just now)."""
        with self._lock:  # a system may say it twice, and the timer says it too: once is enough
            if not self._asleep or sleep not in (None, self._sleeps):
                return
            self._asleep = False
            waiting, self._waiting = self._waiting, None
        if waiting is not None and hasattr(waiting, "cancel"):
            waiting.cancel()
        try:
            self.after()
        except Exception:  # noqa: BLE001 - the next wake tries again
            applog.note(f"After waking up:\n{traceback.format_exc().rstrip()}")
