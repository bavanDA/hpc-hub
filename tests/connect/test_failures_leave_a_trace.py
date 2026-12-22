"""2026-12-06, owner: "silent is bad, log or show an error whenever something bad happens", and the app must not
crash. A Windows tester's VPN and SSH kept dropping and nothing said why. The first pass (test_no_silent_failures.py)
covered the main connection paths; these are the rest of connect/: an error that ended a worker thread (so a card
stayed at Disconnecting, or a node request never answered), an outside program that isn't there or hangs, and a
note of the VPN from before that can't be read (so it isn't picked up, and the next Connect starts a second one).
Each fails without its fix. Everything is a stand-in: no real cluster, VPN or Chrome."""

import hashlib
import json
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from hpc_hub.compute import salloc, slurm
from hpc_hub.connect import askpass_server, vpn, vpn_android, vpn_helper, vpn_local, vpn_sleeps
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.connect.vpn import VpnError
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.paths import runtime_dir


@pytest.fixture(autouse=True)
def nothing_said_yet(monkeypatch):
    """What was said once is kept for the process: a run of these tests before in the same process (mutmut runs
    them twice in one, its stats and then its clean run) had said it already, and the next saw it said 0 times."""
    monkeypatch.setattr(vpn_android, "_said_note", set())
    monkeypatch.setattr(vpn_android, "_said_gone", set())
    monkeypatch.setattr(vpn_local, "_copy_failed", set())


class Listener:
    def __init__(self):
        self.lines: list[str] = []

    def state_changed(self, s):
        pass

    def log(self, s, line):
        self.lines.append(line)


def session() -> tuple[ClusterSession, Listener]:
    listener = Listener()
    return ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), None, listener), listener


class BrokenSsh:
    """An SSH login whose end fails (a control socket that can't be removed, asyncssh's loop gone)."""

    work_node = ""

    def stop(self):
        raise OSError("control socket busy")


# -- worker threads that ended, leaving a card or a caller waiting ---------------------------------------------

def test_disconnect_ends_even_when_ending_the_ssh_login_fails():
    """The disconnect thread ended at ssh.stop(): the card stayed at Disconnecting, and on_done (connect the other
    cluster, when switching VPNs) never ran."""
    s, said = session()
    s.state, s.ssh = State.CONNECTED, BrokenSsh()
    done = threading.Event()
    s.disconnect(on_done=done.set)
    assert done.wait(5)
    assert s.state == State.DISCONNECTED and s.ssh is None
    assert "Ending the SSH login failed: OSError: control socket busy" in said.lines


def test_a_failed_connect_ends_even_when_ending_the_ssh_login_fails():
    s, said = session()
    s.state, s.ssh = State.SIGNING_IN, BrokenSsh()
    s._fail("Permission denied")
    assert s.state == State.ERROR and s.detail == "Permission denied"
    assert "Ending the SSH login failed: OSError: control socket busy" in said.lines


def test_a_node_request_that_breaks_says_why_on_the_card(monkeypatch):
    """An error _allocate_safely didn't expect ended its thread: the card said nothing, and a node never came."""
    def broken(ssh):
        raise RuntimeError("squeue printed something odd")

    monkeypatch.setattr(slurm, "running_jobs", broken)
    s, said = session()
    s.state, s.ssh = State.CONNECTED, SimpleNamespace(work_node="")
    s.request_node()
    s._thread.join(5)
    assert s.state == State.CONNECTED and "squeue printed something odd" in str(s.detail)
    assert any("Traceback" in line for line in said.lines)


def test_whoever_waits_for_a_node_gets_an_answer_when_checking_it_breaks(monkeypatch):
    """ensure_node's thread ended before on_done: an agent's tab (tools._node) waited for good."""
    s, said = session()
    s.state, s.ssh = State.CONNECTED, SimpleNamespace(work_node="")

    def broken():
        raise RuntimeError("Slurm went away")

    monkeypatch.setattr(s, "check_node", broken)
    got: list = []
    done = threading.Event()
    s.ensure_node(lambda a: (got.append(a), done.set()))
    assert done.wait(5)
    assert got == [None]
    assert any("Slurm went away" in line for line in said.lines)


