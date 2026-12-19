"""What the lab's small servers share: HTTP(S) servers on threads, JSON in and out. Standard library only, plus
cryptography where a service makes keys. Runs inside the lab's containers (python3 of Debian), never in the tests."""

import json
import os
import ssl
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


def log(name: str, line: str) -> None:
    sys.stderr.write(f"{name}: {line}\n")
    sys.stderr.flush()


class Handler(BaseHTTPRequestHandler):
    """One request. Subclasses set NAME and answer in do_GET / do_POST."""

    NAME = "lab"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log(self.NAME, fmt % args)

    @property
    def path_only(self) -> str:
        return urlsplit(self.path).path

    @property
    def query(self) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}

    def body(self) -> bytes:
        size = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(size) if size else b""

    def form(self) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(self.body().decode(errors="replace")).items()}

    def json_in(self) -> dict:
        try:
            data = json.loads(self.body() or b"{}")
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def send(self, status: int, body: bytes | str = b"", kind: str = "text/plain; charset=utf-8",
             headers: list[tuple[str, str]] | None = None) -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        for k, v in headers or []:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_json(self, obj, status: int = 200) -> None:
        self.send(status, json.dumps(obj), "application/json")

    def html(self, page: str, status: int = 200, headers: list[tuple[str, str]] | None = None) -> None:
        self.send(status, page, "text/html; charset=utf-8", headers)

    def redirect(self, url: str, status: int = 302, headers: list[tuple[str, str]] | None = None) -> None:
        self.send(status, b"", headers=[("Location", url), *(headers or [])])

    def cookies(self) -> dict[str, str]:
        out = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, sep, v = part.strip().partition("=")
            if sep:
                out[k] = v
        return out


def serve(handler: type[Handler], port: int, cert: str = "", key: str = "",
          host: str = "0.0.0.0") -> ThreadingHTTPServer:
    """Start a server on a thread of its own; HTTPS when cert and key are given."""
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    if cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        # the handshake happens on the request's own thread: a client that never speaks TLS holds up nobody else
        server.socket = ctx.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log(handler.NAME, f"listening on {host}:{port}{' (TLS)' if cert else ''}")
    return server


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def forever() -> None:
    threading.Event().wait()
