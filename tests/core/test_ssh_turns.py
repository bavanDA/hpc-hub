"""A big transfer into the cluster shares the connection fairly (hpc_hub/core/ssh_turns.py): 2026-12-24, two pushes of
tens of MB held up the connection checks until the login was taken for lost, and Duo asked again.

The link here (Link) counts bytes and stands still when it has let its share pass, so nothing depends on how fast this
computer is: a check must get through while a few MB pass, not after everything the server would take."""

import contextlib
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

from hpc_hub.core import ssh, ssh_async, ssh_bridge, ssh_turns  # noqa: E402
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
                if not (data := src.recv(16384)):
                    break
                if counts:
                    with self.turn:
                        self.turn.wait_for(lambda: self.left is None or self.left > 0)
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
    ssh_async.KNOWN_HOSTS.write_text(f"[127.0.0.1]:{link.port} {sshd.public()}\n")
    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="T", host="127.0.0.1", port=link.port), "u", {},
                                 lambda said: None, answers([]))
    m.start(timeout=30)
    assert m.run("echo hi").stdout == "hi\n"
    yield m, link
    link.close()
    m.stop()


@contextlib.contextmanager
def limited(stop, seconds: float = 90):
    """What is read in here ends when stop() is called after that time: a lost wake-up fails the test, not the run."""
    late = threading.Timer(seconds, stop)
    late.start()
    try:
        yield
    finally:
        late.cancel()


class Push:
    """Data into a command through the bridge, as git push does it."""

    def __init__(self, m, command: str, data: bytes, when: threading.Event | None = None):
        argv = m.argv(command)
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env=ssh_bridge.env_for(argv))
        self.taken, self.data, self.when = 0, data, when
        self.feeder = threading.Thread(target=self._feed, daemon=True)
        self.feeder.start()

    def line(self) -> bytes:
        with limited(self.proc.kill):
            return self.proc.stdout.readline()

    def _feed(self) -> None:
        if self.when:
            self.when.wait(120)
        try:
            for i in range(0, len(self.data), 65536):
                self.proc.stdin.write(self.data[i:i + 65536])
                self.proc.stdin.flush()
                self.taken += 65536
            self.proc.stdin.close()
        except OSError:  # stopped
            pass

    def end(self) -> bytes:
        with limited(self.proc.kill):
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
    end = time.monotonic() + 60  # for all of it: a connection that stands still for good fails here
    for _ in range(most // 65536):
        if got or time.monotonic() > end:
            break
        link.let(65536)
        until(lambda: got or link.left <= 0, end - time.monotonic())
        time.sleep(0.01)
    ok = bool(until(lambda: got, 15))  # now: it is answered in the end, once everything passed
    link.let(None)
    t.join(60)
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
    with limited(p.kill):
        assert p.wait() == 0
    assert (sshd.root / "big").stat().st_size == BIG


def test_two_pushes_take_turns(slow):
    m, link = slow
    go = threading.Event()
    second = Push(m, "echo up; wc -c", b"x" * 65536, go)
    assert second.line() == b"up\n"  # it runs, and waits for its input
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
    sock.settimeout(60)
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
    while_waiting(8000, MB)  # heard, but long before the check gave up: the link broke during the transfer
    with pytest.raises(subprocess.TimeoutExpired):
        master.on_login(ssh.CHECK, timeout=9000)
    while_waiting(0, 0)
    with pytest.raises(subprocess.TimeoutExpired):
        master.on_login(ssh.CHECK, timeout=9000)
    while_waiting(0, MB)
    excused = master.on_login(ssh.CHECK, timeout=9000)
    assert (excused.returncode, excused.stderr) == (0, ssh.EXCUSED)


def test_a_big_output_that_goes_on_counts_as_the_server_said_something(master, monkeypatch):  # noqa: F811
    """The answer to a check waits in the server behind the output of another command."""
    argv = master.argv("cat /dev/zero")
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, env=ssh_bridge.env_for(argv))
    turns = master._turns

    def late(timeout):
        before = turns.got
        assert until(lambda: turns.got - before > MB, 60)
        raise subprocess.TimeoutExpired(ssh.CHECK, timeout)
    monkeypatch.setattr(master, "_ask", late)
    monkeypatch.setattr(master, "_ask_on", lambda turns: None)
    try:
        assert master.on_login(ssh.CHECK, timeout=9000).returncode == 0
    finally:
        proc.kill()


