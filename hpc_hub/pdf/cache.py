"""Local disk cache + loopback HTTP Range server for fast binary PDF loading (no base64 or JSON-RPC overhead)."""

import atexit
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..core import ssh_bridge
from ..core.paths import no_window
from ..core.text import t
from .readaloud.stream import _Loopback, span

MAX_FILES = 16
MAX_BYTES = 256 * 1024 * 1024  # a bigger file is not cached: the app reads it in chunks (load.ts)
COPY_CHUNK = 256 * 1024
# a download that takes longer is a hung ssh: it is killed, so it can't hold the file's lock for good
DEADLINE = 120.0  # seconds, plus the time the file takes at SLOWEST
SLOWEST = 256 * 1024  # bytes a second
# the app's own pages: tauri://localhost on Linux and macOS, http(s)://tauri.localhost on Windows and Android
ORIGINS = frozenset({"tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"})
RUN = re.compile(r"run-(\d+)-")


class PdfCache:
    """Downloads remote PDFs as raw binary streams into a bounded local cache and serves them over 127.0.0.1.
    Each run keeps its files in a folder of its own under parent (per user, 0700); folders of runs that ended
    without cleaning up (killed) go when the next run starts."""

    def __init__(self, parent: Path | None = None):
        self._parent = parent
        self._root: Path | None = None
        self._lock = threading.Lock()
        self._fetching: dict[tuple[str, str], list] = {}  # key -> [lock, how many use it]
        self._entries: OrderedDict[tuple[str, str], tuple[int, str, str, Path]] = OrderedDict()
        self._tokens: dict[str, Path] = {}
        self._bytes = 0
        self._http: ThreadingHTTPServer | None = None

    def _dir(self) -> Path:
        with self._lock:
            if self._root is None:
                parent = self._parent or _user_folder()
                _sweep(parent)
                self._root = Path(tempfile.mkdtemp(prefix=f"run-{os.getpid()}-", dir=parent))
                atexit.register(self.close)
            root = self._root
        root.mkdir(parents=True, exist_ok=True)
        return root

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

    @contextmanager
    def _key_lock(self, key: tuple[str, str]) -> Iterator[None]:
        """One fetch of a file at a time; its lock goes when nobody uses it, so the dict doesn't grow."""
        with self._lock:
            held = self._fetching.setdefault(key, [threading.Lock(), 0])
            held[1] += 1
        try:
            with held[0]:
                yield
        finally:
            with self._lock:
                held[1] -= 1
                if held[1] == 0 and self._fetching.get(key) is held:
                    del self._fetching[key]

    def _evict_locked(self) -> None:
        while self._entries and (len(self._entries) > MAX_FILES or self._bytes > MAX_BYTES):
            _, (size, _, token, file_path) = self._entries.popitem(last=False)
            self._tokens.pop(token, None)
            self._bytes = max(0, self._bytes - size)
            try:
                file_path.unlink(missing_ok=True)
            except OSError:  # quiet: temp file already gone or locked on Windows
                pass

    def get(self, cluster: str, path: str, ssh, size: int, mtime: int, version: str = "") -> dict:
        """Return {url, size, mtime}, serving from cache when size and version (exact mtime, else mtime) match.
        url is "" for a file bigger than MAX_BYTES: the app reads that one in chunks."""
        if size > MAX_BYTES:
            return {"url": "", "size": size, "mtime": mtime}
        version = version or str(mtime)
        key = (cluster, path)
        with self._key_lock(key):
            hit_token = ""
            with self._lock:
                hit = self._entries.get(key)
                if hit and hit[0] == size and hit[1] == version and hit[3].is_file():
                    self._entries.move_to_end(key)
                    hit_token = hit[2]
            if hit_token:
                return {"url": self._url(hit_token), "size": size, "mtime": mtime}

            token = secrets.token_hex(16)
            dst = self._dir() / f"{token}.pdf"
            tmp = dst.with_suffix(".part")
            try:
                _download_raw(ssh, path, tmp, DEADLINE + size / SLOWEST)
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
                self._entries[key] = (real_size, version, token, dst)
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


def _user_folder() -> Path:
    """hpchub-pdf-<uid> in the temp folder, 0700 and yours (Windows: the temp folder is already yours). Someone
    else's, or not a folder: a fresh one of this run's own instead."""
    temp = Path(tempfile.gettempdir())
    if sys.platform == "win32":
        path = temp / "hpchub-pdf"
        path.mkdir(exist_ok=True)
        return path
    path = temp / f"hpchub-pdf-{os.getuid()}"
    try:
        path.mkdir(mode=0o700, exist_ok=True)
        st = os.lstat(path)
        if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid():
            if stat.S_IMODE(st.st_mode) != 0o700:
                os.chmod(path, 0o700)
            return path
    except OSError:  # quiet: can't make or check it; a folder of this run's own below
        pass
    return Path(tempfile.mkdtemp(prefix="hpchub-pdf-"))


def _sweep(parent: Path) -> None:
    """Remove the folders of earlier runs that ended without cleaning up (killed, crashed)."""
    try:
        folders = list(parent.iterdir())
    except OSError:  # quiet: nothing to sweep
        return
    for folder in folders:
        m = RUN.match(folder.name)
        if m and folder.is_dir() and not _running(int(m[1])):
            shutil.rmtree(folder, ignore_errors=True)


def _running(pid: int) -> bool:
    if pid == os.getpid():
        return True
    from ..connect.vpn_local import image  # what program pid runs, "" when none
    return bool(image(pid))


def _download_raw(ssh, path: str, dst: Path, seconds: float) -> None:
    """Stream raw bytes over SSH into dst (no base64 inflation or FastShell buffering). Killed after seconds, or once
    it passes MAX_BYTES (the file grew), so a hung ssh can't hold the file's lock for good."""
    expired = threading.Event()
    with tempfile.TemporaryFile() as err_out:  # a file, not a pipe: ssh can't block on a full stderr
        argv = ssh.argv(f"cat -- {shlex.quote(path)}")
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err_out,
                                env=ssh_bridge.env_for(argv), **no_window())
        assert proc.stdout is not None

        def expire():
            expired.set()
            proc.kill()

        watchdog = threading.Timer(seconds, expire)
        watchdog.daemon = True
        watchdog.start()
        got = 0
        try:
            with open(dst, "wb") as out:
                while chunk := proc.stdout.read(COPY_CHUNK):
                    got += len(chunk)
                    if got > MAX_BYTES:
                        raise OSError(t("backend.latex.files.couldNotRead"))
                    out.write(chunk)
            rc = proc.wait()  # the watchdog ends a process that hangs on after its output
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        finally:
            watchdog.cancel()
            proc.stdout.close()
        if expired.is_set():
            raise OSError(t("backend.latex.files.tookTooLong"))
        if rc != 0:
            err_out.seek(0)
            err = err_out.read().decode(errors="replace").strip()
            raise OSError(err.splitlines()[-1] if err else t("backend.latex.files.couldNotRead"))


def _handler(find) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_HEAD(self) -> None:
            self._send(body=False)

        def do_GET(self) -> None:
            self._send(body=True)

        def _allow(self) -> None:
            """Only the app's own page may read the bytes from another origin: its Origin is echoed, no other. What
            goes in the header is our own copy from ORIGINS, never the request's text."""
            sent = self.headers.get("Origin")
            origin = next((o for o in sorted(ORIGINS) if o == sent), None)
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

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
                self._allow()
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
            self._allow()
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


def get(cluster: str, path: str, ssh, size: int, mtime: int, version: str = "") -> dict:
    return _cache.get(cluster, path, ssh, size, mtime, version)
