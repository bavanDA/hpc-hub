"""A name that is taken is never written over without an answer: paste, copy between clusters, upload, unzip and a
project's copy ask first (replace, keep both, leave it out), and the backend refuses when nobody answered, as an
older page or the phone would call it. Real files, the local bash stands in for the clusters."""

import os
import shutil
import stat
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_module
from hpc_hub.api.methods import files as api
from hpc_hub.api.methods import files_copy, files_local, projects_copy
from hpc_hub.files import place, remote_fs, transfer
from tests.helpers import LocalShell, on_linux_cluster

pytestmark = on_linux_cluster


class FakeHub:
    def __init__(self):
        self.events = []
        self.sessions = {c: SimpleNamespace(cfg=SimpleNamespace(id=c, name=c, short_name=c, globus=SimpleNamespace(
            collection_id=c)), ssh=LocalShell(), connected=True) for c in ("a", "b")}

    def session(self, cluster):
        return self.sessions[cluster]
    connected = session

    def emit(self, name, data):
        self.events.append((name, data))


@pytest.fixture
def h(monkeypatch):
    fake = FakeHub()
    monkeypatch.setattr(hub_module, "_hub", fake)
    monkeypatch.setattr(files_copy, "_transfers", {})
    monkeypatch.setattr(files_local, "REMOTE_EVERY", 0.05)
    return fake


def _wait(h, got, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        done = [d for n, d in h.events if n == "transfer" and d["id"] == got["id"] and d["finished"]]
        if done:
            return done[-1]
        time.sleep(0.02)
    raise AssertionError("transfer did not finish")


def tree(folder) -> dict:
    """What is in folder, hidden leftovers too: a file's text, None for a folder."""
    return {str(p.relative_to(folder)): None if p.is_dir() else p.read_text() for p in sorted(folder.rglob("*"))}


@pytest.fixture
def two(tmp_path):
    """The same names on both sides: mine (new) and there (old, with more in it)."""
    src, dst = tmp_path / "src", tmp_path / "dst"
    for base, text in ((src, "new"), (dst, "old")):
        (base / "res").mkdir(parents=True)
        for name in ("r.txt", "res/same.csv", f"res/only-{text}.csv"):
            (base / name).write_text(text)
            if text == "old":  # rsync takes two files of one size and time as the same
                os.utime(base / name, (1.7e9, 1.7e9))
    return src, dst


FILE = {"replace": {"r.txt": "new"}, "keep": {"r.txt": "old", "r (1).txt": "new"}, "skip": {"r.txt": "old"}}
OLD = {"res": None, "res/same.csv": "old", "res/only-old.csv": "old"}
FOLDER = {
    "replace": {**OLD, "res/same.csv": "new", "res/only-new.csv": "new"},
    "keep": {**OLD, "res (1)": None, "res (1)/same.csv": "new", "res (1)/only-new.csv": "new"},
    "skip": {**OLD, "res/only-new.csv": "new"},
}


def _copy(to):
    return lambda src, dst, name, answer: files_copy.copy("a", str(src / name), to, str(dst), exists=answer)


def _upload(src, dst, name, answer):
    return files_local.upload("a", [str(src / name)], str(dst), {name: answer} if answer else None)


WAYS = {"on one cluster": _copy("a"), "between clusters": _copy("b"), "upload": _upload}


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("name", ["r.txt", "res"])
def test_a_taken_name_is_refused_without_an_answer(h, two, way, name):
    src, dst = two
    before = tree(dst)
    with pytest.raises(place.Taken, match=f"Already there: {name}. Nothing was replaced"):
        WAYS[way](src, dst, name, "")
    assert tree(dst) == before
    assert api.taken("a", str(dst), ["r.txt", "res", "new.txt"]) == [{"name": "r.txt", "folder": False},
                                                                     {"name": "res", "folder": True}]


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("answer", place.ANSWERS)
@pytest.mark.parametrize("name", ["r.txt", "res"])
def test_each_answer_does_what_it_says(h, two, way, answer, name):
    src, dst = two
    want = {**tree(dst)}
    for gone in [k for k in want if k.split("/")[0] == name]:
        del want[gone]
    want |= (FILE if name == "r.txt" else FOLDER)[answer]
    last = _wait(h, WAYS[way](src, dst, name, answer))
    assert not last["error"], last
    assert tree(dst) == want  # and no hidden leftovers
    assert tree(src)["r.txt"] == "new"
    if answer == "skip" and name == "r.txt":
        assert not last["status"].startswith("Done")  # nothing was copied


@pytest.mark.parametrize("way", WAYS)
def test_a_file_and_a_folder_of_one_name_never_replace_each_other(h, tmp_path, way):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "x").mkdir(parents=True)
    (src / "x" / "in").write_text("new")
    (src / "y").write_text("new")
    (dst / "y").mkdir(parents=True)
    (dst / "y" / "in").write_text("old")
    (dst / "x").write_text("old")
    before = tree(dst)
    for name in ("x", "y"):
        with pytest.raises(place.FsError, match="can't replace it"):
            WAYS[way](src, dst, name, "replace")
    assert tree(dst) == before


