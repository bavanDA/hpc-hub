"""Every way a file goes up to a cluster stops when no data moved for stall.STALL_LIMIT (shrunk here), with a message
that reaches the caller, and leaves no program or channel behind; a slow upload that moves is never stopped. Fakes
only: the local bash stands in for scp and ssh, a fake SFTP for asyncssh's."""

import asyncio
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_module
from hpc_hub.api.methods import files_copy, files_local, projects_local
from hpc_hub.core import applog, stall
from hpc_hub.files import remote_fs, transfer
from tests.helpers import LocalShell

MESSAGE = "The upload stopped: no data moved for 1 minute. Check the connection and try again."
bash_only = pytest.mark.skipif(sys.platform == "win32", reason="the local bash stands in for scp and ssh")


def _gnu_du() -> bool:
    try:
        return subprocess.run(["du", "-sb", "--time", "."], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):  # quiet: no du here at all, so not GNU's
        return False


# What has arrived is read on the cluster with GNU du (-b, --time: transfer.arrived). The local shell stands in for
# the cluster here, and macOS's du is BSD's: every look failed, so a moving upload read as stalled (CI, 2026-12-07)
gnu_du = pytest.mark.skipif(not _gnu_du(), reason="needs GNU du, as on the cluster (macOS's is BSD's)")


@pytest.fixture(autouse=True)
def short_limit(monkeypatch):
    monkeypatch.setattr(stall, "STALL_LIMIT", 0.5)
    monkeypatch.setattr(files_local, "REMOTE_EVERY", 0.05)
    monkeypatch.setattr(remote_fs, "UPLOAD_CHECK", 0.05, raising=False)


@pytest.fixture
def notes(monkeypatch):
    lines: list[str] = []
    monkeypatch.setattr(applog, "note", lines.append)
    return lines


class FakeHub:
    def __init__(self, ssh):
        self.events: list[tuple[str, dict]] = []
        self.s = SimpleNamespace(cfg=SimpleNamespace(id="wulver", name="Wulver", short_name="Wulver"), ssh=ssh,
                                 connected=True)

    def connected(self, cluster):
        return self.s

    def emit(self, name, data):
        self.events.append((name, data))


@pytest.fixture
def h(monkeypatch):
    fake = FakeHub(LocalShell())
    monkeypatch.setattr(hub_module, "_hub", fake)
    monkeypatch.setattr(files_copy, "_transfers", {})
    return fake


class Clock:
    """stall's own clock: it stands still unless the test moves it on, so how slow the computer is doesn't count."""

    def __init__(self, monkeypatch):
        self.now = 0.0
        monkeypatch.setattr(stall, "time", SimpleNamespace(monotonic=lambda: self.now))


