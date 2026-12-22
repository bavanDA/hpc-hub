"""Copies on and between clusters with links in them say which don't lead to the same files any more, names that aren't
UTF-8 work like any other, and rename, New folder and search say and find what is there."""

import errno
import os
import subprocess

import pytest

from hpc_hub.api.methods import files, files_copy, files_local
from hpc_hub.code import edit
from hpc_hub.core.ssh_copy import Left
from hpc_hub.files import remote_fs, transfer
from tests.files.test_taken_names import _wait, h  # noqa: F401 - the fixture
from tests.helpers import LocalShell, on_linux_cluster

pytestmark = on_linux_cluster
ODD = "r\udce9sum\udce9.txt"  # the bytes r\xe9sum\xe9.txt, as Linux names them; Windows can't make it with fsdecode


@pytest.fixture
def linked(tmp_path):
    top = tmp_path / "data"
    (top / "sub").mkdir(parents=True)
    (tmp_path / "out").write_text("o")
    (top / "x").write_text("x")
    for name, to in {"inside": "x", "sub/inside": "../x", "out": "../out", "sub/out": "../../out", "broken": "nope",
                     "full": str(tmp_path / "out"), "left": "../out"}.items():
        (top / name).symlink_to(to)
    return top


def test_a_copy_between_clusters_says_which_links_lead_out(h, linked, tmp_path):  # noqa: F811
    last = _wait(h, files_copy.copy("a", str(linked), "b", str(tmp_path / "to"), skip=["left"]))
    assert not last["error"]
    assert last["note"] == last["status"] == ("Copied data, but 3 links in it lead to things outside that were not "
                                              "copied: full, out, sub/out")
    assert os.readlink(tmp_path / "to" / "data" / "broken") == "nope"  # links stay links
    assert (tmp_path / "to" / "data" / "sub" / "inside").read_text() == "x"


def test_a_copy_on_one_cluster_names_only_links_that_break(h, linked, tmp_path):  # noqa: F811
    (tmp_path / "to").mkdir()
    last = _wait(h, files_copy.copy("a", str(linked), "a", str(tmp_path / "to")))
    assert last["note"].endswith("not copied: left, out, sub/out") and not last["error"]


def test_a_linked_folder_is_copied_as_the_folder(h, tmp_path):  # noqa: F811
    """Only the link came over, and the page said Done."""
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "x").write_text("x")
    (tmp_path / "data").symlink_to("real")
    for to in ("a", "b"):
        (tmp_path / to).mkdir()
        last = _wait(h, files_copy.copy("a", str(tmp_path / "data"), to, str(tmp_path / to)))
        assert last["status"].startswith("Done") and not last["note"]
        assert (tmp_path / to / "data" / "x").read_text() == "x" and not (tmp_path / to / "data").is_symlink()


def test_links_that_cant_be_checked_are_not_called_fine(tmp_path):
    class Broken(LocalShell):
        def run(self, command, timeout=60, fast=None):
            return subprocess.CompletedProcess(command, 1, "", "no find here")
    assert "could not be checked" in transfer.links_note(Broken(), str(tmp_path), None, False)


@pytest.mark.parametrize("left, error, note", [
    (Left(links=["up"], links_count=1), "", "Copied d, but left out up: it leads nowhere"),
    (Left(failed=["k"], failed_count=1, why="Permission denied"), "Could not copy k: Permission denied. The rest is in",
     ""),
])
def test_a_download_that_left_something_out_never_says_done(h, tmp_path, monkeypatch, left, error, note):  # noqa: F811
    (tmp_path / "d").mkdir()
    (tmp_path / "said").write_text(left.line())
    monkeypatch.setattr(h.sessions["a"].ssh, "copy_argv",
                        lambda a, b: ["bash", "-c", 'mkdir "$0"; cat "$1" >&2', b, str(tmp_path / "said")],
                        raising=False)
    last = _wait(h, files_local.download("a", str(tmp_path / "d"), str(tmp_path / "here")))
    assert last["error"].startswith(error) and bool(last["error"]) == bool(error)
    assert last["note"].startswith(note) and not last["status"].startswith("Done")


