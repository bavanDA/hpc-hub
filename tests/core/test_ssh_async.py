"""The asyncssh login (the closed login every system signs in with) against an SSH server in this process
(tests/fake_sshd.py)."""

import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest

asyncssh = pytest.importorskip("asyncssh")

from hpc_hub.connect import prompts  # noqa: E402
from hpc_hub.core import known_hosts, loopback, new_host_key, remote_shell, ssh, ssh_async, ssh_bridge  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from tests import fake_sshd  # noqa: E402
from tests.helpers import until, when_all_are_here  # noqa: E402

NOTHING_KNOWN = True  # the sshd fixture: each test here says itself what is known


def answers(asked: list[str]):
    """What the session answers: the password, then "push" turned into Duo's menu number."""
    def ask(prompt: str) -> str | None:
        asked.append(prompt)
        kind = prompts.classify(prompt)
        if kind == prompts.PASSWORD:
            return fake_sshd.PASSWORD
        if kind == prompts.DUO:
            return prompts.duo_reply(prompt, "push")
        return None
    return ask


def login(sshd, ask, user="u") -> ssh_async.AsyncSshMaster:
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port)
    lines: list[str] = []
    master = ssh_async.AsyncSshMaster(cfg, user, {}, lines.append, ask=ask)  # never OpenSSH: not your ~/.ssh
    master.lines = lines
    new_host_key.settle(cfg, "u", lambda key: True)  # as Connect does: shown, and trusted
    master.start(timeout=30)
    return master


@pytest.fixture
def master(sshd):
    m = login(sshd, answers([]))
    yield m
    m.stop()


def test_picks_the_closed_login_on_every_system_and_openssh_only_when_asked(monkeypatch):
    monkeypatch.delenv("HPC_HUB_SSH", raising=False)
    cfg = ClusterConfig(id="t", name="Test", host="h")
    # Linux and macOS as Windows: no ControlMaster socket other programs could use
    assert isinstance(ssh.new_master(cfg, "u", {}, print), ssh_async.AsyncSshMaster)
    monkeypatch.setenv("HPC_HUB_SSH", "openssh")
    assert type(ssh.new_master(cfg, "u", {}, print)) is ssh.SshMaster


def test_password_then_duo_push(sshd):
    asked: list[str] = []
    m = login(sshd, answers(asked))
    try:
        assert m.alive()
        assert asked == ["Password: ", fake_sshd.DUO]
        assert sshd.duo == [["1"]]  # "push" became Duo's menu number
        assert f"[127.0.0.1]:{sshd.port} ssh-ed25519 " in ssh_async.KNOWN_HOSTS.read_text()
    finally:
        m.stop()
    assert not m.alive()
    assert m.run("true").returncode == 255


def test_plain_password_auth(sshd):
    sshd.mode = "password"
    asked: list[str] = []
    m = login(sshd, answers(asked))
    m.stop()
    assert asked == ["u@127.0.0.1's password: "]  # as OpenSSH asks, so the session knows it


def test_refused_answer_is_permission_denied(sshd):
    with pytest.raises(ssh.SshError, match="Permission denied"):
        login(sshd, lambda prompt: "wrong" if "Password" in prompt else None)
    with pytest.raises(ssh.SshError, match="Permission denied"):
        login(sshd, lambda prompt: None)  # the session refusing (asked twice, or cancelled)


def test_a_picked_key_that_is_gone_does_not_stop_the_login(sshd, tmp_path):
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port, ssh_key=str(tmp_path / "id_ed25519"))
    lines: list[str] = []
    new_host_key.settle(cfg, "u", lambda key: True)
    m = ssh_async.AsyncSshMaster(cfg, "u", {}, lines.append, ask=answers([]))
    m.start(timeout=30)
    try:
        assert m.alive()
        assert any("isn't there any more" in line for line in lines)
    finally:
        m.stop()


def test_a_key_your_ssh_config_names_but_is_gone_does_not_stop_the_login(sshd, tmp_path, monkeypatch):
    """OpenSSH skips an IdentityFile that isn't there; asyncssh stopped the login (a report from Windows)."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    conf = home / ".ssh" / "config"
    conf.write_text("Host *\n  IdentityFile ~/.ssh/id_rsa\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(ssh_async, "OPTIONS", {"agent_path": None, "config": [str(conf)]})
    m = login(sshd, answers([]))
    try:
        assert m.alive()
        assert any("name " in line and "id_rsa" in line and "isn't there" in line for line in m.lines)
    finally:
        m.stop()


def test_changed_host_key_is_refused(sshd):
    other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode().split()
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True)
    ssh_async.KNOWN_HOSTS.write_text(f"[127.0.0.1]:{sshd.port} {other[0]} {other[1]}\n")
    with pytest.raises(ssh.SshError, match="Host key verification failed"):
        login(sshd, answers([]))


def test_a_key_the_computer_pins_still_refuses_a_changed_one(sshd):
    """/etc/ssh/ssh_known_hosts, as OpenSSH reads it: a cluster key an administrator pinned there makes a different
    key fail, though your own known_hosts doesn't know the cluster, and nothing is added to yours."""
    other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode().split()
    ssh_async.SYSTEM_KNOWN_HOSTS.parent.mkdir(parents=True)
    ssh_async.SYSTEM_KNOWN_HOSTS.write_text(f"[127.0.0.1]:{sshd.port} {other[0]} {other[1]}\n")
    with pytest.raises(ssh.SshError, match="Host key verification failed") as e:
        login(sshd, answers([]))
    assert str(ssh_async.SYSTEM_KNOWN_HOSTS) in str(e.value)
    assert ssh_async.KNOWN_HOSTS.read_text() == ""


def test_a_bad_line_in_the_computers_known_hosts_is_skipped_as_openssh_skips_it(sshd):
    """asyncssh refuses a whole known_hosts file over one line it can't read; OpenSSH skips the line. A pinned key
    next to a bad line still refuses a changed one, and a file of nothing but bad lines doesn't stop the login."""
    other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode().split()
    ssh_async.SYSTEM_KNOWN_HOSTS.parent.mkdir(parents=True)
    ssh_async.SYSTEM_KNOWN_HOSTS.write_text(f"garbage\n[127.0.0.1]:{sshd.port} {other[0]} {other[1]}\nhost3")
    with pytest.raises(ssh.SshError, match="Host key verification failed"):
        login(sshd, answers([]))
    assert ssh_async.KNOWN_HOSTS.read_text() == ""

    ssh_async.SYSTEM_KNOWN_HOSTS.write_text("garbage\nhost3\n")
    m = login(sshd, answers([]))
    try:
        assert m.alive()
        assert any("ssh_known_hosts: 2 line(s) couldn't be read and were skipped" in line for line in m.lines)
        assert f"[127.0.0.1]:{sshd.port} ssh-ed25519 " in ssh_async.KNOWN_HOSTS.read_text()  # new, so yours
    finally:
        m.stop()


def test_a_known_hosts_that_cant_be_read_when_a_key_is_checked_never_takes_it_as_new(sshd, monkeypatch):
    """Deciding whether a key is new fails closed: a file that couldn't be read then might have held the cluster's
    other key, so the key is refused, never added."""
    read = ssh_async.AsyncSshMaster._read_known

    def unreadable_when_checking(self, path, strict=False, say=True):
        if strict:
            raise PermissionError(13, "Permission denied", str(path))
        return read(self, path, strict, say)

    monkeypatch.setattr(ssh_async.AsyncSshMaster, "_read_known", unreadable_when_checking)
    with pytest.raises(ssh.SshError, match="couldn't be checked") as e:
        login(sshd, answers([]))
    assert str(ssh_async.KNOWN_HOSTS) in str(e.value) and "you have no access to it" in str(e.value)
    assert not ssh_async.KNOWN_HOSTS.exists() or ssh_async.KNOWN_HOSTS.read_text() == ""


def _pub(key) -> str:
    return " ".join(key.export_public_key().decode().split()[:2])


HOSTA = "hosta ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"


@pytest.mark.parametrize("yours", [HOSTA, "# my hosts"])
def test_your_known_hosts_without_a_last_newline_never_hides_the_computers_pin(sshd, yours):
    """Your file's last line, with no newline, never runs into the computer's first line (2026-12-19: joined as
    text, the computer's pin became part of your comment, and another key for the host was added as new)."""
    other = asyncssh.generate_private_key("ssh-ed25519")
    for f in (ssh_async.KNOWN_HOSTS, ssh_async.SYSTEM_KNOWN_HOSTS):
        f.parent.mkdir(parents=True)
    ssh_async.KNOWN_HOSTS.write_text(yours)
    ssh_async.SYSTEM_KNOWN_HOSTS.write_text(f"[127.0.0.1]:{sshd.port} {_pub(other)}\n")
    with pytest.raises(ssh.SshError, match="Host key verification failed"):
        login(sshd, answers([]))
    assert ssh_async.KNOWN_HOSTS.read_text() == yours


def test_a_key_the_computer_revokes_on_its_first_line_is_refused(sshd):
    """@revoked on the computer's first line, after a file of yours with no last newline, still refuses the key, at
    the login and in the check after it alike, and the key is never added."""
    for f in (ssh_async.KNOWN_HOSTS, ssh_async.SYSTEM_KNOWN_HOSTS):
        f.parent.mkdir(parents=True)
    ssh_async.KNOWN_HOSTS.write_text("# my hosts")
    ssh_async.SYSTEM_KNOWN_HOSTS.write_text(f"@revoked [127.0.0.1]:{sshd.port} {_pub(sshd.key)}\n")
    with pytest.raises(ssh.SshError):
        login(sshd, answers([]))
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port), "u", {},
                                 lambda line: None)
    assert m._known_by_now("127.0.0.1", "127.0.0.1", sshd.port, sshd.key.convert_to_public()) is False
    assert ssh_async.KNOWN_HOSTS.read_text() == "# my hosts"


def test_a_new_key_is_added_on_a_line_of_its_own_after_a_last_line_with_no_newline(sshd):
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True)
    ssh_async.KNOWN_HOSTS.write_text("# my hosts")
    login(sshd, answers([])).stop()
    lines = ssh_async.KNOWN_HOSTS.read_text().splitlines()
    assert lines == ["# my hosts", f"[127.0.0.1]:{sshd.port} {_pub(sshd.key)}"]


def test_a_key_the_computer_pins_is_trusted_and_never_copied_to_yours(sshd):
    real = sshd.key.export_public_key().decode().split()
    ssh_async.SYSTEM_KNOWN_HOSTS.parent.mkdir(parents=True)
    ssh_async.SYSTEM_KNOWN_HOSTS.write_text(f"[127.0.0.1]:{sshd.port} {real[0]} {real[1]}\n")
    m = login(sshd, answers([]))
    try:
        assert m.alive()
        assert ssh_async.KNOWN_HOSTS.read_text() == ""  # only a new host is written, and only to yours
        assert ssh_async.SYSTEM_KNOWN_HOSTS.read_text().count("\n") == 1
    finally:
        m.stop()


