"""Uploads and downloads of folders with links, unreadable files and odd names in them: all that can come over does,
the rest is named, and nothing runs in circles."""

import asyncio
import contextlib
import json
import multiprocessing
import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("asyncssh")

from hpc_hub.core import file_names, ssh_async, ssh_bridge, ssh_copy  # noqa: E402
from hpc_hub.core.ssh_copy import MARK, Left, left_of, take  # noqa: E402
from tests.core.test_ssh_async import answers, login  # noqa: E402
from tests.helpers import until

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
    got = [take(str(tmp_path), ssh_copy._name(n)) for n in (b"r\xe9.txt", b"r\xe8.txt")]
    assert [os.path.basename(path) for path, _ in got] == ["r\ufffd.txt", "r\ufffd (1).txt"]


def test_a_name_that_is_taken(tmp_path):
    here = str(tmp_path)
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "b").symlink_to("nowhere")
    for name, path, part in (("a.txt", "a (1).txt", "a (1).txt.part"), ("b", "b (1)", "b (1).part"),
                             (".rc", ".rc", ".rc.part"), (".rc", ".rc (1)", ".rc (1).part")):
        assert take(here, name) == (str(tmp_path / path), str(tmp_path / part))
    assert take(here, "c", {"c.part", "c.1.part"})[1].endswith("/c.2.part")
    long = "é" * 127
    path, part = take(here, long)  # the longest name there is still gets a .part beside it
    asyncio.run(ssh_copy.settle(part, path))
    assert os.path.basename(path) == long and os.path.exists(path) and not os.path.exists(part)
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("a")) == ["a (1).txt.part", "a.txt"]


@pytest.mark.parametrize("links", [True, False])
def test_a_file_gets_its_name_but_never_anothers(tmp_path, monkeypatch, links):
    if not links:
        def none(*_a):
            raise PermissionError(1, "Operation not permitted")
        monkeypatch.setattr(os, "link", none)
    path, part = take(str(tmp_path), "a")
    asyncio.run(ssh_copy.settle(part, path))
    assert os.listdir(tmp_path) == ["a"]
    path, part = take(str(tmp_path), "b")
    (tmp_path / "b").write_text("theirs")
    with pytest.raises(FileExistsError):
        asyncio.run(ssh_copy.settle(part, path))
    assert (tmp_path / "b").read_text() == "theirs" and (tmp_path / "b.part").exists()


def test_a_download_with_files_that_are_called_part_themselves(master, sshd, tmp_path):
    top = sshd.root / "data"
    top.mkdir()
    for n in ("x", "x.part", "x.1.part", "y.part"):
        (top / n).write_text(n)
    assert _copy(master, ":/data", str(tmp_path / "got"))[0] == 0
    assert tree(tmp_path / "got") == {n: n for n in ("x", "x.part", "x.1.part", "y.part")}


def test_get_fills_what_is_there_already(master, sshd, tmp_path):
    (sshd.root / "data").mkdir()
    (sshd.root / "data" / "x").write_text("x")
    here = tmp_path / "here"
    (here / "got").mkdir(parents=True)
    (here / "f.part").touch()
    for src, dst in ((":/data", "got"), (":/data/x", "f.part")):
        argv = master.get_argv(src, str(here / dst))
        subprocess.run(argv, env=ssh_bridge.env_for(argv), check=True, timeout=60)
    assert tree(here) == {"got": None, "got/x": "x", "f.part": "x"}


@pytest.mark.parametrize("fails", [1, 99])
def test_a_file_whose_name_cant_be_given_stays_whole_and_the_others_come(tmp_path, monkeypatch, fails):
    """1: a scanner lets it go again."""
    monkeypatch.setattr(ssh_copy, "WAITS", (0, 0))
    move, tries = ssh_copy._move, []

    def held(part, path):
        if path.endswith("f7"):
            tries.append(path)
            if len(tries) <= fails:
                raise PermissionError(13, "in use")
        move(part, path)
    monkeypatch.setattr(ssh_copy, "_move", held)

    async def end():
        pass
    sftp = _Sftp(end)
    sftp.slow = False
    left = asyncio.run(ssh_copy.copy(sftp, "/data", str(tmp_path / "got"), False, None))
    got = tree(tmp_path / "got")
    assert len(got) == 200 and set(got.values()) == {"whole"} and ("f7.part" in got) == (fails == 99)
    assert left.failed == (["f7"] if fails == 99 else []) and ("f7.part" in left.why) == (fails == 99)


