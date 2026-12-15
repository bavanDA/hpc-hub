"""Loopback HTTP CONNECT proxy for a cluster's key page (Yale's sshkeys.ycrc.yale.edu) over HPC Hub's no-admin VPN.

LocalVpn (hpc-hub-vpn-tunnel) forwards the key page's HTTPS port to a local port without administrator privileges.
This proxy runs only on 127.0.0.1 and routes CONNECT requests for that key page through the local tunnel while
letting identity providers (Microsoft, Yale CAS, Duo) go directly over the internet."""

import socket
import threading
from urllib.parse import urlsplit

from ..core import tunnels

BUF = 65536
TIMEOUT = 20

_lock = threading.Lock()
_proxies: dict[tuple[str, int], "_Proxy"] = {}


def _relay(src: socket.socket, dst: socket.socket) -> None:
    try:
        while chunk := src.recv(BUF):
            dst.sendall(chunk)
    except OSError:  # quiet: one side closed the tunnel
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:  # quiet: already closed
                pass


class _Proxy:
    def __init__(self, target_host: str, target_port: int, local_port: int):
        self.target_host = target_host.lower()
        self.target_port = target_port
        self.local_port = local_port
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(32)
        self.port = self._sock.getsockname()[1]
        self._closed = False
        threading.Thread(target=self._accept, daemon=True, name="key-page-proxy").start()

    def _accept(self) -> None:
        while not self._closed:
            try:
                client, _ = self._sock.accept()
            except OSError:  # quiet: proxy closed
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        upstream = None
        try:
            client.settimeout(TIMEOUT)
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 16384:
                chunk = client.recv(4096)
                if not chunk:
                    return
                head += chunk
            first = head.split(b"\r\n", 1)[0].decode("ascii", "replace").split()
            if len(first) < 2 or first[0].upper() != "CONNECT":
                client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
                return
            host, _, port_s = first[1].rpartition(":")
            host = host.strip("[]")
            port = int(port_s) if port_s.isdigit() else 443
            if not host or port <= 0 or port > 65535:
                client.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                return
            dest = ("127.0.0.1", self.local_port) if (host.lower(), port) == (self.target_host, self.target_port) else (
                host, port
            )
            upstream = socket.create_connection(dest, timeout=TIMEOUT)
            client.settimeout(None)
            upstream.settimeout(None)
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            t1 = threading.Thread(target=_relay, args=(client, upstream), daemon=True)
            t2 = threading.Thread(target=_relay, args=(upstream, client), daemon=True)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
        except OSError:  # quiet: upstream refused or browser closed the connection
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            except OSError:  # quiet: client already closed
                pass
        finally:
            for s in (client, upstream):
                if s is not None:
                    try:
                        s.close()
                    except OSError:  # quiet: already closed
                        pass

    def close(self) -> None:
        self._closed = True
        try:
            self._sock.close()
        except OSError:  # quiet: already closed
            pass


def proxy_url_for(key_page: str) -> str:
    """http://127.0.0.1:<port> when key_page is routed through LocalVpn, else ''."""
    parts = urlsplit(key_page or "")
    if not parts.hostname:
        return ""
    try:
        port = parts.port or (80 if parts.scheme == "http" else 443)
    except ValueError:  # quiet: malformed port in URL
        return ""
    local = tunnels.local_port(parts.hostname, port)
    if not local:
        return ""
    key = (parts.hostname.lower(), port)
    with _lock:
        existing = _proxies.get(key)
        if existing and existing.local_port == local:
            return f"http://127.0.0.1:{existing.port}"
        if existing:
            existing.close()
        proxy = _Proxy(parts.hostname, port, local)
        _proxies[key] = proxy
        return f"http://127.0.0.1:{proxy.port}"