class Forward:
    """What the phone's VPN gives SSH: a local port that leads to the cluster (here: to the fake sshd)."""

    def __init__(self, port: int):
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port, self.to, self.used = self.server.getsockname()[1], port, 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            self.used += 1
            upstream = socket.create_connection(("127.0.0.1", self.to))
            for a, b in ((client, upstream), (upstream, client)):
                threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    @staticmethod
    def _pipe(a, b):
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self):
        self.server.close()


def test_a_tunnel_port_keeps_the_cluster_name_for_the_host_key(sshd):
    from hpc_hub.core import tunnels
    fwd = Forward(sshd.port)
    tunnels.use("Cluster.Example", 22, fwd.port)  # a name that resolves nowhere: only the tunnel reaches it
    cfg = ClusterConfig(id="t", name="Test", host="cluster.example")
    try:
        new_host_key.settle(cfg, "u", lambda key: True)
        m = ssh_async.AsyncSshMaster(cfg, "u", {}, print, answers([]))
        m.start(timeout=30)
        assert m.run("echo hi").stdout.strip() == "hi"
        m.stop()
        assert fwd.used == 2  # the look at its key, then the login
        assert ssh_async.KNOWN_HOSTS.read_text().startswith("cluster.example ssh-ed25519 ")

        other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode().split()
        ssh_async.KNOWN_HOSTS.write_text(f"cluster.example {other[0]} {other[1]}\n")
        with pytest.raises(ssh.SshError, match="Host key verification failed"):
            ssh_async.AsyncSshMaster(cfg, "u", {}, print, answers([])).start(timeout=30)
    finally:
        tunnels.drop("cluster.example", 22)
        fwd.close()
    assert tunnels.local_port("cluster.example", 22) is None


def test_cancel_while_waiting_for_duo(sshd):
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port)
    asking, stop = threading.Event(), threading.Event()

    def ask(prompt):
        if "Password" in prompt:
            return fake_sshd.PASSWORD
        asking.set()
        stop.wait(10)
        return None

    new_host_key.settle(cfg, "u", lambda key: True)
    m = ssh_async.AsyncSshMaster(cfg, "u", {}, print, ask)
    with pytest.raises(ssh.SshError, match="Cancelled"):
        m.start(timeout=30, cancelled=asking.is_set)
    stop.set()
    assert not m.alive()


def test_commands(master):
    quick = master.run("echo out; echo err >&2; exit 3")  # a shell kept open
    assert (quick.returncode, quick.stdout, quick.stderr) == (3, "out\n", "err\n")
    assert master._idle  # back in the pool
    slow = master.run("echo slow; exit 4", timeout=120)  # a channel of its own
    assert (slow.returncode, slow.stdout) == (4, "slow\n")
    for fast in (True, False):
        with pytest.raises(subprocess.TimeoutExpired):
            master.run("sleep 3", timeout=0.5, fast=fast)
    assert master.run("echo again").stdout == "again\n"


def test_commands_run_at_the_same_time(master, tmp_path):
    master.run("true")  # one shell open, so all three share it
    with ThreadPoolExecutor(3) as pool:
        got = list(pool.map(lambda i: master.run(when_all_are_here(tmp_path, 3, i), timeout=20).stdout, range(3)))
    assert got == ["0\n", "1\n", "2\n"]
    assert len(master._open) == 1  # all in one shell


def test_big_outputs_at_once_stay_whole(master):
    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(lambda c: master.run(f"head -c 200000 /dev/zero | tr '\\0' {c}").stdout, "abcd"))
    assert got == [c * 200000 for c in "abcd"]


def test_a_timeout_stops_only_that_command(master, tmp_path):
    master.run("true")  # one shell open, so both share it
    mark = tmp_path / "ran"
    with ThreadPoolExecutor(2) as pool:
        slow = pool.submit(master.run, "sleep 1; echo slow", 20)
        end = time.monotonic() + 3.5
        with pytest.raises(subprocess.TimeoutExpired):
            master.run(f"sleep 3; touch {mark}", timeout=0.3, fast=True)
        assert slow.result(20).stdout == "slow\n"
    assert len(master._open) == 1 and master.run("echo again").stdout == "again\n"
    time.sleep(max(0.5, end - time.monotonic()))
    assert not mark.exists()


def test_argv_runs_on_the_connection(master):
    """Code that starts ssh.argv(...) itself, with ssh_bridge.env_for(argv) (the bridge's token goes only to it),
    gets the bridge: stdin, stdout, stderr and the exit code."""
    argv = master.argv("cat; echo bad >&2; exit 5")
    res = subprocess.run(argv, input=b"data\x00\xff", capture_output=True, timeout=30, env=ssh_bridge.env_for(argv))
    assert (res.returncode, res.stdout, res.stderr) == (5, b"data\x00\xff", b"bad\n")
    proc = master.popen("echo Pending; sleep 0.2; echo Granted", stdout=subprocess.PIPE)
    assert [line.strip() for line in proc.stdout] == ["Pending", "Granted"]
    assert proc.wait(10) == 0


def test_bridge_needs_the_secret(master, monkeypatch):
    monkeypatch.setenv("HPC_HUB_SSH_BRIDGE", "not-it")
    res = subprocess.run(master.argv("echo hi"), capture_output=True, timeout=30)
    assert res.returncode == 255 and res.stdout == b""


def test_stopping_the_local_process_closes_the_channel(master, sshd):
    argv = master.argv("echo started; sleep 30")
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, env=ssh_bridge.env_for(argv))
    assert proc.stdout.readline() == b"started\n"
    proc.kill()
    proc.wait(10)
    assert master.run("echo fine").stdout == "fine\n"


