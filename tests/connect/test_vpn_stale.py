"""A sign-in left by an app that quit holds openconnect's browser port: the next one ends it first, and only it."""

import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from hpc_hub.connect import vpn
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.paths import runtime_dir

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no sign-in window of HPC Hub's on Windows")


@pytest.fixture
def waiting(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    ps = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "openconnect", "--authenticate",
                            "--external-browser", "/x/bin/hpc-hub-sso"], start_new_session=True) for _ in range(2)]
    yield ps
    for p in ps:
        p.kill()
        p.wait()


def test_only_the_sign_in_that_was_noted_is_ended(waiting):
    ours, other = waiting
    note = vpn._note_sign_in(ours.pid)
    vpn.end_stale_sign_ins()
    assert ours.wait(timeout=5) != 0 and other.poll() is None and not note.exists()


def test_a_noted_number_used_again_is_left_alone(waiting):
    note = vpn._note_sign_in(waiting[0].pid)
    note.write_text(note.read_text() + "1")
    vpn.end_stale_sign_ins()
    time.sleep(0.5)
    assert waiting[0].poll() is None and not note.exists()


LOOK = vpn._sign_ins  # the real one: a test gets one that finds none (conftest.py)
SIGN_IN = ["--authenticate", "--protocol", "anyconnect", "--external-browser", "/x/bin/hpc-hub-sso", "vpn.example.edu"]
STARTS = ("import subprocess, sys; n = subprocess.DEVNULL; "
          "print(subprocess.Popen(sys.argv[1:], start_new_session=True, stdin=n, stdout=n, stderr=n).pid)")


def _runs(pid) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return state[:1] not in ("", "Z")


@pytest.fixture
def unnoted(tmp_path, monkeypatch):
    """A sign-in without a note (an earlier HPC Hub's) whose app has gone. Only the test's own are looked at."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    program = tmp_path / "openconnect"
    program.write_text("#!/bin/sh\nsleep 60\nexit 0\n")
    program.chmod(0o755)
    pid = int(subprocess.run([sys.executable, "-c", STARTS, str(program), *SIGN_IN], capture_output=True, text=True,
                             check=True).stdout)
    mine = {pid}
    monkeypatch.setattr(vpn, "_sign_ins", lambda: [x for x in LOOK() if x[0] in mine])
    for _ in range(100):
        if found := vpn._sign_ins():
            break
        time.sleep(0.05)
    monkeypatch.setattr(vpn, "_adopts", lambda parent: parent == found[0][1])  # a job's own first program, here
    yield pid, program, mine
    if _runs(pid):
        os.killpg(pid, signal.SIGKILL)


def test_a_sign_in_without_a_note_whose_app_has_gone_is_ended(unnoted, capsys):
    pid, _, _ = unnoted
    assert vpn.end_stale_sign_ins() == []
    for _ in range(100):
        if not _runs(pid):
            break
        time.sleep(0.05)
    assert not _runs(pid) and f"(program {pid})" in capsys.readouterr().err


def test_a_sign_in_of_an_app_that_runs_goes_on_and_is_said(unnoted, capsys):
    _, program, mine = unnoted
    p = subprocess.Popen([str(program), *SIGN_IN], start_new_session=True, stdout=subprocess.DEVNULL)
    mine.add(p.pid)
    try:
        for _ in range(100):
            if len(vpn._sign_ins()) == 2:
                break
            time.sleep(0.05)
        assert vpn.end_stale_sign_ins() == [p.pid] and p.poll() is None
        assert f"another sign-in still waits (program {p.pid})" in capsys.readouterr().err
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()


def test_a_sign_ins_number_used_again_meanwhile_is_left_alone(unnoted, monkeypatch):
    pid, _, _ = unnoted
    monkeypatch.setattr(vpn, "_sign_ins", lambda: [(pid, vpn_parent(pid), "another start")])
    vpn.end_stale_sign_ins()
    time.sleep(0.5)
    assert _runs(pid)


def test_a_sign_in_of_another_user_is_not_looked_at(unnoted, monkeypatch):
    pid, _, _ = unnoted
    assert pid in [x[0] for x in LOOK()]
    monkeypatch.setattr(vpn.os, "getuid", lambda: 1)
    assert pid not in [x[0] for x in LOOK()]


def vpn_parent(pid) -> int:
    return int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout)


@pytest.mark.parametrize("line,ours", [
    ("openconnect --authenticate --protocol anyconnect --external-browser /x/hpc-hub-sso vpn.example.edu", True),
    ("/usr/sbin/openconnect --authenticate --external-browser /x/hpc-hub-sso v", True),
    ("/bin/sh /usr/local/bin/openconnect --authenticate --external-browser /x/hpc-hub-sso v", True),
    ("openconnect --authenticate vpn.example.edu", False),  # one you started yourself
    ("openconnect --cookie-on-stdin v", False),
    ("vim notes about openconnect --authenticate and hpc-hub-sso", False),
])
def test_which_command_lines_are_sign_ins(line, ours):
    assert bool(vpn.SIGN_IN_LINE.match(line)) == ours


def test_what_adopts_a_program():
    assert vpn._adopts(1) and not vpn._adopts(os.getpid())


def test_the_card_says_that_another_sign_in_holds_the_port(monkeypatch, tmp_path):
    program = tmp_path / "openconnect"
    program.write_text("#!/bin/sh\necho 'Failed to bind: Address already in use' >&2\nexit 1\n")
    program.chmod(0o755)
    monkeypatch.setattr(vpn, "end_stale_sign_ins", lambda: [4242])
    v = vpn.Vpn(ClusterConfig(id="c", name="C", host="h.example.edu"), print)
    v.cfg.vpn.gateway = "vpn.example.edu"
    v.openconnect = str(program)
    with pytest.raises(vpn.VpnError, match="Another VPN sign-in still waits on this computer .program 4242"):
        v.authenticate("jdoe", "x", lambda q: None, lambda: None)


def test_the_boot_is_in_a_sign_ins_note():
    boot = "/proc/sys/kernel/random/boot_id"
    if not os.path.exists(boot):
        pytest.skip("the boot is told by /proc")
    with open(boot) as f:
        assert vpn._began(os.getpid()).split()[0] == f.read().strip()


def test_any_fault_ends_the_program_before_its_note_goes(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    pids = []

    def answer(question):
        pids.extend(int(p.name[len(vpn.SIGN_IN):]) for p in runtime_dir().glob(f"{vpn.SIGN_IN}*"))
        raise RuntimeError("no window")
    asks = "import sys, time; print('Password:', end='', file=sys.stderr, flush=True); time.sleep(60)"
    with pytest.raises(RuntimeError, match="no window"):
        vpn.run_interactive([sys.executable, "-c", asks], answer, print, with_window=True)
    assert len(pids) == 1 and not _runs(pids[0]) and not list(runtime_dir().glob(f"{vpn.SIGN_IN}*"))


def test_a_sign_in_is_noted_while_it_waits(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    stop, notes = threading.Event(), []

    def look():
        for _ in range(100):
            if seen := list(runtime_dir().glob(f"{vpn.SIGN_IN}*")):
                notes.extend(p.read_text() for p in seen)
                break
            time.sleep(0.05)
        stop.set()
    threading.Thread(target=look, daemon=True).start()
    with pytest.raises(vpn.VpnError):
        vpn.run_interactive([sys.executable, "-c", "import time; time.sleep(60)"], lambda q: None, print,
                            cancelled=stop.is_set, with_window=True)
    assert len(notes) == 1 and notes[0] and not list(runtime_dir().glob(f"{vpn.SIGN_IN}*"))
