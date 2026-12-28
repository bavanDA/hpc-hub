"""Loopback HTTP CONNECT proxy for a cluster's key page (Yale's sshkeys.ycrc.yale.edu) over HPC Hub's no-admin VPN.

LocalVpn (hpc-hub-vpn-tunnel) forwards the key page's HTTPS port to a local port without administrator privileges.
This proxy runs only on 127.0.0.1 and routes CONNECT requests for that key page through the local tunnel while
letting identity providers (Microsoft, Yale CAS, Duo) go directly over the internet.

Anything on this computer can reach 127.0.0.1, so it is no open proxy (review of PR #17: a CONNECT to 127.0.0.1's
other ports went through): the key page's own host and port go to the tunnel, any other host only on 443 and only
to a public address, the one that was checked (not the name again, so DNS can't change it in between). Only your
own programs may use it (core/loopback.py). It closes when that
cluster's VPN goes down (vpn_local.LocalVpn.down and is_active)."""

import ipaddress
import socket
import threading
import time
from urllib.parse import urlsplit

from ..core import loopback, tunnels

BUF = 65536
TIMEOUT = 20  # seconds for the browser's CONNECT header, and to reach the other end
IDLE = 300  # seconds a relayed connection may carry nothing either way before it is closed
LAST = 30  # the same once one side has ended: time for the other to send its last bytes, or to end too
HEAD_MAX = 16384  # bytes of CONNECT header
MAX_CONNECTIONS = 64  # at once, per proxy
MAX_WAITING = 64  # connections whose owner isn't known yet, or being turned down; more wait in the system's queue
AT_WORK = 5  # seconds since its last byte in which a connection counts as at work, and isn't cut for a new one
PLACE_WAIT = 5  # seconds for a connection that was cut to give its place back
LOOK = 1  # seconds in which a waiting connection sees that it was cut: Windows doesn't wake it for that
ACCEPT_PAUSE = 0.1  # seconds before accept is tried again after it failed (no file descriptor left just then)
DRAIN_S, DRAIN_MAX = 0.3, 65536  # reading what's left before closing after an answer: seconds in all, and bytes
OTHER_PORT = 443  # the only port other hosts are reached on (the sign-in pages are all https)

_lock = threading.Lock()
_proxies: dict[tuple[str, int], "_Proxy"] = {}


def allowed_address(addr: str) -> bool:
    """A public address: never this computer, the local network, link-local, multicast or a reserved one (an
    IPv4 address written as IPv6 is judged as the IPv4 one)."""
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:  # quiet: not an address, so nothing to reach
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    bad = (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_unspecified
           or ip.is_reserved or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local))
    return not bad and ip.is_global


def open_upstream(host: str, port: int) -> socket.socket | None:
    """A connection to host:port at an address allowed_address() passed, or None. The name is looked up once."""
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):  # quiet: no such name; the browser gets 502
        return None
    for _family, _type, _proto, _name, address in found:
        if not allowed_address(address[0]):
            continue
        try:
            return socket.create_connection(address[:2], timeout=TIMEOUT)
        except OSError:  # quiet: the next address, if there is one
            continue
    return None


class _Relay:
    """The browser and the far side, each one's bytes to the other. When one ends, the other is told and what it still
    sends goes on, so the last bytes of a page arrive; it may then be quiet for LAST only, and is cut before that when
    its place is needed (_Proxy._place)."""

    def __init__(self, browser: socket.socket, far: socket.socket):
        self.browser, self.far = browser, far
        self.last = time.monotonic()  # when a byte came, either way (one quiet side alone is a download)
        self.ended = False  # one side has ended
        self.writing = False  # bytes are on their way to the browser, which can be slow to take them
        self.over = False  # it was cut: nothing waits any more

    def run(self, first: bytes) -> None:
        """Until both directions have ended. first: what the browser sent with its header."""
        tick = min(IDLE, LAST, LOOK)
        self.browser.settimeout(tick)
        self.far.settimeout(tick)
        up = threading.Thread(target=self._up, args=(first,), daemon=True)
        up.start()
        self._down()
        up.join()

    def _read(self, src: socket.socket) -> bytes:
        """The next bytes, b"" at its end; TimeoutError: quiet for too long, or cut."""
        while not self.over:
            try:
                chunk = src.recv(BUF)
            except TimeoutError:
                if time.monotonic() - self.last >= (LAST if self.ended else IDLE):
                    raise
                continue
            self.last = time.monotonic()
            return chunk
        raise TimeoutError

    def _write(self, dst: socket.socket, chunk: bytes) -> None:
        """All of chunk; TimeoutError: that took too long, or it was cut."""
        until, left = time.monotonic() + min(IDLE, LAST), memoryview(chunk)
        while left:
            try:
                left = left[dst.send(left):]
            except TimeoutError:
                if self.over or time.monotonic() >= until:
                    raise

    def _up(self, first: bytes) -> None:
        until = None  # the far side takes nothing more: until when the browser's bytes are read and dropped
        try:
            chunk = first or self._read(self.browser)
            while chunk and (until is None or time.monotonic() < until):
                if until is None:
                    try:
                        self._write(self.far, chunk)
                    except TimeoutError:  # it takes nothing for too long, but hasn't ended: nothing may be left out
                        raise
                    except OSError:  # quiet: it ended, and what it sent before may still be on its way down
                        # read on: closing with the browser's bytes unread resets it, which can cost it the last ones
                        until, self.ended = time.monotonic() + LAST, True
                chunk = self._read(self.browser)
        except OSError:  # quiet: the browser went away, or both were quiet
            self.cut()
            return
        self._finish(self.far)

    def _down(self) -> None:
        try:
            while True:
                try:
                    chunk = self._read(self.far)
                except TimeoutError:
                    raise
                except OSError:  # quiet: it was reset: its end too
                    chunk = b""
                if not chunk:
                    break
                self.writing = True
                self._write(self.browser, chunk)
                self.last = time.monotonic()
                self.writing = False
        except OSError:  # quiet: the browser went away, or both were quiet
            self.cut()
            return
        self._finish(self.browser)

    def quiet(self) -> float:
        """Seconds since it carried a byte."""
        return 0.0 if self.writing else time.monotonic() - self.last

    def _finish(self, dst: socket.socket) -> None:
        self.ended = True
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:  # quiet: already closed
            pass

    def cut(self) -> None:
        self.over = True
        for s in (self.browser, self.far):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:  # quiet: already closed
                pass


