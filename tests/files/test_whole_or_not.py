"""A copy that breaks off changes nothing: no part of a file under its real name, no Done for what isn't there, and
nobody gets more access than before. Real files, the local bash stands in for the clusters."""

import io
import os
import shutil
import stat
import subprocess
import tarfile
import threading
from types import SimpleNamespace

import pytest

from hpc_hub.agents import chat_copy
from hpc_hub.api.methods import files_copy, projects_local
from hpc_hub.files import place, transfer
from tests.helpers import LocalShell, on_linux_cluster

pytestmark = on_linux_cluster


def seen(folder) -> dict:
    """What a person sees in folder: a file's bytes, None for a folder. A killed local bash can't clean its hidden
    folder up; over ssh the cluster's own shell does."""
    return {str(p.relative_to(folder)): None if p.is_dir() else p.read_bytes() for p in sorted(folder.rglob("*"))
            if ".hpchub-new-" not in str(p)}


def mode(p) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def between(src, dst, answer=""):
    transfer.copy(LocalShell(), str(src), LocalShell(), str(dst), transfer.Progress(), answer=answer)


def project(src, dst, answer=""):
    transfer.copy_here(LocalShell(), str(src), str(dst), transfer.Progress(), answer=answer)


def paste(src, dst, answer=""):
    t = files_copy.Transfer("1", src.name, "cluster")
    files_copy._on_cluster(t, LocalShell(), str(src), str(dst), src.name, src.is_dir(), answer)


ROADS = {"between clusters": between, "a project": project, "a paste": paste}


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(files_copy, "emit", lambda t: None)


@pytest.fixture
def two(tmp_path):
    """The folder res in src and in dst, with other content."""
    src, dst = tmp_path / "src" / "res", tmp_path / "dst" / "res"
    for d, text in ((src, b"new" * 100_000), (dst, b"old")):
        (d / "sub").mkdir(parents=True)
        (d / "model.bin").write_bytes(text)
        (d / "sub" / "k").write_bytes(text)
    (src / "only-new").write_bytes(b"n" * 200_000)
    return src, dst


@pytest.mark.parametrize("answer", ["", "replace", "skip"])
@pytest.mark.parametrize("cut", ["part of a file", "between two files", "the end, and the source had failed"])
def test_a_copy_that_breaks_off_changes_nothing_and_the_next_one_is_whole(two, monkeypatch, answer, cut):
    src, dst = two
    if not answer:
        shutil.rmtree(dst)
    before, real = seen(dst.parent), transfer.pack_command
    if cut == "between two files":
        with io.BytesIO(subprocess.run(["tar", "cf", "-", "-C", str(src), "."], capture_output=True).stdout) as f:
            size = [m.offset for m in tarfile.open(fileobj=f) if m.isfile()][-1]
    else:
        size = 150_000 if cut == "part of a file" else 10**9
    with monkeypatch.context() as m:
        m.setattr(transfer, "pack_command", lambda *a: f"{{ {real(*a)}; }} | head -c {size}; echo gone >&2; exit 1")
        with pytest.raises(transfer.TransferError):
            between(src, dst.parent, answer)
    assert seen(dst.parent) == before
    between(src, dst.parent, answer)
    want = seen(src)
    if answer == "skip":
        want |= {"model.bin": b"old", "sub/k": b"old"}
    assert seen(dst) == want


def test_a_folder_copied_onto_itself_through_two_clusters_stays_as_it_is(two):
    """Two clusters can see one disk: what the copy unpacks aside isn't read again."""
    src, _ = two
    before = seen(src)
    (src / ".hpchub-new-abc123").mkdir()  # another copy at work
    (src / ".hpchub-new-abc123" / "x").write_text("x")
    between(src, src.parent, "replace")
    assert seen(src) == before
    between(src, src.parent.parent / "other")
    assert not list((src.parent.parent / "other").rglob(".hpchub*"))


