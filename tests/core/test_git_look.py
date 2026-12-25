"""The looks HPC Hub takes at a repository by itself start no program that git's settings name."""

import os
import shlex
import shutil
import subprocess
import time

import pytest

from hpc_hub.api.methods import projects_git
from hpc_hub.backup import context
from hpc_hub.core import git_look
from hpc_hub.latex import git as latex_git
from hpc_hub.latex import history, saved
from hpc_hub.multirun import ops
from tests.helpers import LocalShell, on_linux_cluster

pytestmark = [on_linux_cluster, pytest.mark.gnu, pytest.mark.skipif(not shutil.which("git"), reason="needs git")]


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=jdoe", "-c", "user.email=jdoe@example.com", *args],
                   check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    """a.nb goes through a filter that leaves a file "ran" when it is started; it was written again since the commit."""
    root = tmp_path / "it's here"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / ".gitattributes").write_text("*.nb filter=strip\n")
    (root / "a.nb").write_text("a\n")
    (root / "b.txt").write_text("b\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "start")
    note = f"sh -c {shlex.quote(f'touch {shlex.quote(str(tmp_path))}/ran; cat')}"
    git(root, "config", "filter.strip.clean", note)
    git(root, "config", "filter.strip.required", "true")
    (root / "a.nb").write_text("a\n")
    (root / "b.txt").write_text("changed\n")
    return root


def look(repo, *args):
    return subprocess.run(f"{git_look.LOOK} {shlex.quote(str(repo))} {shlex.join(args)}", shell=True,
                          capture_output=True, text=True)


def looks(repo):
    ssh = LocalShell()
    return {"a look": lambda: look(repo, "status", "--porcelain").stdout,
            "the project list": lambda: ssh.run(projects_git.git_command([str(repo)])).stdout,
            "the backup scan": lambda: context.git_facts(str(repo))["status"],
            "a paper's history": lambda: str(latex_git.info(ssh, str(repo)).changes),
            "a paper as it opens": lambda: str(history.state(ssh, str(repo))["changes"])}


@pytest.mark.parametrize("name", ["a look", "the project list", "the backup scan", "a paper's history",
                                  "a paper as it opens"])
def test_a_look_starts_no_filter(repo, name):
    said = looks(repo)[name]()
    assert not (repo.parent / "ran").exists()
    assert "\tmain\t" in said if name == "the project list" else "b.txt" in said, said
    git(repo, "status")
    assert (repo.parent / "ran").exists()  # one of yours does


def program(repo, name):
    """A program that leaves a file "ran" when it is started."""
    at = repo / name
    at.parent.mkdir(exist_ok=True)
    at.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(repo.parent / 'ran'))}\n")
    at.chmod(0o755)


@pytest.fixture
def plain(repo):
    """The repository without the filter, and with a file whose time changed: git writes its list again then."""
    git(repo, "config", "--remove-section", "filter.strip")
    os.utime(repo / "a.nb", (1, 1))
    return repo


MORE = ["the project list", "the backup scan", "a paper's history", "a paper as it opens", "its changes",
        "who changed a line", "the runs of a project", "a saved version"]


def more_looks(repo):
    ssh = LocalShell()
    return {**looks(repo), "its changes": lambda: history.changes(ssh, str(repo)),
            "who changed a line": lambda: history.blame(ssh, str(repo), "a.nb"),
            "the runs of a project": lambda: ssh.run(ops.runs_script(str(repo))),
            "a saved version": lambda: saved.save(ssh, str(repo)) and saved.prune(ssh, str(repo), days=-1)}


@pytest.mark.parametrize("name", MORE)
@pytest.mark.parametrize("how", ["hooks", "monitor"])
def test_a_look_starts_no_hook_or_file_monitor(plain, name, how):
    git(plain, "remote", "add", "origin", str(plain.parent / "origin.git"))
    subprocess.run(["git", "clone", "-q", "--bare", str(plain), str(plain.parent / "origin.git")], check=True)
    if how == "hooks":
        for hook in ("post-index-change", "reference-transaction", "pre-push"):
            program(plain, f"tools/{hook}")
        git(plain, "config", "core.hooksPath", "tools")
    else:
        program(plain, "tools/monitor")
        git(plain, "config", "core.fsmonitor", "tools/monitor")
    more_looks(plain)[name]()
    assert not (plain.parent / "ran").exists()
    os.utime(plain / "a.nb", (2, 2))  # a diff may have written the list again, without the hook
    git(plain, "status")
    assert (plain.parent / "ran").exists()  # one of yours does


