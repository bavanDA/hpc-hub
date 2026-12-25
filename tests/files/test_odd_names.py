"""A name that isn't UTF-8 (r\\xe9.txt, from an old Windows archive) stays itself wherever the cluster lists it, beside
one really called r\ufffd.txt: what is opened, saved, left out or deleted is the one that was picked."""

import base64
import errno
import io
import os
import shutil
import subprocess
import tarfile

import pytest

from hpc_hub.agents import skills
from hpc_hub.api.methods import projects
from hpc_hub.api.methods.latex import files as latex_files
from hpc_hub.code import asks, edit
from hpc_hub.files import place, remote_fs, transfer
from hpc_hub.globus import api as globus
from hpc_hub.latex import branches, git
from hpc_hub.latex.history import commits, diff
from hpc_hub.latex.history.state import state
from hpc_hub.projects import papers
from tests.files.test_taken_names import h  # noqa: F401 - the fixture
from tests.helpers import LocalShell, on_linux_cluster

pytestmark = [on_linux_cluster, pytest.mark.gnu]
ODD, TWIN = "r\udce9", "r\ufffd"


class Cluster(LocalShell):
    """As the real one: a command goes there as UTF-8, and what isn't UTF-8 in its answer comes as \ufffd."""

    def run(self, command, timeout=60, fast=None):
        command.encode()
        got = subprocess.run(self.argv(command), capture_output=True, timeout=timeout)
        return subprocess.CompletedProcess(command, got.returncode, got.stdout.decode(errors="replace"),
                                           got.stderr.decode(errors="replace"))
    on_login = read = run


@pytest.fixture
def odd_names(tmp_path):
    try:
        (tmp_path / ODD).mkdir()
    except OSError as e:
        if e.errno != errno.EILSEQ:
            raise
        pytest.skip("this disk (macOS's) takes no such name")
    (tmp_path / ODD).rmdir()


@pytest.fixture
def both(odd_names, tmp_path):
    top = tmp_path / "data"
    for name in (ODD, TWIN):
        (top / name).mkdir(parents=True)
        (top / name / "x").write_text(ascii(name))
        (top / f"{name}.tex").write_text("\\documentclass{article}\n" + ascii(name))
    return top


def test_a_folder_left_out_is_not_copied(both, tmp_path):
    (both / "..dots\nx").mkdir()
    sizes = dict(transfer.subfolder_sizes(Cluster(), str(both)))
    assert set(sizes) == {ODD, TWIN, f"{ODD}.tex", f"{TWIN}.tex", "..dots\nx"}
    left = next(n for n in sizes if n == ODD)
    transfer.copy(LocalShell(), str(both), LocalShell(), str(tmp_path / "far"), transfer.Progress(), skip=[left])
    transfer.copy_here(LocalShell(), str(both), str(tmp_path / "near"), transfer.Progress(), skip=[left])
    for to in ("far", "near"):
        assert set(os.listdir(tmp_path / to / "data")) == set(sizes) - {ODD}


@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_sizes_are_read_behind_what_a_login_prints(both, tmp_path, monkeypatch, shell):
    if not shutil.which(shell):
        pytest.skip(f"no {shell} here")
    (tmp_path / "home").mkdir()
    for rc in (".bashrc", ".zshenv"):
        (tmp_path / "home" / rc).write_text("echo Welcome; printf 'Bye '\n")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZDOTDIR", str(tmp_path / "home"))

    class Greets(Cluster):
        def argv(self, command, tty=False):
            return [shell, "-c", (". ~/.bashrc; " if shell == "bash" else "") + command]
    assert {n for n, _ in transfer.subfolder_sizes(Greets(), str(both))} == {ODD, TWIN, f"{ODD}.tex", f"{TWIN}.tex"}


def test_sizes_need_no_file_for_each_pattern(both):
    """zsh stops at a pattern that matches nothing: bash is what gets them."""
    asked = []

    class Strict(Cluster):
        def argv(self, command, tty=False):
            asked.append(command)
            return ["bash", "-O", "failglob", "-c", command]
    assert len(transfer.subfolder_sizes(Strict(), str(both))) == 4 and len(asked) == 1