@pytest.mark.parametrize("answer", ["", "replace"])
def test_a_paste_into_its_own_folder_makes_a_second_one(h, two, answer):
    src, _ = two
    for name, copy in (("r.txt", "r (1).txt"), ("res", "res (1)")):
        last = _wait(h, files_copy.copy("a", str(src / name), "a", str(src) + "/", exists=answer))
        assert not last["error"] and (src / copy).exists() and (src / name).exists()
    assert tree(src / "res") == tree(src / "res (1)")


def test_a_paste_into_itself_is_refused(h, two):
    src, _ = two
    (src / "res" / "deep").mkdir()
    before = tree(src)
    for into in ("res", "res/deep"):
        with pytest.raises(ValueError, match="can't go inside itself"):
            files_copy.copy("a", str(src / "res"), "a", str(src / into))
    assert tree(src) == before


@pytest.mark.parametrize("to", ["a", "b"])
def test_a_private_folder_stays_private_in_its_copy(h, tmp_path, to):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "keys").mkdir(parents=True, mode=0o700)
    dst.mkdir()
    (src / "keys").chmod(0o700)
    (src / "keys" / "k").write_text("s")
    assert not _wait(h, files_copy.copy("a", str(src / "keys"), to, str(dst)))["error"]
    assert stat.S_IMODE((dst / "keys").stat().st_mode) == 0o700


@pytest.mark.gnu
def test_a_part_left_out_is_that_name_and_no_pattern(h, tmp_path):
    """Leaving out run[1] took run[1] along and left run1 behind."""
    src = tmp_path / "sk"
    for n in ("run[1]", "run1", "a*", "ab", "back\\slash", "sub"):
        (src / n).mkdir(parents=True)
        (src / n / "f").write_text("1")
    (src / "sub" / "run[1]").mkdir()  # the same name deeper down is kept
    want = {"run1", "ab", "back\\slash", "sub"}
    for way, copy in enumerate((transfer.copy, None)):
        dst = tmp_path / f"dst{way}"
        if copy:
            copy(LocalShell(), str(src), LocalShell(), str(dst), transfer.Progress(), skip=["run[1]", "a*"])
        else:
            transfer.copy_here(LocalShell(), str(src), str(dst), transfer.Progress(), skip=["run[1]", "a*"])
        assert {p.name for p in (dst / "sk").iterdir()} == want and (dst / "sk" / "sub" / "run[1]").is_dir()
    out = tmp_path / "back"
    transfer.copy_here(LocalShell(), str(src), str(out), transfer.Progress(), skip=["back\\slash"])
    assert not (out / "sk" / "back\\slash").exists()


def test_two_files_of_one_name_in_one_upload_dont_replace_each_other(h, tmp_path):
    for d in ("one", "two", "remote"):
        (tmp_path / d).mkdir()
    (tmp_path / "one" / "a.txt").write_text("first")
    (tmp_path / "two" / "a.txt").write_text("second")
    last = _wait(h, files_local.upload("a", [str(tmp_path / "one" / "a.txt"), str(tmp_path / "two" / "a.txt")],
                                       str(tmp_path / "remote")))
    assert "Already there: a.txt" in last["error"] and tree(tmp_path / "remote") == {"a.txt": "first"}


