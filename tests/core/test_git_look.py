"""The looks HPC Hub takes at a repository by itself start no program that git's settings name."""

import shlex
import shutil
import subprocess

import pytest

from hpc_hub.api.methods import projects_git
from hpc_hub.backup import context
from hpc_hub.core import git_look
from hpc_hub.latex import git as latex_git
from hpc_hub.latex import history
from tests.helpers import LocalShell, on_linux_cluster

pytestmark = [on_linux_cluster, pytest.mark.skipif(not shutil.which("git"), reason="needs git")]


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
