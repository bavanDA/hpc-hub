"""A big transfer into the cluster shares the connection fairly (hpc_hub/core/ssh_turns.py): 2026-12-24, two pushes of
tens of MB held up the connection checks until the login was taken for lost, and Duo asked again.

The link here (Link) counts bytes and stands still when it has let its share pass, so nothing depends on how fast this
computer is: a check must get through while a few MB pass, not after everything the server would take."""

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest

asyncssh = pytest.importorskip("asyncssh")

from hpc_hub.core import ssh, ssh_async, ssh_bridge  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from tests.core.test_ssh_async import answers, master  # noqa: E402, F401
from tests.helpers import until  # noqa: E402

MB = 1024 * 1024
BIG = 48 * MB  # what is sent, and what the server takes at once (as a server built for fast links does)
FEW = 8 * MB  # what may pass before a check is answered: far more than is kept ready, far less than BIG


class Link:
    """A local port that leads to the server. Up to `left` more bytes go in (None: all); the answers always pass."""

    def __init__(self, to: int):
        self.to, self.left, self.passed, self.turn = to, None, 0, threading.Condition()
        self.server = socket.socket()
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen()
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def let(self, left: int | None) -> None:
        with self.turn:
            self.left = left
            self.turn.notify_all()

    def _accept(self) -> None:
        while True:
            try:
                near, _ = self.server.accept()
            except OSError:  # closed
                return
            far = socket.create_connection(("127.0.0.1", self.to))
            threading.Thread(target=self._pipe, args=(near, far, True), daemon=True).start()
            threading.Thread(target=self._pipe, args=(far, near, False), daemon=True).start()

    def _pipe(self, src: socket.socket, dst: socket.socket, counts: bool) -> None:
        try:
            while True:
                if counts:
                    with self.turn:
                        self.turn.wait_for(lambda: self.left is None or self.left > 0)
                if not (data := src.recv(16384)):
                    break
                dst.sendall(data)
                if counts:
                    with self.turn:
                        self.passed += len(data)
                        if self.left is not None:
                            self.left -= len(data)
        except OSError:  # an end went away
            pass
        for s in (src, dst):
            s.close()

    def close(self) -> None:
        self.let(None)
        self.server.close()


@pytest.fixture
def slow(sshd):
    """A login over a Link to a server that takes BIG at once, with a quick shell open."""
    sshd.stop()
    sshd.window = BIG
    sshd.start()
    link = Link(sshd.port)
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="T", host="127.0.0.1", port=link.port), "u", {},
                                 lambda said: None, answers([]))
    m.start(timeout=30)
    assert m.run("echo hi").stdout == "hi\n"
    yield m, link
    link.close()
    m.stop()


class Push:
    """Data into a command through the bridge, as git push does it."""

    def __init__(self, m, command: str, data: bytes, when: threading.Event | None = None):
        argv = m.argv(command)
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env=ssh_bridge.env_for(argv))
        self.taken, self.data, self.when = 0, data, when
        self.feeder = threading.Thread(target=self._feed, daemon=True)
        self.feeder.start()

    def _feed(self) -> None:
        if self.when:
            self.when.wait()
        try:
            for i in range(0, len(self.data), 65536):
                self.proc.stdin.write(self.data[i:i + 65536])
                self.proc.stdin.flush()
                self.taken += 65536
            self.proc.stdin.close()
        except OSError:  # stopped
            pass

    def end(self) -> bytes:
        out = self.proc.stdout.read()
        self.feeder.join(60)
        assert self.proc.wait(60) == 0
        return out


