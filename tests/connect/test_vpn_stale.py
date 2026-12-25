"""A sign-in left by an app that quit holds openconnect's browser port: the next one ends it first, and only it."""

import errno
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid

import pytest

from hpc_hub.connect import vpn
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.paths import runtime_dir

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no sign-in window of HPC Hub's on Windows")


MARK = f"stand-in-{uuid.uuid4().hex}"  # in the command lines of this run's sign-ins, and no real one's words


@pytest.fixture(autouse=True)
def _only_this_runs(monkeypatch, request):
    if request.node.originalname != "test_which_command_lines_are_sign_ins":
        monkeypatch.setattr(vpn, "SIGN_IN_LINE", re.compile(f".*{MARK}"))


@pytest.fixture
def waiting(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    ps = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", MARK], start_new_session=True)
          for _ in range(2)]
    yield ps
    for p in ps:
        p.kill()
        p.wait()


def left_by(note, number=None, since="a start"):
    """The note as an app wrote it that has gone, or as the app with this number and start did."""
    lines = note.read_text().split("\n")
    if number is None:
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        number = gone.pid
    note.write_text("\n".join([lines[0], str(number), since, *lines[3:]]))
    return note


def test_only_the_sign_in_that_was_noted_is_ended(waiting):
    ours, other = waiting
    note = left_by(vpn._note_sign_in(ours.pid))
    vpn.end_stale_sign_ins()
    assert ours.wait(timeout=5) != 0 and other.poll() is None and not note.exists()


def test_a_noted_number_used_again_is_left_alone(waiting):
    note = vpn._note_sign_in(waiting[0].pid)
    note.write_text(note.read_text().replace("\n", "1\n", 1))
    vpn.end_stale_sign_ins()
    time.sleep(0.5)
    assert waiting[0].poll() is None and not note.exists()


def test_the_sign_in_of_another_app_that_runs_goes_on_and_is_said(waiting, capsys):
    ours, app = waiting
    note = left_by(vpn._note_sign_in(ours.pid), app.pid, vpn._began(app.pid))
    assert vpn.end_stale_sign_ins() == [ours.pid]
    time.sleep(0.3)
    assert ours.poll() is None and note.exists()
    assert f"another sign-in still waits (program {ours.pid})" in capsys.readouterr().err


def test_an_apps_number_used_again_is_not_that_app(waiting):
    ours, other = waiting
    note = left_by(vpn._note_sign_in(ours.pid), other.pid)
    assert vpn.end_stale_sign_ins() == []
    assert ours.wait(timeout=5) != 0 and other.poll() is None and not note.exists()


def test_a_start_the_system_cant_tell_ends_nothing(waiting, monkeypatch):
    ours, app = waiting
    note = left_by(vpn._note_sign_in(ours.pid), app.pid, vpn._began(app.pid))
    monkeypatch.setattr(vpn, "_began", lambda pid: "")
    assert vpn.end_stale_sign_ins() == [ours.pid] and ours.poll() is None and note.exists()


def test_a_note_of_another_computer_is_left_alone(waiting):
    note = left_by(vpn._note_sign_in(waiting[0].pid))
    note.write_text(note.read_text().replace(socket.gethostname(), "another"))
    assert vpn.end_stale_sign_ins() == [] and waiting[0].poll() is None and note.exists()


@pytest.mark.parametrize("app_runs", [True, False])
def test_a_note_with_only_the_start_goes_by_the_programs_parent(waiting, monkeypatch, app_runs):
    """As an earlier HPC Hub wrote it."""
    ours = waiting[0]
    note = vpn._note_sign_in(ours.pid)
    note.write_text(vpn._began(ours.pid))
    monkeypatch.setattr(vpn, "_adopts", lambda parent: parent == os.getpid() and not app_runs)
    assert vpn.end_stale_sign_ins() == ([ours.pid] if app_runs else [])
    if app_runs:
        time.sleep(0.3)
        assert ours.poll() is None and note.exists()
    else:
        assert ours.wait(timeout=5) != 0 and not note.exists()