def test_a_new_node_that_breaks_still_answers(monkeypatch):
    def broken(*a, **k):
        raise KeyError("JobId")

    monkeypatch.setattr(salloc, "allocate", broken)
    s, said = session()
    s.state, s.ssh = State.CONNECTED, SimpleNamespace(work_node="")
    monkeypatch.setattr(s, "fit", lambda profile: profile)
    got: list = []
    done = threading.Event()
    s.extra_node("hpc-hub-claude", lambda a, why: (got.append((a, why)), done.set()))
    assert done.wait(5)
    assert got[0][0] is None and "JobId" in str(got[0][1])


# -- the VPN from before ---------------------------------------------------------------------------------------

def test_a_vpn_note_that_cant_be_read_says_why_once(capsys, monkeypatch):
    """Unread, the VPN from before isn't picked up, and Connect starts a second one: the owner's rule is that HPC
    Hub's VPN outlives the window and is reused. Said once, not at every 30 s check."""
    monkeypatch.setattr(vpn_android, "_said_note", set())  # nothing said yet, whatever ran before in this process
    note = runtime_dir() / "vpn-garbled.json"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("{not json")
    try:
        assert vpn_android._read_state("garbled") is None
        assert vpn_android._read_state("garbled") is None
    finally:
        note.unlink()
    err = capsys.readouterr().err
    assert err.count("vpn: garbled: the note of its VPN (vpn-garbled.json) couldn't be read") == 1
    assert "JSONDecodeError" in err


def test_a_vpn_note_without_pid_and_port_says_so(capsys, monkeypatch):
    monkeypatch.setattr(vpn_android, "_said_note", set())  # nothing said yet, whatever ran before in this process
    note = runtime_dir() / "vpn-halfway.json"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(json.dumps(["not", "a", "note"]))
    try:
        assert vpn_android._read_state("halfway") is None  # a list: .get broke on it before
    finally:
        note.unlink()
    assert "the note of its VPN (vpn-halfway.json) has no pid and port" in capsys.readouterr().err


def test_no_note_is_no_vpn_from_before_and_says_nothing(capsys):
    assert vpn_android._read_state("never-connected") is None
    assert "vpn" not in capsys.readouterr().err


def test_measuring_one_vpn_after_a_sleep_failing_doesnt_stop_the_others(monkeypatch):
    """The timer's thread ended at the first cluster whose result couldn't be noted: the rest went unmeasured."""
    monkeypatch.setattr(vpn_local, "is_local", lambda v: True)
    monkeypatch.setattr(vpn_android, "_read_state", lambda cluster: {"pid": 42, "port": 1})
    monkeypatch.setattr(vpn_android, "ssh_answers", lambda port: True)

    def note(cluster, slept, kept, why=""):
        if cluster == "a":
            raise OSError("disk full")

    monkeypatch.setattr(vpn_sleeps, "note", note)
    monkeypatch.setattr(vpn_sleeps, "limit", lambda cluster: (60, None))
    logs: dict[str, list[str]] = {"a": [], "b": []}

    def a_session(cid):
        return SimpleNamespace(cfg=SimpleNamespace(id=cid, vpn=SimpleNamespace(enabled=True)), vpn_used=True,
                               vpn=SimpleNamespace(_running=lambda pid: True), _log=logs[cid].append)

    vpn_sleeps.after_wake([a_session("a"), a_session("b")], 3600, later=lambda wait, fn: fn())
    assert logs["a"] == ["Measuring the VPN after a sleep failed: OSError: disk full"]
    assert logs["b"] and logs["b"][0].startswith("VPN after a sleep of 60 min: the gateway kept the session")


# -- outside programs ------------------------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform == "win32", reason="no pkill on Windows: the next test")
def test_signing_in_without_pkill_goes_on_and_says_why(monkeypatch, capsys):
    """A Linux without pkill (procps not installed): FileNotFoundError ended the VPN sign-in before it began."""
    def missing(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "pkill")

    monkeypatch.setattr(vpn.subprocess, "run", missing)
    vpn.end_stale_sign_ins()
    assert "vpn: sign-ins left waiting couldn't be ended (pkill: FileNotFoundError" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "win32", reason="no pkill on Windows: the next test")
def test_a_pkill_that_hangs_is_given_up(monkeypatch, capsys):
    def hangs(argv, **k):
        assert k.get("timeout")  # before: no timeout, so a hung pkill held the sign-in for good
        raise subprocess.TimeoutExpired(argv, k["timeout"])

    monkeypatch.setattr(vpn.subprocess, "run", hangs)
    vpn.end_stale_sign_ins()
    assert "TimeoutExpired" in capsys.readouterr().err