def prints(m) -> Push:
    """A command that goes on saying something, as a terminal does."""
    talks = Push(m, "while echo x; do sleep 0.1; done", b"")
    assert talks.line() == b"x\n"
    threading.Thread(target=talks.proc.stdout.read, daemon=True).start()
    return talks


def hang(m, monkeypatch) -> None:
    """Every command hangs from now on: the connection lives, and no check is answered."""
    def never(timeout):
        time.sleep(min(timeout, 5))
        raise subprocess.TimeoutExpired(ssh.CHECK, timeout)
    monkeypatch.setattr(m, "_ask", never)


def test_data_that_only_waits_is_no_sign_of_life(master, monkeypatch, tmp_path):  # noqa: F811
    """A push into a program that reads nothing, while a terminal prints and every command hangs: a login node whose
    file system hangs during an upload. The check fails, and the login isn't kept as connected."""
    (here := tmp_path / "here").touch()
    talks = prints(master)
    push = Push(master, f"while [ -e '{here.as_posix()}' ]; do sleep 0.2; done", os.urandom(MB) * 24)
    given = [-1]

    def stuck() -> bool:
        same, given[0] = given[0] == master._turns.given, master._turns.given
        time.sleep(0.5)
        return same and given[0] > MB and any(c._send_buf and not c._send_window  # the server takes no more
                                              for c in list(master._conn._channels.values()))
    assert until(stuck, 60)
    hang(master, monkeypatch)
    for _ in range(2):
        with pytest.raises(subprocess.TimeoutExpired):
            master.on_login(ssh.CHECK, timeout=2)
    here.unlink()
    for p in (talks, push):
        p.proc.kill()


def test_a_push_that_goes_on_hides_hanging_commands_only_for_a_while(master, monkeypatch):  # noqa: F811
    talks = prints(master)
    ends = threading.Event()
    argv = master.argv("cat >/dev/null")
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, env=ssh_bridge.env_for(argv))

    def goes_on() -> None:
        with contextlib.suppress(OSError):  # stopped
            while not ends.wait(0.01):
                proc.stdin.write(bytes(65536))
    threading.Thread(target=goes_on, daemon=True).start()
    before = master._turns.given
    assert until(lambda: master._turns.given - before > 4 * MB, 60)
    hang(master, monkeypatch)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            for _ in range(5):  # more than are excused
                master.on_login(ssh.CHECK, timeout=2)
        with pytest.raises(subprocess.TimeoutExpired):  # and it stays so: the check looks twice
            master.on_login(ssh.CHECK, timeout=2)
    finally:
        ends.set()
        for p in (proc, talks.proc):
            p.kill()


class Steps:
    """The time module, with a clock that stands still until step(): Windows' moves only every 16 ms."""

    def __init__(self):
        self.now = time.monotonic()

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self) -> float:
        return self.now

    def step(self) -> None:
        self.now += 0.016