def test_a_keeper_that_is_killed_leaves_no_half_file_under_a_real_name(tmp_path):
    async def end():
        os.kill(os.getpid(), signal.SIGKILL)

    def run():
        asyncio.run(ssh_copy.copy(_Sftp(end), "/data", str(tmp_path / "got"), False, None))
    child = multiprocessing.get_context("fork").Process(target=run)
    child.start()
    child.join(30)
    got = tree(tmp_path / "got")
    assert child.exitcode == -signal.SIGKILL and any(n.endswith(".part") for n in got)
    assert {v for n, v in got.items() if not n.endswith(".part")} == {"whole"}


def test_a_copy_program_that_is_killed_leaves_only_whole_files(master, sshd, tmp_path):
    (sshd.root / "data").mkdir()
    for i in range(40):
        (sshd.root / "data" / str(i)).write_bytes(b"z" * 8_000_000)
    (tmp_path / "got").mkdir()
    argv = master.get_argv(":/data", str(tmp_path / "got"))
    program = subprocess.Popen(argv, env=ssh_bridge.env_for(argv))
    while len(os.listdir(tmp_path / "got")) < 6:
        time.sleep(0.01)
    program.kill()
    program.wait()

    def sizes():
        found = {}
        for p in (tmp_path / "got").iterdir():
            with contextlib.suppress(FileNotFoundError):  # a .part goes, or gets its name, while this looks
                found[p.name] = p.stat().st_size
        return found
    assert {s for n, s in sizes().items() if not n.endswith(".part")} <= {8_000_000}
    assert until(lambda: not any(n.endswith(".part") for n in sizes()))
    time.sleep(1)  # and no more of them come
    assert set(sizes().values()) == {8_000_000} and len(sizes()) < 40
    assert not any(n.endswith(".part") for n in sizes())


def test_a_download_that_is_asked_to_stop_takes_away_only_its_own(master, sshd, tmp_path):
    for i in range(40):
        (sshd.root / "data" / "sub" / str(i)).mkdir(parents=True)
        (sshd.root / "data" / "sub" / str(i) / "x").write_bytes(b"z" * 4_000_000)
    got = tmp_path / "got"
    got.mkdir()
    argv = master.get_argv(":/data", str(got))
    first, second = [e.name for e in os.scandir(sshd.root / "data" / "sub")][:2]  # it copies in the disk's order
    program = subprocess.Popen(argv, env=ssh_bridge.env_for(argv), stdin=subprocess.PIPE)
    while not (got / "sub" / second).exists() or not (got / "sub" / first / "x").exists():
        time.sleep(0.01)
    done = got / "sub" / first
    (done / "x").write_text("edited")
    (got / "sub" / "notes").write_text("mine")
    program.communicate(b"stop", timeout=30)
    assert program.returncode == 255
    kept = {"sub": None, "sub/notes": "mine", f"sub/{done.name}": None, f"sub/{done.name}/x": "edited"}
    assert tree(got) == kept  # when it answers, all is done


def test_only_the_very_file_that_was_made_is_taken_away(tmp_path):
    def other(path):  # a disk gives the number of a deleted file to the next one
        os.remove(path)
        path.write_text("another download's")
    for held in (False, True):
        _, part = take(str(tmp_path), "x")
        if held:
            part.hold()
        other(tmp_path / "x.part")
        assert not part.ours()
        part.drop()
        with pytest.raises(FileNotFoundError):
            asyncio.run(ssh_copy.settle(part, str(tmp_path / "x")))
        part.close()
        assert tree(tmp_path) == {"x.part": "another download's"}
        os.remove(tmp_path / "x.part")
    mine = ssh_copy.Mine()
    (tmp_path / "d").mkdir()
    mine.folder(str(tmp_path / "d"))
    (tmp_path / "d").rename(tmp_path / "moved")
    (tmp_path / "d").mkdir()
    assert not mine.has(str(tmp_path / "d"))
    mine.undo()
    assert sorted(os.listdir(tmp_path)) == ["d", "moved"]