def _bridged(argv: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(argv, env=ssh_bridge.env_for(argv), **kwargs)


def test_copies(master, sshd, tmp_path):
    local = tmp_path / "local"
    (local / "folder" / "sub").mkdir(parents=True)
    (local / "folder" / "sub" / "a.txt").write_text("hello")
    (sshd.root / "dest").mkdir()
    up = _bridged(master.copy_argv(str(local / "folder"), ":/dest/"), capture_output=True, text=True)
    assert up.returncode == 0, up.stderr
    assert (sshd.root / "dest" / "folder" / "sub" / "a.txt").read_text() == "hello"

    (tmp_path / "back").mkdir()
    down = _bridged(master.copy_argv(":/dest/folder", str(tmp_path / "back")), capture_output=True, text=True)
    assert down.returncode == 0, down.stderr
    assert (tmp_path / "back" / "folder" / "sub" / "a.txt").read_text() == "hello"

    missing = _bridged(master.copy_argv(":/nope", str(tmp_path)), capture_output=True, text=True)
    assert missing.returncode == 1 and missing.stderr.strip()


def test_forward(master):
    with socket.create_server(("127.0.0.1", 0)) as server:
        def echo():
            conn, _ = server.accept()
            with conn:
                conn.sendall(conn.recv(100).upper())
        threading.Thread(target=echo, daemon=True).start()
        port = master.forward("127.0.0.1", server.getsockname()[1])
        with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
            c.sendall(b"ping")
            assert c.recv(100) == b"PING"


def stream_both_ways(stream) -> None:
    """A stream to `cat` gives back every byte sent, and ends when its input does."""
    data = bytes(range(256)) * 300
    with stream:
        stream.settimeout(10)
        stream.sendall(data)
        stream.shutdown(socket.SHUT_WR)
        got = b""
        while part := stream.recv(65536):
            got += part
    assert got == data


def test_a_stream_to_a_command(master):
    stream_both_ways(master.open_stream("cat"))


def test_a_stream_without_a_connection_says_so(master):
    master.stop()
    with pytest.raises(ssh.SshError):
        master.open_stream("cat")


def read_to_end(stream, seconds: float = 30) -> bytes:
    with stream:
        stream.settimeout(seconds)
        stream.shutdown(socket.SHUT_WR)
        got = b""
        while part := stream.recv(65536):
            got += part
    return got


def free_sessions(master) -> int:
    """How many of the plain sessions are free now (taken and given back at once)."""
    taken = 0
    while master._plain.acquire(blocking=False):
        taken += 1
    for _ in range(taken):
        master._plain.release()
    return taken


def wait_until(ready, seconds: float = 30) -> bool:
    end = time.monotonic() + seconds
    while not ready() and time.monotonic() < end:
        time.sleep(0.05)
    return bool(ready())


def sessions_back(master, want: int, seconds: float = 30) -> bool:
    end = time.monotonic() + seconds
    while free_sessions(master) != want and time.monotonic() < end:
        time.sleep(0.05)
    return free_sessions(master) == want


@pytest.fixture(autouse=True)
def streams_end_by_themselves(monkeypatch):
    """A stream that is only closed after STREAM_ENDS (15 s) is seen: no test here waits that long."""
    monkeypatch.setattr(ssh_async, "STREAM_ENDS", 120)


def test_a_stream_holds_one_of_the_plain_sessions_until_it_ends(master, monkeypatch):
    monkeypatch.setattr(ssh, "STREAM_WAIT", 0.2, raising=False)
    for _ in range(ssh.PLAIN_SESSIONS - 1):
        assert master._plain.acquire(blocking=False)
    try:
        stream = master.open_stream("cat")  # the last free one
        assert free_sessions(master) == 0
        with pytest.raises(ssh.SshError):
            master.open_stream("cat")  # none left: refused, not one more than the server allows
        stream_both_ways(stream)
        assert sessions_back(master, 1), "its session comes back when it ends"
    finally:
        for _ in range(ssh.PLAIN_SESSIONS - 1):
            master._plain.release()


def test_a_stream_that_cant_be_set_up_closes_its_command_and_gives_its_session_back(master, monkeypatch):
    closed, real = [], master._conn.create_process

    async def create_process(*args, **kwargs):
        proc = await real(*args, **kwargs)
        close = proc.close
        proc.close = lambda: (closed.append(1), close())[1]
        return proc

    async def broken(*args, **kwargs):
        raise OSError("no socket here")
    monkeypatch.setattr(master._conn, "create_process", create_process)
    monkeypatch.setattr(ssh_async.asyncio, "open_connection", broken)
    with pytest.raises(ssh.SshError):
        master.open_stream("cat")
    assert closed == [1]
    assert sessions_back(master, ssh.PLAIN_SESSIONS)


def test_a_stream_whose_command_says_much_on_stderr_still_ends(master):
    stream = master.open_stream("head -c 3000000 /dev/zero >&2; echo done")
    assert read_to_end(stream) == b"done\n"


def test_streams_never_take_all_the_sessions_for_commands(master, monkeypatch):
    monkeypatch.setattr(ssh, "STREAM_WAIT", 0.2, raising=False)
    kept = [master.open_stream("cat") for _ in range(ssh.STREAM_SESSIONS)]
    try:
        with pytest.raises(ssh.SshError, match=ssh.REFUSED):
            master.open_stream("cat")
        assert free_sessions(master) == ssh.PLAIN_SESSIONS - ssh.STREAM_SESSIONS > 0
    finally:
        for stream in kept:
            stream.close()
    assert sessions_back(master, ssh.PLAIN_SESSIONS)


def test_a_stream_whose_command_hangs_is_closed_after_its_input_ended(master, monkeypatch):
    monkeypatch.setattr(ssh_async, "STREAM_ENDS", 0.3, raising=False)
    stream = master.open_stream("sleep 60")
    assert free_sessions(master) == ssh.PLAIN_SESSIONS - 1
    stream.close()
    assert sessions_back(master, ssh.PLAIN_SESSIONS)


def close_with_bytes_unread(stream) -> None:
    """The far side of the socket sees a reset, not an end: what a viewer that lagged behind leaves when it goes."""
    stream.settimeout(10)
    assert stream.recv(1, socket.MSG_PEEK)  # there, and never read
    stream.close()


def test_a_stream_reset_with_bytes_unread_ends_its_quiet_command_at_once(master):
    """The command says nothing more, so only the end of its input can end it: STREAM_ENDS is for one that hangs."""
    for _ in range(ssh.STREAM_SESSIONS + 1):
        close_with_bytes_unread(master.open_stream("echo hello; cat"))
        assert sessions_back(master, ssh.PLAIN_SESSIONS)
    assert not any("didn't end" in line for line in master.lines), master.lines


def test_streams_closed_while_their_command_talks_leave_the_login_open(master):
    """A viewer that goes mid-picture ends its own stream only, as on a real cluster."""
    talks = "for i in $(seq 500); do head -c 20000 /dev/zero || exit; sleep 0.01; done"
    for _ in range(5):
        stream = master.open_stream(talks)
        stream.settimeout(10)
        assert stream.recv(1000)
        stream.close()
        assert sessions_back(master, ssh.PLAIN_SESSIONS)
    time.sleep(0.5)
    assert master.alive() and master._run_plain("echo still here", 20).stdout.strip() == "still here"


def test_a_forward_refuses_another_users_program(master, monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as server:
        def echo():
            conn, _ = server.accept()
            with conn:
                conn.sendall(conn.recv(100).upper())
        threading.Thread(target=echo, daemon=True).start()
        port = master.forward("127.0.0.1", server.getsockname()[1])
        monkeypatch.setattr(loopback, "me", lambda: "someone else")  # the test's own connection: "another user's"
        with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
            c.sendall(b"ping")
            try:
                got = c.recv(100)
            except ConnectionError:  # closed on it: a reset, or on Windows an abort
                got = b""
            assert got == b"", got


def test_a_bridge_process_gets_a_token_that_works_once(master):
    argv = master.argv("echo hi")
    env = ssh_bridge.env_for(argv)
    assert env[ssh_bridge.TOKEN_ENV] and ssh_async.TOKEN not in env[ssh_bridge.TOKEN_ENV]
    first = subprocess.run(argv, env=env, capture_output=True, timeout=30)
    assert (first.returncode, first.stdout.strip()) == (0, b"hi"), first.stderr
    again = subprocess.run(argv, env=env, capture_output=True, timeout=30)  # read from a running one's environment
    assert again.returncode != 0 and b"hi" not in again.stdout
    other = ssh_bridge.env_for(argv)  # each start gets its own
    assert other[ssh_bridge.TOKEN_ENV] != env[ssh_bridge.TOKEN_ENV]
    assert subprocess.run(argv, env=other, capture_output=True, timeout=30).stdout.strip() == b"hi"


def test_terminal_channel(master):
    assert master.argv("tmux attach -t x", tty=True) == [ssh_async.CHANNEL, "t", "tmux attach -t x"]
    out, ended = bytearray(), threading.Event()
    codes = []
    ch = master.open_channel("tmux attach -t x", 100, 30, out.extend, lambda code: (codes.append(code), ended.set()))

    def wait_for(text: bytes):
        deadline = time.monotonic() + 30
        while text not in out and time.monotonic() < deadline:
            time.sleep(0.02)
        assert text in out, bytes(out)

    wait_for(f"pty xterm-256color 100x30 {remote_shell.line('tmux attach -t x')}".encode())
    ch.resize(120, 40)
    wait_for(b"size 120x40")
    ch.write("héllo\n")
    wait_for("echo héllo".encode())
    ch.write("exit\n")
    assert ended.wait(30) and codes == [3]


def test_lost_connection(master, sshd):
    sshd.stop()
    ssh_async.soon(master._conn.abort)  # on its own thread, as all that touches the connection
    deadline = time.monotonic() + 30
    while master.alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not master.alive()
    assert master.run("true").returncode == 255


# -- nothing on the SSH loop fails unseen (2026-12-06, owner: "silent is bad") --------------------------------------

def _noted(monkeypatch) -> list[str]:
    from hpc_hub.core import applog
    lines: list[str] = []
    monkeypatch.setattr(applog, "note", lines.append)
    return lines


def _until(found, seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not found() and time.monotonic() < deadline:
        time.sleep(0.02)


def test_a_terminal_whose_output_cant_be_passed_on_still_ends(master, monkeypatch):
    """2026-12-06: on_data raising (the window's side gone) ended the output pump with the error lost, and the
    terminal was never told it had ended. Now the error is logged and on_exit still comes."""
    lines = _noted(monkeypatch)
    ended, codes = threading.Event(), []

    def broken(_data: bytes) -> None:
        raise RuntimeError("the window went away")

    master.open_channel("tmux attach -t x", 100, 30, broken, lambda code: (codes.append(code), ended.set()))
    assert ended.wait(10), "the terminal was never told it ended"
    assert codes and any("a terminal's output couldn't be passed on: RuntimeError: the window went away" in line
                         for line in lines)


def test_an_error_on_the_loop_is_logged(monkeypatch):
    lines = _noted(monkeypatch)

    def raises():
        raise RuntimeError("a callback broke")

    ssh_async.loop().call_soon_threadsafe(raises)
    _until(lambda: any("a callback broke" in line for line in lines))
    assert any(line.startswith("ssh: on the SSH loop") and "RuntimeError: a callback broke" in line for line in lines)


def test_soon_says_what_failed_but_not_a_channel_already_gone(monkeypatch):
    lines = _noted(monkeypatch)

    def gone():
        raise BrokenPipeError("channel closed")

    def broken():
        raise KeyError("size")

    ssh_async.soon(gone)
    ssh_async.soon(broken)
    _until(lambda: lines)
    time.sleep(0.1)
    assert len(lines) == 1 and "KeyError: 'size'" in lines[0] and "broken" in lines[0]


def test_a_kept_shells_reader_that_breaks_frees_the_commands_waiting(monkeypatch):
    """An error the reader didn't foresee ended it with the commands still waiting: each hung to its timeout, and the
    shell still looked open. Now it is logged, and they get FastShellError at once."""
    lines = _noted(monkeypatch)

    class Out:
        async def readline(self):
            raise RuntimeError("unforeseen")

    class Proc:
        stdout, exit_status = Out(), None

        def close(self):
            pass

    async def go():
        shell = ssh_async._Shell(Proc())
        waiting = asyncio.get_running_loop().create_future()
        shell.waiting[b"HPCHUB_x"] = waiting
        await shell._read_results()
        return shell, waiting

    shell, waiting = ssh_async.call(go(), 10)
    assert shell.closed and isinstance(waiting.exception(), ssh_async.FastShellError)
    assert any("a kept shell's reader broke: RuntimeError: unforeseen" in line for line in lines)


def test_each_supported_clusters_host_keys_come_with_hpc_hub():
    from hpc_hub import clusters
    from hpc_hub.clusters import host_keys
    known = asyncssh.import_known_hosts(host_keys.KNOWN)
    for m in clusters.ALL:
        host = m.cluster().host
        if host in host_keys.OWNER_TO_ADD:  # not reachable from where they were collected: see host_keys
            continue
        assert known.match(host, "", None)[0], host


def test_a_supported_clusters_host_showing_another_key_is_refused(sshd, monkeypatch):
    from hpc_hub.clusters import host_keys
    other = asyncssh.generate_private_key("ssh-ed25519")
    monkeypatch.setattr(host_keys, "KNOWN", f"[127.0.0.1]:{sshd.port} {_pub(other)}\n")
    with pytest.raises(ssh.SshError):
        login(sshd, answers([]))
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port), "u", {},
                                 lambda line: None)
    assert m._known_by_now("127.0.0.1", "127.0.0.1", sshd.port, sshd.key.convert_to_public()) is False
    assert not ssh_async.KNOWN_HOSTS.exists() or "127.0.0.1" not in ssh_async.KNOWN_HOSTS.read_text()
    monkeypatch.setattr(host_keys, "KNOWN", f"[127.0.0.1]:{sshd.port} {_pub(sshd.key)}\n")
    login(sshd, answers([])).stop()  # its own key: in, and nothing to add to your file


def test_openssh_checks_the_same_host_keys(monkeypatch, tmp_path):
    from hpc_hub.clusters import host_keys
    monkeypatch.setattr(ssh, "runtime_dir", lambda: tmp_path)
    argv = ssh.SshMaster(ClusterConfig(id="t", name="Test", host="wulver.njit.edu"), "u", {}, print).argv("true")
    opt = next(a for a in argv if a.startswith("GlobalKnownHostsFile="))
    shipped = Path(opt.split('"')[1])
    assert shipped.read_text() == host_keys.KNOWN and str(ssh_async.SYSTEM_KNOWN_HOSTS) in opt


def _on_a_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def test_a_forward_and_the_bridge_look_their_caller_up_off_the_event_loop(master, monkeypatch):
    """Looking a connection's owner up can take seconds (lsof on macOS): it runs beside the SSH connection's event
    loop, so every other channel on it goes on meanwhile."""
    seen = []
    monkeypatch.setattr(loopback, "owners", lambda ends: seen.append(_on_a_loop()) or [loopback.me()] * len(ends))
    with socket.create_server(("127.0.0.1", 0)) as server:
        def echo():
            conn, _ = server.accept()
            with conn:
                conn.sendall(conn.recv(100).upper())
        threading.Thread(target=echo, daemon=True).start()
        port = master.forward("127.0.0.1", server.getsockname()[1])
        with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
            c.sendall(b"ping")
            assert c.recv(100) == b"PING"
    argv = master.argv("echo hi")
    done = subprocess.run(argv, env=ssh_bridge.env_for(argv), capture_output=True, timeout=30)
    assert done.stdout.strip() == b"hi", done.stderr
    assert seen and not any(seen), seen


def test_a_changed_key_of_a_cluster_hpc_hub_knows_says_how_to_go_on(sshd, monkeypatch):
    """The message names your known_hosts (where a new key you trust can go) and updating HPC Hub, not a file inside
    the app that can't be edited."""
    from hpc_hub.clusters import host_keys
    other = asyncssh.generate_private_key("ssh-ed25519")
    monkeypatch.setattr(host_keys, "KNOWN", f"[127.0.0.1]:{sshd.port} {_pub(other)}\n")
    with pytest.raises(ssh.SshError, match="Host key verification failed") as e:
        login(sshd, answers([]))
    said = str(e.value)
    assert "host_keys" not in said and ".py" not in said, said
    assert str(ssh_async.KNOWN_HOSTS) in said and "update HPC Hub" in said, said


def test_a_key_of_yours_that_isnt_the_one_hpc_hub_knows_is_warned_about(sshd, monkeypatch):
    """Your known_hosts wins, as in OpenSSH (it is how a changed key is taken), but a key of yours for a cluster HPC
    Hub knows that isn't the one HPC Hub came with is said at every sign-in."""
    from hpc_hub.clusters import host_keys
    other = asyncssh.generate_private_key("ssh-ed25519")
    monkeypatch.setattr(host_keys, "KNOWN", f"[127.0.0.1]:{sshd.port} {_pub(other)}\n")
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True, exist_ok=True)
    ssh_async.KNOWN_HOSTS.write_text(f"[127.0.0.1]:{sshd.port} {_pub(sshd.key)}\n")
    m = login(sshd, answers([]))
    try:
        warned = [line for line in m.lines if "isn't the one HPC Hub came with" in line]
        assert warned and str(ssh_async.KNOWN_HOSTS) in warned[0], m.lines
    finally:
        m.stop()
    monkeypatch.setattr(host_keys, "KNOWN", f"[127.0.0.1]:{sshd.port} {_pub(sshd.key)}\n")
    m = login(sshd, answers([]))  # the same key in both: nothing to say
    try:
        assert not [line for line in m.lines if "HPC Hub came with" in line], m.lines
    finally:
        m.stop()