def test_a_file_that_cant_be_read_is_said_and_the_rest_arrives(two):
    if os.geteuid() == 0:
        pytest.skip("root reads everything")
    src, dst = two
    (src / "only-new").chmod(0)
    for road in ROADS.values():
        with pytest.raises((transfer.TransferError, RuntimeError)):
            road(src, dst.parent, "replace")
        assert (dst / "model.bin").read_bytes() == b"new" * 100_000 and not (dst / "only-new").exists()
        (dst / "model.bin").write_bytes(b"old")


@pytest.mark.parametrize("road", ROADS)
def test_replace_in_a_folder_leaves_who_may_open_what(two, road):
    src, dst = two
    (dst / "model.bin").chmod(0o600)
    for d in (dst, dst / "sub"):
        d.chmod(0o700)
    acl = shutil.which("setfacl") and subprocess.run(
        ["setfacl", "-m", "u:nobody:rw", str(dst / "sub" / "k")], capture_output=True).returncode == 0

    def who():
        return subprocess.run(["getfacl", "-cp", str(dst / "sub" / "k")], capture_output=True).stdout if acl else b""
    was = who()
    ROADS[road](src, dst.parent, "replace")
    assert seen(dst) == seen(src)
    assert [oct(mode(p)) for p in (dst, dst / "sub", dst / "model.bin")] == ["0o700", "0o700", "0o600"]
    assert who() == was


@pytest.mark.parametrize("road", ROADS)
@pytest.mark.parametrize("answer", ["", "replace", "skip"])
def test_a_private_folder_that_is_new_there_stays_private(tmp_path, road, answer):
    src = tmp_path / "id"
    src.mkdir(mode=0o700)
    (src / "tool.txt").write_text("x")
    ROADS[road](src, tmp_path / "there" if road != "a paste" else _made(tmp_path / "there"), answer)
    assert mode(tmp_path / "there" / "id") == 0o700 and (tmp_path / "there" / "id" / "tool.txt").read_text() == "x"


def _made(folder):
    folder.mkdir()
    return folder


@pytest.mark.parametrize("road", ROADS)
def test_a_file_and_a_folder_of_one_name_inside_a_folder_both_stay(two, road):
    src, dst = two
    (src / "x").mkdir()
    (src / "x" / "in").write_text("new")
    (dst / "x").write_text("my notes")
    (src / "y").write_text("new")
    (dst / "y").mkdir()
    ROADS[road](src, dst.parent, "skip")
    assert (dst / "x").read_text() == "my notes" and (dst / "y").is_dir() and (dst / "only-new").exists()
    with pytest.raises((transfer.TransferError, RuntimeError), match="could not be put in place"):
        ROADS[road](src, dst.parent, "replace")
    assert (dst / "x").read_text() == "my notes" and (dst / "y").is_dir()
    assert (dst / "model.bin").read_bytes() == b"new" * 100_000


@pytest.mark.parametrize("road", ROADS)
def test_a_link_to_a_folder_inside_the_folder_stays_that_link(two, tmp_path, road):
    src, dst = two
    (dst / "sub").rename(tmp_path / "far")
    (dst / "sub").symlink_to(tmp_path / "far")
    (src / "sub" / "deep").mkdir()
    (src / "sub" / "deep" / "f").write_text("f")
    ROADS[road](src, dst.parent, "replace")
    assert (dst / "sub").is_symlink() and sorted(p.name for p in (tmp_path / "far").iterdir()) == ["deep", "k"]
    assert (tmp_path / "far" / "k").read_bytes() == b"new" * 100_000


def test_a_paste_whose_name_was_taken_meanwhile_is_no_done(tmp_path):
    (tmp_path / "f").write_text("new")
    dst = _made(tmp_path / "dst")
    (dst / "f").write_text("old")
    with pytest.raises(RuntimeError, match="f: already there"):
        paste(tmp_path / "f", dst)
    assert seen(dst) == {"f": b"old"}


