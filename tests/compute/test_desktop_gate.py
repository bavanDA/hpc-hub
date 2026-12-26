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


def start_gate(d, key: str = KEY, limit_files: int = 0, seconds: int = 0) -> subprocess.Popen:
    """seconds: a longer wait for the key than the job's, so a busy machine never closes a connection for its time."""
    (d / "key").write_text(key)
    (d / "display").write_text("3")
    script = desktop_job.GATE_SCRIPT % (seconds, desktop_job.GATE_WAITING) if seconds else desktop_job.GATE
    (d / "gate.py").write_text(script)

    def lower():
        import resource
        resource.setrlimit(resource.RLIMIT_NOFILE, (limit_files, limit_files))
    return subprocess.Popen([sys.executable, str(d / "gate.py"), str(d)], stderr=subprocess.PIPE,
                            preexec_fn=lower if limit_files else None)


def gate_port(d, proc) -> int:
    for _ in range(600):
        if (d / "gate").exists():
            return int((d / "gate").read_text())
        if proc.poll() is not None:
            return 0
        time.sleep(0.05)
    return 0


def through(port: int, data: bytes, timeout: float = 30) -> bytes:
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
    assert closed_after is not None, "a byte now and then kept it open"  # the whole key would take 36 s


def connect_one_by_one(port: int, n: int) -> list:
    """n connections that send nothing, each taken by the gate before the next comes."""
    idle = []
    for _ in range(n):
        idle.append(socket.create_connection(("127.0.0.1", port), timeout=30))
        time.sleep(0.05)
    return idle


def closed_ones(idle: list, want: int, seconds: float) -> set:
    closed = set()
    end = time.monotonic() + seconds  # a busy machine starts threads slowly
    while len(closed) < want and time.monotonic() < end:
        for c in select.select([c for c in idle if c not in closed], [], [], 0.2)[0]:
            if c.recv(1) == b"":
                closed.add(c)
    return closed


def test_connections_waiting_for_their_key_are_capped_closing_the_oldest(gate):
    _, port = gate(seconds=120)
    idle = connect_one_by_one(port, desktop_job.GATE_WAITING + 8)
    try:
        assert closed_ones(idle, 8, 40) == set(idle[:8])
        assert closed_ones(idle[8:], 1, 1) == set()  # the newest stay
    finally:
        for c in idle:
            c.close()
    assert reaches_vnc(port)  # and the gate is still there


def test_connections_that_send_nothing_never_keep_the_owner_out(gate):
    _, port = gate(seconds=120)
    idle = connect_one_by_one(port, desktop_job.GATE_WAITING)
    try:
        assert through(port, KEY.encode()) == b"RFB 003.008\n"  # on its first try
    finally:
        for c in idle:
            c.close()


def test_a_connection_that_sends_nothing_is_let_go_within_3_seconds(gate):
    """HPC Hub's bridge sends the key in its first packet, so the gate needs to wait only a moment for it."""
    _, port = gate()
    with socket.create_connection(("127.0.0.1", port), timeout=30) as c:
        start = time.monotonic()
        readable = select.select([c], [], [], 30)[0]
        closed_after = time.monotonic() - start
        assert readable and c.recv(1) == b""
    assert desktop_job.GATE_SECONDS == 3 and closed_after < 15, closed_after  # its number is in the gate's script


def reaches_vnc(port: int, seconds: float = 40) -> bool:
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
                many.append(socket.create_connection(("127.0.0.1", port), timeout=10))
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