def _wait(h, tid, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        done = [d for n, d in h.events if n == "transfer" and d["id"] == tid and d["finished"]]
        if done:
            return done[-1]
        time.sleep(0.02)
    raise AssertionError("transfer did not finish")


# files.upload: scp on macOS and Linux, the bridge to SFTP on Windows; both are a local program


@bash_only
def test_a_stalled_upload_fails_with_the_message_on_its_row(h, tmp_path, monkeypatch, notes):
    (tmp_path / "big.bin").write_bytes(b"x" * 1000)
    (tmp_path / "remote").mkdir()
    pidfile = tmp_path / "scp.pid"
    monkeypatch.setattr(h.s.ssh, "copy_argv", lambda a, b: ["bash", "-c", f"echo $$ > {pidfile}; exec sleep 120"],
                        raising=False)
    start = time.monotonic()
    t = _wait(h, files_local.upload("wulver", [str(tmp_path / "big.bin")], str(tmp_path / "remote"))["id"])
    assert time.monotonic() - start < 40
    assert t["error"] == MESSAGE  # what the app shows on the transfer's row and in its notification
    assert t["status"] == f"Failed: {MESSAGE}" and not t["cancelled"]
    assert _gone(int(pidfile.read_text()))
    assert any("big.bin" in n and "no data moved" in n and "0 bytes" in n for n in notes)


@bash_only
@gnu_du
def test_a_slow_upload_that_moves_finishes(h, tmp_path, monkeypatch):
    (tmp_path / "slow.bin").write_bytes(b"x" * 8)
    remote = tmp_path / "remote"
    remote.mkdir()
    clock, arrived, last = Clock(monkeypatch), transfer.arrived, []

    def moves_the_clock(*a):  # 0.4 s for each new size, the limit is 0.5 s
        if last[-1:] != [got := arrived(*a)]:
            last.append(got)
            clock.now += 0.4
        return got
    monkeypatch.setattr(transfer, "arrived", moves_the_clock)
    slow = "for i in 1 2 3 4 5 6 7 8; do printf x >> \"$0\"slow.bin; sleep 0.2; done"
    monkeypatch.setattr(h.s.ssh, "copy_argv", lambda a, b: ["bash", "-c", slow, b.lstrip(":")], raising=False)
    t = _wait(h, files_local.upload("wulver", [str(tmp_path / "slow.bin")], str(remote))["id"])
    assert t["error"] == ""
    assert (remote / "slow.bin").read_bytes() == b"x" * 8


@bash_only
def test_a_download_is_not_watched(h, tmp_path, monkeypatch):
    (tmp_path / "remote.txt").write_text("x")
    monkeypatch.setattr(h.s.ssh, "copy_argv", lambda a, b: ["bash", "-c", f"sleep 1; cp {a.lstrip(':')} {b}"],
                        raising=False)
    t = _wait(h, files_local.download("wulver", ":" + str(tmp_path / "remote.txt"), str(tmp_path / "here"))["id"])
    assert t["error"] == ""


# remote_fs.upload: the skills' install


@bash_only
def test_remote_fs_upload_raises_the_message(tmp_path, monkeypatch, notes):
    ssh = LocalShell()
    (tmp_path / "skill").mkdir()
    monkeypatch.setattr(ssh, "copy_argv", lambda a, b: ["bash", "-c", "exec sleep 120"], raising=False)
    start = time.monotonic()
    with pytest.raises(stall.Stalled) as got:
        remote_fs.upload(ssh, str(tmp_path / "skill"), str(tmp_path / "remote"))
    assert str(got.value) == MESSAGE and time.monotonic() - start < 40
    assert any("skill" in n and "no data moved" in n for n in notes)


@bash_only
def test_remote_fs_upload_still_copies(tmp_path):
    (tmp_path / "skill").mkdir()
    (tmp_path / "skill" / "SKILL.md").write_text("hi")
    (tmp_path / "remote").mkdir()
    remote_fs.upload(LocalShell(), str(tmp_path / "skill"), str(tmp_path / "remote"))
    assert (tmp_path / "remote" / "skill" / "SKILL.md").read_text() == "hi"


# projects.local_copy: a tar fed into ssh's input


class FixedShell(LocalShell):
    """Runs the same bash line whatever command it is asked for."""

    def __init__(self, line: str):
        self.line = line

    def argv(self, command, tty=False):
        return ["bash", "-c", self.line]


@bash_only
def test_a_project_upload_into_a_dead_connection_stops(tmp_path, notes):
    pidfile = tmp_path / "ssh.pid"
    dst = SimpleNamespace(ssh=FixedShell(f"echo $$ > {pidfile}; exec sleep 120"))  # never reads its input
    start = time.monotonic()
    with pytest.raises(transfer.TransferError) as got:
        projects_local._stream(dst, "tar xf -", lambda out: out.write(b"x" * 4_000_000), "myproj")
    assert str(got.value) == MESSAGE and time.monotonic() - start < 40
    assert _gone(int(pidfile.read_text()))
    assert any("myproj" in n and "no data moved" in n for n in notes)


@bash_only
def test_a_slow_project_upload_finishes(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    dst = SimpleNamespace(ssh=FixedShell(f"cat > {tmp_path / 'got'}"))

    def slowly(out):
        for _ in range(8):  # 3.2 s, the limit is 0.5 s
            clock.now += 0.4
            out.write(b"x")
            time.sleep(0.2)  # the guard looks
    projects_local._stream(dst, "cat", slowly, "myproj")
    assert (tmp_path / "got").read_bytes() == b"x" * 8


# transfer.copy: a copy between clusters, through this computer


@bash_only
def test_a_copy_between_clusters_that_stalls_stops(monkeypatch, notes):
    monkeypatch.setattr(transfer, "kind", lambda ssh, path: "d")  # asked before: src's line would take 120 s for it too
    progress, start = transfer.Progress(), time.monotonic()
    src = FixedShell("printf abc; exec sleep 120")  # the source's connection died after 3 bytes
    with pytest.raises(transfer.TransferError):
        transfer.copy(src, "/home/jdoe/data", FixedShell("cat > /dev/null"), "/home/jdoe/in", progress, total=3)
    assert time.monotonic() - start < 40
    assert str(progress.error).startswith("The copy stopped: no data moved for 1 minute.")
    assert progress.finished and progress.done == 3
    assert any("data" in n and "3 bytes" in n for n in notes)


# Windows: the SFTP upload in this process (asyncssh), which the bridge program asks for


class FakeSftp:
    def __init__(self, put):
        self._put, self.exited = put, False

    async def put(self, src, dst, **kwargs):
        await self._put(kwargs["progress_handler"])

    def exit(self):
        self.exited = True


class FakeConn:
    def __init__(self, put):
        self.sftp = FakeSftp(put)

    async def start_sftp_client(self):
        return self.sftp


class FakeWriter:
    def __init__(self):
        self.data = b""

    def write(self, b):
        self.data += b


def _bridge_copy(conn, eof=False, lines=None):
    ssh_async = pytest.importorskip("hpc_hub.core.ssh_async")

    async def go():
        reader, writer = asyncio.StreamReader(), FakeWriter()
        if eof:
            reader.feed_eof()
        rc = await ssh_async.AsyncSshMaster._bridge_copy(conn, "/home/jdoe/big.bin", ":/home/jdoe/in/", reader,
                                                         writer, (lines if lines is not None else []).append)
        return rc, writer.data
    return asyncio.run(go())


def test_a_stalled_sftp_upload_stops_and_closes_its_channel():
    async def hangs(progress):
        progress(b"/home/jdoe/big.bin", b"/home/jdoe/in/big.bin", 4096, 10_000)
        await asyncio.Event().wait()  # the connection died
    conn, lines = FakeConn(hangs), []
    start = time.monotonic()
    rc, said = _bridge_copy(conn, lines=lines)
    assert rc == 1 and MESSAGE.encode() in said and time.monotonic() - start < 40
    assert conn.sftp.exited  # the SFTP channel is closed
    assert any("big.bin" in n and "4096 bytes" in n for n in lines)


def test_a_slow_sftp_upload_that_moves_finishes(monkeypatch):
    clock = Clock(monkeypatch)

    async def slow(progress):
        for i in range(8):  # 3.2 s, the limit is 0.5 s
            await asyncio.sleep(0.2)  # the guard looks
            clock.now += 0.4
            progress(b"/home/jdoe/big.bin", b"/home/jdoe/in/big.bin", i * 100, 800)
    conn = FakeConn(slow)
    rc, said = _bridge_copy(conn)
    assert rc == 0 and said == b"" and conn.sftp.exited


def test_an_sftp_copy_whose_program_was_stopped_ends():
    async def hangs(progress):
        await asyncio.Event().wait()
    conn = FakeConn(hangs)
    rc, _said = _bridge_copy(conn, eof=True)
    assert rc == 255 and conn.sftp.exited


def _gone(pid: int, seconds: float = 20) -> bool:
    import os
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:
            with open(f"/proc/{pid}/stat") as f:  # a zombie no one reaped yet is gone too
                if f.read().split(") ", 1)[1].startswith("Z"):
                    return True
        except (FileNotFoundError, ProcessLookupError, IndexError):  # quiet: no /proc, or it ended now: asked again
            pass
        time.sleep(0.05)
    return False