@pytest.mark.parametrize("given_up", [False, True])
def test_the_sign_in_of_another_cluster_goes_on_until_it_is_given_up(tmp_path, monkeypatch, given_up):
    """Two clusters in one HPC Hub: the second's look leaves the first's sign-in, unless that was cancelled."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    stop, seen, looked, result = threading.Event(), threading.Event(), threading.Event(), []

    def cancelled():  # given up, but its own loop hasn't come round to it yet
        if threading.current_thread() is first:
            seen.set()
            looked.wait(10)
            return stop.is_set()
        return given_up

    def sign_in():
        try:
            vpn.run_interactive([sys.executable, "-c", "import time; time.sleep(60)", MARK], lambda q: None, print,
                                cancelled=cancelled, with_window=True)
        except vpn.VpnError as e:
            result.append(e)
    first = threading.Thread(target=sign_in, daemon=True)
    first.start()
    assert seen.wait(10)
    [note] = runtime_dir().glob(f"{vpn.SIGN_IN}*")
    pid = int(note.name[len(vpn.SIGN_IN):])
    try:
        assert vpn.end_stale_sign_ins() == ([] if given_up else [pid])
        for _ in range(100 if given_up else 10):
            if not _runs(pid):
                break
            time.sleep(0.05)
        assert _runs(pid) != given_up and note.exists() != given_up
    finally:
        stop.set()
        looked.set()
        first.join(10)
    assert result and not _runs(pid) and pid not in vpn._waiting


LOOK = vpn._sign_ins  # the real one: a test gets one that finds none (conftest.py)
STARTS = ("import subprocess, sys; n = subprocess.DEVNULL; "
          "print(subprocess.Popen(sys.argv[1:], start_new_session=True, stdin=n, stdout=n, stderr=n).pid)")


def _runs(pid) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return state[:1] not in ("", "Z")


@pytest.fixture
def unnoted(tmp_path, monkeypatch):
    """A sign-in without a note (an earlier HPC Hub's) whose app has gone. Only the test's own are looked at."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    program = tmp_path / "waits"
    program.write_text("#!/bin/sh\nsleep 60\nexit 0\n")
    program.chmod(0o755)
    pid = int(subprocess.run([sys.executable, "-c", STARTS, str(program), MARK], capture_output=True, text=True,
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
    p = subprocess.Popen([str(program), MARK], start_new_session=True, stdout=subprocess.DEVNULL)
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
    ("/usr/sbin/openconnect --authenticate --external-browser /x/bin/hpc-hub-askpass v", True),  # the server engine's
    ("openconnect --authenticate vpn.example.edu", False),  # one you started yourself
    ("openconnect --cookie-on-stdin v", False),
    ("vim notes about openconnect --authenticate and hpc-hub-sso", False),
])
def test_which_command_lines_are_sign_ins(line, ours):
    assert bool(vpn.SIGN_IN_LINE.match(line)) == ours


@pytest.mark.parametrize("more,found", [(0, True), (1, False)])
def test_a_sign_in_of_another_person_is_never_looked_at(monkeypatch, more, found):
    line = f"{os.getpid()} 1 {os.getuid() + more} S openconnect --authenticate {MARK}\n"
    monkeypatch.setattr(vpn.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, line, ""))
    assert bool(LOOK()) is found


