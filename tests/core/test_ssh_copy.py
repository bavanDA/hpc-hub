"""Uploads and downloads of folders with links, unreadable files and odd names in them: all that can come over does,
the rest is named, and nothing runs in circles."""

import asyncio
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("asyncssh")

from hpc_hub.core import file_names, ssh_async, ssh_bridge, ssh_copy  # noqa: E402
from hpc_hub.core.ssh_copy import MARK, Left, _free, left_of  # noqa: E402
from tests.core.test_ssh_async import answers, login  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="making links there needs rights of its own")


@pytest.fixture
def master(sshd):
    m = login(sshd, answers([]))
    yield m
    m.stop()


def _copy(master, src, dst) -> tuple[int, Left, str]:
    argv = master.copy_argv(src, dst)
    got = subprocess.run(argv, env=ssh_bridge.env_for(argv), capture_output=True, text=True, timeout=60)
    return got.returncode, *left_of(got.stderr)


def tree(folder) -> dict:
    return {str(p.relative_to(folder)): None if p.is_dir() else p.read_text() for p in sorted(folder.rglob("*"))}


def _with_links(top, out):
    (top / "sub").mkdir(parents=True)
    out.mkdir()
    (out / "far.txt").write_text("far")
    (top / "a.txt").write_text("a")
    (top / "sub" / "b.txt").write_text("b")
    (top / "broken").symlink_to("nowhere")
    (top / "circle").symlink_to("circle")
    (top / "up").symlink_to(".")
    (top / "sub" / "over").symlink_to("../..")
    (top / "file").symlink_to("a.txt")
    (top / "again").symlink_to("sub")
    (top / "far").symlink_to(os.path.relpath(out, top))
    os.mkfifo(top / "pipe")  # opening one waits for ever
    (top / "z.txt").write_text("z")


WANT = {"a.txt": "a", "again": None, "again/b.txt": "b", "far": None, "far/far.txt": "far", "file": "a",
        "sub": None, "sub/b.txt": "b", "z.txt": "z"}
LEFT = ["again/over", "broken", "circle", "pipe", "sub/over", "up"]


def test_a_download_follows_links_and_names_what_it_leaves_out(master, sshd, tmp_path):
    """A broken link ended the download part way, and a link to a folder around it filled the disk with copies."""
    _with_links(sshd.root / "data", sshd.root / "out")
    code, left, err = _copy(master, ":/data", str(tmp_path / "got"))
    assert (code, err) == (0, "") and tree(tmp_path / "got") == WANT
    assert (sorted(left.links), left.links_count, left.failed) == (LEFT, len(LEFT), [])


def test_an_upload_does_the_same(master, sshd, tmp_path):
    _with_links(tmp_path / "data", tmp_path / "out")
    (sshd.root / "in").mkdir()
    code, left, err = _copy(master, str(tmp_path / "data"), ":/in/")
    assert (code, err) == (0, "") and tree(sshd.root / "in" / "data") == WANT
    assert sorted(left.links) == LEFT


def test_a_linked_folder_comes_down_as_the_folder(master, sshd, tmp_path):
    (sshd.root / "real").mkdir()
    (sshd.root / "real" / "x").write_text("x")
    (sshd.root / "data").symlink_to("real")
    assert _copy(master, ":/data", str(tmp_path / "got"))[0] == 0
    assert tree(tmp_path / "got") == {"x": "x"} and not (tmp_path / "got").is_symlink()


def test_a_file_that_cant_be_read_doesnt_stop_the_others(master, sshd, tmp_path):
    top = sshd.root / "data"
    (top / "shut").mkdir(parents=True)
    for n in ("a", "locked", "z"):
        (top / n).write_text(n)
    (top / "locked").chmod(0)
    (top / "shut").chmod(0)
    if os.access(top / "locked", os.R_OK):
        pytest.skip("root reads everything")
    try:
        code, left, _ = _copy(master, ":/data", str(tmp_path / "got"))
    finally:
        (top / "shut").chmod(0o755)
    assert code == 0 and sorted(left.failed) == ["locked", "shut"] and "denied" in left.why.lower()
    assert tree(tmp_path / "got") == {"a": "a", "shut": None, "z": "z"}


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux has names that aren't UTF-8")
def test_names_that_arent_utf8_come_and_go_as_they_are(master, sshd, tmp_path):
    odd = os.fsdecode(b"r\xe9sum\xe9")
    (sshd.root / odd).mkdir()
    (sshd.root / odd / (odd + ".txt")).write_text("cv")
    code, _, err = _copy(master, ":/" + odd, str(tmp_path / "got"))
    assert (code, err) == (0, "") and os.listdir(os.fsencode(tmp_path / "got")) == [b"r\xe9sum\xe9.txt"]
    (tmp_path / "got" / "back\\slash").write_text("b")
    (sshd.root / "in").mkdir()
    assert _copy(master, str(tmp_path / "got"), ":/in/")[0] == 0
    assert sorted(os.listdir(os.fsencode(sshd.root / "in" / "got"))) == [b"back\\slash", b"r\xe9sum\xe9.txt"]


