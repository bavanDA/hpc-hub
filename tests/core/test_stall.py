"""The stall watchdog for uploads: on a dead connection scp and SFTP wait for ever, so one where no data moved for
stall.STALL_LIMIT seconds is stopped with a message; a slow upload that still moves goes on (no total time limit)."""

import os
import sys
import time
from types import SimpleNamespace

import pytest

from hpc_hub.core import stall

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the local bash stands in for the copy program")

ORIGINAL_LIMIT = stall.STALL_LIMIT  # before the fixture below shrinks it
MESSAGE = "The upload stopped: no data moved for 1 minute. Check the connection and try again."


@pytest.fixture(autouse=True)
def short_limit(monkeypatch):
    monkeypatch.setattr(stall, "STALL_LIMIT", 0.5)


def _gone(pid: int, seconds: float = 20) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:
            with open(f"/proc/{pid}/stat") as f:  # a zombie no one reaped yet is gone too
                if f.read().split(") ", 1)[1].startswith("Z"):
                    return True
        except (FileNotFoundError, ProcessLookupError, IndexError):  # quiet: no /proc, or it ended now: asked again
            pass
        time.sleep(0.05)
    return False


def test_the_message_says_minutes():
    assert str(stall.message(180)) == ("The upload stopped: no data moved for 3 minutes. Check the connection and "
                                       "try again.")
    assert str(stall.message(0.5)) == MESSAGE
    assert str(stall.message(180, "copy")).startswith("The copy stopped: no data moved for 3 minutes.")


def test_the_limit_is_three_minutes():
    assert ORIGINAL_LIMIT == 180


def test_a_stalled_upload_is_stopped_with_the_message_and_its_helpers_killed(tmp_path):
    pidfile = tmp_path / "helper.pid"
    lines: list[str] = []
    start = time.monotonic()
    with pytest.raises(stall.Stalled) as got:
        stall.run(["bash", "-c", f"sleep 120 & echo $! > {pidfile}; wait"], lambda: (4096, "same"),
                  "the upload of big.bin", every=0.05, log=lines.append)
    assert time.monotonic() - start < 40
    assert str(got.value) == MESSAGE
    assert _gone(int(pidfile.read_text()))  # scp's ssh, here the sleep: nothing left behind
    assert len(lines) == 1 and "big.bin" in lines[0] and "4096 bytes" in lines[0] and "no data moved" in lines[0]


@pytest.fixture
def moving(monkeypatch, tmp_path):
    """moving(sizes): a program that ends once each size was seen. stall's own clock moves on only with them, 0.4 s
    for each (the limit is 0.5 s), so how slow the computer is doesn't count."""
    now, over = [0.0], tmp_path / "over"
    monkeypatch.setattr(stall, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def run(sizes, name):
        n = [0]

        def measure():
            if n[0] < len(sizes):
                n[0] += 1
                now[0] += 0.4
            else:
                over.touch()
            return sizes[n[0] - 1], f"t{n[0]}"
        runs = f"while [ ! -e {over} ] && [ $SECONDS -lt 120 ]; do sleep 0.05; done"
        return stall.run(["bash", "-c", runs], measure, name, every=0.1)
    return run


def test_a_slow_upload_that_moves_is_not_stopped(moving):
    assert moving(range(10, 110, 10), "the upload of slow.bin") == (0, "")


def test_a_size_that_stays_but_a_time_that_moves_counts_as_moving(moving):
    """An overwritten file of the same size: the size stays, its change time does not."""
    assert moving([100] * 10, "the upload of same.bin")[0] == 0


def test_a_check_that_fails_counts_as_nothing_moved():
    lines: list[str] = []

    def measure():
        raise OSError("Not connected to the cluster")
    with pytest.raises(stall.Stalled):
        stall.run(["bash", "-c", "exec sleep 120"], measure, "the upload of a.txt", every=0.05, log=lines.append)
    assert "Not connected to the cluster" in lines[0]


def test_a_check_that_hangs_does_not_hold_up_the_stop():
    def measure():  # a size check on a dead connection waits too
        time.sleep(120)
        return 1
    start = time.monotonic()
    with pytest.raises(stall.Stalled):
        stall.run(["bash", "-c", "exec sleep 120"], measure, "the upload of a.txt", every=0.05, log=lambda s: None)
    assert time.monotonic() - start < 40


def test_without_watch_a_quiet_program_runs_to_its_end():
    assert stall.run(["bash", "-c", "sleep 1"], lambda: 0, "a download", every=0.05, watch=False)[0] == 0


def test_a_failure_of_its_own_is_not_called_a_stall():
    code, err = stall.run(["bash", "-c", "echo 'No space left' >&2; exit 1"], lambda: 0, "the upload of a", every=0.05)
    assert (code, err.strip()) == (1, "No space left")


def test_a_program_already_waited_for_is_not_killed_by_its_number(monkeypatch):
    proc = stall.popen(["bash", "-c", "exit 0"])
    proc.wait()
    sent = []
    monkeypatch.setattr(stall.os, "killpg", lambda *a: sent.append(a))  # the number may be another's by now
    stall.kill(proc)
    assert sent == []
