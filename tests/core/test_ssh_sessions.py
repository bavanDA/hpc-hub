"""The closed login against OpenSSH's own server, whose sessions on one connection (MaxSessions) are all taken: what
the server really answers, and that each way to open a session waits for a free one and never runs a command twice."""

import asyncio
import getpass
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest

asyncssh = pytest.importorskip("asyncssh")

from hpc_hub.core import ssh, ssh_async, ssh_bridge, ssh_keeper, stall  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from hpc_hub.files import remote_fs  # noqa: E402

SSHD = next((p for p in ("/usr/sbin/sshd", "/usr/local/sbin/sshd") if os.path.exists(p)), "")
pytestmark = pytest.mark.skipif(not (sys.platform == "linux" and SSHD), reason="needs Linux's OpenSSH server (sshd)")
SESSIONS = 3


def children(pid: int) -> list[int]:
    """The programs pid started, and those they started in turn."""
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, check=True).stdout
    pairs = [tuple(map(int, line.split())) for line in out.splitlines()]
    found, new = [], [pid]
    while new:
        new = [p for p, parent in pairs if parent in new]
        found += new
    return found


def end(pids: list[int]) -> None:
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


@pytest.fixture
def server(tmp_path, monkeypatch):
    """This test's own sshd: its own keys and settings, a made-up home, ended by its number. (sshd, port)"""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("host", "me"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / name)], check=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (tmp_path / "conf").write_text(
        f"Port {port}\nListenAddress 127.0.0.1\nHostKey {tmp_path}/host\nAuthorizedKeysFile {tmp_path}/me.pub\n"
        "PidFile none\nStrictModes no\nUsePAM no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
        f"PermitUserRC no\nPrintMotd no\nSubsystem sftp internal-sftp\nMaxSessions {SESSIONS}\nSetEnv HOME={home}\n")
    with open(tmp_path / "log", "w") as log:
        p = subprocess.Popen([SSHD, "-D", "-e", "-f", str(tmp_path / "conf")], stderr=log, stdin=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                assert p.poll() is None, (tmp_path / "log").read_text()
                time.sleep(0.05)
        monkeypatch.setattr(ssh_async, "KNOWN_HOSTS", tmp_path / "known_hosts")
        monkeypatch.setattr(ssh_async, "SYSTEM_KNOWN_HOSTS", tmp_path / "none")
        monkeypatch.setattr(ssh_async, "OPTIONS", {"agent_path": None, "config": []})
        yield p, port
    finally:
        end([*children(p.pid), p.pid])
        p.wait(10)


@pytest.fixture
def full(server, tmp_path):
    """A login whose sessions are all taken. free(after) gives one back."""
    m = ssh_async.AsyncSshMaster(
        ClusterConfig(id="t", name="Test", host="127.0.0.1", port=server[1], ssh_key=str(tmp_path / "me")),
        getpass.getuser(), {}, lambda line: None)
    m.start(timeout=30)
    held = [ssh_async.call(m._conn.create_process("cat"), 30) for _ in range(SESSIONS)]
    m.free = lambda after=0.0: threading.Timer(after, lambda: ssh_async.soon(held.pop().stdin.write_eof)).start()
    yield m
    m.stop()


def test_what_the_server_answers_when_its_sessions_are_taken(full):
    with pytest.raises(asyncssh.ChannelOpenError) as e:
        ssh_async.call(full._conn.create_process("true"), 30)
    assert (e.value.code, e.value.reason) == (asyncssh.OPEN_CONNECT_FAILED, "open failed")
    assert ssh_async._refused(e.value) and full.alive()


def test_a_command_waits_for_a_free_session_and_runs_once(full, tmp_path):
    full.free(1)
    res = full._run_plain(f"echo ran >> {tmp_path}/ran; echo done", 30)
    assert (res.returncode, res.stdout) == (0, "done\n"), res.stderr
    assert (tmp_path / "ran").read_text() == "ran\n"


def test_a_command_that_never_gets_a_session_says_so_and_never_ran(full, tmp_path, monkeypatch):
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (0.1, 0.1))
    res = full._run_plain(f"echo ran >> {tmp_path}/ran", 30)
    assert res.returncode == 255 and ssh.REFUSED in res.stderr and "broke" not in res.stderr
    assert not (tmp_path / "ran").exists() and full.alive()


def test_a_file_is_read_once_a_session_is_free(full, tmp_path):
    (tmp_path / "f").write_bytes(b"\0text\xff")
    full.free(1)
    assert remote_fs.read_bytes(full, str(tmp_path / "f")) == b"\0text\xff"


def test_a_file_is_written_once_a_session_is_free(full, tmp_path):
    full.free(1)
    remote_fs.write_bytes(full, str(tmp_path / "new"), b"\0text\xff")
    assert (tmp_path / "new").read_bytes() == b"\0text\xff"