def test_an_upload_that_breaks_leaves_the_old_file_and_nothing_else(h, two, monkeypatch):
    src, dst = two
    before = tree(dst)
    monkeypatch.setattr(h.sessions["a"].ssh, "copy_argv",
                        lambda a, b: ["bash", "-c", 'printf ha > "$0/r.txt"; exit 1', b.lstrip(":")], raising=False)
    assert _wait(h, _upload(src, dst, "r.txt", "replace"))["error"]
    assert tree(dst) == before


def test_stopping_a_replace_leaves_the_old_file(h, tmp_path, monkeypatch):
    src, dst = tmp_path / "pipe", tmp_path / "dst"
    dst.mkdir()
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "cat").write_text(  # the copy waits in the middle
        f'#!/bin/bash\ncase $1 in /proc/*) exec {shutil.which("cat")} "$@";; esac\nexec sleep 30\n')
    (tmp_path / "bin" / "cat").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    (dst / "pipe").write_text("old")
    src.write_text("new")
    t = files_copy.Transfer("1", "x", "cluster")
    threading.Timer(1, t.progress.cancelled.set).start()
    with pytest.raises(RuntimeError, match="Cancelled"):
        files_copy._on_cluster(t, LocalShell(), str(src), str(dst), "pipe", False, "replace")
    time.sleep(0.5)
    assert tree(dst) == {"pipe": "old"}


# unzip

@pytest.fixture(params=["zip", "tar.gz"])
def archive(request, tmp_path):
    """zz/{same,new,deep/x} zipped, then the folder edited after it."""
    d = tmp_path / "zz"
    (d / "deep").mkdir(parents=True)
    for n in ("same.txt", "gone.txt", "deep/x.txt"):
        (d / n).write_text("zipped")
    (d / "shut").mkdir()
    (d / "shut" / "in").write_text("zipped")
    (d / "shut").chmod(0o555)
    a = tmp_path / f"zz.{request.param}"
    if request.param == "zip" and not shutil.which("unzip"):
        pytest.skip("unzip is on the clusters, not on this machine")
    shutil.make_archive(str(tmp_path / "zz"), "zip" if request.param == "zip" else "gztar", tmp_path, "zz")
    (d / "shut").chmod(0o755)
    (d / "gone.txt").unlink()
    (d / "same.txt").write_text("edited")
    (d / "deep" / "x.txt").write_text("edited")
    (d / "shut" / "in").unlink()
    (d / "shut").rmdir()
    yield a
    if (d / "shut").exists():
        (d / "shut").chmod(0o755)


def _rest(folder):
    return {k: v for k, v in tree(folder / "zz").items()}


def test_unzip_asks_about_files_that_are_there(h, archive):
    d = archive.parent
    before = _rest(d)
    asked = api.taken_inside("a", str(archive))
    assert (sorted(asked["names"]), asked["count"]) == (["zz/deep/x.txt", "zz/same.txt"], 2)
    with pytest.raises(place.Taken, match="2 are already there"):
        api.extract("a", str(archive))
    with pytest.raises(place.Taken, match="Already there: zz/same.txt"):  # one answered isn't both
        api.extract("a", str(archive), {"zz/deep/x.txt": "replace"})
    assert _rest(d) == before and sorted(p.name for p in d.iterdir()) == ["zz", archive.name]


@pytest.mark.parametrize("answers, others, same, x, extra", [
    (None, "replace", "zipped", "zipped", set()),
    (None, "skip", "edited", "edited", set()),
    (None, "keep", "edited", "edited", {"same (1).txt", "deep/x (1).txt"}),
    ({"zz/same.txt": "keep"}, "replace", "edited", "zipped", {"same (1).txt"}),
])
def test_unzip_by_the_answers(h, archive, answers, others, same, x, extra):
    d = archive.parent
    api.extract("a", str(archive), answers, others)
    got = _rest(d)
    assert (got["same.txt"], got["deep/x.txt"], got["gone.txt"], got["shut/in"]) == (same, x, "zipped", "zipped")
    assert set(got) - {"same.txt", "deep", "deep/x.txt", "gone.txt", "shut", "shut/in"} == extra
    assert all(got[e] == "zipped" for e in extra)
    assert sorted(p.name for p in d.iterdir()) == ["zz", archive.name]