@pytest.mark.parametrize("helper", ["SSO_BIN", "ASKPASS_BIN"])
def test_a_sign_in_of_a_killed_program_is_ended_whichever_helper_it_used(tmp_path, monkeypatch, helper):
    """The app's window, or the engine's link: a kill leaves openconnect waiting, and its port taken."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    program = tmp_path / "openconnect"
    program.write_text(f"#!/bin/sh\necho $$ > {tmp_path}/pid\nexec sleep 60\n")
    program.chmod(0o755)
    signs_in = f"""if True:
        from hpc_hub.connect import vpn
        from hpc_hub.core.config import ClusterConfig
        vpn.end_stale_sign_ins = lambda: []
        v = vpn.Vpn(ClusterConfig(id="c", name="C", host="127.0.0.1"), print)
        v.cfg.vpn.gateway = "127.0.0.1"
        v.openconnect, v.external_browser = {str(program)!r}, str(vpn.{helper})
        v.authenticate("jdoe", "x", lambda q: None, lambda: None)"""
    app = subprocess.Popen([sys.executable, "-c", signs_in], start_new_session=True)
    pid = 0
    try:
        for _ in range(200):
            if list(runtime_dir().glob(f"{vpn.SIGN_IN}*")) and (tmp_path / "pid").exists():
                break
            time.sleep(0.05)
        app.kill()
        app.wait()
        pid = int((tmp_path / "pid").read_text())
        assert _runs(pid)
        assert vpn.end_stale_sign_ins() == []
        for _ in range(100):
            if not _runs(pid):
                break
            time.sleep(0.05)
        assert not _runs(pid)
    finally:
        app.kill()
        if pid and _runs(pid):
            os.kill(pid, signal.SIGKILL)


def says(tmp_path, line: str) -> vpn.Vpn:
    """A VPN whose openconnect says this and fails."""
    program = tmp_path / "openconnect"
    program.write_text(f"#!/bin/sh\necho '{line}' >&2\necho 'Failed to complete authentication' >&2\nexit 1\n")
    program.chmod(0o755)
    v = vpn.Vpn(ClusterConfig(id="c", name="C", host="127.0.0.1"), print)
    v.cfg.vpn.gateway = "127.0.0.1"
    v.openconnect, v.external_browser = str(program), "/x/window"
    return v


PORT = "Failed to listen on local port 29786: "


@pytest.mark.parametrize("why,said", [("Address already in use", "another program uses it"),
                                      ("Cannot assign requested address", "IPv6 is off here"),
                                      ("Address family not supported by protocol", "IPv6 is off here"),
                                      ("Permission denied", "port 29786: Permission denied")])
def test_a_port_that_cant_be_had_is_told_with_its_reason(monkeypatch, tmp_path, why, said):
    monkeypatch.setattr(vpn, "end_stale_sign_ins", lambda: [])
    v = says(tmp_path, PORT + why)
    with pytest.raises(vpn.VpnError, match=said):
        v.authenticate("jdoe", "x", lambda q: None, lambda: None)
    told = []
    v.without_port = told.append  # the engine goes on without it
    with pytest.raises(vpn.NeedsWebLogin):
        v.authenticate("jdoe", "x", lambda q: None, lambda: None)
    assert told == [why]


@pytest.mark.parametrize("number,said", [(errno.EADDRINUSE, "another program uses it"),
                                         (errno.EADDRNOTAVAIL, "IPv6 is off here"),
                                         (errno.EAFNOSUPPORT, "IPv6 is off here"),
                                         (None, "port 29786: Adressen er i brug")])
def test_a_port_that_cant_be_had_is_told_in_any_language(monkeypatch, tmp_path, number, said):
    """openconnect's line as it is in Danish."""
    tried = []

    class Socket(socket.socket):
        def bind(self, address):
            tried.append(address)
            if number:
                raise OSError(number, os.strerror(number))
    monkeypatch.setattr(vpn, "end_stale_sign_ins", lambda: [])
    v = says(tmp_path, "Kunne ikke lytte til lokal port 29786: Adressen er i brug")
    monkeypatch.setattr(vpn.socket, "socket", Socket)
    with pytest.raises(vpn.VpnError, match=said):
        v.authenticate("jdoe", "x", lambda q: None, lambda: None)
    assert tried == [("::1", 29786)]
    if number == errno.EADDRINUSE:  # one of your own holds it
        monkeypatch.setattr(vpn, "end_stale_sign_ins", lambda: [4242])
        with pytest.raises(vpn.VpnError, match="program 4242"):
            v.authenticate("jdoe", "x", lambda q: None, lambda: None)


def test_the_sign_in_window_keeps_the_computers_language(monkeypatch, tmp_path):
    """openconnect starts it, so it gets openconnect's environment."""
    monkeypatch.setattr(vpn, "end_stale_sign_ins", lambda: [])
    v = says(tmp_path, "x")
    program = tmp_path / "openconnect"
    program.write_text(f'#!/bin/sh\necho "$LANG $LANGUAGE ${{LC_ALL-none}}" > {tmp_path}/language\nexit 1\n')
    with pytest.raises(vpn.VpnError):
        v.authenticate("jdoe", "x", lambda q: None, lambda: None,
                       env={"PATH": os.environ["PATH"], "LANG": "da_DK.UTF-8", "LANGUAGE": "da"})
    assert (tmp_path / "language").read_text() == "da_DK.UTF-8 da none\n"


def test_what_adopts_a_program():
    assert vpn._adopts(1) and not vpn._adopts(os.getpid())


def test_the_card_says_that_another_sign_in_holds_the_port(monkeypatch, tmp_path):
    program = tmp_path / "openconnect"
    program.write_text("#!/bin/sh\necho 'Failed to bind: Address already in use' >&2\nexit 1\n")
    program.chmod(0o755)
    monkeypatch.setattr(vpn, "end_stale_sign_ins", lambda: [4242])
    v = vpn.Vpn(ClusterConfig(id="c", name="C", host="h.example.edu"), print)
    v.cfg.vpn.gateway = "vpn.example.edu"
    v.openconnect, v.external_browser = str(program), "/x/window"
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