def test_what_is_missing_comes_whatever_its_name_begins_with(tmp_path):
    names = [";a", "#b", "#dir/;x", "-c", "plain", " d"]
    for name in names:
        (tmp_path / "data" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "data" / name).write_text(name)
    (tmp_path / "to/data").mkdir(parents=True)
    (tmp_path / "to/data/plain").write_text("mine")
    transfer.copy_here(LocalShell(), str(tmp_path / "data"), str(tmp_path / "to"), transfer.Progress(), answer="skip")
    got = tmp_path / "to/data"
    assert {str(f.relative_to(got)): f.read_text() for f in got.rglob("*") if f.is_file()} \
        == {n: "mine" if n == "plain" else n for n in names}


def test_globus_does_not_start_when_it_cant_leave_a_folder_out(monkeypatch):
    sent = []
    monkeypatch.setattr(globus.Globus, "_token", lambda self: "t")
    listed = [{"name": n, "type": "dir"} for n in ("ok", "other")]
    monkeypatch.setattr(globus, "_http", lambda *a, **k: sent.append(a) or {"value": "s", "task_id": "t",
                                                                           "DATA": listed})
    with pytest.raises(globus.GlobusError, match="through this laptop") as e:
        globus.Globus("cid").submit("a", "/x", "b", "/y", "x", True, skip=["ok", ODD])
    assert not sent and str(e.value).encode()  # a message can be shown
    assert globus.Globus("cid").submit("a", "/x", "b", "/y", "x", True, skip=["ok"]) == "t"


def test_search_opens_the_file_it_shows(both):
    found = edit.find_files(Cluster(), str(both), ".TEX")
    assert {f["name"] for f in found} == {f"{ODD}.tex", f"{TWIN}.tex"}
    for f in found:
        assert edit.open_file(Cluster(), f["path"]).text.endswith(ascii(f["name"][:-4]))


def test_the_papers_files_are_themselves(h, both):  # noqa: F811
    paths = {e["path"] for e in latex_files.tree("a", str(both))}
    assert paths == {ODD, TWIN, f"{ODD}/x", f"{TWIN}/x", f"{ODD}.tex", f"{TWIN}.tex"}
    for name in (ODD, TWIN):
        assert base64.b64decode(latex_files.chunk("a", f"{both}/{name}/x")["data"]).decode() == ascii(name)
        assert latex_files.stat(Cluster(), f"{both}/{name}/x") and latex_files.stamp(Cluster(), f"{both}/{name}/x")
    made = latex_files.new_file("a", str(both), f"{both}/{ODD}", "new.tex")
    assert os.path.exists(made) and not (both / TWIN / "new.tex").exists()


def test_papers_are_found_by_their_own_names(both, tmp_path, monkeypatch):
    assert set(papers.find_main_tex(Cluster(), str(both))) == {f"{ODD}.tex", f"{TWIN}.tex"}
    record = base64.b64encode(b"17|/s/r\xe9/main.tex\0").decode()
    found = papers.parse_papers(record)
    assert [p.folder for p in found] == [f"/s/{ODD}"]
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    papers.save_papers("a", found)
    assert papers.load_papers("a")[0] == found


def test_a_project_is_added_beside_a_main_file_that_cant_be_saved(h, both):  # noqa: F811
    assert projects._checked("a", "x", str(both)).main_tex == f"{TWIN}.tex"
    (both / f"{TWIN}.tex").unlink()
    assert projects._checked("a", "x", str(both)).main_tex == ""


def _git(at, *args):
    return subprocess.run(["git", "-C", str(at), *args], capture_output=True, check=True).stdout


@pytest.fixture
def repo(both, monkeypatch):
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "jdoe")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "jdoe@example.edu")
    _git(both, "init", "-q", "-b", "main")
    _git(both, "add", "-A")
    _git(both, "commit", "-qm", "first")
    return both


def test_a_commit_takes_the_changes_that_were_picked(repo):
    for name in (ODD, TWIN):
        (repo / f"{name}.tex").write_text("new")
        (repo / f"{name}.new").write_text("new")
    want = {f"{ODD}.tex", f"{TWIN}.tex", f"{ODD}.new", f"{TWIN}.new"}
    assert {c.path for c in git.info(Cluster(), str(repo)).changes} == want
    assert {c["path"] for c in state(Cluster(), str(repo))["changes"]} == want
    git.commit_paths(Cluster(), str(repo), "one", [f"{ODD}.tex"])
    assert _git(repo, "show", "--name-only", "-z", "--format=") == b"r\xe9.tex\0"
    assert commits.file_at(Cluster(), str(repo), "HEAD", f"{ODD}.tex") == "new"


