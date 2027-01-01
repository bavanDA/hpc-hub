"""The engine from end to end, as its user has it: the real command in a terminal, the engine it starts, and an SSH
server with a password and Duo (tests/fake_sshd.py) on 127.0.0.1."""

import os
import secrets
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

if not sys.platform.startswith("linux"):
    pytest.skip("the engine is for Linux servers", allow_module_level=True)

import resource  # noqa: E402 - not on Windows

from hpc_hub.engine import client, place, serve  # noqa: E402
from tests import fake_sshd  # noqa: E402
from tests.engine.helpers import ROOT, Server  # noqa: E402
from tests.helpers import until  # noqa: E402

PASSWORD = "horse-" + secrets.token_hex(8)  # of this run, so what is found with it is from this run


@pytest.fixture
def server(sshd, tmp_path, monkeypatch):
    monkeypatch.setattr(fake_sshd, "PASSWORD", PASSWORD)
    made = Server(tmp_path / "h", sshd.port)
    yield made
    made.ends()


def connected(server) -> None:
    who = server.signs_in(PASSWORD)
    who.sees("Connected to Wulver (NJIT).")
    assert who.leaves() == 0, who.seen


def test_sign_in_close_the_terminal_run_and_disconnect(server, sshd):
    who = server.signs_in(PASSWORD)
    who.sees("Approve the Duo push on your phone")
    who.sees("Connected to Wulver (NJIT).")
    who.closes_the_terminal()
    assert sshd.duo == [["1"]] and sshd.users == ["jdoe"]
    assert PASSWORD not in who.seen

    got = server("run", "wulver", "echo out; echo err >&2; exit 7")  # one word: a shell line
    assert (got.stdout, got.stderr, got.returncode) == ("out\n", "err\n", 7)
    got = server("run", "wulver", "--", "printf", "%s|", "a b", "$HOME", "it's")  # more: each word as typed
    assert (got.stdout, got.returncode) == ("a b|$HOME|it's|", 0)

    assert server.wulver()["connected"] and server("status", "wulver").returncode == 0
    assert server("disconnect", "wulver").returncode == 0
    assert not server.wulver()["connected"] and server("status", "wulver").returncode == 3
    late = server("run", "wulver", "true")
    assert late.returncode == 253 and "safe to run it again" in late.stderr
    assert "hpc-hub-engine connect wulver" in late.stderr
    assert len(sshd.duo) == 1  # nothing but the person's connect ever sent a push


def test_the_password_is_nowhere(server):
    connected(server)
    server("run", "wulver", "true")
    assert server.files_with(PASSWORD) == []
    assert PASSWORD not in server("status", "--json").stdout + server("log", "wulver").stdout + server("log").stdout
    pid = server.status()["engine"]["pid"]
    if os.getuid():  # root may read any program's memory
        with pytest.raises(PermissionError):  # closed to other programs of the same user
            Path(f"/proc/{pid}/environ").read_bytes()


def test_the_engine_holds_the_login_itself_whatever_the_environment_says(server, sshd):
    """No keeper and no OpenSSH socket, which other programs of the same user could use: with the engine, all of it
    ends."""
    server.env.update(HPC_HUB_SSH="openssh", HPC_HUB_SSH_PERSIST="1")
    connected(server)
    assert server("run", "wulver", "echo on").stdout == "on\n"
    pid = server.status()["engine"]["pid"]
    limits = Path(f"/proc/{pid}/limits").read_text()
    assert [x.split()[4:6] for x in limits.splitlines() if x.startswith("Max core file size")] == [["0", "0"]]
    assert "Umask:\t0077\n" in Path(f"/proc/{pid}/status").read_text()
    assert Path(f"/proc/{pid}/task/{pid}/children").read_text() == ""
    assert until(lambda: len([c for c in sshd.conns if not c.is_closed()]) == 1)  # the look at its key has ended
    conns = [c for c in sshd.conns if not c.is_closed()]
    os.kill(pid, signal.SIGKILL)
    assert until(conns[0].is_closed)


