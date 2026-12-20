"""The Desktop's viewer (noVNC, in the app) speaks WebSocket; a VNC server speaks plain TCP. This bridge, on this
computer only, turns one into the other: the VNC port is already forwarded here over SSH, and the viewer connects to
ws://127.0.0.1:<port>/<token>. The token is a one-time secret in the path, so a web page open in a browser on this
computer can't reach the desktop through it: each URL lets in one viewer, and opening the Desktop again gets a new
one. On Linux another user's program is refused even with a token (core/loopback.py). Standard library
only (RFC 6455, binary frames)."""

import base64
import hashlib
import hmac
import secrets
import socket
import struct
import threading
import time

from ..core import applog, loopback

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC11B85"
MAX_HEADER = 16384
CHUNK = 65536
_now = time.monotonic
TOKEN_S = 120  # a viewer's token not used by then lets no one in (opening the Desktop again gets a new one)
# The longest frame a viewer may send: noVNC's own messages are a few bytes, a clipboard paste the biggest (a few MB).
# The length comes from the viewer, up to 2**64: never read more than this into memory
MAX_FRAME = 16 * 1024 * 1024


class Bridge:
    """Listens on 127.0.0.1; each viewer that knows the token gets its own connection to target."""

    def __init__(self, target_host: str, target_port: int, preface: bytes = b""):
        """preface: sent to target first, before the viewer's bytes: the desktop job's gate takes its key so
        (desktop_job.GATE)."""
        self.target = (target_host, target_port)
        self.preface = preface
        self._lock = threading.Lock()
        self._tokens: dict[str, float] = {}  # handed out and not used yet: each lets in one viewer, until then
        self.token = self._new_token()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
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
        try:
            self.sock.close()
        except OSError:  # quiet: closing a socket that is already gone
            pass

    def _accept(self) -> None:
        while not self.closed:
            try:
                conn, _ = self.sock.accept()
            except OSError as e:
                if not self.closed:  # closed: its end, as asked; else the Desktop takes no more viewers
                    applog.note(f"Desktop: the viewer bridge stopped taking connections: {type(e).__name__}: {e}")
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(10)
            head = _read_head(conn)
            mine = head is not None and loopback.sock_from_you(conn, "Desktop viewer bridge")
            reply = self._take(head) if mine else None  # another user's program uses up no token
            if reply is None:
                applog.note("Desktop: the viewer bridge refused a connection without a token it handed out")
                try:
                    conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                except OSError:  # quiet: that viewer has gone already
                    pass
                return
            try:
                vnc = socket.create_connection(self.target, timeout=10)
            except OSError as e:  # the forwarded VNC port: the desktop's server or its tunnel is gone
                applog.note(f"Desktop: the desktop's VNC port {self.target[1]} didn't answer: {type(e).__name__}: {e}")
                try:
                    conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                except OSError:  # quiet: that viewer has gone already
                    pass
                return
            try:
                if self.preface:
                    vnc.sendall(self.preface)
            except OSError as e:  # the gate went away as it was reached
                applog.note(f"Desktop: the desktop's gate didn't take its key: {type(e).__name__}: {e}")
                vnc.close()
                return
            conn.sendall(reply)
            conn.settimeout(None)
            vnc.settimeout(None)
            with vnc:
                done = threading.Event()
                threading.Thread(target=_to_viewer, args=(vnc, conn, done), daemon=True).start()
                _to_vnc(conn, vnc, done)
                done.wait(5)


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