def test_a_switch_sees_a_clash_in_an_odd_name(repo):
    _git(repo, "checkout", "-qb", "other")
    (repo / f"{ODD}.tex").write_text("theirs")
    _git(repo, "commit", "-qam", "theirs")
    _git(repo, "checkout", "-q", "main")
    (repo / f"{ODD}.tex").write_text("mine")
    got = branches.check(Cluster(), str(repo), "other")
    assert [c["path"] for c in got["changes"]] == [c["path"] for c in got["clash"]] == [f"{ODD}.tex"]
    assert got["clash"][0]["line"] == 1


def test_git_names_keep_their_bytes():
    assert git.unquote('"r\\351.tex"') == f"{ODD}.tex" and git.unquote('"r\\303\\251"') == "r\u00e9"


def test_what_an_agent_proposes_stays_in_its_folder():
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in {"root": b"/home/jdoe/r\xe9\n", "proposed/a.py": b"new", "snapshot/a.py": b"old",
                           "put_back": b"r\xe9.py\n"}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    got = asks.parse_result("20261222-120000-abcd", base64.b64encode(out.getvalue()).decode())
    assert [f.path for f in got.files] == [f"/home/jdoe/{ODD}/a.py"] and got.put_back == [f"{ODD}.py"]


def test_removing_a_skill_leaves_its_neighbour(odd_names, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    top = tmp_path / ".claude" / "skills"
    for name in (ODD, TWIN):
        (top / name).mkdir(parents=True)
        (top / name / "SKILL.md").write_text("---\nname: one\n---\n")
    odd = next(s for s in skills.installed(Cluster()) if s.folder == ODD)
    assert Cluster().run(skills.install_command([odd], ["codex"])).returncode == 0
    assert os.listdir(tmp_path / ".codex" / "skills") == [ODD]
    assert Cluster().run(skills.remove_command(odd)).returncode == 0
    assert os.listdir(top) == [TWIN]


def test_a_linked_place_opens_where_it_leads(odd_names, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "to").mkdir()
    (tmp_path / ODD).symlink_to("to")
    assert f"{tmp_path}/{ODD}" in [p.path for p in remote_fs.places(Cluster())]


def test_adding_what_is_missing_also_adds_names_that_end_so(odd_names, tmp_path):
    """bash 5 takes the end of such a name for a part of its last letter, and the next name with it."""
    src, there = tmp_path / "data", tmp_path / "to" / "data"
    there.mkdir(parents=True)
    src.mkdir()
    for name in (ODD, f"a{ODD}", f"z{ODD}", "zz"):
        (src / name).write_text("new")
    (there / f"a{ODD}").write_text("old")
    transfer.copy_here(LocalShell(), str(src), str(tmp_path / "to"), transfer.Progress(), answer="skip")
    assert {n: (there / n).read_text() for n in os.listdir(there)} == {
        ODD: "new", f"a{ODD}": "old", f"z{ODD}": "new", "zz": "new"}


def test_each_file_of_an_archive_gets_its_own_answer(odd_names, tmp_path):
    with tarfile.open(tmp_path / "x.tar", "w") as tar:
        for name in (ODD, "b"):
            info = tarfile.TarInfo(name)
            info.size = 3
            tar.addfile(info, io.BytesIO(b"new"))
            (tmp_path / name).write_text("old")
    there, _ = place.taken_inside(LocalShell(), str(tmp_path / "x.tar"))
    assert set(there) == {ODD, "b"}
    place.extract(LocalShell(), str(tmp_path / "x.tar"), {ODD: "skip", "b": "replace"})
    assert (tmp_path / ODD).read_text() == "old" and (tmp_path / "b").read_text() == "new"


def test_new_files_that_end_so_are_all_listed(repo):
    for name in (f"a{ODD}", "b", "c"):
        (repo / name).write_text("x\n")
    want = {f"a{ODD}", "b", "c"}
    assert {c["path"] for c in state(Cluster(), str(repo))["changes"]} == want
    assert {f["path"] for f in diff.changes(Cluster(), str(repo))["files"]} == want
