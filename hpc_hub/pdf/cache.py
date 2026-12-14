"""Local disk cache + loopback HTTP Range server for fast binary PDF loading (no base64 or JSON-RPC overhead)."""

import atexit
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
import threading
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .readaloud.stream import _Loopback, span

MAX_FILES = 16
MAX_BYTES = 256 * 1024 * 1024
COPY_CHUNK = 256 * 1024


class PdfCache:
    """Downloads remote PDFs as raw binary streams into a bounded local cache and serves them over 127.0.0.1."""

    def __init__(self, root: Path | None = None):
        self._root = root
        self._lock = threading.Lock()
        self._fetching: dict[tuple[str, str], threading.Lock] = {}
        self._entries: OrderedDict[tuple[str, str], tuple[int, int, str, Path]] = OrderedDict()
        self._tokens: dict[str, Path] = {}
        self._bytes = 0
        self._http: ThreadingHTTPServer | None = None

    def _dir(self) -> Path:
        if self._root is None:
            self._root = Path(tempfile.mkdtemp(prefix="hpchub-pdf-"))
            atexit.register(self.close)
        self._root.mkdir(parents=True, exist_ok=True)
        return self._root

    def _find(self, token: str) -> Path | None:
        with self._lock:
            return self._tokens.get(token)

    def _url(self, token: str) -> str:
        with self._lock:
            if self._http is None:
                self._http = _Loopback(("127.0.0.1", 0), _handler(self._find))
                threading.Thread(target=self._http.serve_forever, daemon=True, name="pdf-stream").start()
            port = self._http.server_address[1]
        return f"http://127.0.0.1:{port}/pdf/{token}.pdf"

    def _key_lock(self, key: tuple[str, str]) -> threading.Lock:
        with self._lock:
            return self._fetching.setdefault(key, threading.Lock())

    def _evict_locked(self) -> None:
        while self._entries and (len(self._entries) > MAX_FILES or self._bytes > MAX_BYTES):
            _, (size, _, token, file_path) = self._entries.popitem(last=False)
            self._tokens.pop(token, None)
            self._bytes = max(0, self._bytes - size)
            try:
                file_path.unlink(missing_ok=True)
            except OSError:  # quiet: temp file already gone or locked on Windows
                pass

    def get(self, cluster: str, path: str, ssh, size: int, mtime: int) -> dict:
        """Return {url, size, mtime}, serving from cache when size and mtime match."""
        key = (cluster, path)
        with self._key_lock(key):
            hit_token = ""
            with self._lock:
                hit = self._entries.get(key)
                if hit and hit[0] == size and hit[1] == mtime and hit[3].is_file():
                    self._entries.move_to_end(key)
                    hit_token = hit[2]
            if hit_token:
                return {"url": self._url(hit_token), "size": size, "mtime": mtime}

            token = secrets.token_hex(16)
            dst = self._dir() / f"{token}.pdf"
            tmp = self._dir() / f"{token}.part"
            try:
                _download_raw(ssh, path, tmp)
                tmp.replace(dst)
                real_size = dst.stat().st_size
            except Exception:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:  # quiet: best-effort cleanup of failed temp download
                    pass
                raise

            with self._lock:
                old = self._entries.pop(key, None)
                if old:
                    self._tokens.pop(old[2], None)
                    self._bytes = max(0, self._bytes - old[0])
                    try:
                        old[3].unlink(missing_ok=True)
                    except OSError:  # quiet: best-effort cleanup of replaced cache entry
                        pass
                self._entries[key] = (real_size, mtime, token, dst)
                self._tokens[token] = dst
                self._bytes += real_size
                self._evict_locked()
            return {"url": self._url(token), "size": real_size, "mtime": mtime}

    def close(self) -> None:
        with self._lock:
            http, self._http = self._http, None
            root, self._root = self._root, None
            self._entries.clear()
            self._tokens.clear()
            self._bytes = 0
        if http:
            try:
                http.shutdown()
                http.server_close()
            except OSError:  # quiet: process exit teardown
                pass
        if root and root.exists():
            shutil.rmtree(root, ignore_errors=True)


def _download_raw(ssh, path: str, dst: Path) -> None:
    """Stream raw bytes directly over SSH (no base64 inflation or FastShell buffering)."""
    cmd = f"cat -- {shlex.quote(path)}"
    if hasattr(ssh, "argv"):
        proc = subprocess.Popen(ssh.argv(cmd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdout is not None and proc.stderr is not None
        try:
            with open(dst, "wb") as out:
                while chunk := proc.stdout.read(COPY_CHUNK):
                    out.write(chunk)
            err = proc.stderr.read().decode(errors="replace").strip()
            rc = proc.wait(timeout=30)
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        if rc != 0:
            raise OSError(err.splitlines()[-1] if err else "Could not read file")
        return
    # fallback for test fakes without argv()
    res = ssh.run(f"base64 -w0 -- {shlex.quote(path)}", timeout=300, fast=True)
    if res.returncode != 0:
        raise OSError(res.stderr.strip() or "Could not read file")
    import base64
    dst.write_bytes(base64.b64decode(res.stdout.strip()))


def _handler(find) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_HEAD(self) -> None:
            self._send(body=False)

        def do_GET(self) -> None:
            self._send(body=True)

        def _send(self, body: bool) -> None:
            m = re.fullmatch(r"/pdf/([0-9a-f]+)\.pdf", self.path)
            path = find(m[1]) if m else None
            if path is None or not path.is_file():
                self.send_error(404)
                return
            size = path.stat().st_size
            got = span(self.headers.get("Range"), size)
            if got is None:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                return
            first, last = got
            self.send_response(206 if self.headers.get("Range") else 200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(last - first + 1))
            if self.headers.get("Range"):
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            if not body:
                return
            try:
                with open(path, "rb") as f:
                    f.seek(first)
                    left = last - first + 1
                    while left > 0:
                        piece = f.read(min(left, COPY_CHUNK))
                        if not piece:
                            break
                        self.wfile.write(piece)
                        left -= len(piece)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):  # quiet: client cancelled
                pass
    return Handler


_cache = PdfCache()


def get(cluster: str, path: str, ssh, size: int, mtime: int) -> dict:
    return _cache.get(cluster, path, ssh, size, mtime)