RECORD = """import os, sys
def note(event, args):
    if event == "socket.bind":
        with open(os.environ["BINDS"], "a") as f:
            f.write(repr(args[1]) + "\\n")
sys.addaudithook(note)
"""


@pytest.mark.skipif("HPCHUB_TEST_ENGINE" in os.environ, reason="the frozen program loads no sitecustomize")
def test_the_engine_opens_no_port_and_its_socket_is_private(server, tmp_path):
    (tmp_path / "hook").mkdir()  # each address that a Python of this server binds a socket to
    (tmp_path / "hook" / "sitecustomize.py").write_text(RECORD)
    server.env["PYTHONPATH"] += f":{tmp_path / 'hook'}"
    server.env["BINDS"] = str(tmp_path / "binds")
    connected(server)
    assert server("run", "wulver", "echo on").stdout == "on\n"
    folder = server.run_dir / "hpc-hub"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((folder / "engine.sock").stat().st_mode) == 0o600
    bound = (tmp_path / "binds").read_text().splitlines()
    assert repr(str(folder / "engine.sock")) in bound  # the control: the engine's own is seen
    assert all(address.startswith("'/") for address in bound), bound  # a port would be a pair


def test_a_wrong_password_is_tried_once(server, sshd):
    who = server.signs_in("not-it-at-all")
    who.sees("didn't accept the password for jdoe")
    assert who.leaves() == 1 and sshd.duo == []
    assert not server.wulver()["connected"]
    who = server.person("connect", "wulver")  # the name is kept, the password isn't
    who.sees("Password for jdoe on Wulver (NJIT):")
    who.types(PASSWORD)
    who.sees("Connected to")


def test_closing_the_terminal_during_duo_stops_the_sign_in(server, sshd):
    sshd.unanswered = 1
    who = server.signs_in(PASSWORD)
    who.sees("Approve the Duo push on your phone")
    who.closes_the_terminal()
    end = time.monotonic() + 30
    while server.wulver()["state"] != "Disconnected":
        assert time.monotonic() < end, server.wulver()
        time.sleep(0.2)
    assert len(sshd.duo) == 1


def test_an_agent_cannot_sign_in_and_starts_nothing(server):
    got = server("connect", "wulver")
    assert got.returncode == 1 and "needs a person at a terminal" in got.stderr
    assert server.status() == {"engine": {"running": False}, "clusters": []}


def test_a_passcode_is_typed_without_being_shown(server, sshd):
    who = server.person("connect", "wulver", "--user", "jdoe", "--duo", "passcode")
    who.sees("(y/N)")
    who.types("y")
    who.sees("Password for jdoe")
    who.types(PASSWORD)
    who.sees("Code (not shown)")
    who.types("8315522")
    who.leaves()
    assert sshd.duo == [["8315522"]] and "8315522" not in who.seen
    assert server.files_with("8315522") == []


def test_remember_without_a_keyring_is_refused_before_anything_is_asked(server, sshd):
    who = server.person("connect", "wulver", "--user", "jdoe", "--remember")
    who.sees("no keyring")
    assert who.leaves() == 1 and "Password" not in who.seen and sshd.users == []


def test_a_command_that_takes_too_long(server):
    connected(server)
    got = server("run", "wulver", "--timeout", "5", "sleep 60")
    assert got.returncode == 124 and "didn't end in 5 seconds" in got.stderr and "check before" in got.stderr
    assert server("run", "wulver", "echo on").stdout == "on\n"


def test_a_restart_means_not_connected(server, sshd):
    connected(server)
    assert server("stop").returncode == 0
    assert server.status()["engine"] == {"running": False}
    server("forget", "sdsc")  # starts it again
    assert server.status()["engine"]["running"] and not server.wulver()["connected"]
    assert len(sshd.users) == 1


def test_a_closed_terminal_ends_no_engine_and_an_ended_one_leaves_no_socket(server, sshd):
    connected(server)
    pid, sock = server.status()["engine"]["pid"], server.run_dir / "hpc-hub" / "engine.sock"
    os.kill(pid, signal.SIGHUP)
    time.sleep(0.5)
    assert server("run", "wulver", "echo on").stdout == "on\n" and server.status()["engine"]["pid"] == pid
    conn = sshd.conns[-1]
    os.kill(pid, signal.SIGTERM)  # as systemd ends it
    assert until(conn.is_closed) and until(lambda: not sock.exists())