def test_downloads_at_once_all_wait_for_a_free_session(full, tmp_path):
    (tmp_path / "f").write_bytes(b"\0text\xff")
    started = []
    for i in range(6):
        (tmp_path / f"got{i}.part").touch()
        argv = full.get_argv(f":{tmp_path}/f", str(tmp_path / f"got{i}.part"))
        started.append(subprocess.Popen(argv, env=ssh_bridge.env_for(argv), stdin=subprocess.PIPE,
                                        stderr=subprocess.PIPE))
    for after in (1, 2, 3):
        full.free(after)
    said = [p.communicate(timeout=60)[1] for p in started]
    assert [p.returncode for p in started] == [0] * 6, said
    assert all((tmp_path / f"got{i}.part").read_bytes() == b"\0text\xff" for i in range(6))


@pytest.mark.parametrize("way", ["up", "down"])
def test_a_copy_says_that_it_waits_for_a_session_and_that_is_no_stall(full, tmp_path, monkeypatch, way):
    monkeypatch.setattr(stall, "STALL_LIMIT", 4.0)
    (tmp_path / "f").write_bytes(b"\0text\xff")
    (tmp_path / "to").mkdir()
    argv = full.copy_argv(str(tmp_path / "f"), f":{tmp_path}/to/")
    if way == "down":
        (tmp_path / "to" / "f").touch()
        argv = full.get_argv(f":{tmp_path}/f", str(tmp_path / "to" / "f"))
    waits = []
    full.free(9)
    code, err = stall.run(argv, lambda: 0, "the upload of f", every=0.2, log=lambda line: None, watch=way == "up",
                          ask=way == "down", on_wait=lambda w: waits.append((w, time.monotonic())))
    assert (code, err) == (0, "") and (tmp_path / "to" / "f").read_bytes() == b"\0text\xff"
    assert [w for w, _ in waits] == [True, False] and waits[1][1] - waits[0][1] > 4


def test_the_copy_program_tells_when_it_waits_and_when_it_goes_on(full, tmp_path):
    full.free(3)
    (tmp_path / "f").write_bytes(b"x")
    (tmp_path / "got").touch()
    argv = full.get_argv(f":{tmp_path}/f", str(tmp_path / "got"))
    p = subprocess.Popen(argv, env=ssh_bridge.env_for(argv), stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert p.communicate(timeout=20)[1].decode().split() == [stall.WAITS, stall.GOES] and p.returncode == 0


def test_a_copy_that_gets_a_session_soon_says_nothing_of_waiting(full, tmp_path):
    full.free(0.3)
    (tmp_path / "f").write_bytes(b"x")
    (tmp_path / "got").touch()
    waits = []
    assert stall.run(full.get_argv(f":{tmp_path}/f", str(tmp_path / "got")), lambda: 0, "f", every=0.2, watch=False,
                     ask=True, on_wait=waits.append) == (0, "") and not waits


def test_a_copy_that_never_gets_a_session_says_what_helps(full, tmp_path, monkeypatch):
    monkeypatch.setattr(ssh_async, "COPY_WAITS", (0.1, 0.1))
    (tmp_path / "f").write_bytes(b"x")
    (tmp_path / "got").touch()
    code, err = stall.run(full.get_argv(f":{tmp_path}/f", str(tmp_path / "got")), lambda: 0, "f", every=0.2,
                          watch=False, ask=True)
    assert code == 1 and err == ("The copy didn't start: too many terminals and chats are open on this cluster. "
                                 "Close one you don't need, then try again.\n")


def test_a_bridged_command_waits_for_a_free_session(full, tmp_path):
    full.free(1)
    argv = full.argv(f"echo ran >> {tmp_path}/ran; cat")
    res = subprocess.run(argv, env=ssh_bridge.env_for(argv), input=b"in", capture_output=True, timeout=30)
    assert (res.returncode, res.stdout) == (0, b"in"), res.stderr
    assert (tmp_path / "ran").read_text() == "ran\n"


@pytest.mark.parametrize("size", [0, 3_000_000])
def test_a_bridged_command_whose_program_has_ended_never_runs(full, tmp_path, size):
    """Ended while its command waits for a session, also with input that nobody has read yet."""
    argvs = [full.argv(f"echo {i} >> {tmp_path}/ran; cat") for i in range(6)]
    programs = [subprocess.Popen(argv, env=ssh_bridge.env_for(argv), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL) for argv in argvs]
    for p in programs:
        threading.Thread(target=feed, args=(p, b"x" * size), daemon=True).start()
    time.sleep(1.2)
    for p in programs:
        p.kill()
        p.wait(10)
    full.free()
    time.sleep(6)  # longer than all the waits
    assert not (tmp_path / "ran").exists()
    assert full._run_plain("echo fine", 30).stdout == "fine\n"


def feed(p: subprocess.Popen, data: bytes) -> None:
    try:
        p.stdin.write(data)
        p.stdin.flush()
    except OSError:  # it was ended
        pass


def test_a_terminal_that_gets_no_session_says_what_to_do(full, monkeypatch):
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (0.1, 0.1))
    with pytest.raises(ssh.SshError, match="no more sessions.*Close a terminal"):
        full.open_channel("true", 80, 24, lambda _data: None, lambda _code: None)
    assert full.alive()