def _said(status: bytes) -> bytes:
    return b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"


def _turn_down(client: socket.socket) -> None:
    """Another user's connection: told so if that takes no wait, and closed at once. Nothing it sends is read, so it
    can't keep its place among the waiting ones."""
    try:
        client.setblocking(False)
        client.send(_said(b"403 Forbidden"))
    except OSError:  # quiet: it went away already
        pass
    client.close()


def _answer(client: socket.socket, status: bytes) -> None:
    """Send status, then end politely: closing with the browser's bytes still unread resets the connection, and on
    Windows a reset throws away the answer before the browser reads it (WinError 10053)."""
    until = time.monotonic() + DRAIN_S
    try:
        client.settimeout(DRAIN_S)
        client.sendall(_said(status))
        client.shutdown(socket.SHUT_WR)
        left = DRAIN_MAX
        while left > 0 and (wait := until - time.monotonic()) > 0:
            client.settimeout(wait)
            got = client.recv(min(BUF, left))
            if not got:
                break
            left -= len(got)
    except OSError:  # quiet: the browser went away already, or kept quiet past DRAIN_S
        pass


class _Proxy:
    def __init__(self, target_host: str, target_port: int, local_port: int):
        self.target_host = target_host.lower()
        self.target_port = target_port
        self.local_port = local_port
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._relays: set[_Relay] = set()  # those that hold a place and carry bytes
        self._relays_lock = threading.Lock()
        # its own: another user's connections must not take the places of yours
        self._waiting = threading.BoundedSemaphore(MAX_WAITING)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        # short on purpose: every connection in this queue is looked up before the ones after it, so with thousands of
        # another user's in a long one yours waited up to 26 s (measured; with 32, under 0.3 s)
        self._sock.listen(32)
        self.port = self._sock.getsockname()[1]
        self._closed = False
        threading.Thread(target=self._accept, daemon=True, name="key-page-proxy").start()

    def _accept(self) -> None:
        while not self._closed:
            try:
                client, _ = self._sock.accept()
            except OSError:  # quiet: proxy closed, or no file descriptor left: one may be free in a moment
                if not self._closed:
                    time.sleep(ACCEPT_PAUSE)
                continue
            while not self._closed and not self._waiting.acquire(timeout=1):
                pass
            if self._closed:
                client.close()
                return
            # its owner is looked up, and it is answered, beside this loop: the next connection doesn't wait for it
            try:
                threading.Thread(target=self._take, args=(client,), daemon=True).start()
            except RuntimeError:  # quiet: no thread to be had; the browser sees it closed and tries again
                client.close()
                self._waiting.release()

    def _take(self, client: socket.socket) -> None:
        try:
            yours = loopback.sock_from_you(client, "key page proxy")
            taken = yours and self._place()
            if not yours:
                _turn_down(client)
            elif not taken:
                _answer(client, b"503 Service Unavailable")
                client.close()
        finally:
            self._waiting.release()
        if taken:
            self._handle(client)

    def _place(self) -> bool:
        """One of the MAX_CONNECTIONS places. When all are taken, one of which a side has ended is cut for it: the
        one that has been quiet the longest, never one at work. False: there is none."""
        if self._slots.acquire(blocking=False):
            return True
        with self._relays_lock:
            idle = [(quiet, id(r), r) for r in self._relays if r.ended and (quiet := r.quiet()) >= AT_WORK]
            if not idle:
                return False
            idlest = max(idle)[2]
            self._relays.discard(idlest)  # another connection that comes now takes the next one's
        idlest.cut()
        return self._slots.acquire(timeout=PLACE_WAIT)

    def _head(self, client: socket.socket) -> tuple[bytes, bytes] | None:
        """The CONNECT header and whatever the browser sent after it, within TIMEOUT and HEAD_MAX; None: it
        closed, was too slow, or too long (then it was told)."""
        deadline = time.monotonic() + TIMEOUT
        head = b""
        while b"\r\n\r\n" not in head:
            if len(head) > HEAD_MAX:
                _answer(client, b"431 Request Header Fields Too Large")
                return None
            left = deadline - time.monotonic()
            if left <= 0:
                _answer(client, b"408 Request Timeout")
                return None
            client.settimeout(left)
            chunk = client.recv(4096)
            if not chunk:
                return None
            head += chunk
        header, rest = head.split(b"\r\n\r\n", 1)
        if len(header) > HEAD_MAX:
            _answer(client, b"431 Request Header Fields Too Large")
            return None
        return header, rest

    def _upstream(self, host: str, port: int) -> tuple[socket.socket | None, bytes]:
        """Where CONNECT host:port goes, or None and the status the browser is told."""
        if (host.lower(), port) == (self.target_host, self.target_port):
            if tunnels.local_port(self.target_host, self.target_port) != self.local_port:
                return None, b"502 Bad Gateway"  # that VPN is down or another one is up: close() is on its way
            try:
                return socket.create_connection(("127.0.0.1", self.local_port), timeout=TIMEOUT), b""
            except OSError:  # quiet: the tunnel is going down; the browser gets 502
                return None, b"502 Bad Gateway"
        if port != OTHER_PORT:
            return None, b"403 Forbidden"
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:  # quiet: a name, looked up below
            literal = None
        if literal is not None and not allowed_address(host):
            return None, b"403 Forbidden"
        upstream = open_upstream(host, port)
        return upstream, b"" if upstream else b"403 Forbidden"

    def _handle(self, client: socket.socket) -> None:
        upstream = relay = None
        try:
            got = self._head(client)
            if got is None:
                return
            header, rest = got
            first = header.split(b"\r\n", 1)[0].decode("ascii", "replace").split()
            if len(first) < 2 or first[0].upper() != "CONNECT":
                _answer(client, b"405 Method Not Allowed")
                return
            host, _, port_s = first[1].rpartition(":")
            host = host.strip("[]")
            port = int(port_s) if port_s.isdigit() else 0
            if not host or port <= 0 or port > 65535:
                _answer(client, b"400 Bad Request")
                return
            upstream, status = self._upstream(host, port)
            if upstream is None:
                _answer(client, status)
                return
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            relay = _Relay(client, upstream)
            with self._relays_lock:
                self._relays.add(relay)
            relay.run(rest)  # rest: the start of the TLS handshake, sent with the header
        except OSError:  # quiet: the browser closed the connection, or took too long
            pass
        finally:
            with self._relays_lock:
                self._relays.discard(relay)
            self._slots.release()
            for s in (client, upstream):
                if s is not None:
                    try:
                        s.close()
                    except OSError:  # quiet: already closed
                        pass

    def close(self) -> None:
        self._closed = True
        try:  # wakes the accept() in _accept (close alone leaves the port listening on Linux while it waits)
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:  # quiet: not listening any more, or Windows, where close is enough
            pass
        try:
            self._sock.close()
        except OSError:  # quiet: already closed
            pass


def _target(key_page: str) -> tuple[str, int] | None:
    parts = urlsplit(key_page or "")
    if not parts.hostname:
        return None
    try:
        port = parts.port or (80 if parts.scheme == "http" else 443)
    except ValueError:  # quiet: malformed port in URL
        return None
    return parts.hostname.lower(), port


def proxy_url_for(key_page: str) -> str:
    """http://127.0.0.1:<port> when key_page is routed through LocalVpn, else ''."""
    key = _target(key_page)
    if not key:
        return ""
    local = tunnels.local_port(*key)
    if not local:
        close(*key)
        return ""
    with _lock:
        existing = _proxies.get(key)
        if existing and existing.local_port == local:
            return f"http://127.0.0.1:{existing.port}"
        if existing:
            existing.close()
        proxy = _Proxy(key[0], key[1], local)
        _proxies[key] = proxy
        return f"http://127.0.0.1:{proxy.port}"


def close(host: str, port: int) -> None:
    """The VPN that carried host:port's key page went down: its proxy goes with it."""
    with _lock:
        proxy = _proxies.pop((host.lower(), port), None)
    if proxy:
        proxy.close()
