"""The desktop job's gate (desktop_job.GATE), run here in front of a stand-in VNC server on a socket file, as the job
runs it on the node: it lets a connection through only after the whole key, in time, and keeps going when many
connections come at once."""

import select
import socket
import subprocess
import sys
import threading
import time

import pytest

from hpc_hub.compute import desktop_job

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the node's Unix sockets and file modes")
KEY = "Ab3dEf9hJk" * 4


def vnc_on_socket(d) -> threading.Event:
    """A stand-in VNC server on d/vnc.sock: says hello, then answers every byte with the same bytes."""
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(d / "vnc.sock"))
    srv.listen(8)
    stop = threading.Event()

    def one(conn):
        with conn:
            conn.sendall(b"RFB 003.008\n")
            while data := conn.recv(65536):
                conn.sendall(data)

    def run():
        while not stop.is_set():
            conn, _ = srv.accept()
            threading.Thread(target=one, args=(conn,), daemon=True).start()
    threading.Thread(target=run, daemon=True).start()
    return stop


def start_gate(d, key: str = KEY, limit_files: int = 0) -> subprocess.Popen:
    (d / "key").write_text(key)
    (d / "display").write_text("3")
    (d / "gate.py").write_text(desktop_job.GATE)

    def lower():
        import resource
        resource.setrlimit(resource.RLIMIT_NOFILE, (limit_files, limit_files))
    return subprocess.Popen([sys.executable, str(d / "gate.py"), str(d)], stderr=subprocess.PIPE,
                            preexec_fn=lower if limit_files else None)


def gate_port(d, proc) -> int:
    for _ in range(200):
        if (d / "gate").exists():
            return int((d / "gate").read_text())
        if proc.poll() is not None:
            return 0
        time.sleep(0.05)
    return 0


def through(port: int, data: bytes, timeout: float = 5) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as c:
        c.sendall(data)
        try:
            return c.recv(100)
        except OSError:
            return b""


@pytest.fixture
def gate(tmp_path):
    stop = vnc_on_socket(tmp_path)
    procs = []

    def run(**kw):
        p = start_gate(tmp_path, **kw)
        procs.append(p)
        return p, gate_port(tmp_path, p)
    yield run
    stop.set()
    for p in procs:
        p.kill()
        p.wait()


def test_the_right_key_reaches_vnc_on_its_socket_file(gate):
    _, port = gate()
    assert port and through(port, KEY.encode()) == b"RFB 003.008\n"
    assert through(port, b"x" * 40) == b""


@pytest.mark.parametrize("key", ["", "short", KEY[:39], KEY + "x", KEY[:39] + "-", KEY[:39] + "\u00e9"])
def test_the_gate_starts_only_with_a_whole_key(gate, key):
    proc, port = gate(key=key)
    assert port == 0 and proc.wait(timeout=10) != 0
    assert not through_any(proc)


def through_any(proc) -> bool:
    return proc.poll() is None


def test_a_key_sent_slowly_runs_out_of_time(gate):
    """One deadline for the whole key: a byte every 0.9 s keeps the connection no longer than that."""
    _, port = gate()
    start = time.monotonic()
    closed_after = None
    with socket.create_connection(("127.0.0.1", port), timeout=30) as c:
        for ch in KEY.encode():
            try:
                c.sendall(bytes([ch]))
            except OSError:
                closed_after = time.monotonic() - start
                break
            if select.select([c], [], [], 0.9)[0]:
                closed_after = time.monotonic() - start
                break
            if time.monotonic() - start > 20:
                break
    assert closed_after is not None and closed_after < desktop_job.GATE_SECONDS + 3, closed_after


def test_connections_waiting_for_their_key_are_capped(gate):
    _, port = gate()
    idle = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(desktop_job.GATE_WAITING + 8)]
    closed = set()
    try:
        end = time.monotonic() + 8  # a busy machine starts threads slowly
        while len(closed) < 8 and time.monotonic() < end:
            for c in select.select(idle, [], [], 0.5)[0]:
                if c.recv(1) == b"":
                    closed.add(c)
        assert len(closed) == 8
    finally:
        for c in idle:
            c.close()
    assert reaches_vnc(port)  # and the gate is still there


def reaches_vnc(port: int, seconds: float = 15) -> bool:
    """The right key gets through, once the gate has let go of the connections that closed."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if through(port, KEY.encode()) == b"RFB 003.008\n":
                return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


def test_running_out_of_files_never_ends_the_gate(gate):
    _, port = gate(limit_files=24)
    many = []
    try:
        for _ in range(60):
            try:
                many.append(socket.create_connection(("127.0.0.1", port), timeout=2))
            except OSError:
                break
        time.sleep(0.5)
    finally:
        for c in many:
            c.close()
    assert reaches_vnc(port)


def test_the_gate_port_is_known_before_vnc_starts():
    """The job waits for the gate's port before it starts VNC, so a ready display always has its gate."""
    body = desktop_job.body()
    assert body.index('"$d/gate"') < body.index('"$vnc" -fg')
    assert '-rfbunixpath "$d/vnc.sock"' in body and "-rfbunixmode 0600" in body