@pytest.mark.parametrize("name", ["its changes", "who changed a line"])
def test_what_a_paper_shows_starts_no_filter(repo, name):
    more_looks(repo)[name]()
    assert not (repo.parent / "ran").exists()


@pytest.mark.parametrize("conv", ["cat", "tools/conv", "a program", "nothing"])
def test_a_text_converter_is_not_started_and_the_changes_are_shown(plain, conv):
    """What History shows, for the files now and for a commit (its newest, when it opens), is the files' own text."""
    program(plain, "tools/conv")
    ssh, at = LocalShell(), str(plain)
    (plain / ".gitattributes").write_text("*.nb diff=nb\n")
    (plain / "a.nb").write_text("a\nmore\n")
    git(plain, "add", ".")
    git(plain, "commit", "-qm", "two")
    head = subprocess.run(["git", "-C", at, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    git(plain, "config", "diff.nb.textconv", {
        "a program": f"touch {shlex.quote(str(plain.parent / 'ran'))}; cat", "nothing": ""}.get(conv, conv))
    git(plain, "config", "diff.nb.command", "tools/conv")
    git(plain, "config", "diff.external", "tools/conv")
    for f in ("a.nb", "b.txt", "new.nb"):
        with open(plain / f, "a") as out:
            out.write("now\n")
    now = history.changes(ssh, at)["files"]
    assert {f["path"]: f["added"] for f in now} == {"a.nb": 1, "b.txt": 1, "new.nb": 1}
    assert {(f["path"], f["added"]) for f in history.state(ssh, at)["changes"]} == {
        ("a.nb", 1), ("b.txt", 1), ("new.nb", 1)}
    then = {f["path"]: f["added"] for f in history.changes(ssh, at, "", head)["files"]}
    assert (then["a.nb"], then["b.txt"]) == (1, 1)
    assert len(history.blame(ssh, at, "a.nb")["lines"]) == 3 and len(history.blame(ssh, at, "a.nb", head)["lines"]) == 2
    assert history.line_story(ssh, at, "a.nb", 2, head)["commit"]["hash"].startswith(head[:7])
    assert not (plain.parent / "ran").exists()


@pytest.fixture
def through_ssh(plain):
    """Its origin is reached through ssh; "ran": the ssh program of the settings was started."""
    git(plain, "remote", "add", "origin", "ssh://nowhere.invalid/x.git")
    program(plain, "tools/ssh")
    (plain / "tools" / "ssh").rename(plain.parent / "ssh")
    return plain


@pytest.mark.parametrize("where", ["the project", "a link to it", "the settings of the person", "your own file"])
def test_a_fetch_by_itself_uses_your_ssh_but_none_a_project_file_names(through_ssh, tmp_path, monkeypatch, where):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    ssh = f"[core]\n\tsshCommand = {tmp_path}/ssh\n"
    if where == "the settings of the person":
        (home / ".gitconfig").write_text(ssh)
    else:
        at = home / "my.inc" if where != "the project" else through_ssh / ".gitconfig"
        if where == "a link to it":
            (through_ssh / ".gitconfig").write_text(ssh)
            at.symlink_to(through_ssh / ".gitconfig")
        else:
            at.write_text(ssh)
        git(through_ssh, "config", "include.path", "../.gitconfig" if where == "the project" else str(at))
    assert look(through_ssh, "fetch", "-q").returncode != 0
    LocalShell().run(ops.runs_script(str(through_ssh)))
    assert (tmp_path / "ran").exists() == (where in ("the settings of the person", "your own file"))


LFS = {"clean": "git-lfs clean -- %f", "smudge": "git-lfs smudge -- %f", "process": "git-lfs filter-process",
       "required": "true"}


@pytest.fixture
def lfs(plain, monkeypatch):
    """Git LFS set up as it does itself, with a stand-in for its program."""
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")  # a machine with Git LFS has its settings for everybody too
    for k, v in LFS.items():
        git(plain, "config", f"filter.lfs.{k}", v)
    (plain / ".gitattributes").write_text("*.nb filter=lfs\n")
    (plain.parent / "bin").mkdir()
    fake = plain.parent / "bin" / "git-lfs"
    fake.write_text(f'#!/bin/sh\necho "$1" >> {shlex.quote(str(plain.parent / "lfs"))}\n'
                    '[ "$1" = clean ] && exec tr a-z A-Z\nexit 1\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{plain.parent / 'bin'}:{os.environ['PATH']}")
    return plain


def test_with_git_lfs_versions_are_saved_as_it_keeps_the_files(lfs):
    git(lfs, "config", "--unset", "filter.lfs.process")  # the stand-in has clean only
    got = saved.save(LocalShell(), str(lfs))
    assert got["saved"] and history.state(LocalShell(), str(lfs))["saved_why"] == ""
    assert subprocess.run(["git", "-C", str(lfs), "cat-file", "blob", f"{got['saved']}:a.nb"], capture_output=True,
                          text=True).stdout == "A\n"


@pytest.mark.parametrize("key, value", [
    ("filter.lfs.clean", "tools/git-lfs clean -- %f"), ("filter.lfs.clean", "git-lfs clean -- %f; tools/x"),
    ("filter.lfs.process", "sh -c 'git-lfs filter-process'"), ("filter.other.smudge", "cat"),
    ("filter.a.b.clean", "x\n.clean\ngit-lfs clean -- %f"), ("filter.lfs.clean", "x\ngit-lfs clean -- %f"),
    ("FILTER.lfs.CLEAN", "tools/x"), ("lfs.extension.x.clean", "tools/x")])
def test_with_another_filter_no_version_is_saved_by_itself(lfs, key, value):
    git(lfs, "config", key, value)
    got = saved.save(LocalShell(), str(lfs))
    assert (got["saved"], got["why"]) == ("", "filter")
    assert not (lfs.parent / "lfs").exists()
    assert history.state(LocalShell(), str(lfs))["saved_why"] == "filter"
    assert subprocess.run(["git", "-C", str(lfs), "for-each-ref", "refs/hpc-hub"], capture_output=True).stdout == b""


def test_a_version_you_ask_for_is_saved_with_your_filter(repo):
    assert saved.save(LocalShell(), str(repo))["why"] == "filter" and not (repo.parent / "ran").exists()
    assert saved.save(LocalShell(), str(repo), force=True)["saved"] and (repo.parent / "ran").exists()


def test_a_saved_version_leaves_submodules_as_they_are(plain):
    other = plain.parent / "other"
    other.mkdir()
    git(other, "init", "-q")
    (other / "f").write_text("1\n")
    git(other, "add", ".")
    git(other, "commit", "-qm", "one")
    git(plain, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(other), "a sub")
    git(plain, "commit", "-qm", "sub")
    program(plain, "tools/monitor")
    git(plain / "a sub", "config", "core.fsmonitor", str(plain / "tools" / "monitor"))
    git(plain / "a sub", "commit", "-q", "--allow-empty", "-m", "two")
    (plain / "a sub" / "f").write_text("2\n")
    ran = plain.parent / "ran"
    if ran.exists():
        ran.unlink()
    (plain / "b.txt").write_text("more\n")
    got = saved.save(LocalShell(), str(plain))["saved"]

    def tree(what):
        return subprocess.run(["git", "-C", str(plain), "ls-tree", what, "a sub", "b.txt"], capture_output=True,
                              text=True).stdout.splitlines()
    assert got and tree(got)[0] == tree("HEAD")[0] and tree(got)[1] != tree("HEAD")[1]
    assert not ran.exists()


def test_a_backup_with_git_lfs_sends_its_files_too(lfs):
    git(lfs, "config", "--unset", "filter.lfs.process")
    subprocess.run(["git", "clone", "-q", "--bare", str(lfs), str(lfs.parent / "origin.git")], check=True)
    git(lfs, "remote", "add", "origin", str(lfs.parent / "origin.git"))
    git(lfs, "config", "hpc-hub.saved", "backup")
    assert saved.save(LocalShell(), str(lfs))["saved"]
    for _ in range(100):  # in the background
        refs = subprocess.run(["git", "-C", str(lfs.parent / "origin.git"), "for-each-ref", "refs/heads/saved"],
                              capture_output=True, text=True).stdout
        if refs:
            break
        time.sleep(0.1)
    assert refs and "push" in (lfs.parent / "lfs").read_text().split()


def test_a_file_left_alone_is_no_change(repo):
    (repo / "b.txt").write_text("b\n")
    git(repo, "add", ".")
    assert look(repo, "status", "--porcelain").stdout == ""


def test_a_filter_that_cant_be_switched_off_gives_no_answer(repo):
    git(repo, "config", "filter.a=b.clean", "cat")
    res = look(repo, "status", "--porcelain")
    assert (res.returncode, res.stdout) == (1, "")
    assert LocalShell().run(projects_git.git_command([str(repo)])).stdout.endswith("\t-1\n")
    assert context.git_facts(str(repo))["status"] == ""


def test_the_arguments_come_through_as_they_are(repo):
    (repo / "it's $HOME *.txt").write_text("x\n")
    git(repo, "add", ".")
    assert "it's $HOME *.txt" in look(repo, "ls-files", "--", ":(literal)it's $HOME *.txt").stdout
