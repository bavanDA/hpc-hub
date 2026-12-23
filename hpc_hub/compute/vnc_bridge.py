"""The Desktop's viewer (noVNC, in the app) speaks WebSocket; a VNC server speaks plain TCP. This bridge, on this
computer only, turns one into the other. It reaches VNC through a stream the SSH login opens for each viewer (to
VNC's socket file on the node), or else through a port forwarded here over SSH (the desktop's gate), and the viewer
connects to ws://127.0.0.1:<port>/<token>. The token is a one-time secret in the path, so a web page open in a
browser on this computer can't reach the desktop through it: each URL lets in one viewer, and opening the Desktop
again gets a new one. Another user's program is refused even with a token (core/loopback.py). Standard library only
(RFC 6455, binary frames)."""

import base64
import hashlib
import hmac
import secrets
import socket
import struct
import threading
import time
from collections.abc import Callable
from typing import NamedTuple

from ..core import applog, loopback
from ..core.ssh import SshError

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC11B85"
MAX_HEADER = 16384
CHUNK = 65536
_now = time.monotonic
TOKEN_S = 120  # a viewer's token not used by then lets no one in (opening the Desktop again gets a new one)
# The longest frame a viewer may send: noVNC's own messages are a few bytes, a clipboard paste the biggest (a few MB).
# The length comes from the viewer, up to 2**64: never read more than this into memory
MAX_FRAME = 16 * 1024 * 1024
MAX_WAITING = 64  # connections whose owner isn't known yet; more wait in the system's queue
ACCEPT_PAUSE = 0.1  # seconds before accept is tried again after it failed (no file descriptor left just then)
ACCEPT_SAID = 60  # seconds before the log says again that it failed

LET_GO = 0.1  # seconds for each thread of a viewer to end by itself, before its sockets are closed
FIRST_WAIT = 20  # seconds for VNC to say hello once reached (it speaks first); else the viewer is told it failed


