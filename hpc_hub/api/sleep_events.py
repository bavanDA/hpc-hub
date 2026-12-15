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


class Events:
    def __init__(self, before: Callable[[], None], after: Callable[[], None], late: float = LATE,
                 timer: Callable = threading.Timer):
        self.before, self.after, self.late, self.timer = before, after, late, timer
        self._lock = threading.Lock()
        self._asleep = False
        self._sleeps = 0  # which sleep a timer was started for: an earlier one's timer says nothing about this one

    def sleeping(self) -> None:
        """About to sleep: before() may take a moment (sleep_watch.HOLD), and the system waits for this to return."""
        with self._lock:
            self._asleep = True
            self._sleeps += 1
            this = self._sleeps
        try:
            self.before()
        except Exception:  # noqa: BLE001 - sleeping must never wait on a mistake here
            applog.note(f"Before sleeping:\n{traceback.format_exc().rstrip()}")
        waiting = self.timer(self.late, lambda: self.woke(this))
        waiting.daemon = True
        waiting.start()

    def woke(self, sleep: int | None = None) -> None:
        """sleep: the timer's, for that sleep only (the computer may be going to sleep again just now)."""
        with self._lock:  # a system may say it twice, and the timer says it too: once is enough
            if not self._asleep or sleep not in (None, self._sleeps):
                return
            self._asleep = False
        try:
            self.after()
        except Exception:  # noqa: BLE001 - the next wake tries again
            applog.note(f"After waking up:\n{traceback.format_exc().rstrip()}")
