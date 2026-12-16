"""2026-12-11, the owner: "add option to resend the duo, like after 5 seconds, show the button ... so user can't spam
sending duo", then "5, 10, 15". The wait between two pushes is the backend's, so no double click, second window or
phone gets around it."""

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from hpc_hub.connect import duo_resend, vpn
from hpc_hub.connect.duo_resend import DuoResend
from hpc_hub.connect.vpn import VpnError


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(duo_resend.time, "monotonic", lambda: now[0])
    yield now


def press(r: DuoResend) -> bool:
    """A click that goes all the way: the step ends and the new push goes out."""
    push, _ = r.claim()
    if push is None or not r.go(push):
        return False
    assert r.over() and r.take() and not r.over()
    r.offer()
    return True


def test_the_wait_grows_5_10_15_20(clock):
    r = DuoResend()
    r.offer()
    for seconds in (5, 10, 15, 20):
        assert r.told()["in"] == seconds
        clock[0] += seconds - 0.1
        assert not press(r)  # a moment too early: nothing goes out
        clock[0] += 0.1
        assert press(r)
    assert r.count == 4


def test_too_early_says_how_long_is_left(clock):
    r = DuoResend()
    r.offer()
    clock[0] += 2
    assert r.claim() == (None, 3.0)


def test_the_last_moment_is_never_called_no_wait(clock):
    r = DuoResend()
    r.offer()
    clock[0] += 4.999
    assert r.told()["in"] > 0 and r.claim()[1] > 0


def test_clicks_at_the_same_moment_send_one(clock):
    r = DuoResend()
    r.offer()
    clock[0] += 5
    got = [r.claim()[0] for _ in range(5)]
    assert sum(p is not None for p in got) == 1
    assert r.go(got[0]) and not r.go(got[0])
    assert r.claim() == (None, 0.0)  # being sent
    assert r.take() and not r.take()
    assert r.claim() == (None, 0.0)  # its step starts again: the new push isn't out yet
    assert r.told() == {"count": 1, "sending": True, "in": 0.0}


def test_nothing_waits_nothing_to_send(clock):
    r = DuoResend()
    assert r.told() is None and r.claim() == (None, 0.0)
    r.offer()
    r.withdraw()
    clock[0] += 60
    assert r.told() is None and r.claim() == (None, 0.0)


def test_approved_while_you_were_asked_sends_nothing(clock):
    r = DuoResend()
    r.offer()
    clock[0] += 5
    push, _ = r.claim()
    assert r.withdraw()  # a question was open: it goes too
    assert not r.go(push) and not r.over()


def test_not_now_keeps_the_push_that_waits(clock):
    r = DuoResend()
    r.offer()
    clock[0] += 5
    push, _ = r.claim()
    r.release(push)
    assert not r.over() and r.count == 0
    assert press(r)  # you may change your mind


@pytest.mark.skipif(sys.platform == "win32", reason="Windows signs in on the app's own page, with no such window")
@pytest.mark.parametrize("ours", [True, False])
def test_ending_the_vpn_sign_in_closes_hpc_hubs_sign_in_window(tmp_path, ours):
    """Started again for a new push, the old window would stay beside the new one. Another program's window (your own
    browser) is never closed."""
    pid_file, over = tmp_path / "window", threading.Event()
    argv = ["sh", "-c", f'sleep 60 & echo $! > "{pid_file}"; wait']

    def there() -> bool:
        return pid_file.exists() and bool(pid_file.read_text().strip())

    def cancelled() -> bool:
        if there():
            over.set()
        return over.is_set()

    with pytest.raises(VpnError):
        vpn.run_interactive(argv, lambda p: None, lambda line: None, timeout=20, cancelled=cancelled, with_window=ours)
    window = int(pid_file.read_text())

    def gone() -> bool:
        try:
            os.kill(window, 0)
        except ProcessLookupError:
            return True
        if not os.path.isdir("/proc/self"):  # macOS
            return False
        try:  # ended, but its new parent hasn't looked yet
            return Path(f"/proc/{window}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
        except (FileNotFoundError, ProcessLookupError):  # it looked just now
            return True

    deadline = time.monotonic() + (5 if ours else 0.5)
    while not gone() and time.monotonic() < deadline:
        time.sleep(0.05)
    closed = gone()
    if not closed:
        os.kill(window, 9)
    assert closed == ours


def test_the_wait_is_not_one_hundredth_too_long_from_a_float_error():
    """Windows CI, 2026-12-15: the clock read the same time twice, (t + 5) - t came out 5.0000000000009, and the
    wait showed 5.01 s. A press just after the wait still says 0.01, never 0 (0: nothing to send again)."""
    t = 8187.799070003332
    assert duo_resend.up((t + 5.0) - t) == 5.0
    assert duo_resend.up(1e-9) == 0.01
    assert duo_resend.up(4.991) == 5.0
    assert duo_resend.up(0.0) == 0.0  # nothing left to wait
