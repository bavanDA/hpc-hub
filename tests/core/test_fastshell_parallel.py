import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from hpc_hub.core.fastshell import SLOTS, START, FastShell, FastShellError
from tests.helpers import counted_ps, until, when_all_are_here

# FastShell waits on a local ssh's pipes with selectors, which Windows only has for sockets; Windows signs in with
# asyncssh instead (core/ssh_async.py), whose shells reuse only fastshell's protocol, tested on its own.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="FastShell runs a local ssh; Windows uses asyncssh")


@pytest.fixture
def shell():
    sh = FastShell(["bash", "-c"])
    yield sh
    sh.close()


def test_a_command_gives_output_errors_and_code(shell):
    got = shell.run("echo out; echo err >&2; exit 3", 10)
    assert (got.returncode, got.stdout, got.stderr) == (3, "out\n", "err\n")


def test_commands_really_run_at_the_same_time(shell, tmp_path):
    with ThreadPoolExecutor(3) as pool:
        got = list(pool.map(lambda i: shell.run(when_all_are_here(tmp_path, 3, i), 20).stdout, range(3)))
    assert got == ["0\n", "1\n", "2\n"]


def test_big_outputs_at_once_stay_whole(shell):
    with ThreadPoolExecutor(SLOTS) as pool:
        got = list(pool.map(lambda c: shell.run(f"head -c 300000 /dev/zero | tr '\\0' {c}", 20).stdout, "abcdefgh"))
    assert got == [c * 300000 for c in "abcdefgh"]


def test_only_so_many_run_at_once(shell):
    start = time.monotonic()
    with ThreadPoolExecutor(SLOTS + 1) as pool:
        list(pool.map(lambda i: shell.run("sleep 0.5", 10), range(SLOTS + 1)))
    assert time.monotonic() - start >= 0.95


def test_a_shell_can_be_given_more_room(tmp_path):
    wide = FastShell(["bash", "-c"], slots=16)
    try:
        with ThreadPoolExecutor(16) as pool:  # with the usual number at a time none of them would end
            got = list(pool.map(lambda i: wide.run(when_all_are_here(tmp_path, 16, i), 30).stdout, range(16)))
    finally:
        wide.close()
    assert got == [f"{i}\n" for i in range(16)]


def test_a_slow_command_does_not_hold_up_the_others(shell, tmp_path):
    slow = threading.Thread(target=lambda: shell.run(f"touch {tmp_path}/runs; sleep 120", 150), daemon=True)
    slow.start()
    assert until((tmp_path / "runs").exists)
    start = time.monotonic()
    assert shell.run("echo quick", 60).stdout == "quick\n" and time.monotonic() - start < 40  # not the 120 s


def test_a_timeout_stops_only_that_command(shell, tmp_path):
    mark = tmp_path / "ran"
    end = time.monotonic() + 3.5
    with pytest.raises(subprocess.TimeoutExpired):
        shell.run(f"sleep 3; touch {mark}", 0.2)
    assert shell.alive and shell.run("echo still here", 15).stdout == "still here\n"
    time.sleep(max(0.5, end - time.monotonic()))
    assert not mark.exists()


def test_a_command_that_is_stopped_never_gets_to_its_next_step(shell, tmp_path):
    """Its children end one after another: when the one it waits for ended first, it went on until its own turn."""
    mark = tmp_path / "ran"
    with pytest.raises(subprocess.TimeoutExpired):
        shell.run(f"sleep 30 & a=$!; for i in 1 2 3 4 5 6; do sleep 30 & done; wait $a; touch {mark}", 1)
    assert shell.run("echo still here", 15).stdout == "still here\n"
    time.sleep(1)
    assert not mark.exists()


@pytest.fixture
def looks(tmp_path, monkeypatch):
    return counted_ps(tmp_path, monkeypatch)


def test_stopping_many_programs_holds_nobody_up(looks, shell, tmp_path):
    """One look at the list of programs for all of them, not one for each: 200 took 24 seconds."""
    pids = tmp_path / "pids"
    with pytest.raises(subprocess.TimeoutExpired):
        shell.run(f"for i in $(seq 150); do sleep 180 & echo $! >> {pids}; done; (sleep 181; echo no) | cat; wait", 8)
    assert shell.run("echo still here", 60).stdout == "still here\n"
    assert 0 < looks() <= 40  # 20 rounds at the most for each stop
    numbers = pids.read_text().split()
    assert len(numbers) == 150
    end = time.monotonic() + 30
    while left := [s for s in subprocess.run(["ps", "-o", "stat=", "-p", ",".join(numbers)], capture_output=True,
                                             text=True).stdout.split() if not s.startswith("Z")]:
        assert time.monotonic() < end, left
        time.sleep(0.1)


@pytest.mark.parametrize("listed", ["$((900000 + hh_i)) 4242", "11 4242; echo 10 11; echo 11 10"],
                         ids=["always a new one", "a circle"])
def test_a_stop_ends_whatever_the_list_of_programs_says(listed):
    """Root's programs (sudo) can't be held and start others for ever: the shell answered nothing meanwhile."""
    fake = f"kill() {{ :; }}; ps() {{ echo {listed}; }}; "
    got = subprocess.run(["bash", "-c", f"{fake}{START}stop 4242; echo $hh_i"], capture_output=True, text=True,
                         timeout=20)
    assert int(got.stdout.split()[-1]) == (21 if "hh_i" in listed else 2)


def test_the_lock_is_free_after_a_timeout(shell):
    with pytest.raises(subprocess.TimeoutExpired):
        shell.run("sleep 120", 0.2)
    time.sleep(0.3)
    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(lambda i: shell.run(f"echo {i}", 30).stdout, range(3))) == ["0\n", "1\n", "2\n"]


def test_when_the_shell_dies_waiting_commands_are_told(shell, tmp_path):
    with ThreadPoolExecutor(2) as pool:
        waiting = pool.submit(shell.run, f"touch {tmp_path}/runs; sleep 120", 150)
        assert until((tmp_path / "runs").exists)
        shell.close()
        with pytest.raises(FastShellError) as e:
            waiting.result(30)
    assert e.value.sent and not shell.alive


def test_a_closed_shell_says_nothing_was_sent(shell):
    shell.close()
    time.sleep(0.1)
    with pytest.raises(FastShellError) as e:
        shell.run("echo x", 2)
    assert not e.value.sent