def test_two_names_that_are_one_here_both_stay(tmp_path, monkeypatch):
    """A.txt and a.txt on Windows or macOS, or two names that differ in bytes no text has."""
    monkeypatch.setattr(sys, "platform", "darwin")
    got = [os.path.basename(_free(str(tmp_path), n, lambda p: open(p, "xb").close()))
           for n in (b"r\xe9.txt", b"r\xe8.txt")]
    assert got == ["r\ufffd.txt", "r\ufffd (1).txt"]


def test_what_was_left_out_survives_the_trip():
    left = Left()
    for i in range(50):
        left.link(f"l{i}")
    left.fail(os.fsdecode(b"\xe9"), "No\nsuch")
    back, rest = left_of("first\n" + left.line() + "last\n")
    assert back == left and back.links_count == 50 and len(back.links) == 20 and rest == "first\nlast"
    assert Left().line() == "" and json.loads(left.line().removeprefix(MARK))["failed_count"] == 1


class _Sftp:
    """A folder of 200 files, each "whole"; the 10th to be read ends the copy as `end` says, half of it written."""
    def __init__(self, end):
        self.end, self.gets = end, 0

    async def scandir(self, _path):
        file = SimpleNamespace(type=ssh_copy.constants.FILEXFER_TYPE_REGULAR)
        for i in range(200):
            yield SimpleNamespace(filename=b"f%d" % i, attrs=file)

    async def stat(self, _path):
        return SimpleNamespace(type=ssh_copy.constants.FILEXFER_TYPE_DIRECTORY)

    async def realpath(self, path):
        return path

    async def get(self, _path, to, **_kw):
        self.gets += 1
        n = self.gets
        with open(to, "w") as f:
            f.write("wh")
            f.flush()
            await asyncio.sleep(0)
            if n == 10:
                await self.end()
            if n > 10:
                await asyncio.sleep(30)
            f.write("ole")


@pytest.mark.parametrize("how", ["the connection", "a full disk", "cancel"])
def test_a_download_that_ends_early_leaves_only_whole_files(tmp_path, how):
    async def go():
        async def end():
            if how == "the connection":
                raise ssh_copy.GONE[1]("gone")
            if how == "a full disk":
                raise OSError(28, "No space left on device")
            job.cancel()
            await asyncio.sleep(30)
        job = asyncio.ensure_future(ssh_copy.copy(_Sftp(end), "/data", str(tmp_path / "got"), False, None))
        with pytest.raises((Exception, asyncio.CancelledError)):
            await job
        return tree(tmp_path / "got")  # at once: nothing goes on behind it
    got = asyncio.run(go())
    assert 6 <= len(got) <= 9 and set(got.values()) == {"whole"}


def test_a_copy_names_the_links_that_lead_out_of_the_folder(master, sshd, tmp_path):
    _with_links(sshd.root / "data", sshd.root / "out")
    down = _copy(master, ":/data", str(tmp_path / "got"))[1]
    assert (down.followed_count, down.followed) == (1, ["far → /out"])
    (sshd.root / "in").mkdir()
    _with_links(tmp_path / "data", tmp_path / "out")
    up = _copy(master, str(tmp_path / "data"), ":/in/")[1]
    assert up.followed == [f"far → {os.path.realpath(tmp_path / 'out')}"]


def test_a_command_that_cant_be_sent_takes_no_session():
    class Conn:
        opened = 0

        async def create_process(self, *_a, **_kw):
            self.opened += 1
            raise OSError("opened")
    conn = Conn()
    for run in (ssh_async._process(conn, "cd r\udce9"), ssh_async.AsyncSshMaster._exec(conn, "cd r\udce9", 5)):
        with pytest.raises(UnicodeEncodeError):
            asyncio.run(run)
    assert conn.opened == 0


def test_a_name_in_a_message_shows_what_it_is():
    assert file_names.shown_name("a b\"é.txt") == "a b\"é.txt"
    assert file_names.shown_name("x\u202egnp.exe\n\x1b[31m") == '"x\\u202egnp.exe\\n\\u001b[31m"'


def test_quoting_gives_the_shell_the_same_bytes():
    if not os.path.exists("/bin/bash"):
        pytest.skip("no bash")
    for raw in (b"plain", b"sp ace'\"$x`", b"r\xe9sum\xe9.txt", b"\xff\\n'\x01\n\xc3\xa9e\xe9a", b""):
        line = file_names.quote(file_names.text(raw))
        line.encode()  # a command goes over as UTF-8
        assert subprocess.run(["/bin/bash", "-c", "printf %s " + line], capture_output=True).stdout == raw