class Bridge:
    """Listens on 127.0.0.1; each viewer that knows the token gets its own connection to VNC."""

    def __init__(self, target_host: str = "", target_port: int = 0, preface: bytes = b"",
                 opener: "Callable[[], Reached | None] | None" = None):
        """opener: reaches VNC for each viewer (None: it couldn't, and said why); else target_host:target_port.
        preface: sent to it first, before the viewer's bytes: the desktop job's gate takes its key so
        (desktop_job.GATE)."""
        self.target = (target_host, target_port)
        self.preface = preface
        self.opener = opener
        self._lock = threading.Lock()
        self._tokens: dict[str, float] = {}  # handed out and not used yet: each lets in one viewer, until then
        self.token = self._new_token()
        self._waiting = threading.BoundedSemaphore(MAX_WAITING)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(32)
        self.port = self.sock.getsockname()[1]
        self.closed = False
        threading.Thread(target=self._accept, daemon=True, name="vnc-bridge").start()

    def _new_token(self) -> str:
        token = secrets.token_urlsafe(24)
        with self._lock:
            now = _now()
            self._tokens = {t: until for t, until in self._tokens.items() if until > now}
            self._tokens[token] = now + TOKEN_S
        return token

    @property
    def url(self) -> str:
        """The viewer's address, with a new one-time token each time it is asked for (desktop.open)."""
        self.token = self._new_token()
        return f"ws://127.0.0.1:{self.port}/{self.token}"

    def _take(self, head: bytes) -> bytes | None:
        """The 101 answer for a request with a token not used yet, which it uses up; None for anything else."""
        with self._lock:
            now = _now()
            for token, until in list(self._tokens.items()):
                if until > now and (reply := handshake(head, token)) is not None:
                    del self._tokens[token]
                    return reply
        return None

    def close(self) -> None:
        self.closed = True
        try:  # wakes the accept() in _accept (close alone leaves the port listening on Linux while it waits)
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:  # quiet: not listening any more, or Windows, where close is enough
            pass
        try:
            self.sock.close()
        except OSError:  # quiet: closing a socket that is already gone
            pass

    def _accept(self) -> None:
        said = None  # when the log last said that accept failed
        while not self.closed:
            try:
                conn, _ = self.sock.accept()
            except OSError as e:
                if not self.closed:  # closed: its end, as asked; else one may be free in a moment
                    if said is None or time.monotonic() - said >= ACCEPT_SAID:
                        said = time.monotonic()
                        applog.note(f"Desktop: the viewer bridge couldn't take a connection, trying again: "
                                    f"{type(e).__name__}: {e}")
                    time.sleep(ACCEPT_PAUSE)
                continue
            while not self.closed and not self._waiting.acquire(timeout=1):
                pass
            if self.closed:
                conn.close()
                return
            try:
                threading.Thread(target=self._take_in, args=(conn,), daemon=True).start()
            except RuntimeError:  # quiet: no thread to be had; the viewer sees it closed
                conn.close()
                self._waiting.release()

    def _take_in(self, conn: socket.socket) -> None:
        """Serves a connection of yours. Another user's is closed at once, nothing read from it or said to it: its
        place among the waiting goes to the next one however slow it is, and it uses up no token."""
        try:
            mine = loopback.sock_from_you(conn, "Desktop viewer bridge")  # says in the log when it isn't
            if not mine:
                conn.close()
        finally:
            self._waiting.release()
        if mine:
            self._serve(conn)

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(10)
            head = _read_head(conn)
            reply = self._take(head) if head is not None else None
            if reply is None:
                applog.note("Desktop: the viewer bridge refused a connection without a token it handed out")
                try:
                    conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                except OSError:  # quiet: that viewer has gone already
                    pass
                return
            reached = self._reach()
            if not reached:
                try:
                    conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                except OSError:  # quiet: that viewer has gone already
                    pass
                return
            try:
                with reached.sock:
                    _join(conn, reached.sock, reply + frame(reached.first))
            finally:
                reached.done()

    def _reach(self) -> "Reached | None":
        """VNC for one viewer; None when it couldn't be reached, said why in HPC Hub's log."""
        try:
            if self.opener:
                return self.opener()
            return connect(*self.target, preface=self.preface)
        except (OSError, SshError) as e:  # the desktop's server, the way to it, or the SSH login is gone
            way = "the way to the desktop's VNC" if self.opener else f"the desktop's VNC port {self.target[1]}"
            applog.note(f"Desktop: {way} didn't answer: {type(e).__name__}: {e}")
            return None


class Reached(NamedTuple):
    """VNC, reached for one viewer: it has said hello."""
    sock: socket.socket
    first: bytes  # what it said so far, the viewer's first frame
    done: Callable[[], None] = lambda: None  # called once, when the viewer has gone


def connect(host: str, port: int, preface: bytes = b"") -> Reached | None:
    """VNC behind a port (the desktop's gate, forwarded here: preface is its key). OSError when nothing listens."""
    return reach(socket.create_connection((host, port), timeout=10), f"the desktop's VNC port {port}", preface)


def reach(vnc: socket.socket, way: str, preface: bytes = b"", done: Callable[[], None] = lambda: None
          ) -> Reached | None:
    """vnc once it said hello; None when it didn't: closed, done called, and HPC Hub's log says why."""
    first, why = hello(vnc, preface)
    if first:
        return Reached(vnc, first, done)
    if preface:  # the gate closes a connection whose key came too late or wrong, or when it is full
        applog.note(f"Desktop: the desktop's gate closed the connection before VNC answered ({why}): its key was "
                    "refused or came too late, or many connections were waiting there")
    else:
        applog.note(f"Desktop: {way} ended before VNC answered ({why})")
    vnc.close()
    done()
    return None


def hello(vnc: socket.socket, preface: bytes = b"") -> tuple[bytes, str]:
    """(the first bytes VNC says, after preface is sent to it; why there are fewer than 4)."""
    first = b""
    try:
        vnc.settimeout(FIRST_WAIT)
        if preface:
            vnc.sendall(preface)
        while len(first) < 4:  # "RFB ", then its version
            part = vnc.recv(CHUNK)
            if not part:
                return first, "it closed"
            first += part
    except OSError as e:
        return first, f"{type(e).__name__}: {e}"
    return first, ""