def answered_within(link: Link, ask, most: int) -> bool:
    """Whether ask() is answered with at most this many more bytes let through."""
    got = []
    t = threading.Thread(target=lambda: got.append(ask()), daemon=True)
    t.start()
    time.sleep(1)  # it is asked by now; and a little at a time, or it all passes before a slow computer asked
    for _ in range(most // 65536):
        if got:
            break
        link.let(65536)
        until(lambda: got or link.left <= 0, 60)
        time.sleep(0.01)
    ok = bool(until(lambda: got, 15))  # now: it is answered in the end, once everything passed
    link.let(None)
    t.join(120)
    return ok


def piled_up(m, link: Link, before: int, taken=lambda: 0) -> bool:
    """The transfer is under way, the link stands still, and so does all that waits for it on our side."""
    seen = [None]

    def still() -> bool:
        now = taken(), m._conn._transport.get_write_buffer_size()
        same, seen[0] = seen[0] == now, now
        time.sleep(0.5)
        return same
    return until(lambda: link.passed - before > MB and link.left <= 0, 60) and until(still, 60)


@pytest.mark.parametrize("ask", ["check", "command"])
def test_a_check_and_a_small_command_get_through_a_big_push(slow, ask):
    m, link = slow
    data, before = os.urandom(MB) * (BIG // MB), link.passed
    link.let(2 * MB)
    push = Push(m, "wc -c", data)
    assert piled_up(m, link, before, lambda: push.taken)
    held = {"check": lambda: m.on_login(ssh.CHECK, timeout=100), "command": lambda: m.run("echo ok", timeout=100)}
    assert answered_within(link, held[ask], FEW), "it waited behind the push"
    assert str(BIG) in push.end().decode()
    assert m.alive()


def test_a_push_does_not_gather_in_our_memory(slow, monkeypatch):
    """What HPC Hub holds itself; the system's own buffers between two programs differ from computer to computer."""
    m, link = slow
    readers, real = [], ssh_async.read_request

    async def noted(reader, token):
        readers.append(reader)
        return await real(reader, token)
    monkeypatch.setattr(ssh_async, "read_request", noted)

    def held() -> int:
        conn = m._conn
        return (sum(len(r._buffer) for r in readers) + conn._transport.get_write_buffer_size()
                + sum(c._send_buf_len for c in list(conn._channels.values())))
    before = link.passed
    link.let(2 * MB)
    push = Push(m, "wc -c", os.urandom(MB) * (BIG // MB))
    assert piled_up(m, link, before, lambda: push.taken)
    assert len(readers) == 1 and 0 < held() < 2 * MB, f"{held() / MB:.0f} MB are held while 2 MB passed"
    link.let(None)
    assert str(BIG) in push.end().decode()


def test_a_check_gets_through_a_big_upload(slow, tmp_path, sshd):
    m, link = slow
    (tmp_path / "big").write_bytes(os.urandom(MB) * (BIG // MB))
    before = link.passed
    link.let(2 * MB)
    argv = m.copy_argv(str(tmp_path / "big"), ":big")
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, env=ssh_bridge.env_for(argv))
    assert piled_up(m, link, before)
    assert answered_within(link, lambda: m.on_login(ssh.CHECK, timeout=100), FEW), "it waited behind the upload"
    assert p.wait(120) == 0
    assert (sshd.root / "big").stat().st_size == BIG


def test_two_pushes_take_turns(slow):
    m, link = slow
    go = threading.Event()
    second = Push(m, "echo up; wc -c", b"x" * 65536, go)
    assert second.proc.stdout.readline() == b"up\n"  # it runs, and waits for its input
    before = link.passed
    link.let(2 * MB)
    first = Push(m, "wc -c", os.urandom(MB) * (BIG // MB))
    assert piled_up(m, link, before, lambda: first.taken)
    go.set()
    assert until(lambda: second.taken, 60)
    assert answered_within(link, second.end, FEW), "the second one waited"
    assert str(BIG) in first.end().decode()


@pytest.mark.parametrize("size", [100, 200_000, 3_000_000])
def test_a_long_request_and_what_follows_it_arrive_whole(master, size):  # noqa: F811
    """The request line may be far longer than what is kept ready of the input after it."""
    sock = socket.create_connection(("127.0.0.1", master._port))
    line = json.dumps({"token": ssh_bridge.one_time(ssh_async.TOKEN), "op": "exec",
                       "args": ["cat; : " + "x" * (size if size < 100_000 else 100)], "more": "y" * size})
    data = os.urandom(MB)
    with sock:
        threading.Thread(target=lambda: sock.sendall(line.encode() + b"\n" + ssh_bridge.frame(b"i", data)
                                                     + ssh_bridge.frame(b"c")), daemon=True).start()
        reader, got = sock.makefile("rb"), b""
        while True:
            kind, n = ssh_bridge.HEAD.unpack(reader.read(ssh_bridge.HEAD.size))
            part = reader.read(n)
            if kind == b"x":
                break
            got += part if kind == b"o" else b""
    assert part == b"0" and got == data


def test_a_link_that_stands_still_is_still_noticed(slow):
    m, link = slow
    before = link.passed
    link.let(2 * MB)
    push = Push(m, "wc -c", os.urandom(MB) * (BIG // MB))
    assert piled_up(m, link, before, lambda: push.taken)
    with pytest.raises(subprocess.TimeoutExpired):
        for _ in range(3):  # the server's last words may still come during the first
            m.on_login(ssh.CHECK, timeout=2)
    push.proc.kill()


def test_a_check_that_waited_too_long_counts_what_the_server_said_meanwhile(master, monkeypatch):  # noqa: F811
    """A link so slow that even a little takes longer than a check waits: the server that goes on taking the data is
    there. One that says nothing, or a login with nothing to send, is not excused."""
    def late(timeout):
        raise subprocess.TimeoutExpired(ssh.CHECK, timeout)
    monkeypatch.setattr(master, "_ask", late)
    turns = master._turns
    with pytest.raises(subprocess.TimeoutExpired):  # nothing sent, nothing heard
        master.on_login(ssh.CHECK, timeout=1)

    def while_waiting(ago: float, given: int):
        def ask(timeout):
            turns.heard = time.monotonic() - ago
            turns.given += given
            late(timeout)
        monkeypatch.setattr(master, "_ask", ask)
    while_waiting(4000, MB)  # heard, but long before the check gave up: the link broke during the transfer
    with pytest.raises(subprocess.TimeoutExpired):
        master.on_login(ssh.CHECK, timeout=9000)
    while_waiting(0, 0)
    with pytest.raises(subprocess.TimeoutExpired):
        master.on_login(ssh.CHECK, timeout=9000)
    while_waiting(0, MB)
    assert master.on_login(ssh.CHECK, timeout=9000).returncode == 0


def both_ways(m) -> None:
    data = os.urandom(6 * MB)
    got = Push(m, "cat", data).end()
    assert len(got) == len(data) and hashlib.sha256(got).digest() == hashlib.sha256(data).digest()


def test_every_byte_arrives_while_the_keys_change(sshd, monkeypatch):
    """New keys are agreed many times during one push: what waits then is sent after, in order."""
    monkeypatch.setitem(ssh_async.OPTIONS, "rekey_bytes", 300_000)
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="T", host="127.0.0.1", port=sshd.port), "u", {},
                                 lambda said: None, answers([]))
    m.start(timeout=30)
    try:
        both_ways(m)
        assert m.run("echo ok").stdout == "ok\n"
    finally:
        m.stop()


def test_a_connection_through_a_jump_host_takes_turns_too(sshd, monkeypatch):
    sshd.mode = "password"
    made = []
    real = ssh_async.ssh_turns.Turns
    monkeypatch.setattr(ssh_async.ssh_turns, "Turns", lambda conn: made.append(real(conn)) or made[-1])
    tunnel = ssh_async.call(asyncssh.connect("127.0.0.1", sshd.port, username="u", password="pw", known_hosts=None,
                                             client_keys=None, agent_path=None, config=[]), 30)
    monkeypatch.setitem(ssh_async.OPTIONS, "tunnel", tunnel)
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="T", host="127.0.0.1", port=sshd.port), "u", {},
                                 lambda said: None, answers([]))
    m.start(timeout=30)
    try:
        assert [t.conn for t in made] == [tunnel, m._conn]
        both_ways(m)
    finally:
        m.stop()
        ssh_async.soon(tunnel.close)


@pytest.mark.posix
def test_a_connection_through_a_proxy_command_takes_turns_too(sshd, tmp_path, monkeypatch):
    relay = tmp_path / "relay.py"
    relay.write_text("import os, socket, sys, threading\n"
                     "s = socket.create_connection(('127.0.0.1', int(sys.argv[1])))\n"
                     "def back():\n"
                     "    while d := s.recv(65536): os.write(1, d)\n"
                     "    os._exit(0)\n"
                     "threading.Thread(target=back, daemon=True).start()\n"
                     "while d := os.read(0, 65536): s.sendall(d)\n")
    monkeypatch.setitem(ssh_async.OPTIONS, "proxy_command", [sys.executable, str(relay), str(sshd.port)])
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="T", host="127.0.0.1", port=sshd.port), "u", {},
                                 lambda said: None, answers([]))
    m.start(timeout=30)
    try:
        assert m._turns
        both_ways(m)
    finally:
        m.stop()


def test_an_asyncssh_without_these_parts_still_connects(monkeypatch, sshd):
    said = []
    monkeypatch.setattr(ssh_async.ssh_turns, "_CONN", ("no_such_part",))
    monkeypatch.setattr(ssh_async.ssh_turns.applog, "note", said.append)
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="T", host="127.0.0.1", port=sshd.port), "u", {},
                                 lambda said: None, answers([]))
    m.start(timeout=30)
    try:
        assert m._turns is None and any("no_such_part" in line for line in said)
        assert m.on_login(ssh.CHECK, timeout=30).returncode == 0
    finally:
        m.stop()
