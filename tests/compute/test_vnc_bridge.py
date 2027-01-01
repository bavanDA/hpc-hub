"""The Desktop's local bridge: a WebSocket viewer on one side, the VNC port (forwarded here) on the other."""

import base64
import errno
import os
import select
import socket
import struct
import sys
import threading
import time

import pytest

from hpc_hub.compute import vnc_bridge
from tests.helpers import until


def echo_server() -> tuple[int, threading.Event]:
    """A stand-in VNC server: answers every byte it gets with the same bytes."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    stop = threading.Event()

    def run():
        conn, _ = srv.accept()
        with conn:
            conn.sendall(b"RFB 003.008\n")  # VNC speaks first
            while data := conn.recv(65536):
                conn.sendall(data)
        srv.close()
    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1], stop


def upgrade(port: int, path: str, protocol: str = "binary") -> tuple[socket.socket, bytes]:
    s = socket.create_connection(("127.0.0.1", port), timeout=30)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall((f"GET /{path} HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: {protocol}\r\n\r\n")
              .encode())
    head = b""
    while b"\r\n\r\n" not in head:
        try:
            byte = s.recv(1)
        except ConnectionError:  # closed on it with its request unread: a reset
            break
        if not byte:  # closed with no answer: the head so far
            break
        head += byte
    return s, head


def masked(payload: bytes) -> bytes:
    """A viewer's frame: binary, masked as browsers must."""
    mask = os.urandom(4)
    n = len(payload)
    head = struct.pack("!BB", 0x82, 0x80 | n) if n < 126 else struct.pack("!BBH", 0x82, 0x80 | 126, n)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def test_viewer_and_vnc_talk_through_the_bridge():
    port, _ = echo_server()
    bridge = vnc_bridge.Bridge("127.0.0.1", port)
    try:
        assert bridge.url == f"ws://127.0.0.1:{bridge.port}/{bridge.token}"
        s, head = upgrade(bridge.port, bridge.token)
        with s:
            assert head.startswith(b"HTTP/1.1 101") and b"Sec-WebSocket-Protocol: binary" in head
            assert vnc_bridge.read_frame(s) == (2, b"RFB 003.008\n")
            big = os.urandom(70000)  # a frame with the 8-byte length
            s.sendall(masked(b"hello") + masked(big[:60000]))
            got = b""
            while len(got) < 60005:
                got += vnc_bridge.read_frame(s)[1]
            assert got == b"hello" + big[:60000]
    finally:
        bridge.close()


def test_a_wrong_token_or_plain_request_gets_nothing():
    port, _ = echo_server()
    bridge = vnc_bridge.Bridge("127.0.0.1", port)
    try:
        s, head = upgrade(bridge.port, "guess")
        s.close()
        assert head.startswith(b"HTTP/1.1 403")
        plain = socket.create_connection(("127.0.0.1", bridge.port), timeout=30)
        plain.sendall(f"GET /{bridge.token} HTTP/1.1\r\nHost: x\r\n\r\n".encode())  # no upgrade: not a viewer
        assert plain.recv(100).startswith(b"HTTP/1.1 403")
        plain.close()
    finally:
        bridge.close()


def test_it_listens_on_this_computer_only():
    port, _ = echo_server()
    bridge = vnc_bridge.Bridge("127.0.0.1", port)
    try:
        assert bridge.sock.getsockname()[0] == "127.0.0.1"
    finally:
        bridge.close()


def test_frames_of_every_length():
    for n in (0, 125, 126, 65535, 65536):
        data = vnc_bridge.frame(b"x" * n)
        a, b = socket.socketpair()
        with a, b:
            threading.Thread(target=a.sendall, args=(data,), daemon=True).start()
            assert vnc_bridge.read_frame(b) == (2, b"x" * n)


@pytest.mark.parametrize("length", [vnc_bridge.MAX_FRAME + 1, 2 ** 40, 2 ** 63])
def test_a_frame_longer_than_any_viewer_sends_ends_the_connection(length):
    """A frame length over MAX_FRAME (the viewer may say up to 2**64) ends the connection before anything is read."""
    a, b = socket.socketpair()
    with a, b:
        a.sendall(struct.pack("!BBQ", 0x82, 0x80 | 127, length) + os.urandom(4) + b"x" * 1000)
        a.shutdown(socket.SHUT_WR)
        b.settimeout(30)
        with pytest.raises(ConnectionError, match="too long"):
            vnc_bridge.read_frame(b)


