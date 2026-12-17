"""Local PDF binary cache and loopback HTTP Range server. The download runs the real streaming path: ssh.argv gives a
local stand-in command (python printing the file's bytes) instead of ssh, so nothing goes to a cluster."""

import os
import subprocess
import sys
import threading
import urllib.request

import pytest

from hpc_hub.api.methods.latex import files
from hpc_hub.pdf import cache as pdf_cache
from hpc_hub.pdf.cache import PdfCache

PATH = "/home/jdoe/paper.pdf"


class FakeSsh:
    """ssh.argv(command) -> a local program printing payload (or one that fails, or hangs)."""

    def __init__(self, payload: bytes = b"", tmp=None):
        self.payload, self.tmp = payload, tmp
        self.commands: list[str] = []
        self.fail = ""
        self.hang = False

    @property
    def calls(self) -> int:
        return len(self.commands)

    def argv(self, command: str | None = None, tty: bool = False) -> list[str]:
        self.commands.append(command or "")
        if self.hang:
            return [sys.executable, "-c", "import time; time.sleep(60)"]
        if self.fail:
            return [sys.executable, "-c", f"import sys; sys.stderr.write({self.fail!r} + '\\n'); sys.exit(1)"]
        src = self.tmp / f"remote-{self.calls}.bin"
        src.write_bytes(self.payload)
        return [sys.executable, "-c", "import shutil, sys; shutil.copyfileobj(open(sys.argv[1], 'rb'), "
                "sys.stdout.buffer)", str(src)]


@pytest.fixture
def cache(tmp_path):
    c = PdfCache(parent=tmp_path / "cache")
    (tmp_path / "cache").mkdir()
    yield c
    c.close()


@pytest.fixture
def ssh(tmp_path):
    return FakeSsh(b"%PDF-1.7\nhello world\n", tmp_path)


def _get(cache, ssh, **kw):
    kw.setdefault("size", len(ssh.payload))
    kw.setdefault("mtime", 100)
    return cache.get("wulver", PATH, ssh, **kw)


def test_pdf_cache_serves_bytes_and_reuses_same_mtime(cache, ssh):
    first = _get(cache, ssh)
    assert ssh.commands == [f"cat -- {PATH}"]
    with urllib.request.urlopen(first["url"]) as resp:
        assert resp.status == 200
        assert resp.headers["Content-Type"] == "application/pdf"
        assert resp.headers["Accept-Ranges"] == "bytes"
        assert resp.read() == ssh.payload

    # Range request returns 206 with exact slice
    req = urllib.request.Request(first["url"], headers={"Range": "bytes=0-7"})
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 206
        assert resp.read() == b"%PDF-1.7"

    # Same size + mtime hits cache without calling SSH again
    second = _get(cache, ssh)
    assert ssh.calls == 1
    assert second["url"] == first["url"]

    # New mtime refreshes from SSH
    ssh.payload = b"%PDF-1.7\nupdated\n"
    third = _get(cache, ssh, mtime=200)
    assert ssh.calls == 2
    with urllib.request.urlopen(third["url"]) as resp:
        assert resp.read() == ssh.payload


def test_a_file_written_again_in_the_same_second_at_the_same_size_is_read_again(cache, ssh):
    first = _get(cache, ssh, version="100.100000000:42")
    ssh.payload = b"%PDF-1.7\nhello WORLD\n"  # same size, same whole second
    second = _get(cache, ssh, version="100.900000000:42")
    assert ssh.calls == 2 and second["url"] != first["url"]
    with urllib.request.urlopen(second["url"]) as resp:
        assert resp.read() == ssh.payload


def test_a_file_bigger_than_the_cache_is_not_downloaded(cache, ssh, monkeypatch):
    """No url: the app reads it in chunks (load.ts) instead of a download that fills the disk."""
    monkeypatch.setattr(pdf_cache, "MAX_BYTES", 8)
    got = _get(cache, ssh)
    assert got == {"url": "", "size": len(ssh.payload), "mtime": 100}
    assert ssh.calls == 0


def test_a_file_that_grows_past_the_cap_while_read_stops(cache, ssh, monkeypatch):
    monkeypatch.setattr(pdf_cache, "MAX_BYTES", 10)
    with pytest.raises(OSError):
        _get(cache, ssh, size=4)
    assert not list((cache._root or cache._parent).rglob("*.part"))