def _read_head(conn: socket.socket) -> bytes | None:
    data = b""
    while b"\r\n\r\n" not in data:
        try:
            got = conn.recv(4096)
        except OSError:  # quiet: a viewer that left (or said nothing for 10 s) is refused
            return None
        if not got or len(data) > MAX_HEADER:
            return None
        data += got
    return data


def handshake(head: bytes, token: str) -> bytes | None:
    """The 101 answer to a WebSocket upgrade for /<token>; None for anything else."""
    try:
        lines = head.decode("latin-1").split("\r\n")
    except UnicodeDecodeError:  # quiet: not a request, refused
        return None
    parts = lines[0].split(" ")
    if len(parts) != 3 or parts[0] != "GET":
        return None
    if not hmac.compare_digest(parts[1].lstrip("/").split("?")[0].encode(), token.encode()):  # constant time
        return None
    fields = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        fields[name.strip().lower()] = value.strip()
    key = fields.get("sec-websocket-key", "")
    if "websocket" not in fields.get("upgrade", "").lower() or not key:
        return None
    accept = base64.b64encode(hashlib.sha1(key.encode() + GUID).digest()).decode()
    reply = ("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Accept: {accept}\r\n")
    if "binary" in [p.strip() for p in fields.get("sec-websocket-protocol", "").split(",")]:
        reply += "Sec-WebSocket-Protocol: binary\r\n"  # noVNC asks for it
    return (reply + "\r\n").encode()


def frame(payload: bytes, opcode: int = 2) -> bytes:
    """One unmasked frame (server to viewer)."""
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return head + payload


def _exactly(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        got = conn.recv(min(n - len(buf), CHUNK))
        if not got:
            raise ConnectionError("closed")
        buf += got
    return bytes(buf)


def read_frame(conn: socket.socket) -> tuple[int, bytes]:
    """(opcode, payload) of the viewer's next frame, unmasked."""
    b1, b2 = _exactly(conn, 2)
    opcode, n = b1 & 0x0F, b2 & 0x7F
    if n == 126:
        n = struct.unpack("!H", _exactly(conn, 2))[0]
    elif n == 127:
        n = struct.unpack("!Q", _exactly(conn, 8))[0]
    if n > MAX_FRAME:
        raise ConnectionError(f"a frame too long: {n} bytes")
    mask = _exactly(conn, 4) if b2 & 0x80 else b""
    data = _exactly(conn, n)
    if mask:
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return opcode, data


def _join(viewer: socket.socket, vnc: socket.socket, first: bytes) -> None:
    """first to the viewer, then both ways until either side ends. The caller then closes both: on Windows only that
    wakes a thread that still waits for the other side's bytes."""
    try:
        viewer.sendall(first)
    except OSError:  # quiet: that viewer has gone already
        return
    viewer.settimeout(None)
    vnc.settimeout(None)
    done = threading.Event()
    ways = [threading.Thread(target=_to_viewer, args=(vnc, viewer, done), daemon=True),
            threading.Thread(target=_to_vnc, args=(viewer, vnc, done), daemon=True)]
    try:
        for way in ways:
            way.start()
        done.wait()
    finally:
        done.set()
        _shut(viewer)
        _shut(vnc)
    for way in ways:
        way.join(LET_GO)


def _to_vnc(viewer: socket.socket, vnc: socket.socket, done: threading.Event) -> None:
    try:
        while not done.is_set():
            opcode, data = read_frame(viewer)
            if opcode == 8:  # close
                break
            if opcode == 9:  # ping
                viewer.sendall(frame(data, 10))
            elif opcode in (0, 1, 2):
                vnc.sendall(data)
    except (OSError, ConnectionError):  # quiet: the viewer closed or went away: the session's end
        pass
    finally:
        done.set()
        _shut(vnc)


def _to_viewer(vnc: socket.socket, viewer: socket.socket, done: threading.Event) -> None:
    try:
        while not done.is_set():
            data = vnc.recv(CHUNK)
            if not data:
                break
            viewer.sendall(frame(data))
    except OSError:  # quiet: the desktop or the viewer closed: the session's end
        pass
    finally:
        done.set()
        _shut(viewer)


def _shut(s: socket.socket) -> None:
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:  # quiet: already shut by the other side
        pass