ENDS = """import sys, threading, time
from pathlib import Path
from hpc_hub.engine import calls, serve
from hpc_hub.engine.hub import EngineSession
how, marks = sys.argv[1], Path(sys.argv[2])
def mark(name):
    (marks / name).touch()
def disconnect(self):
    time.sleep(1)
    while how == "late" and not (marks.parent / "told").exists():  # the engine is there until the caller has its answer
        time.sleep(0.01)
    mark("disconnected")
    real_disconnect(self)
def until_it_ends():
    mark("begins")
    while not ended.is_set():
        time.sleep(0.01)
    time.sleep(1)
def for_connect(cfg):
    if how == "hangs":
        mark("begins")
        threading.Event().wait()
    if how == "late":
        until_it_ends()
    return real_logins(cfg)
def connect(self, *logins):
    if how == "begins":
        until_it_ends()
    real_connect(self, *logins)
def sign_in(self, *logins):
    mark("signs-in")
    if how == "ignores":
        mark("begins")
        threading.Event().wait()
    self._cancel.wait()
    mark("cancelled")
def made(hub, end):
    global ended
    ended = end
    return Calls(hub, end)
real_disconnect, EngineSession._disconnect = EngineSession._disconnect, disconnect
Calls, calls.Calls = calls.Calls, made
if how != "idle":
    real_logins, calls.logins.for_connect = calls.logins.for_connect, for_connect
    real_connect, EngineSession.connect = EngineSession.connect, connect
    EngineSession._connect = sign_in
if how in ("hangs", "late"):
    serve.GATE = 0.3
serve.SIGN_IN = 2
serve.main()
"""


@pytest.mark.parametrize("how,left", [
    ("idle", ["disconnected"]),  # it waits until each connection is closed
    ("begins", ["begins", "cancelled", "disconnected", "signs-in"]),  # a sign-in that has just begun is one of them
    ("ignores", ["begins", "disconnected", "signs-in"]),  # also when it doesn't end: its VPN is logged out
    ("late", ["begins", "disconnected"]),  # a keyring that answers now begins no sign-in, and sends no push
    ("hangs", ["begins", "disconnected"])])  # a keyring that never answers keeps no VPN from its log-out
def test_an_engine_that_ends_closes_everything_first(server, tmp_path, monkeypatch, how, left):
    marks, sock, told = tmp_path / "marks", server.run_dir / "hpc-hub" / "engine.sock", []
    marks.mkdir()
    monkeypatch.setattr(place, "socket_path", lambda: sock)

    def signs_in():
        try:
            client.call("connect", {"cluster": "wulver", "user": "jdoe"})
        except client.EngineError as e:
            told.append(str(e))
            (tmp_path / "told").touch()
    with subprocess.Popen([sys.executable, "-c", ENDS, how, str(marks)], env=server.env, cwd=ROOT) as engine:
        try:
            assert until(client.running, 60)
            person = threading.Thread(target=signs_in, daemon=True)
            if how != "idle":
                person.start()
                assert until((marks / "begins").exists, 60)
            engine.terminate()
            assert engine.wait(60) == 0
        finally:
            engine.kill()
    assert sorted(x.name for x in marks.iterdir()) == left
    if how != "idle":
        person.join(60)
        assert told and (how != "late" or "The engine is stopping" in told[0])


MOMENT = """import os, signal, sys, threading
from hpc_hub.engine import listen, serve
# the first signal comes while the main thread, on its way to sleep, holds the lock of an Event that it waits for
real, sent, main = threading.Condition.wait, [], threading.main_thread()
def wait(self, timeout=None):
    if threading.current_thread() is main and sys._getframe(2).f_code is serve.main.__code__:
        sent.append(1)
        os.kill(os.getpid(), signal.SIGTERM)
    return real(self, timeout)
threading.Condition.wait = wait
opens = listen.Listener.open
def opened(self):  # and one before it waits at all
    opens(self)
    if sys.argv[1] == "before":
        os.kill(os.getpid(), signal.SIGTERM)
    elif sys.argv[1] == "asleep":
        threading.Timer(1, os.kill, (os.getpid(), signal.SIGTERM)).start()
    elif sys.argv[1] == "unnoticed":  # as one that comes just before the main thread sleeps: nothing wakes it
        threading.Timer(1, lambda: signal.pthread_kill(threading.get_ident(), signal.SIGTERM)).start()
    print("open", flush=True)
listen.Listener.open = opened
serve.main()
"""