def test_a_hung_download_is_killed_and_frees_the_file(cache, ssh, monkeypatch):
    monkeypatch.setattr(pdf_cache, "DEADLINE", 0.5)
    ssh.hang = True
    with pytest.raises(OSError, match="took too long"):
        _get(cache, ssh)
    assert not list(cache._root.glob("*.part"))  # the partial file is gone
    assert cache._fetching == {}  # and the file's lock with it
    ssh.hang = False
    got = _get(cache, ssh)  # the next try is not stuck behind it
    with urllib.request.urlopen(got["url"]) as resp:
        assert resp.read() == ssh.payload


def test_a_failed_read_says_why(cache, ssh):
    ssh.fail = "cat: /home/jdoe/paper.pdf: Permission denied"
    with pytest.raises(OSError, match="Permission denied"):
        _get(cache, ssh)
    assert not list(cache._root.glob("*"))


def test_the_fetch_locks_dont_pile_up(cache, ssh):
    for i in range(5):
        cache.get("wulver", f"/home/jdoe/paper{i}.pdf", ssh, size=len(ssh.payload), mtime=100)
    assert cache._fetching == {}


def test_two_opens_of_one_file_at_once_download_it_once(cache, ssh):
    got: list = []
    threads = [threading.Thread(target=lambda: got.append(_get(cache, ssh))) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(10)
    assert ssh.calls == 1 and len({g["url"] for g in got}) == 1
    assert cache._fetching == {}


def test_only_the_apps_own_page_may_read_it(cache, ssh):
    url = _get(cache, ssh)["url"]
    for origin in sorted(pdf_cache.ORIGINS):
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Origin": origin})) as resp:
            assert resp.headers["Access-Control-Allow-Origin"] == origin
            assert resp.headers["Vary"] == "Origin"
    for origin in ("https://evil.example", "null", "http://localhost:5173"):
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Origin": origin})) as resp:
            assert resp.headers["Access-Control-Allow-Origin"] is None
    with urllib.request.urlopen(url) as resp:
        assert resp.headers["Access-Control-Allow-Origin"] is None


def test_an_origin_with_a_line_break_never_reaches_a_header(cache, ssh):
    """CodeQL alert #23: a folded Origin header (its value then holds CR/LF) is not echoed, so it can't add a header
    of its own to the answer."""
    import socket
    from urllib.parse import urlsplit
    url = urlsplit(_get(cache, ssh)["url"])
    request = (f"GET {url.path} HTTP/1.1\r\nHost: {url.netloc}\r\nConnection: close\r\n"
               f"Origin: {sorted(pdf_cache.ORIGINS)[0]}\r\n X-Injected: yes\r\n\r\n").encode()
    with socket.create_connection((url.hostname, url.port), timeout=10) as s:
        s.sendall(request)
        answer = b""
        while chunk := s.recv(65536):
            answer += chunk
    head = answer.split(b"\r\n\r\n", 1)[0].decode(errors="replace").lower()
    assert head.startswith("http/1.") and "access-control-allow-origin" not in head and "x-injected" not in head


def test_folders_of_runs_that_were_killed_go(tmp_path, ssh):
    parent = tmp_path / "cache"
    parent.mkdir()
    ended = subprocess.Popen([sys.executable, "-c", "pass"])
    ended.wait()
    stale = parent / f"run-{ended.pid}-abc"
    stale.mkdir()
    (stale / "old.pdf").write_bytes(b"old")
    live = parent / f"run-{os.getpid()}-xyz"  # a run still going (here: this one) keeps its folder
    live.mkdir()
    other = parent / "notes"
    other.mkdir()
    c = PdfCache(parent=parent)
    try:
        _get(c, ssh)
        assert not stale.exists() and live.exists() and other.exists()
        assert c._root.parent == parent and c._root.name.startswith(f"run-{os.getpid()}-")
    finally:
        c.close()


@pytest.mark.skipif(sys.platform == "win32", reason="no uid on Windows")
def test_the_users_folder_is_private(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_cache.tempfile, "tempdir", str(tmp_path))
    folder = pdf_cache._user_folder()
    assert folder == tmp_path / f"hpchub-pdf-{os.getuid()}"
    assert (folder.stat().st_mode & 0o777) == 0o700


class StatSsh:
    def __init__(self, out: str, rc: int = 0):
        self.out, self.rc = out, rc

    def run(self, command, timeout=60, fast=None):
        return subprocess.CompletedProcess(command, self.rc, self.out, "")


def test_stamp_reads_the_exact_mtime_and_inode():
    got = files.stamp(StatSsh("1234 1765700000 98765 2026-12-14 10:00:00.123456789 -0500\n"), PATH)
    assert got == (1234, 1765700000, "1765700000.123456789:98765")
    assert files.stamp(StatSsh("", 1), PATH) is None
    assert files.stamp(StatSsh("garbage\n"), PATH) is None
