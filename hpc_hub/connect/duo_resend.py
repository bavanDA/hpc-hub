"""The button that sends the Duo push again (2026-12-11, the owner: "add option to resend the duo, like after 5 seconds
... so user can't spam", then "5, 10, 15"). Only your click sends one, and only after a wait that grows with each:
5 s after the first push, 10 s after the next, then 15, 20... The wait is kept here, in the backend, so a double
click, another window or the phone can't get around it. A new sign-in starts the count again.

A push that is on its way can't be repeated inside its sign-in, so the step Duo waits in (the VPN's sign-in or SSH's)
is ended and started again (session.py: over, take). What that step had before it, a VPN that is up, stays."""

import math
import threading
import time

STEP = 5.0  # seconds added to the wait by each push


def up(seconds: float) -> float:
    """To the next hundredth: rounded down to 0, a press just then was still too early. A float error first goes
    (Windows' clock can read the same time twice: (t + 5) - t gave 5.0000000000009, shown as 5.01)."""
    return 0.0 if seconds <= 0 else max(math.ceil(round(seconds * 100, 6)) / 100, 0.01)


class DuoResend:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.count = 0  # pushes sent again in this sign-in
        self._push: object | None = None  # the push waiting on your phone; None: none, or one that can't be repeated
        self._ready = 0.0  # when it may be sent again
        self._asking = False  # a click is being answered (the question before one push too many)
        self._wanted = False  # the click counts: the step ends and starts again
        self._sending = False  # started again, the new push isn't out yet

    def offer(self) -> None:
        """A push went out that can be sent again."""
        with self._lock:
            self._push = object()
            self._ready = time.monotonic() + STEP * (self.count + 1)
            self._asking = self._wanted = self._sending = False

    def withdraw(self) -> bool:
        """Duo waits no more (approved, refused, stopped). True: a question about another push is still open."""
        with self._lock:
            asking = self._asking
            self._push = None
            self._asking = self._wanted = self._sending = False
            return asking

    def claim(self) -> tuple[object | None, float]:
        """A click: the push it is about, or None and the seconds still to wait (0: nothing to send again)."""
        with self._lock:
            if self._push is None or self._asking or self._wanted:
                return None, 0.0
            left = self._ready - time.monotonic()
            if left > 0:
                return None, up(left)
            self._asking = True
            return self._push, 0.0

    def release(self, push: object) -> None:
        """You chose not to send another: the one on your phone goes on waiting."""
        with self._lock:
            if push is self._push:
                self._asking = False

    def go(self, push: object) -> bool:
        """Send it again. False: Duo was answered meanwhile."""
        with self._lock:
            if push is not self._push or not self._asking:
                return False
            self.count += 1
            self._asking, self._wanted, self._sending = False, True, True
            return True

    def over(self) -> bool:
        """The step that waits should end, to start again."""
        return self._wanted

    def take(self) -> bool:
        """The step ended: was it to send the push again? Once for each click."""
        with self._lock:
            wanted, self._wanted = self._wanted, False
            if wanted:
                self._push = None
            return wanted

    def told(self) -> dict | None:
        """For the window: how many were sent again, the seconds until the next may go, and whether one is on its way.
        None: this push can't be sent again from HPC Hub."""
        with self._lock:
            if self._push is None and not self._sending:
                return None
            left = 0.0 if self._sending else max(0.0, self._ready - time.monotonic())
            return {"count": self.count, "sending": self._sending, "in": up(left)}