def test_openssh_keeps_the_computers_known_hosts_files_beside_the_shipped_keys(monkeypatch, tmp_path):
    """OpenSSH's GlobalKnownHostsFile replaces the whole setting: the files your ssh_config (or OpenSSH's default)
    names stay, ssh_known_hosts2 too, and a cluster HPC Hub has no keys for keeps OpenSSH's own setting."""
    monkeypatch.setattr(ssh, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(ssh, "_known_files", lambda host, port: (
        ["/etc/ssh/ssh_known_hosts", "/etc/ssh/ssh_known_hosts2", "/opt/site known_hosts"],
        [str(ssh_async.KNOWN_HOSTS)]))
    argv = ssh.SshMaster(ClusterConfig(id="t", name="Test", host="wulver.njit.edu"), "u", {}, print).argv("true")
    opt = next(a for a in argv if a.startswith("GlobalKnownHostsFile="))
    assert '"/etc/ssh/ssh_known_hosts2"' in opt and '"/opt/site known_hosts"' in opt, opt
    argv = ssh.SshMaster(ClusterConfig(id="t", name="Test", host="login.example.edu"), "u", {}, print).argv("true")
    assert not any(a.startswith("GlobalKnownHostsFile=") for a in argv), argv


def test_the_computers_known_hosts_files_are_read_from_ssh_g(monkeypatch):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "user u\nglobalknownhostsfile /etc/a /etc/b\n"
                                           "userknownhostsfile none\nport 22\n", "")
    monkeypatch.setattr(ssh.subprocess, "run", run)
    assert ssh._ssh_g_known("wulver.njit.edu", 22) == (["/etc/a", "/etc/b"], [])
    assert calls[0][:2] == ["ssh", "-G"] and calls[0][-1] == "wulver.njit.edu"

    def broken(argv, **kw):
        raise OSError("no ssh")
    monkeypatch.setattr(ssh.subprocess, "run", broken)
    assert ssh._ssh_g_known("wulver.njit.edu", 22) == tuple(
        [str(f), str(f) + "2"] for f in (ssh_async.SYSTEM_KNOWN_HOSTS, ssh_async.KNOWN_HOSTS))


@pytest.mark.parametrize("yours", [["/home/jdoe/other"], [], ["ours"]])
def test_openssh_also_reads_the_file_where_a_trusted_key_is_saved(monkeypatch, yours):
    """Your ssh_config can name other files, or none."""
    yours = [str(ssh_async.KNOWN_HOSTS) if f == "ours" else f for f in yours]
    monkeypatch.setattr(ssh, "_known_files", lambda host, port: (["/etc/ssh/ssh_known_hosts"], yours))
    option = ssh.known_hosts_option("login.example.edu")
    if str(ssh_async.KNOWN_HOSTS) in yours:
        assert option == []
    else:
        assert option[0] == "-o" and option[1] == "UserKnownHostsFile=" + " ".join(
            f'"{f}"' for f in (*yours, ssh_async.KNOWN_HOSTS))


def test_a_program_of_an_older_hpc_hub_is_told_to_reopen_it(master):
    """An HPC Hub from before one-time tokens brings the bridge's own token: it is still refused, and both it (on its
    stderr) and the log say why and what to do."""
    argv = master.argv("echo hi")
    env = ssh_bridge.env_for(argv)
    env[ssh_bridge.TOKEN_ENV] = ssh_async.TOKEN
    old = subprocess.run(argv, env=env, capture_output=True, timeout=30)
    assert old.returncode != 0 and b"hi" not in old.stdout
    assert b"older HPC Hub" in old.stderr and b"open it again" in old.stderr, old.stderr
    assert any("older HPC Hub" in line for line in master.lines), master.lines


# -- the bridge's last words arrive: a program still sending its input when the bridge ends must not be reset ----------
# On Windows a reset drops what the program had not read yet: once the refusal above never arrived (2026-12-22).

def _ask_bridge(port: int, token: str, op: str, *args: str) -> socket.socket:
    s = socket.create_connection(("127.0.0.1", port), timeout=20)
    s.sendall(json.dumps({"token": token, "op": op, "args": args}).encode() + b"\n")
    return s


def _sends_on(s: socket.socket) -> bool:
    """Input sent after the bridge answered, for a moment: whether the connection takes it, without a reset."""
    try:
        for _ in range(10):
            s.sendall(ssh_bridge.frame(b"i", b"more"))
            time.sleep(0.02)
    except OSError:
        return False
    return True


def _rest(s: socket.socket) -> bytes:
    got = b""
    while data := s.recv(65536):
        got += data
    return got


@pytest.mark.parametrize(("what", "says", "code"), [
    ("older app", b"open it again", b"255"), ("not connected", b"Not connected", b"255"),
    ("unknown", b"Unknown request what", b"2"), ("done", b"hi", b"3"), ("refused", ssh.REFUSED.encode(), b"255")])
def test_the_bridges_last_words_arrive_while_a_program_still_sends(master, monkeypatch, what, says, code):
    token = ssh_async.TOKEN if what == "older app" else ssh_bridge.one_time(ssh_async.TOKEN)
    real = master._conn
    if what == "not connected":
        monkeypatch.setattr(master, "_conn", None)
    if what == "refused":
        async def no(*_a, **_k):
            raise asyncssh.ChannelOpenError(asyncssh.OPEN_ADMINISTRATIVELY_PROHIBITED, "open failed")
        monkeypatch.setattr(ssh_async, "_process", no)
    with _ask_bridge(master._port, token, *(("what",) if what == "unknown" else ("exec", "echo hi; exit 3"))) as s:
        first = s.recv(1)  # it answered, so it is about to end
        time.sleep(0.5)
        assert _sends_on(s), "the bridge reset the connection"
        got = first + _rest(s)
    monkeypatch.setattr(master, "_conn", real)
    assert says in got and got.endswith(ssh_bridge.frame(b"x", code)), got


def test_the_bridge_waits_only_a_while_for_a_program_that_never_ends(master, monkeypatch):
    monkeypatch.setattr(ssh_async, "LAST_WORDS_S", 0.5)
    with _ask_bridge(master._port, ssh_bridge.one_time(ssh_async.TOKEN), "what") as s:
        s.recv(1)
        began = time.monotonic()
        while _sends_on(s) and time.monotonic() - began < 60:
            pass
        assert time.monotonic() - began < 60


def test_the_bridge_ends_its_side_before_the_program_ends_its_own(master, monkeypatch):
    """A program that reads to the end before it closes must not wait for the bridge, which waits for it."""
    monkeypatch.setattr(ssh_async, "LAST_WORDS_S", 3600.0)
    with _ask_bridge(master._port, ssh_bridge.one_time(ssh_async.TOKEN), "what") as s:
        s.settimeout(60)  # only reached when the end never comes
        assert _rest(s).endswith(ssh_bridge.frame(b"x", b"2"))


def test_a_program_without_a_token_gets_nothing_and_isnt_waited_for(master, monkeypatch):
    monkeypatch.setattr(ssh_async, "LAST_WORDS_S", 120)
    with _ask_bridge(master._port, "x" * 64, "exec", "echo hi") as s:
        began = time.monotonic()
        try:
            got = _rest(s)
        except ConnectionError:  # closed with its request unread
            got = b""
        assert got == b"" and time.monotonic() - began < 40
        assert until(lambda: not _sends_on(s), 40)  # closed, not only its sending side


# -- a busy login: the server refuses a session past its MaxSessions (2026-12-21 report) -----------------------------
# OpenSSH's sshd answers a session past MaxSessions (10 by default) with OPEN_CONNECT_FAILED, "open failed"
# (test_ssh_sessions.py asks a real one); asyncssh raises it as ChannelOpenError. Nothing ran and the connection is
# fine, so wait for a free session as the OpenSSH path does.

class _Out:
    async def read(self, _n: int = -1) -> bytes:
        return b""


class _Proc:
    def __init__(self, conn: "_Busy"):
        self.conn, self.exit_status = conn, 0
        self.stdout = self.stderr = _Out()

    async def communicate(self):
        await asyncio.sleep(self.conn.hold)
        return b"done\n", b""

    async def wait_closed(self):
        pass

    def close(self):
        with self.conn.lock:
            self.conn.now -= 1


class _Busy:
    """A connection whose server refuses the first `refusals` sessions (every one with refusals=-1)."""

    def __init__(self, refusals: int = 0, hold: float = 0.0,
                 code: int = asyncssh.OPEN_CONNECT_FAILED, reason: str = "open failed"):
        self.refusals, self.hold, self.code, self.reason = refusals, hold, code, reason
        self.tries = self.now = self.most = 0
        self.lock = threading.Lock()

    async def create_process(self, *_args, **_kwargs):
        self.tries += 1
        if self.refusals:
            self.refusals -= 1
            raise asyncssh.ChannelOpenError(self.code, self.reason)
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
        return _Proc(self)


@pytest.fixture
def busy(monkeypatch):
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (0, 0, 0))
    lines: list[str] = []
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="Test", host="login.example.edu", port=22), "jdoe", {},
                                 lines.append)
    m.lines = lines
    yield m
    m._conn = None