@pytest.fixture
def kept(full, tmp_path):
    """The same login behind the SSH keeper: what the app holds of it, and the keeper's address."""
    path, token = tmp_path / "keeper.json", "k" * 64
    keeper = ssh_keeper.KeeperServer(path, token, bridge_token="b" * 64, idle_exit=60.0)
    keeper.masters["t"] = full
    thread = threading.Thread(target=lambda: asyncio.run(keeper.serve()), daemon=True)
    thread.start()
    for _ in range(200):
        if state := ssh_keeper._live_state(path):
            break
        time.sleep(0.05)
    m = ssh_keeper.PersistentSshMaster(full.cfg, full.username, {}, lambda line: None, keeper_state=path)
    monkey = pytest.MonkeyPatch()
    monkey.setattr(m, "_get_state", lambda: state)
    yield m, state
    monkey.undo()
    ssh_keeper._rpc(state, {"op": "shutdown"}, timeout=5.0)
    thread.join(10)


def test_a_terminal_through_the_keeper_says_the_same(kept, monkeypatch):
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (0.1, 0.1))
    with pytest.raises(ssh.SshError, match="no more sessions.*Close a terminal"):
        kept[0].open_channel("true", 80, 24, lambda _data: None, lambda _code: None)


@pytest.mark.parametrize("ask", [{"op": "pty"}, {"op": "cmd", "fn": "on_login", "kwargs": {"fast": False}}])
def test_what_an_app_that_has_gone_asked_the_keeper_never_runs(kept, full, tmp_path, ask):
    command, state = f"echo ran >> {tmp_path}/ran", kept[1]
    ask = {"token": state["token"], "cluster": "t", "command": command, **ask}
    if ask["op"] == "cmd":
        ask["args"] = [command]
    with socket.create_connection(("127.0.0.1", state["port"]), 10) as s:
        s.sendall(json.dumps(ask).encode() + b"\n")
        time.sleep(1.2)
    full.free()
    time.sleep(6)
    assert not (tmp_path / "ran").exists()


def test_a_stream_says_that_no_session_is_free_so_its_caller_asks_again(full):
    with pytest.raises(ssh.SshError, match=ssh.REFUSED):
        full.open_stream("cat")
    full.free()
    for pause in (*ssh.REFUSED_WAITS, None):  # as the desktop's viewer does
        try:
            stream = full.open_stream("cat")
            break
        except ssh.SshError as e:
            assert ssh.REFUSED in str(e) and pause is not None
            time.sleep(pause)
    with stream:
        stream.settimeout(10)
        stream.sendall(b"hello")
        assert stream.recv(100) == b"hello"


def test_a_terminal_waits_for_a_free_session(full):
    full.free(1)
    said, ended = [], threading.Event()
    full.open_channel("echo in a terminal", 80, 24, said.append, lambda _code: ended.set())
    assert ended.wait(20) and b"in a terminal" in b"".join(said)


def test_a_connection_that_closes_while_a_session_is_asked_for_is_no_refusal(full, server):
    """asyncssh gives it the number of a refusal, with words of its own."""
    mine, got = children(server[0].pid), []
    assert mine
    for pid in mine:  # the server answers nothing any more
        os.kill(pid, signal.SIGSTOP)
    asked = threading.Thread(target=lambda: got.append(full._run_plain("true", 30)))
    asked.start()
    time.sleep(1)
    end(mine)
    asked.join(20)
    assert got and got[0].returncode == 255
    assert "SSH connection closed" in got[0].stderr and ssh.REFUSED not in got[0].stderr


def test_a_command_whose_connection_closes_never_runs_again(full, server, tmp_path):
    full.free()
    ran, got = tmp_path / "ran", []
    asked = threading.Thread(target=lambda: got.append(full._run_plain(f"echo ran >> {ran}; sleep 60", 30)))
    asked.start()
    for _ in range(200):
        if ran.exists():
            break
        time.sleep(0.05)
    end(children(server[0].pid))
    asked.join(20)
    assert got and got[0].returncode != 0 and ssh.REFUSED not in got[0].stderr
    assert ran.read_text() == "ran\n"