def test_of_two_files_of_one_name_pasted_at_once_one_is_refused(tmp_path):
    dst, said = _made(tmp_path / "dst"), []
    for d in ("one", "two"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "r").write_bytes(d.encode() * 20_000_000)

    def go(d):
        try:
            paste(tmp_path / d / "r", dst)
            said.append(d)
        except RuntimeError as e:
            assert "already there" in str(e)
    both = [threading.Thread(target=go, args=(d,)) for d in ("one", "two")]
    for x in both:
        x.start()
    for x in both:
        x.join()
    assert len(said) == 1 and (dst / "r").read_bytes()[:3] == said[0].encode()


def test_not_being_able_to_look_where_a_copy_goes_stops_it():
    class Gone(LocalShell):
        def run(self, command, timeout=60, fast=None):
            return subprocess.CompletedProcess(command, 255, "", "Not connected to the cluster")
    with pytest.raises(RuntimeError, match="Not connected"):
        files_copy._where(Gone(), "/a/b", "/c")


def test_part_of_a_chat_never_takes_the_place_of_the_whole(tmp_path):
    folder = tmp_path / "chats"

    def write(data, size):
        return subprocess.run(["bash", "-c", chat_copy.write_command(str(folder), "c1", size)], input=data).returncode
    assert write(b"whole chat\n", 11) == 0 and mode(folder) == 0o700 and mode(folder / "c1.jsonl") == 0o600
    assert write(b"whole ch", 20) != 0 and (folder / "c1.jsonl").read_bytes() == b"whole chat\n"


def test_a_project_from_this_computer_that_breaks_off_isnt_there(tmp_path, monkeypatch):
    path, there = _made(tmp_path / "proj"), _made(tmp_path / "there")
    (path / "a.bin").write_bytes(b"a" * 300_000)
    real = projects_local.from_laptop.pack
    monkeypatch.setattr(projects_local, "_add", lambda p: None)
    dst = SimpleNamespace(ssh=LocalShell(), cfg=SimpleNamespace(id="a"))

    def broken(folder, out, *a):
        whole = io.BytesIO()
        real(folder, whole, *a)
        out.write(whole.getvalue()[:100_000])
        raise OSError("gone")
    work = projects_local._files(str(path), dst, str(there), str(there / "proj"), [], 1)
    with monkeypatch.context() as m, pytest.raises(transfer.TransferError):
        m.setattr(projects_local.from_laptop, "pack", broken)
        work(transfer.Progress(), lambda *a, **k: None)
    assert seen(there) == {}
    work(transfer.Progress(), lambda *a, **k: None)
    assert seen(there / "proj") == {"a.bin": b"a" * 300_000}


# archives

def _tar(path, members):
    with tarfile.open(path, "w") as t:
        for name, kind, perms in members:
            m = tarfile.TarInfo(name)
            m.type, m.mode, m.size = kind, perms, 3 if kind == tarfile.REGTYPE else 0
            t.addfile(m, io.BytesIO(b"new") if m.size else None)


def test_the_question_names_a_file_that_a_folder_would_take_the_place_of(tmp_path):
    _tar(tmp_path / "a.tar", [("x/", tarfile.DIRTYPE, 0o755), ("x/in", tarfile.REGTYPE, 0o644),
                              ("x/in2", tarfile.REGTYPE, 0o644), ("d/f", tarfile.REGTYPE, 0o644)])
    (tmp_path / "x").write_text("my notes")
    (tmp_path / "d").mkdir()
    assert place.taken_inside(LocalShell(), str(tmp_path / "a.tar")) == (["x"], 1)
    place.extract(LocalShell(), str(tmp_path / "a.tar"), {"x": "keep"})
    assert (tmp_path / "x").read_text() == "my notes" and (tmp_path / "x (1)" / "in").read_text() == "new"


def test_an_archive_of_a_read_only_folder_unpacks(tmp_path):
    _tar(tmp_path / "a.tar", [("./", tarfile.DIRTYPE, 0o555), ("./f", tarfile.REGTYPE, 0o644)])
    place.extract(LocalShell(), str(tmp_path / "a.tar"))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.tar", "f"]