def test_windows_whoami_that_hangs_is_a_vpn_error_that_says_why(monkeypatch, capsys):
    def hangs(argv, **k):
        raise subprocess.TimeoutExpired(argv, k["timeout"])

    monkeypatch.setattr(vpn_helper, "WINDOWS", True)
    monkeypatch.setattr(vpn_helper.subprocess, "run", hangs)
    with pytest.raises(VpnError):
        vpn_helper._user_id()
    assert "vpn: whoami couldn't say who you are: TimeoutExpired" in capsys.readouterr().err


def test_an_answer_to_a_program_that_ended_on_windows_doesnt_hide_its_own_reason(monkeypatch):
    """Windows says EINVAL, not BrokenPipeError, when the VPN program ended before its answer was written: that
    OSError went up instead of the program's exit code and its last words."""
    real = subprocess.Popen

    class ClosedPipe:
        def write(self, data):
            raise OSError(22, "Invalid argument")

        def flush(self):
            pass

    def popen(*a, **k):
        proc = real(*a, **k)
        proc.stdin.close()
        proc.stdin = ClosedPipe()
        return proc

    monkeypatch.setattr(vpn.subprocess, "Popen", popen)
    script = "import sys, time; sys.stderr.write('Password:'); sys.stderr.flush(); time.sleep(0.6); sys.exit(3)"
    said: list[str] = []
    code, out, err = vpn.run_interactive([sys.executable, "-c", script], lambda prompt: "x", said.append, timeout=20)
    assert code == 3


# -- the sign-in questions' socket -----------------------------------------------------------------------------

def test_a_question_whose_answer_breaks_gets_no_and_says_why(capsys):
    """The handler's error ended the thread with no reply: ssh read nothing, and nothing said why."""
    server = askpass_server.AskpassServer("askpass-test.sock")
    server.start(tcp=True)
    try:
        def broken(prompt):
            raise RuntimeError("the window went away")

        token = server.register(broken)
        port = int(server.address.rsplit(":", 1)[1])
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            c.sendall(json.dumps({"token": token, "prompt": "Password:"}).encode() + b"\n")
            reply = c.makefile("rb").readline()
    finally:
        server.stop()
    assert json.loads(reply) == {"ok": False, "answer": ""}
    err = capsys.readouterr().err
    assert "askpass: answering a sign-in question failed" in err and "the window went away" in err


def test_vpn_helper_install_that_hangs_on_macos_says_why(monkeypatch, tmp_path, capsys):
    program = tmp_path / "hpc-hub-vpn-helper"
    program.write_text("")
    monkeypatch.setattr(vpn_helper, "WINDOWS", False)
    monkeypatch.setattr(vpn_helper, "helper_program", lambda: program)
    monkeypatch.setattr(vpn_helper, "bundle", lambda: tmp_path)
    monkeypatch.setattr(vpn_helper, "_user_id", lambda: "501")
    monkeypatch.setattr(vpn_helper, "HELPER_SHA256", hashlib.sha256(b"").hexdigest())

    class Hangs:
        returncode = None

        def __init__(self, argv, **k):
            pass

        def communicate(self, input=None, timeout=None):
            raise subprocess.TimeoutExpired("osascript", timeout)

    monkeypatch.setattr(vpn_helper.subprocess, "Popen", Hangs)
    monkeypatch.setattr(vpn_helper, "_waiting", None)
    started = time.monotonic()
    with pytest.raises(VpnError):
        vpn_helper.install(["vpn.example.edu"])
    assert time.monotonic() - started < 5
    assert "installing the VPN helper failed (exit code -1): TimeoutExpired" in capsys.readouterr().err


def test_on_windows_ending_stale_sign_ins_is_skipped_not_a_crash(monkeypatch):
    """Windows has no os.getuid (and no pkill): it raised AttributeError there (CI, 2026-12-06)."""
    monkeypatch.delattr(vpn.os, "getuid", raising=False)

    def never(*a, **k):
        raise AssertionError("pkill isn't run on Windows")

    monkeypatch.setattr(vpn.subprocess, "run", never)
    vpn.end_stale_sign_ins()