def test_a_refused_session_waits_for_a_free_one(busy):
    busy._conn = _Busy(refusals=2)
    res = busy._run_plain("tmux -u list-sessions", 30)
    assert (res.returncode, res.stdout) == (0, "done\n") and busy._conn.tries == 3


def test_a_session_refused_every_time_says_so_and_keeps_the_connection(busy):
    busy._conn = _Busy(refusals=-1)
    res = busy._run_plain("tmux -u list-sessions", 30)
    assert res.returncode == 255 and ssh.REFUSED in res.stderr and "broke" not in res.stderr
    assert busy._conn.tries == len(ssh_async.REFUSED_WAITS) + 1 and busy.alive()


def test_a_closed_connection_is_not_waited_for(busy):
    busy._conn = _Busy(refusals=-1, reason="SSH connection closed")
    res = busy._run_plain("true", 30)
    assert res.returncode == 255 and ssh.REFUSED not in res.stderr and busy._conn.tries == 1


@pytest.mark.parametrize("code,again", [
    (asyncssh.OPEN_ADMINISTRATIVELY_PROHIBITED, True), (asyncssh.OPEN_CONNECT_FAILED, True),
    (asyncssh.OPEN_RESOURCE_SHORTAGE, True), (asyncssh.OPEN_UNKNOWN_CHANNEL_TYPE, False),
    (0xffffffff, False),  # asyncssh's own: the session opened, and no yes came for the command, which may have run
])
def test_only_a_session_that_never_opened_is_asked_for_again(busy, code, again):
    busy._conn = _Busy(refusals=1, code=code, reason="no")
    res = busy._run_plain("true", 30)
    assert (busy._conn.tries, res.returncode) == ((2, 0) if again else (1, 255))


def test_what_asyncssh_says_when_the_connection_closes_is_no_refusal(master):
    """The closing connection's own words are what tells it from a server's refusal with the same number."""
    async def go():
        conn = master._conn
        conn.abort()
        await conn.wait_closed()
        await conn.create_process("true")
    with pytest.raises(asyncssh.ChannelOpenError) as e:
        ssh_async.call(go(), 10)
    assert e.value.code == asyncssh.OPEN_CONNECT_FAILED and not ssh_async._refused(e.value)


def test_a_burst_of_plain_commands_waits_its_turn(busy):
    busy._conn = _Busy(hold=0.05)
    with ThreadPoolExecutor(12) as pool:
        got = list(pool.map(lambda i: busy._run_plain("git log", 120).returncode, range(12)))
    assert got == [0] * 12 and busy._conn.most == ssh.PLAIN_SESSIONS


class _Writer:
    def __init__(self):
        self.sent = b""

    def write(self, data: bytes) -> None:
        self.sent += data

    async def drain(self) -> None:
        pass

    def is_closing(self) -> bool:
        return False


def _bridge(conn: "_Busy") -> tuple[int, bytes]:
    async def go():
        reader, writer = asyncio.StreamReader(), _Writer()
        reader.feed_eof()
        return await ssh_async.AsyncSshMaster._bridge_exec(conn, "claude -p hi", reader, writer), writer.sent
    return ssh_async.call(go(), 10)


def test_a_bridged_command_refused_says_refused_so_its_caller_tries_again(busy):
    rc, sent = _bridge(_Busy(refusals=-1))
    assert rc == 255 and ssh.REFUSED.encode() in sent and b"broke" not in sent


def test_a_bridged_command_waits_for_a_free_session(busy):
    conn = _Busy(refusals=2)
    rc, _sent = _bridge(conn)
    assert rc == 0 and conn.tries == 3


def test_a_terminal_waits_for_a_free_session(busy):
    busy._conn = _Busy(refusals=2)
    ended = threading.Event()
    busy.open_channel("", 80, 24, lambda _data: None, lambda _code: ended.set())
    assert ended.wait(10) and busy._conn.tries == 3


@pytest.mark.skipif(sys.platform == "win32", reason="the login shells of a server")
@pytest.mark.parametrize("shell", ["bash", "tcsh", "zsh"])
def test_a_login_shell_that_greets_or_isnt_bash_changes_nothing(sshd, tmp_path, shell):
    """What the shell's start file prints isn't the command's output, and bash reads the command."""
    if not shutil.which(shell):
        pytest.skip(f"no {shell} here")
    greets = tmp_path / "greets"
    options = "-f -c" if shell != "bash" else "-c"
    greets.write_text(f"#!/bin/sh\necho 'Welcome to the lab!'\necho noise >&2\nexec {shell} {options} \"$1\"\n")
    greets.chmod(0o755)
    sshd.login_shell = [str(greets)]
    command = "x=(a 'b!'); if [[ ${x[1]} == b* ]]; then\n printf '%s\\n' \"${x[1]}\"\nfi; echo bad >&2; exit 5"
    m = login(sshd, answers([]))
    try:
        for fast in (True, False):
            res = m.on_login(command, fast=fast)
            assert (res.returncode, res.stdout) == (5, "b!\n") and res.stderr.strip() == "bad", res
        res = _bridged(m.argv("cat; echo bad >&2; exit 5"), input=b"\0data\xff", capture_output=True)
        assert (res.returncode, res.stdout, res.stderr.strip()) == (5, b"\0data\xff", b"bad")
        (tmp_path / "f.bin").write_bytes(b"\0\xff\r\n" * 50_000)
        res = _bridged(m.argv(f"cat {tmp_path}/f.bin"), capture_output=True)
        assert res.stdout == (tmp_path / "f.bin").read_bytes()
        stream_both_ways(m.open_stream("cat"))  # the desktop's: only VNC's own bytes, from the first one
        m.lines.clear()
        assert read_to_end(m.open_stream("x=(a 'b!'); printf %s \"${x[1]}\"; echo bad >&2")) == b"b!"
        assert wait_until(lambda: any("command said: bad" in line for line in m.lines)), m.lines
        assert not any("noise" in line for line in m.lines), m.lines
    finally:
        m.stop()


@pytest.mark.skipif(sys.platform == "win32", reason="the login shells of a server")
def test_a_stream_whose_shell_never_starts_the_command_gives_what_it_said(sshd, tmp_path):
    """No mark came, so what the login shell printed is the only reason there is."""
    closed = tmp_path / "closed"
    closed.write_text("#!/bin/sh\necho 'This account is closed'\nexit 1\n")
    closed.chmod(0o755)
    sshd.login_shell = [str(closed)]
    m = login(sshd, answers([]))
    try:
        assert read_to_end(m.open_stream("cat")) == b"This account is closed\n"
    finally:
        m.stop()


# -- a new key exchange on a connection that is open (every 1 GB or hour, and whenever the cluster likes) --------------

KINDS = ["ssh-ed25519", "ecdsa-sha2-nistp256", "ssh-rsa"]


@pytest.fixture
def exchanges(monkeypatch):
    """The key exchanges on the cluster's side of the connections, and the cluster's end of each."""
    seen, real = [], fake_sshd._Server.connection_made

    def made(self, conn):
        seen.append(conn)
        real(self, conn)
    monkeypatch.setattr(fake_sshd._Server, "connection_made", made)
    return seen


def exchange_again(conn, keys=None) -> None:
    """The cluster starts a new key exchange with the next thing it sends, showing keys from now on if they are
    given."""
    async def go():
        if keys:
            pairs = asyncssh.load_keypairs(keys)
            conn._server_host_keys = {alg: pair for pair in pairs for alg in pair.host_key_algorithms}
            conn._server_host_key_algs = list(conn._server_host_keys)
        conn._rekey_time = 0
    ssh_async.call(go(), 10)


def goes_on(m) -> bool:
    for _ in range(3):
        if m.run("echo there").stdout != "there\n":
            return False
    return m.alive()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("known", ["", "# mine", "other.example ssh-ed25519 AAAA\n"])
def test_the_first_connection_to_a_new_host_stays_at_a_new_key_exchange(sshd, exchanges, kind, known):
    sshd.key = asyncssh.generate_private_key(kind)
    sshd.stop()
    sshd.start()
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True)
    ssh_async.KNOWN_HOSTS.write_text(known)
    m = login(sshd, answers([]))
    try:
        text = ssh_async.KNOWN_HOSTS.read_text()
        for _ in range(3):
            exchange_again(exchanges[-1])
            assert goes_on(m), m.lines
        assert ssh_async.KNOWN_HOSTS.read_text() == text and text.count(_pub(sshd.key)) == 1  # added once
    finally:
        m.stop()


@pytest.mark.parametrize("limit", [{"rekey_bytes": 100_000}, {"rekey_seconds": 1}], ids=["bytes", "time"])
def test_the_first_connection_stays_past_the_limits_of_a_key_exchange(sshd, monkeypatch, limit):
    monkeypatch.setattr(ssh_async, "OPTIONS", {**ssh_async.OPTIONS, **limit})
    m = login(sshd, answers([]))
    try:
        for _ in range(3):
            assert len(m.run("head -c 300000 /dev/zero | tr '\\0' a").stdout) == 300_000, m.lines
            time.sleep(0.5)
        assert goes_on(m), m.lines
    finally:
        m.stop()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("before", ["new", "known"])
@pytest.mark.parametrize("meanwhile", ["as it was", "emptied", "gone", "has the other key"])
def test_another_key_at_a_new_key_exchange_is_always_refused(sshd, exchanges, kind, before, meanwhile):
    """Whatever known_hosts says by then: only the key this connection began with goes on."""
    known, other = ssh_async.KNOWN_HOSTS, asyncssh.generate_private_key(kind)
    known.parent.mkdir(parents=True)
    known.write_text(f"[127.0.0.1]:{sshd.port} {_pub(sshd.key)}\n" if before == "known" else "")
    m = login(sshd, answers([]))
    try:
        if meanwhile == "emptied":
            known.write_text("")
        elif meanwhile == "gone":
            known.unlink()
        elif meanwhile == "has the other key":
            known.write_text(f"[127.0.0.1]:{sshd.port} {_pub(other)}\n")
        text = known.read_text() if known.exists() else None
        exchange_again(exchanges[-1], [other])
        assert not goes_on(m) and not m.alive()
        # the last two: it knew another kind of key, said by this end or by the cluster's (asyncssh before 2.25)
        why = ("Host key is not trusted", "No matching host key algorithm", "Unable to find compatible server host key")
        assert any(w in line for line in m.lines for w in why), m.lines
        assert (known.read_text() if known.exists() else None) == text  # and never remembered
    finally:
        m.stop()


def test_the_next_connection_judges_the_key_anew(sshd, exchanges):
    """What one connection accepted is no pass for another: signing in again reads known_hosts as ever."""
    m = login(sshd, answers([]))
    ssh_async.KNOWN_HOSTS.write_text(f"[127.0.0.1]:{sshd.port} {_pub(asyncssh.generate_private_key('ssh-ed25519'))}\n")
    exchange_again(exchanges[-1])
    assert goes_on(m)
    m.stop()
    with pytest.raises(ssh.SshError):
        m.start(timeout=30)