def test_a_viewers_biggest_frames_still_go_through():
    """noVNC's own messages are small; a clipboard paste is the biggest (a few MB)."""
    n = 4 * 1024 * 1024
    data = vnc_bridge.frame(b"x" * n)
    a, b = socket.socketpair()
    with a, b:
        threading.Thread(target=a.sendall, args=(data,), daemon=True).start()
        assert vnc_bridge.read_frame(b) == (2, b"x" * n)


class Gate:
    """The desktop job's gate (desktop_job.GATE) run here, in front of a stand-in VNC server on its socket file."""

    def __init__(self, tmp_path):
        import subprocess
        import sys
        import time

        from hpc_hub.compute import desktop_job
        from tests.compute.test_desktop_gate import vnc_on_socket
        self.stop = vnc_on_socket(tmp_path)
        self.d = tmp_path
        (tmp_path / "key").write_text("k" * 40)
        (tmp_path / "gate.py").write_text(desktop_job.GATE)
        self.proc = subprocess.Popen([sys.executable, str(tmp_path / "gate.py"), str(tmp_path)])
        for _ in range(600):
            if (tmp_path / "gate").exists():
                break
            time.sleep(0.05)
        self.port = int((tmp_path / "gate").read_text())

    def close(self):
        self.stop.set()
        self.proc.kill()
        self.proc.wait()


@pytest.mark.skipif(sys.platform == "win32", reason="the node's Unix socket files")
def test_the_gate_lets_only_the_key_through(tmp_path):
    """The desktop's gate relays to VNC only after the right key."""
    gate = Gate(tmp_path)
    try:
        assert gate.port != 0
        wrong = socket.create_connection(("127.0.0.1", gate.port), timeout=30)
        with wrong:
            wrong.sendall(b"x" * 40)
            assert wrong.recv(100) == b""  # closed: VNC never spoke
        bridge = vnc_bridge.Bridge("127.0.0.1", gate.port, preface=b"k" * 40)
        try:
            s, head = upgrade(bridge.port, bridge.token)
            with s:
                assert b" 101 " in head
                assert vnc_bridge.read_frame(s) == (2, b"RFB 003.008\n")
        finally:
            bridge.close()
    finally:
        gate.close()


def vnc_stream() -> socket.socket:
    """A stream to a stand-in VNC, as the SSH login gives one (open_stream): says hello, then echoes."""
    mine, theirs = socket.socketpair()

    def run():
        with theirs:
            theirs.sendall(b"RFB 003.008\n")
            while data := theirs.recv(65536):
                theirs.sendall(data)
    threading.Thread(target=run, daemon=True).start()
    return mine


class Unwoken:
    """A socket as on Windows: shutdown tells the other side, but only close wakes a thread that waits on it here."""

    def __init__(self, sock: socket.socket):
        self.sock = sock

    def __getattr__(self, name):
        return getattr(self.sock, name)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def shutdown(self, how):
        self.sock.shutdown(socket.SHUT_WR if how == socket.SHUT_RDWR else how)

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