@pytest.mark.parametrize("when", ["before", "asleep", "unnoticed", "stop"])
def test_a_signal_ends_the_engine_whenever_it_comes(server, monkeypatch, when):
    monkeypatch.setattr(place, "socket_path", lambda: server.run_dir / "hpc-hub" / "engine.sock")
    with subprocess.Popen([sys.executable, "-c", MOMENT, when], env=server.env, cwd=ROOT, stdout=subprocess.PIPE,
                          text=True) as engine:
        try:
            assert engine.stdout.readline() == "open\n"
            if when == "stop":
                assert client.call("stop", wait=30) == {}
            assert engine.wait(40) == 0
        finally:
            engine.kill()


def test_the_service_gives_the_engine_the_time_it_takes_to_end():
    unit = (ROOT / "packaging" / "install-engine.sh").read_text()
    assert serve.GATE + serve.END + 5 <= int(unit.split("TimeoutStopSec=")[1].split()[0])
    assert serve.SIGN_IN + 15 + 5 < serve.END  # the SSH login and the VPN, each with its own limit (ssh_async.py)


def test_the_app_and_the_engine_never_hold_the_clusters_together(server):
    hold = "from hpc_hub.core import single; import time; print(single.take(), flush=True); time.sleep(60)"
    app = subprocess.Popen([sys.executable, "-c", hold], env=server.env, stdout=subprocess.PIPE, text=True)
    try:
        assert app.stdout.readline() == "True\n"
        got = server("forget", "wulver")
        assert got.returncode == 1 and "app or another engine runs on this computer" in got.stderr
    finally:
        app.kill()
        app.wait()
    assert server("forget", "wulver").returncode == 0
    blocked = ("from hpc_hub.api import hub; from hpc_hub.api.methods import app; h = hub.start(lambda *a: None); "
               "print(h.blocked, app.status(), flush=True); import os; os._exit(0)")
    out = subprocess.run([sys.executable, "-c", blocked], env=server.env, capture_output=True, text=True).stdout
    assert out.startswith("True") and "hpc-hub-engine stop" in out and "'here'" not in out


def test_a_request_that_makes_no_sense_ends_nothing(server):
    server("forget", "wulver")
    for line in (b"GET / HTTP/1.1\r\n", b"[]\n", b'{"do": ["x"]}\n', b'{"do": "run", "cluster": "wulver"}\n'):
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(str(server.run_dir / "hpc-hub" / "engine.sock"))
            s.sendall(line)
            s.shutdown(socket.SHUT_WR)
            s.settimeout(20)
            assert b"done" not in s.makefile("rb").read()
    assert server.status()["engine"]["running"]


def test_a_connection_that_breaks_during_a_command_is_no_never_sent(server, sshd, tmp_path):
    connected(server)
    did = tmp_path / "did"
    got = subprocess.Popen(server.command("run", "wulver", f"echo x >> {did}; sleep 30"), env=server.env, cwd=ROOT,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL)
    end = time.monotonic() + 30
    while not did.exists():
        assert time.monotonic() < end
        time.sleep(0.05)
    sshd.drop()
    _, err = got.communicate(timeout=60)
    assert got.returncode == 254 and "may have run" in err
    assert any(line.startswith("hpc-hub-engine: ") for line in err.splitlines()), err
    assert did.read_text() == "x\n"