@pytest.mark.gnu
def test_a_name_that_isnt_utf8_opens_renames_copies_and_goes(h, tmp_path):  # noqa: F811
    try:
        (tmp_path / ODD).write_text("cv")
    except OSError as e:
        if e.errno != errno.EILSEQ:
            raise
        pytest.skip("this disk (macOS's) takes no such name")
    (tmp_path / "to").mkdir()
    name = next(e["name"] for e in files.list_dir("a", str(tmp_path))["entries"] if e["kind"] == "f")
    path = f"{tmp_path}/{name}"
    assert name == ODD and files.read("a", path)["text"] == "cv"
    assert files.taken("a", str(tmp_path), [name, "no"]) == [{"name": name, "folder": False}]
    for to in ("a", "b"):
        assert not _wait(h, files_copy.copy("a", path, to, str(tmp_path / "to"), exists="keep"))["error"]
    assert len(os.listdir(tmp_path / "to")) == 2 and (tmp_path / "to" / ODD).read_text() == "cv"
    files.rename("a", path, "cv.txt")
    assert (tmp_path / "cv.txt").read_text() == "cv"
    files.rename("a", str(tmp_path / "cv.txt"), name)
    files.delete("a", path)
    assert os.listdir(tmp_path) == ["to"]


def test_rename_says_why_it_failed(tmp_path):
    sh = LocalShell()
    (tmp_path / "a").write_text("a")
    (tmp_path / "b").symlink_to("nowhere")
    with pytest.raises(remote_fs.FsError, match="^b is already there$"):  # a broken link is a taken name too
        remote_fs.rename(sh, str(tmp_path / "a"), str(tmp_path / "b"))
    with pytest.raises(remote_fs.FsError, match="gone is not there|gone"):
        remote_fs.rename(sh, str(tmp_path / "gone"), str(tmp_path / "c"))
    remote_fs.rename(sh, str(tmp_path / "a"), str(tmp_path / "a"))
    if os.geteuid() == 0:
        pytest.skip("root may write everywhere")
    tmp_path.chmod(0o555)
    try:
        with pytest.raises(remote_fs.FsError, match="Permission denied"):  # it said the name exists
            remote_fs.rename(sh, str(tmp_path / "a"), str(tmp_path / "c"))
    finally:
        tmp_path.chmod(0o755)


def test_a_new_folder_whose_name_is_taken_is_no_success(h, tmp_path):  # noqa: F811
    (tmp_path / "there").mkdir()
    (tmp_path / "broken").symlink_to("nowhere")
    for name in ("there", "broken"):
        with pytest.raises(remote_fs.FsError, match=f"{name} is already there"):
            files.mkdir("a", str(tmp_path), name)
    assert (tmp_path / "new").is_dir() is False and files.mkdir("a", str(tmp_path), "new")
    assert (tmp_path / "new").is_dir()


def test_search_works_in_a_linked_folder_and_in_one_called_build(tmp_path):
    build = tmp_path / "build"
    (build / "dist").mkdir(parents=True)
    (build / "main.c").write_text("")
    (build / "dist" / "main.min.js").write_text("")  # still left out inside
    (tmp_path / "link").symlink_to("build")
    for top in (build, tmp_path / "link"):
        assert [f["path"] for f in edit.find_files(LocalShell(), str(top), "main")] == [f"{top}/main.c"]


def test_a_globus_copy_names_every_link_it_leaves_out(linked):
    assert transfer.links_out(LocalShell(), str(linked), ["left"], False, via_globus=True) == [
        "full", "inside", "out", "sub/inside", "sub/out"]
    assert transfer.links_note(LocalShell(), str(linked / "sub"), None, False, via_globus=True) == (
        "Copied sub, but Globus leaves links out (2): inside, out")