@pytest.mark.parametrize("coarse", [False, True])
def test_late_checks_at_the_same_moment_count_once(master, monkeypatch, coarse):  # noqa: F811
    turns, asked, clock = master._turns, 12, Steps() if coarse else time
    monkeypatch.setattr(ssh_turns, "time", clock)
    monkeypatch.setattr(ssh_async, "time", clock)

    def round_() -> list:
        together, got = threading.Barrier(asked), []

        def late(timeout):
            together.wait(60)  # all of them have begun
            turns.heard = clock.monotonic()
            turns.given += MB
            raise subprocess.TimeoutExpired(ssh.CHECK, timeout)
        monkeypatch.setattr(master, "_ask", late)

        def check() -> None:
            try:
                got.append(master.on_login(ssh.CHECK, timeout=9000).stderr)
            except subprocess.TimeoutExpired:
                got.append("late")
        threads = [threading.Thread(target=check, daemon=True) for _ in range(asked)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        return got
    monkeypatch.setattr(master, "_ask_on", lambda turns: None)
    for _ in range(ssh_async.EXCUSES):
        assert round_() == [ssh.EXCUSED] * asked
        if coarse:
            clock.step()
    assert round_() == ["late"] * asked


def test_a_late_answer_starts_the_count_of_excuses_again(master, monkeypatch):  # noqa: F811
    """A link on which every check is late, but answered: the login is kept for as long as the transfer goes on."""
    answer, turns = threading.Event(), master._turns

    def late(timeout):
        if timeout == ssh_async.LATE_ANSWER:
            assert answer.wait(60)
            return subprocess.CompletedProcess(ssh.CHECK, 0, "", "")
        turns.heard = time.monotonic()
        turns.given += MB
        raise subprocess.TimeoutExpired(ssh.CHECK, timeout)
    monkeypatch.setattr(master, "_ask", late)
    for _ in range(ssh_async.EXCUSES):
        assert master.on_login(ssh.CHECK, timeout=9000).returncode == 0
    with pytest.raises(subprocess.TimeoutExpired):
        master.on_login(ssh.CHECK, timeout=9000)
    answer.set()
    assert until(lambda: turns.excused == 0)
    assert master.on_login(ssh.CHECK, timeout=9000).returncode == 0


def test_a_channel_without_these_parts_is_said_once_and_still_sends(master, monkeypatch):  # noqa: F811
    said = []
    monkeypatch.setattr(ssh_turns, "_CHAN", ("no_such_part",))
    monkeypatch.setattr(ssh_turns.applog, "note", said.append)
    both_ways(master)
    both_ways(master)
    assert len(said) == 1 and "no_such_part" in said[0]


def test_the_asyncssh_we_ship_has_every_part_we_use(master, monkeypatch):  # noqa: F811
    """These parts aren't public: a new asyncssh without one would only cost speed, or a heartbeat, and a log line."""
    said, chans, conn = [], [], master._conn
    monkeypatch.setattr(ssh_turns.applog, "note", said.append)
    add = conn.add_channel
    monkeypatch.setattr(conn, "add_channel", lambda chan: chans.append(chan) or add(chan))
    both_ways(master)
    assert not said and master._turns and chans
    for part in ("pause_writing", "resume_writing", "data_received", "_make_keepalive_request"):
        assert callable(getattr(type(conn), part, None)), part
    assert callable(getattr(type(chans[0]), "process_open_confirmation", None))  # close_late
    for part in ("_server_kexinit", "_trusted_host_keys", "_trusted_ca_keys"):  # why a key was refused
        assert hasattr(conn, part), part


def test_late_checks_need_no_part_of_a_channel(master, monkeypatch):  # noqa: F811
    monkeypatch.setitem(master._conn._channels, -1, object())  # a later asyncssh's, without _send_buf
    assert master._turns.moves_data(master._turns.moved, 1) is False


class Chan:
    """A channel as Turns sees one."""

    def __init__(self, conn, flush):
        self._conn, self._send_buf, self._send_window, self.closed = conn, [1], 100, False
        self._flush_send_buf = lambda: flush(self)

    def abort(self) -> None:
        self.closed = True


class Conn:
    def __init__(self):
        self._channels, self._kex_complete, self._transport = {}, True, None

    def add_channel(self, chan) -> int:
        return 1

    def _send_deferred_packets(self) -> None:
        pass

    def data_received(self, data, datatype=None) -> None:
        pass


def test_a_channel_that_fails_stops_no_other(monkeypatch):
    said = []
    monkeypatch.setattr(ssh_turns.applog, "note", said.append)
    conn, sent = Conn(), []
    turns = ssh_turns.Turns(conn)

    def fails(chan) -> None:
        if chan._send_window:
            raise RuntimeError("no good")

    def works(chan) -> None:
        if chan._send_window:
            sent.append(chan)
            chan._send_buf = []
    bad, good = Chan(conn, fails), Chan(conn, works)
    conn.add_channel(bad)
    conn.add_channel(good)
    turns.full = True
    bad._flush_send_buf()
    turns.full = False
    good._flush_send_buf()  # the bad one's turn comes first
    assert sent == [good] and bad.closed and not good.closed and not turns.waiting
    assert len(said) == 1 and "no good" in said[0]
    with pytest.raises(RuntimeError):  # its own writer hears it
        bad._flush_send_buf()


def test_a_channel_waits_once_also_when_it_writes_during_its_turn():
    conn = Conn()
    turns, turned = ssh_turns.Turns(conn), []

    def writes_again(chan) -> None:
        if chan._send_window and not turned:
            turned.append(1)
            turns.full = True
            chan._flush_send_buf()  # its writer goes on, from inside
    chan = Chan(conn, writes_again)
    conn.add_channel(chan)
    chan._flush_send_buf()
    assert turned and len(turns.waiting) == 1


def test_a_connection_gets_its_turns_once(master):  # noqa: F811
    hears = master._conn.pause_writing
    assert ssh_turns.share(master._conn) is master._turns
    assert master._conn.pause_writing == hears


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