# -- several first connections to a new host at the same moment --------------------------------------------------------

FIRST = """
import sys, time
from pathlib import Path
import asyncssh
from hpc_hub.core import new_host_key, ssh_async
folder, key = Path(sys.argv[1]), asyncssh.import_public_key(sys.argv[2])
ssh_async.KNOWN_HOSTS, ssh_async.SYSTEM_KNOWN_HOSTS = folder / "known_hosts", folder / "none"
read = ssh_async.AsyncSshMaster._known_hosts
# so that all of them are at it together
ssh_async.AsyncSshMaster._known_hosts = lambda *a, **k: (read(*a, **k), time.sleep(0.1))[0]
print("ready", flush=True)
sys.stdin.readline()
new_host_key._seen["new.example", 22] = new_host_key.Shown("new.example", "", 22, key)  # what this window showed
try:
    new_host_key.trust("new.example", 22, key.get_fingerprint())
    print(True)
except ValueError:
    print(False)
"""


def _at_once(folder: Path, keys: list) -> list[str]:
    """What each of several processes answers for its key, all asked at the same moment."""
    root = str(Path(ssh_async.__file__).parents[2])
    procs = [subprocess.Popen([sys.executable, "-c", FIRST, str(folder), _pub(k)], stdin=subprocess.PIPE, text=True,
                              stdout=subprocess.PIPE, cwd=root) for k in keys]
    try:
        for p in procs:
            assert p.stdout.readline() == "ready\n"
        for p in procs:
            p.stdin.write("\n")
            p.stdin.flush()
        return [p.communicate(timeout=60)[0].strip() for p in procs]
    finally:
        for p in procs:
            p.kill()


def test_first_connections_of_several_processes_all_take_the_same_key(tmp_path):
    key = asyncssh.generate_private_key("ssh-ed25519")
    assert _at_once(tmp_path, [key] * 5) == ["True"] * 5
    assert (tmp_path / "known_hosts").read_text() == f"new.example {_pub(key)}\n"  # added once


def test_of_several_processes_with_different_keys_only_one_key_is_taken(tmp_path):
    keys = [asyncssh.generate_private_key(k) for k in (*KINDS, "ssh-ed25519")]
    said = _at_once(tmp_path, keys)
    assert sorted(said) == ["False"] * 3 + ["True"]
    assert (tmp_path / "known_hosts").read_text() == f"new.example {_pub(keys[said.index('True')])}\n"


def test_two_first_connections_at_the_same_moment_both_sign_in(sshd, monkeypatch):
    """Both began before either had saved the key."""
    real, first = ssh_async.AsyncSshMaster._known_hosts, {}
    monkeypatch.setattr(ssh_async.AsyncSshMaster, "_known_hosts",
                        lambda self, strict=False, say=True: real(self, strict, say) if strict
                        else first.setdefault("empty", real(self, strict, say)))  # what each saw when it began
    masters = [login(sshd, answers([])) for _ in range(2)]
    try:
        assert all(m.alive() for m in masters)
        assert ssh_async.KNOWN_HOSTS.read_text() == f"[127.0.0.1]:{sshd.port} {_pub(sshd.key)}\n"
    finally:
        for m in masters:
            m.stop()


@pytest.mark.parametrize("line,taken", [("{host} {key}", True), ("{host} {other}\n{host} {key}", True),
                                        ("{host} {other}", False), ("@cert-authority {host} {key}", False),
                                        ("{host} {key}\n@revoked {host} {key}", False),
                                        ("other.example {other}", False)])
def test_a_key_that_is_known_by_now_is_taken_and_no_other(tmp_path, monkeypatch, line, taken):
    monkeypatch.setattr(ssh_async, "KNOWN_HOSTS", tmp_path / "known_hosts")
    monkeypatch.setattr(ssh_async, "SYSTEM_KNOWN_HOSTS", tmp_path / "none")
    key, other = (asyncssh.generate_private_key("ssh-ed25519") for _ in range(2))
    text = line.format(host="new.example", key=_pub(key), other=_pub(other)) + "\n"
    ssh_async.KNOWN_HOSTS.write_text(text)
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="T", host="new.example"), "u", {}, lambda said: None)
    assert m._known_by_now("new.example", "", 22, key.convert_to_public()) is taken
    assert ssh_async.KNOWN_HOSTS.read_text() == text  # a sign-in writes nothing there


# names OpenSSH compares letter by letter, though they look like a network that doesn't exist
NO_NETWORK = ["10.0.0.0/33", "10.0.0.1/8", "rack/3", "*/3", "!10.0.0.0/33", "[rack/3]:22"]


@pytest.mark.parametrize("name", NO_NETWORK)
@pytest.mark.parametrize("marker", ["", "@revoked "])
def test_a_name_that_cant_be_read_never_hides_the_lines_other_names(sshd, marker, name):
    """The host is known, or its key revoked, on a line that names a network that can't be: the other key is refused
    and the revoked one too, as with OpenSSH, and never taken as a new host's."""
    key = sshd.key if marker == "@revoked " else asyncssh.generate_private_key("ssh-ed25519")
    text = f"{marker}[127.0.0.1]:{sshd.port},{name} {_pub(key)}\n"
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True)
    ssh_async.KNOWN_HOSTS.write_text(text)
    with pytest.raises(ssh.SshError, match="Host key verification failed"):
        login(sshd, answers([]))
    assert ssh_async.KNOWN_HOSTS.read_text() == text and not sshd.duo  # not added, and nothing was asked


@pytest.mark.parametrize("name", NO_NETWORK)
def test_an_authority_beside_such_a_name_says_nothing_of_a_plain_key(sshd, name):
    """The server shows no certificate: its key is a new one, which is shown to you, as OpenSSH would ask."""
    text = f"@cert-authority [127.0.0.1]:{sshd.port},{name} {_pub(asyncssh.generate_private_key('ssh-ed25519'))}\n"
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True)
    ssh_async.KNOWN_HOSTS.write_text(text)
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port)
    with pytest.raises(ssh.SshError):
        new_host_key.settle(cfg, "u", None)  # nobody to ask
    assert sshd.users == [] and ssh_async.KNOWN_HOSTS.read_text() == text
    login(sshd, answers([])).stop()
    assert ssh_async.KNOWN_HOSTS.read_text() == text + f"[127.0.0.1]:{sshd.port} {_pub(sshd.key)}\n"


@pytest.mark.parametrize("name", NO_NETWORK)
def test_the_known_key_beside_a_name_that_cant_be_read_signs_in(sshd, name):
    text = f"junk\n|1|no/hash {_pub(sshd.key)}\n{name},[127.0.0.1]:{sshd.port} {_pub(sshd.key)}\n"
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True)
    ssh_async.KNOWN_HOSTS.write_text(text)
    m = login(sshd, answers([]))
    m.stop()
    assert ssh_async.KNOWN_HOSTS.read_text() == text  # known already: not added again
    assert any("known_hosts: 2 line(s) couldn't be read" in line for line in m.lines), m.lines  # the first two


def test_a_host_key_alias_with_a_slash_keeps_its_key(sshd, tmp_path, monkeypatch):
    """HostKeyAlias may be any word: the key remembered for it is the only one taken next time."""
    conf = tmp_path / "config"
    conf.write_text("Host *\n  HostKeyAlias rack/login\n")
    monkeypatch.setattr(ssh_async, "OPTIONS", {"client_keys": None, "agent_path": None, "config": [str(conf)]})
    for _ in range(2):
        login(sshd, answers([])).stop()
    text = ssh_async.KNOWN_HOSTS.read_text()
    assert text == f"rack/login,[rack/login]:{sshd.port} {_pub(sshd.key)}\n"  # added once
    ssh_async.KNOWN_HOSTS.write_text(text.replace(_pub(sshd.key), _pub(asyncssh.generate_private_key("ssh-ed25519"))))
    with pytest.raises(ssh.SshError, match="Host key verification failed"):
        login(sshd, answers([]))


def _lines(text: str, sshd) -> str:
    """OLD: the key that was known; NEW: the one the server shows now."""
    old = _pub(asyncssh.generate_private_key("ssh-ed25519"))
    keys = {"OLD": old, "NEW": _pub(sshd.key)}  # both at once: a key may have these letters in it
    return re.sub("OLD|NEW", lambda found: keys[found[0]], text) + "\n"


ONE_HASHED = "|1|////MzQ1Njc4OTAxMjM0NTY3ODk=|////MzQ1Njc4OTAxMjM0NTY3ODk="
# a host, and lines after which OpenSSH refuses the key NEW for it
REFUSED = [
    ("login3", f"login3,{ONE_HASHED} OLD"),
    ("login3", f"@revoked login3,{ONE_HASHED} NEW"),
    ("rack1.example.org", "*.example.org,!rack/* OLD"),
    ("login3", "login3 OLD\n*/3 NEW"),
    ("rack/login", "rack/login OLD\nrack/login,!rack/login NEW"),
    ("login3", "login3,@x,10.0.0.0/33 OLD"),
    ("login3", "login*,!*/3 OLD"),
    ("10.0.0.124", "10.0.0.*,!10.0.0.*/24 OLD"),
    ("10.1.2.3", "*,!10.0.0.0/8 OLD"),  # letters, not a network
    ("10.1.2.3", "10.1.2.3 OLD\n10.0.0.0/8 NEW"),
    ("login3", "LOGIN3,rack/3 OLD"),
    ("login3", "other OLD mine\x85login3 NEW\nlogin3 OLD"),
    ("login3", "# mine\x0clogin3 NEW\nlogin3 OLD"),
    ("login3", "é/x,login3 OLD"),
]