@pytest.mark.parametrize("ends", ["the desktop", "the viewer"])
def test_a_viewer_leaves_nothing_behind_where_only_close_wakes_a_thread(ends, monkeypatch):
    """The other side stays open and silent: it must not hold the session, its threads or its place."""
    real, threads = vnc_bridge.Bridge._serve, []

    def serve(self, conn):
        threads.append(threading.current_thread())
        real(self, Unwoken(conn))

    def noted(way):
        def run(*args):
            threads.append(threading.current_thread())
            way(*args)
        return run
    monkeypatch.setattr(vnc_bridge.Bridge, "_serve", serve)
    for name in ("_to_viewer", "_to_vnc"):
        monkeypatch.setattr(vnc_bridge, name, noted(getattr(vnc_bridge, name)))
    ours, desktop = socket.socketpair()
    done = threading.Event()
    bridge = vnc_bridge.Bridge(opener=lambda: vnc_bridge.Reached(Unwoken(ours), b"RFB 003.008\n", done.set))
    try:
        viewer, head = upgrade(bridge.port, bridge.token)
        with viewer, desktop:
            assert b" 101 " in head
            assert vnc_bridge.read_frame(viewer) == (2, b"RFB 003.008\n")
            viewer.sendall(masked(b"hello"))
            desktop.settimeout(30)
            assert desktop.recv(16) == b"hello"  # both ways are at work
            time.sleep(0.3)  # until both wait for more
            gone, stays = (desktop, viewer) if ends == "the desktop" else (viewer, desktop)
            gone.shutdown(socket.SHUT_WR)
            assert done.wait(30)
            assert stays.recv(16) == b""
            for t in list(threads):
                t.join(30)
            assert not [t for t in threads if t.is_alive()]
    finally:
        bridge.close()


def test_the_bridge_reaches_vnc_through_a_stream_it_opens():
    opened, done = [], threading.Event()
    bridge = vnc_bridge.Bridge(opener=lambda: opened.append(1) or vnc_bridge.reach(vnc_stream(), way="a stream",
                                                                                     done=done.set))
    try:
        s, head = upgrade(bridge.port, bridge.token)
        with s:
            assert b" 101 " in head and opened == [1]
            assert vnc_bridge.read_frame(s) == (2, b"RFB 003.008\n")
            s.sendall(masked(b"hello"))
            assert vnc_bridge.read_frame(s) == (2, b"hello")
            assert not done.is_set()
        assert done.wait(10), "the opener is told when its viewer has gone"
    finally:
        bridge.close()


def notes(monkeypatch) -> list[str]:
    said: list[str] = []
    monkeypatch.setattr(vnc_bridge.applog, "note", said.append)
    return said


@pytest.mark.skipif(sys.platform == "win32", reason="the node's Unix socket files")
def test_a_gate_that_closes_before_vnc_answers_is_logged_and_the_viewer_told(tmp_path, monkeypatch):
    said = notes(monkeypatch)
    gate = Gate(tmp_path)
    try:
        bridge = vnc_bridge.Bridge("127.0.0.1", gate.port, preface=b"x" * 40)  # not its key
        try:
            s, head = upgrade(bridge.port, bridge.token)
            s.close()
            assert head.startswith(b"HTTP/1.1 502")
            assert any("gate" in n and "before" in n for n in said), said
        finally:
            bridge.close()
    finally:
        gate.close()


def test_a_stream_that_ends_before_vnc_answers_is_logged_and_the_viewer_told(monkeypatch):
    said = notes(monkeypatch)
    released = []

    def closed():
        a, b = socket.socketpair()
        b.close()
        return vnc_bridge.reach(a, way="a stream", done=lambda: released.append(1))
    bridge = vnc_bridge.Bridge(opener=closed)
    try:
        s, head = upgrade(bridge.port, bridge.token)
        s.close()
        assert head.startswith(b"HTTP/1.1 502") and any("before" in n for n in said), said
        assert released == [1], "what the opener took is given back when VNC never answered"
    finally:
        bridge.close()


def test_an_opener_that_finds_no_way_gets_the_viewer_an_error():
    bridge = vnc_bridge.Bridge(opener=lambda: None)
    try:
        s, head = upgrade(bridge.port, bridge.token)
        s.close()
        assert head.startswith(b"HTTP/1.1 502")
    finally:
        bridge.close()


@pytest.fixture
def own(monkeypatch):
    """The ports of your own connections; any other connection is another user's."""
    ports = set()
    monkeypatch.setattr(vnc_bridge.loopback, "sock_from_you", lambda conn, what="": conn.getpeername()[1] in ports)
    return ports


def connect_as_you(port: int, own: set[int]) -> socket.socket:
    s = socket.socket()
    s.settimeout(10)
    s.bind(("127.0.0.1", 0))
    own.add(s.getsockname()[1])
    s.connect(("127.0.0.1", port))
    return s