def test_a_command_whose_output_the_engine_has_no_memory_for_is_no_never_sent(server, tmp_path):
    connected(server)
    pid, did, codes = server.status()["engine"]["pid"], tmp_path / "did", []
    rest = len(os.listdir(f"/proc/{pid}/task"))
    used = int(Path(f"/proc/{pid}/statm").read_text().split()[0]) * os.sysconf("SC_PAGE_SIZE")
    for n, left in enumerate((400, 100, 60), 1):  # MB. Zeros take six times their size in the answer
        until(lambda: len(os.listdir(f"/proc/{pid}/task")) <= rest)  # the thread before, which holds its output, ended
        resource.prlimit(pid, resource.RLIMIT_AS, (used + left * 2**20, resource.RLIM_INFINITY))
        got = server("run", "wulver", f"echo x >> {did}; head -c 9000000 /dev/zero; head -c 9000000 /dev/zero >&2")
        codes.append(got.returncode)
        assert did.read_text() == "x\n" * n and "not sent" not in got.stderr[-500:]
    resource.prlimit(pid, resource.RLIMIT_AS, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    assert codes[0] == 0 and 254 in codes and set(codes) == {0, 254}, codes
    assert server("run", "wulver", "echo ok").stdout == "ok\n"  # and the engine goes on


def test_output_that_cannot_be_written_is_no_exit_code_of_the_command(server):
    connected(server)
    with open("/dev/full", "w") as full:
        got = subprocess.run(server.command("run", "wulver", "echo hi"), env=server.env, cwd=ROOT, stdout=full,
                             stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL, timeout=90)
    assert got.returncode == 254 and "may have run" in got.stderr


def test_an_exit_code_of_the_commands_own_is_passed_on(server):
    connected(server)
    got = server("run", "wulver", "exit 255")
    assert (got.returncode, got.stderr) == (255, "")


def test_an_engine_that_ends_during_a_command_leaves_it_open_whether_it_ran(server, tmp_path):
    connected(server)
    pid = server.status()["engine"]["pid"]
    got = subprocess.Popen(server.command("run", "wulver", f"touch {tmp_path}/on; sleep 30"), env=server.env, cwd=ROOT,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL)
    assert until((tmp_path / "on").exists, 60)
    os.kill(pid, signal.SIGKILL)
    _, err = got.communicate(timeout=60)
    assert got.returncode == 254 and "may have run" in err


def test_two_commands_that_start_the_engine_start_one(server):
    """2026-12-25 review: a second connect was told to close an app that wasn't there, or a second engine waited for
    the lock and ran on after a stop."""
    both = [subprocess.Popen(server.command("forget", "wulver"), env=server.env, cwd=ROOT, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL) for _ in range(4)]
    for each in both:
        _, err = each.communicate(timeout=90)
        assert each.returncode == 0, err
    log = server("log", "-n", "9999").stdout
    assert log.count("engine: started") == 1
    assert server("stop").returncode == 0
    time.sleep(6)  # longer than a second engine waits for the lock
    assert not server.status()["engine"]["running"]


def test_output_into_a_program_that_stops_reading_ends_quietly(server):
    connected(server)
    line = " ".join(f"'{w}'" for w in server.command("run", "wulver", "seq 200000")) + " | head -1"
    got = subprocess.run(["bash", "-c", line], env=server.env, cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert (got.stdout, got.stderr) == ("1\n", "")


def test_a_cluster_that_takes_keys_only_is_left_out(server):
    (Path(server.env["XDG_CONFIG_HOME"]) / "hpc-hub" / "app.toml").write_text('[app]\nclusters = "wulver,yale"\n')
    who = server.person("connect", "yale")
    who.sees("takes SSH keys only")
    assert who.leaves() == 1
    assert "yale" not in {c["id"] for c in server.status()["clusters"]}


def test_the_terminal_that_gets_the_password_is_closed_to_others(server, sshd):
    sshd.unanswered = 1
    who = server.signs_in(PASSWORD)
    who.sees("Approve the Duo push on your phone")
    limits = Path(f"/proc/{who.proc.pid}/limits").read_text()
    assert [x.split()[4] for x in limits.splitlines() if x.startswith("Max core file size")] == ["0"]
    if os.getuid():
        with pytest.raises(PermissionError):
            Path(f"/proc/{who.proc.pid}/environ").read_bytes()