def test_a_zip_made_again_holds_only_what_is_there_now(h, tmp_path):
    """zip adds to an archive that is there: a file deleted since was still in it."""
    d = tmp_path / "zz"
    d.mkdir()
    (d / "old").write_text("secret")
    (d / "new").write_text("n")
    first = api.make_zip("a", str(d))
    (d / "old").unlink()
    second = api.make_zip("a", str(d))
    assert first.startswith("zz.") and second != first and "(1)" in second  # the first may be the only copy of old
    if second.endswith(".zip"):
        with zipfile.ZipFile(tmp_path / second) as z:
            assert sorted(z.namelist()) == ["zz/", "zz/new"]
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(["zz", first, second])


def test_free_names():
    sh = LocalShell()

    def free(tmp, name, is_dir=False):
        return place.free_name(sh, str(tmp), name, is_dir)
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        for n in ("a.txt", "a (1).txt", "run.tar.gz", ".bashrc", ".a.cfg", "v1.2", "none"):
            (tmp / n).write_text("")
        (tmp / "broken").symlink_to("nowhere")
        assert [free(tmp, n) for n in ("a.txt", "run.tar.gz", ".bashrc", ".a.cfg", "none", "broken", "x.y")] == [
            "a (2).txt", "run (1).tar.gz", ".bashrc (1)", ".a (1).cfg", "none (1)", "broken (1)", "x.y"]
        assert free(tmp, "v1.2", True) == "v1.2 (1)"


def test_not_being_able_to_look_is_no_free_name(h, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root may look everywhere")
    shut = tmp_path / "shut"
    shut.mkdir()
    (shut / "a").write_text("x")
    shut.chmod(0o600)
    try:
        with pytest.raises(place.FsError, match="No permission"):
            place.taken(LocalShell(), str(shut), ["a"])
    finally:
        shut.chmod(0o700)

    class Gone(LocalShell):
        def run(self, command, timeout=60, fast=None):
            import subprocess
            return subprocess.CompletedProcess(command, 255, "", "Not connected to the cluster")
    with pytest.raises(place.FsError, match="Not connected"):
        place.taken(Gone(), str(tmp_path), ["shut"])


# a project

@pytest.mark.gnu
@pytest.mark.parametrize("name", ["my project", "plain"])
def test_a_project_never_goes_into_itself_through_a_link(tmp_path, name):
    real = tmp_path / name
    (real / "sub").mkdir(parents=True)
    (tmp_path / "link").symlink_to(real / "sub")
    src = SimpleNamespace(ssh=LocalShell(), allocation=SimpleNamespace(job_id="1"), cfg=SimpleNamespace(short_name="A"))
    with pytest.raises(ValueError, match="outside the project"):
        projects_copy._same_cluster_job(src, str(real), str(tmp_path / "link"))
    with pytest.raises(ValueError, match="That is where it is now"):
        projects_copy._same_cluster_job(src, str(real), str(tmp_path))
    assert projects_copy._same_cluster_job(src, str(real), str(tmp_path / "not there yet")) == "1"


def test_moving_and_writing_leave_a_names_link_alone(h, two, tmp_path):
    """Replace into a folder that is a link there: the files go where it leads, the link stays."""
    src, dst = two
    far = tmp_path / "far"
    (dst / "res").rename(far)
    (dst / "res").symlink_to(far)
    for to in ("a", "b"):
        (src / "res" / "same.csv").write_text(f"new from {to}")
        assert not _wait(h, files_copy.copy("a", str(src / "res"), to, str(dst), exists="replace"))["error"]
        assert (dst / "res").is_symlink() and (far / "same.csv").read_text() == f"new from {to}"
        assert (far / "only-old.csv").read_text() == "old"


def test_writing_a_list_still_makes_a_new_file(tmp_path):
    remote_fs.write_bytes(LocalShell(), str(tmp_path / "n.json"), b"[]")
    assert (tmp_path / "n.json").read_bytes() == b"[]"


def test_an_upload_says_what_it_left_out(h, tmp_path):
    (tmp_path / "there").mkdir()
    for n in ("a.txt", "b.txt"):
        (tmp_path / n).write_text("new")
    (tmp_path / "there" / "a.txt").write_text("old")
    last = _wait(h, files_local.upload("a", [str(tmp_path / "a.txt"), str(tmp_path / "b.txt")],
                                       str(tmp_path / "there"), {"a.txt": "skip"}))
    assert last["note"] == "Left out a.txt. What was there stays" and not last["error"]
    assert tree(tmp_path / "there") == {"a.txt": "old", "b.txt": "new"}