def test_a_file_is_never_made_in_a_folder_that_took_the_name(master, sshd, tmp_path, monkeypatch):
    (sshd.root / "data" / "sub").mkdir(parents=True)
    (sshd.root / "data" / "sub" / "x").write_text("x")
    hold = ssh_copy.Part.hold

    def then_renamed(part):
        hold(part)
        (tmp_path / "got" / "sub").rename(tmp_path / "moved")
        (tmp_path / "got" / "sub").mkdir()
    monkeypatch.setattr(ssh_copy.Part, "hold", then_renamed)
    _copy(master, ":/data", str(tmp_path / "got"))
    assert tree(tmp_path / "got") == {"sub": None}


def test_a_folder_that_is_too_deep_is_named_and_the_rest_comes(master, sshd, tmp_path):
    top = sshd.root / "data"
    top.mkdir()
    (top / "top.txt").write_text("t")
    at = os.open(top, os.O_RDONLY)
    for _ in range(1100):
        os.mkdir("d", dir_fd=at)
        at, old = os.open("d", os.O_RDONLY, dir_fd=at), at
        os.close(old)
    os.close(at)
    try:
        code, left, err = _copy(master, ":/data", str(tmp_path / "got"))
        assert (code, err) == (0, "") and (tmp_path / "got" / "top.txt").read_text() == "t"
        assert left.failed == ["d/…/d"] and "too many folders" in left.why
    finally:  # pytest can't take away what is this deep
        for folder in (top, tmp_path / "got"):
            while (folder / "d/d").is_dir():
                (folder / "d/d").rename(folder / "next")
                (folder / "d").rmdir()
                (folder / "next").rename(folder / "d")
    assert not any((folder / "d/d").exists() for folder in (top, tmp_path / "got"))


def test_a_copy_waits_for_a_free_session(master, sshd, tmp_path, monkeypatch):
    (sshd.root / "x").write_text("x")
    monkeypatch.setattr(ssh_async, "COPY_WAITS", (0.01,) * 5)
    start, tries = master._conn.start_sftp_client, []

    async def busy(*a, **kw):
        tries.append(1)
        if len(tries) < 4:
            raise ssh_async.asyncssh.ChannelOpenError(ssh_async.asyncssh.OPEN_RESOURCE_SHORTAGE, "open failed")
        return await start(*a, **kw)
    monkeypatch.setattr(master._conn, "start_sftp_client", busy)
    code, _, err = _copy(master, ":/x", str(tmp_path / "x"))
    assert (code, err, len(tries)) == (0, "", 4) and (tmp_path / "x").read_text() == "x"


def test_a_download_that_breaks_off_still_names_the_links(master, sshd, tmp_path, monkeypatch):
    (sshd.root / "data").mkdir()
    (sshd.root / "data" / "broken").symlink_to("nowhere")
    (sshd.root / "data" / "x").write_text("x")

    def full(*_a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(ssh_copy, "take", full)
    code, left, err = _copy(master, ":/data", str(tmp_path / "got"))
    assert code == 1 and left.links == ["broken"] and "No space left" in err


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
    slow = True  # those after the 10th take long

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
            if n > 10 and self.slow:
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


def test_a_file_put_at_the_part_name_while_it_gets_its_own_stays(tmp_path, monkeypatch):
    path, part = take(str(tmp_path), "x")
    part.hold()
    link = os.link

    def then_another(a, b):
        link(a, b)
        os.remove(a)
        (tmp_path / "x.part").write_text("mine")
    monkeypatch.setattr(os, "link", then_another)
    asyncio.run(ssh_copy.settle(part, path))
    part.close()
    assert tree(tmp_path) == {"x": "", "x.part": "mine"}


def test_a_disk_that_numbers_a_file_anew_once_it_fills(tmp_path):
    path, part = take(str(tmp_path), "x")
    part.hold()
    part._made = (0, 0, *part._made[2:])  # what such a disk said of the empty file
    assert part.ours()
    asyncio.run(ssh_copy.settle(part, path))
    part.close()
    assert tree(tmp_path) == {"x": ""}