def _jumping(sshd, tmp_path, monkeypatch, known: str, alias: str = "localhost", port: int = 0, more: str = "") -> None:
    """Your own ssh_config, which leads to the server through itself, as jump host "hop" with the name alias."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    asyncssh.generate_private_key("ssh-ed25519").write_private_key(home / ".ssh" / "id")
    (home / ".ssh" / "config").write_text(
        f"Host 127.0.0.1\n  ProxyJump u@hop\nHost hop\n  HostName localhost\n  Port {port or sshd.port}\n"
        f"  HostKeyAlias {alias}\n{more}Host *\n  IdentityFile ~/.ssh/id\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(ssh_async, "OPTIONS", {"agent_path": None})  # the config where asyncssh looks for it itself
    monkeypatch.setattr(ssh_async, "KNOWN_HOSTS", home / ".ssh" / "known_hosts")
    ssh_async.KNOWN_HOSTS.write_bytes(known.encode("utf-8", "surrogateescape"))
    sshd.takes_keys = True


def _copies() -> list[Path]:
    return [f for f in ssh_async.runtime_dir().glob(ssh_async.COPY + "*") if f.is_dir()]


@pytest.mark.parametrize("host,lines", REFUSED)
def test_a_key_openssh_refuses_is_refused(sshd, tmp_path, monkeypatch, host, lines):
    conf = tmp_path / "config"
    conf.write_text(f"Host *\n  HostKeyAlias {host}\n")
    monkeypatch.setattr(ssh_async, "OPTIONS", {"client_keys": None, "agent_path": None, "config": [str(conf)]})
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True)
    text = _lines(lines, sshd).encode()
    ssh_async.KNOWN_HOSTS.write_bytes(text)
    with pytest.raises(ssh.SshError, match="Host key verification failed"):
        login(sshd, answers([]))
    assert ssh_async.KNOWN_HOSTS.read_bytes() == text and not sshd.duo


@pytest.mark.parametrize("host,lines", REFUSED)
def test_a_key_openssh_refuses_is_refused_for_a_jump_host_too(sshd, tmp_path, monkeypatch, host, lines):
    # the plain line would let a revoked key in, if the other one were lost
    known = lines + (f"\n{host} NEW" if lines.startswith("@revoked") else "")
    _jumping(sshd, tmp_path, monkeypatch, _lines(known, sshd), host)
    with pytest.raises(ssh.SshError, match="Host key verification failed") as e:
        login(sshd, answers([]))
    assert "localhost" in str(e.value) and not sshd.users and not _copies()


@pytest.mark.parametrize("jump", [False, True])
@pytest.mark.parametrize("host,names", [(host, lines.split("\n")[0].split(" ")[-2]) for host, lines in REFUSED
                                        if lines.endswith("OLD") and "\n" not in lines])
def test_a_revoked_key_is_refused_and_called_revoked(sshd, tmp_path, monkeypatch, host, names, jump):
    """The same names behind @revoked, beside a line that knows the key."""
    known = _lines(f"{host} NEW\n@revoked {names} NEW", sshd)
    _jumping(sshd, tmp_path, monkeypatch, known, host)
    if not jump:
        conf = tmp_path / "direct"
        conf.write_text(f"Host *\n  HostKeyAlias {host}\n")
        monkeypatch.setattr(ssh_async, "OPTIONS", {"client_keys": None, "agent_path": None, "config": [str(conf)]})
    with pytest.raises(ssh.SshError) as e:
        login(sshd, answers([]))
    said = str(e.value)
    assert said.startswith("Host key verification failed") and "marked as revoked" in said, said
    assert str(ssh_async.KNOWN_HOSTS) in said and ("localhost" if jump else "127.0.0.1") in said and not sshd.duo
    assert "is not the server it was before" not in said


def test_a_revoked_key_names_the_file_that_says_so(sshd):
    for f in (ssh_async.KNOWN_HOSTS, ssh_async.SYSTEM_KNOWN_HOSTS):
        f.parent.mkdir(parents=True)
    ssh_async.SYSTEM_KNOWN_HOSTS.write_text(f"@revoked [127.0.0.1]:{sshd.port} {_pub(sshd.key)}\n")
    with pytest.raises(ssh.SshError, match="marked as revoked") as e:
        login(sshd, answers([]))
    assert str(ssh_async.SYSTEM_KNOWN_HOSTS) in str(e.value)


@pytest.mark.parametrize("bad", ["junk", "@what other.example NEW", "other.example,10.0.0.0/33 NEW",
                                 "\udcff\udcfe OLD"])
def test_a_bad_line_never_hides_a_jump_hosts_key(sshd, tmp_path, monkeypatch, bad):
    """asyncssh reads known_hosts for a jump host by itself, and gives up on the whole file over one line."""
    text = _lines(f"{bad}\n[localhost]:{sshd.port} NEW", sshd)
    _jumping(sshd, tmp_path, monkeypatch, text)
    login(sshd, answers([])).stop()
    # the jump host for the look at the cluster's key, then it and the cluster; and nothing is left behind
    assert len(sshd.users) == 3 and not _copies()
    ssh_async.KNOWN_HOSTS.write_bytes(text.replace(f"[localhost]:{sshd.port}", "elsewhere.example")
                                      .encode("utf-8", "surrogateescape"))
    with pytest.raises(ssh.SshError, match="jump host localhost"):  # and one that isn't known is still refused
        login(sshd, answers([]))


@pytest.mark.parametrize("right", [True, False])
def test_a_jump_hosts_own_known_hosts_file_is_the_one_that_counts(sshd, tmp_path, monkeypatch, right):
    """UserKnownHostsFile in your ssh_config: that file, and not your usual one, as with OpenSSH."""
    theirs = tmp_path / "theirs"
    yours, its = ("localhost OLD", "localhost NEW") if right else ("localhost NEW", "localhost OLD")
    theirs.write_text(_lines(f"junk\n{its}", sshd))  # asyncssh alone would give up on this file
    _jumping(sshd, tmp_path, monkeypatch, _lines(yours, sshd), more=f"  UserKnownHostsFile {theirs.as_posix()}\n")
    if right:
        login(sshd, answers([])).stop()
        assert len(sshd.users) == 3
    else:
        with pytest.raises(ssh.SshError, match="jump host localhost"):
            login(sshd, answers([]))


def test_a_jump_hosts_own_jump_host_is_known_too(sshd, tmp_path, monkeypatch):
    _jumping(sshd, tmp_path, monkeypatch, _lines("localhost,first NEW", sshd),
             more=f"  ProxyJump u@far\nHost far\n  HostName localhost\n  Port {sshd.port}\n  HostKeyAlias first\n")
    login(sshd, answers([])).stop()
    assert len(sshd.users) == 5  # both jump hosts twice


def test_a_copy_that_cant_be_removed_never_fails_the_login(sshd, tmp_path, monkeypatch):
    _jumping(sshd, tmp_path, monkeypatch, _lines("localhost NEW", sshd))
    said = []
    monkeypatch.setattr(ssh_async.applog, "note", said.append)

    def held(folder, *a, **k):
        raise PermissionError(13, "used by another program", str(folder))
    with monkeypatch.context() as m:
        m.setattr(ssh_async.shutil, "rmtree", held)
        master = login(sshd, answers([]))
    try:
        assert master.alive() and len(_copies()) == 2 and any("stays for now" in line for line in said), said
    finally:
        master.stop()
        for folder in _copies():  # the other tests look for leftovers, in whatever order they run
            ssh_async.shutil.rmtree(folder)


def test_copies_that_were_left_behind_go_once_they_are_old(sshd):
    old, new, other = (ssh_async.runtime_dir() / name for name in ("known-old", "known-new", "else"))
    for folder in (old, new, other):
        folder.mkdir()
        (folder / "known_hosts").write_text("")
    for folder in (old, other):
        os.utime(folder, (1_000_000_000, 1_000_000_000))
    try:
        login(sshd, answers([])).stop()
        assert not old.exists() and new.exists() and other.exists()
    finally:
        for folder in (new, other):
            ssh_async.shutil.rmtree(folder, ignore_errors=True)


@pytest.mark.parametrize("jump", [False, True])
def test_a_long_known_hosts_is_read_away_from_the_other_connections(sshd, tmp_path, monkeypatch, jump):
    """Every connection waits while the loop is busy, so what takes long in a long file is done in another thread."""
    known = "".join(f"*.h{n}.example,h{n}/x OLD\n" for n in range(500)) + f"localhost,[127.0.0.1]:{sshd.port} NEW"
    _jumping(sshd, tmp_path, monkeypatch, _lines(known, sshd))
    if not jump:
        monkeypatch.setattr(ssh_async, "OPTIONS", {"client_keys": None, "agent_path": None, "config": []})
    on_loop, elsewhere = [], []
    split, find = known_hosts.File.__init__, known_hosts.listed

    def where() -> list:
        try:
            asyncio.get_running_loop()
            return on_loop
        except RuntimeError:
            return elsewhere

    def read(self, data):
        where().append("read")
        split(self, data)

    def listed(name, names):
        if b"127.0.0.1]" in name or name == b"localhost":  # the address alone isn't known before
            where().append("looked up")
        return find(name, names)
    known_hosts.read.cache_clear()
    monkeypatch.setattr(known_hosts.File, "__init__", read)
    monkeypatch.setattr(known_hosts, "listed", listed)
    login(sshd, answers([])).stop()
    assert "read" in elsewhere and "looked up" in elsewhere and not on_loop


@pytest.mark.parametrize("end", ["\n", "\r\n"])
def test_a_good_known_hosts_says_nothing_of_skipped_lines(sshd, end):
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True)
    text = _lines(f"# mine\n\nrack/3,10.0.0.0/33 OLD\n[127.0.0.1]:{sshd.port} NEW", sshd)
    ssh_async.KNOWN_HOSTS.write_text(text, newline=end)
    m = login(sshd, answers([]))
    m.stop()
    assert not [line for line in m.lines if "skipped" in line]


@pytest.mark.parametrize("offered,old", [("ssh-rsa", True), ("ssh-rsa,ssh-dss", True), ("ssh-rsa,ssh-ed25519", False),
                                         ("rsa-sha2-256", False)])
def test_only_a_server_with_nothing_but_sha1_is_called_outdated(offered, old):
    said = ssh_async.old_key_message("h", f"No matching host key algorithm found, sent a,b and received {offered}")
    assert bool(said) is old


def test_a_jump_host_with_only_sha1_signatures_is_the_one_named(sshd, own_sshd, tmp_path, monkeypatch):
    own_sshd.key, own_sshd.key_algs = asyncssh.generate_private_key("ssh-rsa"), ["ssh-rsa"]
    own_sshd.start()
    _jumping(sshd, tmp_path, monkeypatch, f"hop1 {_pub(own_sshd.key)}\n", "hop1", own_sshd.port)
    with pytest.raises(ssh.SshError, match="SHA-1") as e:
        login(sshd, answers([]))
    assert "localhost" in str(e.value) and "127.0.0.1" not in str(e.value)


def test_ssh_settings_that_cant_be_read_are_named(sshd, tmp_path, monkeypatch):
    conf = tmp_path / "config"
    conf.write_text("Host *\n  Port many\n")
    monkeypatch.setattr(ssh_async, "OPTIONS", {"client_keys": None, "agent_path": None, "config": [str(conf)]})
    with pytest.raises(ssh.SshError, match="config line 2: Invalid Port"):
        login(sshd, answers([]))


@pytest.fixture
def own_sshd(tmp_path, sshd):
    """Another server, started by the test once its key is set."""
    server = fake_sshd.FakeSshd(tmp_path / "own")
    yield server
    server.stop()


@pytest.mark.parametrize("names, says", [(["other.example"], "principal mismatch"), ([], "no principals")])
def test_a_host_certificate_that_isnt_accepted_is_said_so(own_sshd, names, says):
    """Its key may be the one it always had: the message doesn't say that the server is another one."""
    ca, key = (asyncssh.generate_private_key("ssh-ed25519") for _ in range(2))
    own_sshd.key = (key, ca.generate_host_certificate(key, "h", principals=names))
    own_sshd.start()
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True, exist_ok=True)
    ssh_async.KNOWN_HOSTS.write_text(f"@cert-authority [127.0.0.1]:{own_sshd.port} {_pub(ca)}\n")
    with pytest.raises(ssh.SshError) as e:
        login(own_sshd, answers([]))
    said = str(e.value)
    assert said.startswith("Host key verification failed") and says in said, said
    assert "is not the server it was before" not in said


