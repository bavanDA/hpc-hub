"""A name left out of a copy means that one file or folder, directly in the folder that is copied: never a pattern,
never the same name deeper down. On every road a copy takes; the local bash stands in for the clusters."""

import os
import random
import shutil

import pytest

from hpc_hub.api.methods import files_copy
from hpc_hub.files import transfer
from tests.files.test_taken_names import _wait, h  # noqa: F401 - the fixture
from tests.helpers import SHELL_CHARS, LocalShell, mac_tools, on_linux_cluster, random_text

pytestmark = [on_linux_cluster, pytest.mark.gnu]
ODD = ["run[1]", "a*", "a?", "[ab]", "[!x]", "[", "]", "back\\slash", "back\\*", "end\\", "\\", "-rf", "--exclude=b",
       "#b", ";b", "! b", "+ b", "- b", "two  words", " b ", "new\nline", "end\n", "tab\t", "$HOME", "c$", "^b", "'b",
       '"b', "~", ".b", "..b", "*", "?", "**", "{a,b}", "b\udce9", "\udce9*", "r\u00e9sum\u00e9", "\u4e2d", "b@"]
PLAIN = ["run1", "ab", "a", "b", "x", "backslash", "bb", "B", "HOME", "c", "words"]


def between(h, src, into, skip, answer):  # noqa: F811
    transfer.copy(LocalShell(), src, LocalShell(), into, transfer.Progress(), skip=skip, answer=answer)


def on_a_node(h, src, into, skip, answer):  # noqa: F811
    transfer.copy_here(LocalShell(), src, into, transfer.Progress(), skip=skip, answer=answer)


def on_one_cluster(h, src, into, skip, answer):  # noqa: F811
    last = _wait(h, files_copy.copy("a", src, "a", into, skip=skip, exists=answer))
    assert not last["error"], last


def without_rsync(folder) -> str:
    """A PATH with all of this one's programs but rsync."""
    folder.mkdir()
    for d in os.environ["PATH"].split(":"):
        for name in os.listdir(d) if os.path.isdir(d) else []:
            if name != "rsync" and not (folder / name).is_symlink():
                (folder / name).symlink_to(os.path.join(d, name))
    return str(folder)


ROADS = {"between clusters": (between, None), "from a Mac": (between, mac_tools), "on a job's node": (on_a_node, None),
         "on one cluster": (on_one_cluster, None), "on a cluster without rsync": (on_one_cluster, without_rsync),
         "on one Mac": (on_one_cluster, mac_tools)}


def made(top, names):
    """Each name as a folder with a file, or as a file, and each once more deeper down."""
    (top / "deep").mkdir(parents=True)
    for i, name in enumerate(names):
        for at in (top, top / "deep"):
            if i % 2:
                (at / name).write_text(name, errors="surrogateescape")
            else:
                (at / name).mkdir()
                (at / name / "f").write_text("1")


@pytest.mark.parametrize("answer", ["", "replace", "skip"])
@pytest.mark.parametrize("road", ROADS)
def test_only_the_names_left_out_stay_behind(h, tmp_path, monkeypatch, road, answer):  # noqa: F811
    copy, tools = ROADS[road]
    top, dst = tmp_path / "res", tmp_path / "dst"
    made(top, [*ODD, *PLAIN])
    (dst / "res" if answer else dst).mkdir(parents=True)
    if tools:
        monkeypatch.setenv("PATH", tools(tmp_path / "tools"))
    copy(h, str(top), str(dst), ODD, answer)
    assert sorted(os.listdir(dst / "res")) == sorted([*PLAIN, "deep"])
    assert sorted(os.listdir(dst / "res" / "deep")) == sorted([*ODD, *PLAIN])
    assert (dst / "res" / "deep" / ODD[0] / "f").read_text() == "1"


@pytest.mark.parametrize("road", ROADS)
def test_one_name_left_out_takes_no_other_with_it(h, tmp_path, monkeypatch, road):  # noqa: F811
    copy, tools = ROADS[road]
    rng = random.Random(7)
    chars = SHELL_CHARS + "\udce9\udcff"
    extra = {x for _ in range(60) if (x := random_text(rng, 6, chars)) not in (".", "..")}
    names = sorted({*ODD, *PLAIN, *extra})
    made(tmp_path / "res", names)
    if tools:
        monkeypatch.setenv("PATH", tools(tmp_path / "tools"))
    for i, name in enumerate(rng.sample(sorted({*ODD, *extra}), 12) + ["*", "[ab]", "\\"]):
        dst = tmp_path / f"dst{i}"
        dst.mkdir()
        copy(h, str(tmp_path / "res"), str(dst), [name], "")
        assert sorted(os.listdir(dst / "res")) == sorted({*names, "deep"} - {name}), repr(name)
        shutil.rmtree(dst)


@pytest.mark.parametrize("road", ["on one cluster", "on a cluster without rsync"])
def test_a_link_left_out_on_one_cluster_is_not_named(h, tmp_path, monkeypatch, road):  # noqa: F811
    (tmp_path / "out").write_text("o")
    made(tmp_path / "res", ["a"])
    (tmp_path / "res" / "left").symlink_to("../out")
    (tmp_path / "dst").mkdir()
    if ROADS[road][1]:
        monkeypatch.setenv("PATH", ROADS[road][1](tmp_path / "tools"))
    last = _wait(h, files_copy.copy("a", str(tmp_path / "res"), "a", str(tmp_path / "dst"), skip=["left"]))
    assert last["status"] == "Done" and sorted(os.listdir(tmp_path / "dst" / "res")) == ["a", "deep"]