def drip(s: socket.socket, stop: threading.Event) -> None:
    try:
        while not stop.wait(0.1):
            s.sendall(b"x")
    except OSError:  # closed on it
        pass


def test_others_who_drip_bytes_and_your_own_quiet_connections_dont_keep_a_viewer_out(own, monkeypatch):
    """More of each than may wait for their owner's lookup, all staying: the viewer is still let in at once."""
    monkeypatch.setattr(vnc_bridge, "MAX_WAITING", 4, raising=False)
    port, _ = echo_server()
    bridge = vnc_bridge.Bridge("127.0.0.1", port)
    stop, crowd = threading.Event(), []
    try:
        for _ in range(12):
            crowd.append(connect_as_you(bridge.port, own))  # says nothing
            crowd.append(socket.create_connection(("127.0.0.1", bridge.port), timeout=10))
            threading.Thread(target=drip, args=(crowd[-1], stop), daemon=True).start()
        with connect_as_you(bridge.port, own) as s:
            s.sendall(f"GET /{bridge.token} HTTP/1.1\r\nUpgrade: websocket\r\nSec-WebSocket-Key: x\r\n\r\n".encode())
            assert s.recv(100).startswith(b"HTTP/1.1 101")
        assert not select.select(crowd[::2], [], [], 0)[0]  # before any of your quiet ones was let go, after 10 s
    finally:
        stop.set()
        for s in crowd:
            s.close()
        bridge.close()


def test_another_users_connection_is_closed_at_once(own, monkeypatch):
    """Nothing is read from it or said to it, so it can't stay by being slow."""
    served = []
    monkeypatch.setattr(vnc_bridge.Bridge, "_serve", lambda self, conn: served.append(conn))
    bridge = vnc_bridge.Bridge("127.0.0.1", 1)
    try:
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=30) as s:
            assert s.recv(100) == b"" and not served
    finally:
        bridge.close()


def test_a_crowd_at_the_viewer_bridge_takes_few_threads(monkeypatch):
    """Connections past the limit wait in the system's queue until one before them is done with."""
    monkeypatch.setattr(vnc_bridge, "MAX_WAITING", 4, raising=False)
    go, now = threading.Event(), []

    def slow(conn, what=""):
        now.append(conn)
        return go.wait(20) and False
    monkeypatch.setattr(vnc_bridge.loopback, "sock_from_you", slow)
    bridge = vnc_bridge.Bridge("127.0.0.1", 1)
    crowd = []
    try:
        for _ in range(12):
            crowd.append(socket.create_connection(("127.0.0.1", bridge.port), timeout=20))
        assert until(lambda: len(now) >= 4)
        time.sleep(0.5)  # and no more of them
        assert len(now) == 4
        go.set()
        for s in crowd:  # every one is dealt with in the end
            assert s.recv(100) == b""
        assert len(now) == 12
    finally:
        go.set()
        for s in crowd:
            s.close()
        bridge.close()


def test_the_viewer_bridge_goes_on_after_accept_failed(capsys):
    """No file descriptor left just then: it waits a moment and goes on, and the log says so once."""
    port, _ = echo_server()
    bridge = vnc_bridge.Bridge("127.0.0.1", port)

    class Full:
        failed = 0

        def __getattr__(self, name):
            return getattr(real, name)

        def accept(self):
            if self.failed < 3:
                self.failed += 1
                raise OSError(errno.EMFILE, "Too many open files")
            return real.accept()
    real, full = bridge.sock, Full()
    bridge.sock = full
    try:
        upgrade(bridge.port, "guess")[0].close()  # the accept that was waiting already
        s, head = upgrade(bridge.port, bridge.token)
        s.close()
        assert head.startswith(b"HTTP/1.1 101") and full.failed == 3
        assert capsys.readouterr().err.count("couldn't take a connection") == 1
    finally:
        bridge.close()


def test_a_closed_bridge_lets_go_of_its_port_at_once():
    bridge = vnc_bridge.Bridge("127.0.0.1", 1)
    time.sleep(0.2)  # it waits for a viewer
    bridge.close()
    time.sleep(0.2)
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", bridge.port), timeout=30)
    bridge.close()  # again: nothing happens