@pytest.mark.parametrize("known", [False, True, "another kind"])
def test_a_server_with_only_sha1_signatures_is_said_so(own_sshd, known):
    """No list of forty algorithms: what the server offers, and that it is too old to be accepted. When a key of
    another kind is known for it, that comes first: it is a changed key."""
    own_sshd.key, own_sshd.key_algs = asyncssh.generate_private_key("ssh-rsa"), ["ssh-rsa"]
    own_sshd.start()
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True, exist_ok=True)
    was = own_sshd.key if known is True else asyncssh.generate_private_key("ssh-ed25519")
    ssh_async.KNOWN_HOSTS.write_text(f"[127.0.0.1]:{own_sshd.port} {_pub(was)}\n" if known else "")
    with pytest.raises(ssh.SshError) as e:
        login(own_sshd, answers([]))
    said = str(e.value)
    if known == "another kind":
        assert "is not the server it was before" in said, said
        return
    assert "SHA-1" in said and "(ssh-rsa)" in said and "127.0.0.1" in said and "sent " not in said, said


def test_a_jump_host_that_isnt_known_is_named(sshd, tmp_path, monkeypatch):
    """Your ssh_config leads through another server first: when that one's key isn't known, the message says so, not
    that the cluster changed."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    conf = home / ".ssh" / "config"
    conf.write_text(f"Host cluster.example\n  ProxyJump u@localhost:{sshd.port}\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(ssh_async, "OPTIONS", {"agent_path": None, "config": [str(conf)]})
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="T", host="cluster.example"), "u", {}, lambda said: None)
    with pytest.raises(ssh.SshError) as e:
        m.start(timeout=30)
    said = str(e.value)
    assert said.startswith("Host key verification failed") and "jump host localhost" in said, said
    assert "is not the server it was before" not in said and "cluster.example" in said
    assert ssh_async.KNOWN_HOSTS.read_text() == ""  # and nothing is taken as new


# -- a refused key: the window says the true reason --------------------------------------------------------------------

CHANGED = "is not the server it was before"


def _refused(sshd) -> tuple[str, list[str]]:
    """What the window says of a login that isn't let in, and what it had asked by then."""
    asked: list[str] = []
    with pytest.raises(ssh.SshError) as e:
        login(sshd, answers(asked))
    return str(e.value), asked


@contextmanager
def _turn_held():
    """Another HPC Hub is at known_hosts (any other open file of the lock counts as another one)."""
    fd = os.open(ssh_async.runtime_dir() / ssh_async.KNOWN_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    assert ssh_async.try_lock(fd)
    try:
        yield lambda: ssh_async.unlock(fd)
    finally:
        os.close(fd)


def test_a_turn_that_never_comes_is_said_and_nothing_is_saved(sshd):
    with _turn_held():
        said, asked = _refused(sshd)
    assert CHANGED not in said and "Host key verification failed" not in said, said
    assert "Another HPC Hub" in said and "ry again" in said and "127.0.0.1" in said, said
    assert not ssh_async.KNOWN_HOSTS.exists() and asked == [] and sshd.users == []


def test_a_turn_that_comes_late_is_waited_for(sshd):
    asked: list[str] = []
    with _turn_held() as let_go:
        threading.Timer(0.8, let_go).start()
        m = login(sshd, answers(asked))
    try:
        assert m.alive() and asked == ["Password: ", fake_sshd.DUO]  # asked once
        assert ssh_async.KNOWN_HOSTS.read_text() == f"[127.0.0.1]:{sshd.port} {_pub(sshd.key)}\n"
    finally:
        m.stop()


@pytest.mark.parametrize("error", [None, ConnectionResetError("reset")])
def test_the_late_end_of_a_try_that_was_given_up_says_nothing_of_the_new_one(master, error):
    current, said = master._client, list(master.lines)
    given_up = ssh_async._Client(master)
    master._client = current
    given_up.connection_lost(error)
    assert master.alive() and master.lines == said
    current.connection_lost(error)
    assert not master.alive() and len(master.lines) == len(said) + 1


def _other_key_known(sshd, file: Path, kind: str = "ssh-ed25519") -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f"[127.0.0.1]:{sshd.port} {_pub(asyncssh.generate_private_key(kind))}\n")


def test_a_changed_key_is_said_to_be_one_whoever_has_the_turn(sshd):
    _other_key_known(sshd, ssh_async.KNOWN_HOSTS)
    with _turn_held():
        said, _ = _refused(sshd)
    assert CHANGED in said, said


@pytest.mark.parametrize("known", ["a folder", "in a file"])
def test_a_known_hosts_that_cant_be_used_is_named(sshd, known):
    file = ssh_async.KNOWN_HOSTS
    if known == "a folder":
        file.mkdir(parents=True)
    else:
        file.parent.write_text("")
    said, asked = _refused(sshd)
    assert CHANGED not in said and "Host key verification failed" not in said and "connect to host" not in said, said
    assert str(file if known == "a folder" else file.parent) in said and asked == [], said


def test_a_changed_key_is_said_to_be_one_when_your_known_hosts_cant_be_read(sshd):
    ssh_async.KNOWN_HOSTS.mkdir(parents=True)
    _other_key_known(sshd, ssh_async.SYSTEM_KNOWN_HOSTS)
    said, _ = _refused(sshd)
    assert CHANGED in said and str(ssh_async.SYSTEM_KNOWN_HOSTS) in said, said


@pytest.mark.parametrize("known,shown", [(a, b) for a in KINDS for b in KINDS if a != b])
def test_a_changed_key_of_another_kind_is_said_to_be_one(sshd, known, shown):
    sshd.key = asyncssh.generate_private_key(shown)
    sshd.stop()
    sshd.start()
    _other_key_known(sshd, ssh_async.KNOWN_HOSTS, known)
    text = ssh_async.KNOWN_HOSTS.read_text()
    said, asked = _refused(sshd)
    assert said.startswith("Host key verification failed") and CHANGED in said, said
    assert str(ssh_async.KNOWN_HOSTS) in said and asked == [] and ssh_async.KNOWN_HOSTS.read_text() == text


@contextmanager
def _hangs_up(host_key_algs: bytes):
    """A server that says which kinds of key it has and hangs up without a word, as OpenSSH's does when none fits."""
    def names(n: bytes) -> bytes:
        return len(n).to_bytes(4, "big") + n
    both = [b"aes128-ctr"] * 2 + [b"hmac-sha2-256"] * 2 + [b"none"] * 2 + [b""] * 2
    init = b"\x14" + bytes(16) + b"".join(map(names, [b"curve25519-sha256", host_key_algs, *both])) + bytes(5)
    pad = 8 - (len(init) + 5) % 8 + 8
    packet = (len(init) + pad + 1).to_bytes(4, "big") + bytes([pad]) + init + bytes(pad)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        def serve():
            conn, _ = listener.accept()
            with conn:
                conn.sendall(b"SSH-2.0-OpenSSH_9.9\r\n" + packet)
                conn.settimeout(10)
                got = b""
                while b"ssh-userauth" not in got and b"curve25519" not in got and (more := conn.recv(65536)):
                    got += more
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        yield types.SimpleNamespace(port=listener.getsockname()[1])
        thread.join(15)


@pytest.mark.parametrize("known,has,changed", [("ssh-ed25519", b"rsa-sha2-512,rsa-sha2-256", True),
                                               ("ssh-rsa", b"ssh-ed25519", True),
                                               ("ssh-rsa", b"ssh-rsa", False),  # the known kind, signed the old way
                                               ("ssh-ed25519", b"rsa-sha2-512,ssh-ed25519", False),
                                               ("", b"kind-of-tomorrow", False)])
def test_a_server_that_hangs_up_changed_its_key_only_when_it_has_none_of_the_known_kind(known, has, changed):
    with _hangs_up(has) as server:
        if known:
            _other_key_known(server, ssh_async.KNOWN_HOSTS, known)
        said, asked = _refused(server)
    assert (CHANGED in said) is changed and asked == [], said


def _counted(monkeypatch) -> list:
    """One entry for each connection a sign-in made."""
    made, connect = [], asyncssh.create_connection

    async def count(*args, **kw):
        made.append(1)
        return await connect(*args, **kw)
    monkeypatch.setattr(asyncssh, "create_connection", count)
    return made


@pytest.mark.parametrize("why", ["changed", "unreadable"])
def test_a_refused_key_isnt_tried_again(sshd, monkeypatch, why):
    if why == "changed":
        _other_key_known(sshd, ssh_async.KNOWN_HOSTS)
    else:
        ssh_async.KNOWN_HOSTS.mkdir(parents=True)
    made = _counted(monkeypatch)
    _refused(sshd)
    assert len(made) == 1


def test_a_connection_that_is_reset_says_a_changed_key_too(monkeypatch):
    """The cluster has no key of the known kind, and its end of the connection came as the system's error."""
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="T", host="cluster.example"), "u", {}, lambda said: None)
    kinds = [b"curve25519-sha256", b"rsa-sha2-512"]
    said = b"\x14" + bytes(16) + b"".join(len(n).to_bytes(4, "big") + n for n in kinds)
    known = asyncssh.generate_private_key("ssh-ed25519").convert_to_public()

    async def reset(_timeout):
        m._client = types.SimpleNamespace(conn=types.SimpleNamespace(
            get_server_host_key=lambda: None, _server_kexinit=said, _trusted_host_keys=[known], _trusted_ca_keys=[]))
        raise ConnectionResetError(104, "Connection reset by peer")
    monkeypatch.setattr(m, "_connect", reset)
    with pytest.raises(ssh.SshError, match=CHANGED):
        m.start(timeout=5)


def test_a_read_that_fails_halfway_names_its_own_file(sshd, monkeypatch):
    ssh_async.SYSTEM_KNOWN_HOSTS.parent.mkdir(parents=True, exist_ok=True)
    ssh_async.SYSTEM_KNOWN_HOSTS.write_text("")
    read = Path.read_bytes

    def halfway(self, *args, **kw):
        if self == ssh_async.SYSTEM_KNOWN_HOSTS:
            raise OSError(5, "Input/output error")  # names no file
        return read(self, *args, **kw)
    monkeypatch.setattr(Path, "read_bytes", halfway)
    said, _ = _refused(sshd)
    assert str(ssh_async.SYSTEM_KNOWN_HOSTS) in said and "Input/output error" in said, said
