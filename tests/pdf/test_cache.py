"""Local PDF binary cache and loopback HTTP Range server."""

import base64
import subprocess
import urllib.request

from hpc_hub.pdf.cache import PdfCache


class FakeSsh:
    def __init__(self, payload: bytes):
        self.payload = payload
        self.calls = 0

    def run(self, command: str, timeout: float = 60, fast: bool = False):
        self.calls += 1
        return subprocess.CompletedProcess(command, 0, base64.b64encode(self.payload).decode(), "")


def test_pdf_cache_serves_bytes_and_reuses_same_mtime(tmp_path):
    cache = PdfCache(root=tmp_path)
    ssh = FakeSsh(b"%PDF-1.7\nhello world\n")
    try:
        first = cache.get("wulver", "/home/jdoe/paper.pdf", ssh, size=len(ssh.payload), mtime=100)
        assert ssh.calls == 1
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
        second = cache.get("wulver", "/home/jdoe/paper.pdf", ssh, size=len(ssh.payload), mtime=100)
        assert ssh.calls == 1
        assert second["url"] == first["url"]

        # New mtime refreshes from SSH
        ssh.payload = b"%PDF-1.7\nupdated\n"
        third = cache.get("wulver", "/home/jdoe/paper.pdf", ssh, size=len(ssh.payload), mtime=200)
        assert ssh.calls == 2
        with urllib.request.urlopen(third["url"]) as resp:
            assert resp.read() == ssh.payload
    finally:
        cache.close()
