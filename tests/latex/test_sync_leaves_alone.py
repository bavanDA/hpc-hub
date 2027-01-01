"""What Get the latest, Push, Stop and Restore must leave alone or keep a copy of: a repository in the place of a file,
your own commits in a paused rebase, files that git ignores (they never reach a remote either), a notebook's results."""

import json
import os
import random
import re
import shutil
import subprocess

import pytest

from hpc_hub.latex import branches, git_shell, saved, sync
from hpc_hub.latex.git import GitError
from hpc_hub.latex.sync import aside
from tests.helpers import LocalShell, on_linux_cluster
from tests.latex.test_sync_keeps_edits import (
    CASES,
    FIRST,
    NAMES,
    TEXT,
    Broken,
    Side,
    behind,
    clash,
    clean,
    commit,
    copy_of,
    cut,
    failing,
    git,
    go_on,
    latest,
    named,
    pair,
    pick,
    subjects,
    versions,
    write,
)

pytestmark = [on_linux_cluster, pytest.mark.gnu]  # its scripts: sort -z, stat -c, sha256sum
SECRET = "KEY=only-on-this-disk\n"


def stop(repo) -> dict:
    return sync.stop(LocalShell(), str(repo))


def restore(repo, kind) -> dict:
    return saved.restore(LocalShell(), str(repo), named(repo, kind))


def clone_at(path):
    """A repository of its own, with a change that isn't committed."""
    write(path / "main.tex", "one\n")
    git(path, "init", "-q")
    git(path, "config", "user.name", "jdoe")
    commit(path, "Inner")
    write(path / "main.tex", "not committed\n")


def intact(path):
    return (path / "main.tex").read_text() == "not committed\n" and subjects(path) == ["Inner"]


def submodule(tmp_path, repo, name="sub"):
    """A submodule in the paper, on origin too."""
    lib = tmp_path / "lib"
    lib.mkdir()
    git(lib, "init", "-q", "-b", "main")
    write(lib / "s.tex", "sub\n")
    commit(lib, "Lib")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), name)
    commit(repo, "Submodule")
    git(repo, "push", "-q", "origin", "main")


# A repository in the place of a file

@pytest.mark.parametrize("ran", [False, True])
@pytest.mark.parametrize("how", ["stop", "again"])
def test_a_clone_put_where_a_file_was_stays(tmp_path, how, ran):
    repo, _ = behind(tmp_path)
    cut(repo, ran=ran)
    (repo / "b.tex").unlink()
    clone_at(repo / "b.tex")
    with pytest.raises(GitError, match="b.tex, which is a git repository of its own"):
        stop(repo) if how == "stop" else latest(repo)
    assert intact(repo / "b.tex")
    (repo / "b.tex").rename(tmp_path / "moved")
    stop(repo) if how == "stop" else latest(repo)
    assert (repo / "m.tex").read_text() == TEXT + "mine\n" and intact(tmp_path / "moved")
    clean(repo)


@pytest.mark.parametrize("name", ["m.tex", "b.tex"])
def test_a_clone_put_where_a_file_was_stays_in_a_pause(tmp_path, name):
    repo = clash(tmp_path)
    (repo / name).unlink()
    clone_at(repo / name)
    with pytest.raises(GitError, match="which is a git repository of its own"):
        stop(repo)
    assert intact(repo / name) and sync.load(LocalShell(), str(repo))
    (repo / name).rename(tmp_path / "moved")
    assert stop(repo)["stopped"] and (repo / "b.tex").read_text() == TEXT + "open\n"
    clean(repo)


def test_a_clone_put_in_a_pause_after_the_push_stays(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": "a\n"})
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "m.tex", "mine\n")
    assert len(latest(repo)["spots"]) == 1
    (repo / "m.tex").unlink()
    clone_at(repo / "m.tex")
    with pytest.raises(GitError, match="which is a git repository of its own"):
        stop(repo)
    assert intact(repo / "m.tex")


@pytest.mark.parametrize("paused", [False, True])
def test_ignored_files_in_a_folder_where_a_file_was_are_kept(tmp_path, paused):
    if paused:
        repo = clash(tmp_path)
    else:
        repo, _ = behind(tmp_path)
        cut(repo)
    write(repo / ".git/info/exclude", "*.dat\n")
    (repo / "b.tex").unlink()
    write(repo / "b.tex/run.dat", "hours of work\n")
    write(repo / "b.tex/in.tex", "text\n")
    end = stop(repo)
    assert end["written"] and (repo / "b.tex").is_file()
    v = named(repo, "Before stopping")
    assert git(repo, "show", f"{v}:b.tex/in.tex") == "text\n"
    assert copy_of(repo, v)["b.tex/run.dat"].read_text() == "hours of work\n"
    restore(repo, "Before stopping")
    assert (repo / "b.tex/run.dat").read_text() == "hours of work\n"


def test_restore_over_a_folder_keeps_the_ignored_files_in_it(tmp_path):
    repo, _ = pair(tmp_path, {"m.tex": TEXT, "x": "a file\n", ".gitignore": "*.dat\n"})
    first = git(repo, "rev-parse", "HEAD").strip()
    (repo / "x").unlink()
    write(repo / "x/run.dat", "hours of work\n")
    saved.restore(LocalShell(), str(repo), first)
    assert (repo / "x").read_text() == "a file\n"
    restore(repo, "Before restoring")
    assert (repo / "x/run.dat").read_text() == "hours of work\n"


def test_restore_where_a_clone_is_says_so(tmp_path):
    repo, _ = pair(tmp_path, {"m.tex": TEXT, "x": "a file\n"})
    first = git(repo, "rev-parse", "HEAD").strip()
    (repo / "x").unlink()
    clone_at(repo / "x")
    write(repo / "m.tex", "mine\n")
    with pytest.raises(GitError, match="x, which is a git repository of its own"):
        saved.restore(LocalShell(), str(repo), first)
    assert intact(repo / "x") and (repo / "m.tex").read_text() == "mine\n"


# Submodules

@pytest.mark.parametrize("own", [False, True])
def test_a_submodule_they_made_a_file_keeps_your_edits(tmp_path, own):
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    submodule(tmp_path, repo)
    git(co, "pull", "-q")
    git(co, "rm", "-q", "--cached", "sub")
    shutil.rmtree(co / "sub")
    write(co / "sub", "a file now\n")
    commit(co, push=True)
    if own:
        write(repo / "own.tex", "own\n")
        commit(repo, "Own")
    write(repo / "sub/s.tex", "my edit\n")
    with pytest.raises(GitError, match="sub, which is a git repository of its own"):
        latest(repo)
    assert (repo / "sub/s.tex").read_text() == "my edit\n"
    clean(repo)


@pytest.mark.parametrize("open_edit", [False, True])
def test_a_submodule_they_removed_stops_nothing(tmp_path, open_edit):
    """git leaves its folder where it is, so a pause and Stop go on as ever."""
    repo, co = pair(tmp_path, {"m.tex": "a\n"})
    submodule(tmp_path, repo)
    git(co, "pull", "-q")
    git(co, "rm", "-q", "--cached", "sub")
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "m.tex", "mine\n")
    if not open_edit:
        git(repo, "add", "m.tex")
        git(repo, "commit", "-qm", "Mine")
    write(repo / "sub/s.tex", "my edit\n")
    assert len(latest(repo)["spots"]) == 1
    assert stop(repo)["stopped"]
    assert (repo / "sub/s.tex").read_text() == "my edit\n" and (repo / "sub/.git").exists()
    clean(repo)


def test_a_file_of_yours_where_a_submodule_was_is_kept(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    submodule(tmp_path, repo)
    git(co, "pull", "-q")
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    shutil.rmtree(repo / "sub")
    write(repo / "sub", "my file\n")
    end = latest(repo)
    assert end["done"]
    if not (repo / "sub").is_file():
        assert end["kept"] == 1 and git(repo, "show", f"{named(repo, end['version'])}:sub") == "my file\n"


# Your own commits while a rebase waits

@pytest.mark.parametrize("by_hand", [False, True])
def test_a_commit_made_in_the_rebase_stays_after_the_app_went_on(tmp_path, by_hand):
    repo = clash(tmp_path)
    write(repo / "m.tex", "both\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "Settled by hand")
    write(repo / "extra.tex", "extra\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "Extra")
    extra = git(repo, "rev-parse", "HEAD").strip()
    if by_hand:
        git(repo, "-c", "core.editor=true", "rebase", "--continue")
    with pytest.raises(GitError):
        sync.go_on(failing("push -q", 255), str(repo), lambda s: None)
    end = stop(repo)
    assert end["said"] and "Everything" not in str(end["said"])
    assert git(repo, "branch", "--contains", extra).strip(), "the commit is on no branch"


def test_the_branch_log_emptied_by_hand_stops_nothing(tmp_path):
    repo, _ = behind(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    cut(repo, ran=True)
    git(repo, "reflog", "expire", "--expire=now", "--all")
    assert not stop(repo)["said"]
    assert git(repo, "rev-parse", "HEAD") == head and (repo / "m.tex").read_text() == TEXT + "mine\n"
    clean(repo)


@pytest.mark.parametrize("take", ["mine", "theirs"])
def test_a_file_they_put_where_your_folder_was_stays(tmp_path, take):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "a/s.tex": TEXT})
    shutil.rmtree(co / "a")
    write(co / "a", "their file\n")
    commit(co, push=True)
    write(repo / "a/s.tex", TEXT + "mine\n")
    paused = latest(repo)
    assert [s["path"] for s in paused["spots"]] == ["a/s.tex"]
    write(repo / "a", "their file\nand what I typed\n")
    if take == "theirs":
        assert pick(repo, paused, take)["done"]
    else:
        with pytest.raises(GitError, match="a is a file now"):
            pick(repo, paused, take)
        assert sync.load(LocalShell(), str(repo))
    assert (repo / "a").read_text() == "their file\nand what I typed\n"


def test_text_only_staged_in_a_paused_rebase_is_kept(tmp_path):
    repo = clash(tmp_path)
    write(repo / "b.tex", TEXT + "only staged\n")
    git(repo, "add", "b.tex")
    write(repo / "b.tex", TEXT)
    end = stop(repo)
    assert "Before stopping (staged)" in end["written"]
    assert "only staged" in git(repo, "show", f"{named(repo, 'Before stopping (staged)')}:b.tex")
    clean(repo)


# Files that git ignores, or that a build made

def on_origin(repo, text) -> bool:
    """The text is in some commit that origin has."""
    origin = repo.parent / "origin.git"
    for c in git(origin, "rev-list", "--all").split():
        if subprocess.run(["git", "-C", str(origin), "grep", "-q", "-F", text.strip(), c], capture_output=True,
                          check=False).returncode == 0:
            return True
    return False


def backed_up(repo):
    """The next version by itself, with "backup" on, once it is on origin."""
    git(repo, "config", "hpc-hub.saved", "backup")
    write(repo / "later.tex", "an edit\n")
    assert saved.save(LocalShell(), str(repo), force=True)["saved"]
    ref = git(repo, "for-each-ref", "--format=%(refname)", "refs/hpc-hub/saved").split()
    for r in ref:  # what the version's own push does, but waited for
        git(repo, "push", "-q", "-f", "origin", f"{r}:refs/heads/saved/{r.rsplit('/', 1)[1]}")


def everywhere_here(repo) -> bytes:
    """The files and the copies that only this clone has."""
    return b"".join(p.read_bytes() for p in repo.rglob("*") if p.is_file()
                    and (".git" not in p.relative_to(repo).parts or "own" in p.relative_to(repo).parts))


def taken_out(tmp_path, own=True):
    """key.env was in git; a commit of yours took it out and named it in .gitignore, and it is still on your disk."""
    repo, co = pair(tmp_path, {"m.tex": "a\n", "b.tex": TEXT, "key.env": "KEY=\n"})
    git(repo, "rm", "-q", "--cached", "key.env")
    write(repo / ".gitignore", "*.env\n")
    if own:
        commit(repo, "No key in git")
    write(repo / "key.env", SECRET)
    return repo, co


@pytest.mark.parametrize("setting", ["backup", "cluster", "off"])
@pytest.mark.parametrize("act", ["latest", "push", "not committed", "stop", "cut", "error", "restore", "settle"])
def test_an_ignored_file_never_reaches_the_remote(tmp_path, act, setting):
    repo, co = taken_out(tmp_path, own=act != "not committed")
    old = git(repo, "rev-parse", "origin/main").strip()
    git(repo, "config", "hpc-hub.saved", setting)
    write(co / "b.tex", "theirs\n" + TEXT)
    if act in ("stop", "settle"):
        write(co / "m.tex", "theirs\n")
        write(repo / "m.tex", "mine\n")
        git(repo, "commit", "-qam", "Mine")
    commit(co, push=True)
    if act == "restore":
        saved.restore(LocalShell(), str(repo), old)
        assert (repo / "key.env").read_text() == "KEY=\n"
        restore(repo, "Before restoring")
    elif act == "cut":
        with pytest.raises(GitError):
            latest(repo, ssh=failing("rebase -q", 255, True))
        assert latest(repo)["done"]
    elif act == "error":
        with pytest.raises(GitError):
            latest(repo, ssh=failing("rebase -q"))
    else:
        end = latest(repo, act == "push")
        if act == "stop":
            assert stop(repo)["stopped"]
        elif act == "settle":
            assert pick(repo, end, "mine")["done"]
        else:
            assert end["done"]
    assert (repo / "key.env").read_text() == SECRET
    backed_up(repo)
    assert not on_origin(repo, SECRET)
    assert git(repo, "status", "--porcelain", "key.env").strip()[:1] != "?"
    clean(repo)


@pytest.mark.parametrize("act", ["latest", "stop", "error", "switch"])
def test_a_file_you_took_out_of_git_stays_out(tmp_path, act):
    """Taken out with git rm --cached, not committed yet: git still lists it that way after a sync or a switch."""
    repo, co = taken_out(tmp_path, own=False)
    git(repo, "branch", "other")
    write(co / "b.tex", "theirs\n" + TEXT)
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    was = git(repo, "status", "--porcelain", "--ignored", "key.env")
    if act == "stop":
        write(repo / "m.tex", "mine\n")
        assert latest(repo)["spots"]
        stop(repo)
    elif act == "error":
        with pytest.raises(GitError):
            latest(repo, ssh=failing("merge -q --ff-only"))
    elif act == "switch":
        branches.switch(LocalShell(), str(repo), "other", "keep", lambda s: None)
        assert branches.switch(LocalShell(), str(repo), "main", "keep", lambda s: None)["back"] == "back"
    else:
        assert latest(repo)["done"]
    assert git(repo, "status", "--porcelain", "--ignored", "key.env") == was
    assert (repo / "key.env").read_text() == SECRET


def test_text_put_in_such_a_file_in_a_pause_never_reaches_the_remote(tmp_path):
    repo, co = taken_out(tmp_path, own=False)
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    git(repo, "config", "hpc-hub.saved", "backup")
    write(repo / "m.tex", "mine\n")
    git(repo, "commit", "-qm", "Mine", "m.tex")
    assert latest(repo)["spots"]
    write(repo / "key.env", "KEY=second\n")
    backed_up(repo)
    assert not on_origin(repo, "KEY=second")
    stop(repo)
    assert (repo / "key.env").read_text() == SECRET
    assert copy_of(repo, named(repo, "Before stopping"))["key.env"].read_text() == "KEY=second\n"
    backed_up(repo)
    assert not on_origin(repo, "KEY=second") and not on_origin(repo, SECRET)


def test_an_ignored_file_made_in_a_pause_never_reaches_the_remote(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": "a\n", "key.env": "KEY=\n"})
    git(co, "rm", "-q", "--cached", "key.env")
    write(co / ".gitignore", "*.env\n")
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "m.tex", "mine\n")
    git(repo, "commit", "-qam", "Mine")
    assert len(latest(repo)["spots"]) == 1
    write(repo / "key.env", SECRET)
    assert stop(repo)["written"] == "Before stopping"
    assert (repo / "key.env").read_text() == "KEY=\n"
    assert copy_of(repo, named(repo, "Before stopping"))["key.env"].read_text() == SECRET
    backed_up(repo)
    assert not on_origin(repo, SECRET)


@pytest.mark.parametrize("name", ["local.env", "gen/tab.tex", "data"])
def test_an_ignored_file_that_comes_in_is_asked_about_first(tmp_path, name):
    repo, co = pair(tmp_path, {"m.tex": TEXT, ".gitignore": "*.env\ngen/\ndata\n"})
    comes = "data/x.tex" if name == "data" else name
    write(co / comes, "theirs\n")
    git(co, "add", "-f", comes)
    commit(co, push=True)
    write(repo / name, SECRET)
    write(repo / "m.tex", TEXT + "mine\n")
    with pytest.raises(GitError, match=f"{name}, which git ignores"):
        latest(repo)
    assert (repo / name).read_text() == SECRET and (repo / "m.tex").read_text() == TEXT + "mine\n"
    clean(repo)
    (repo / name).rename(repo / "mine.env")
    assert latest(repo)["done"] and (repo / "mine.env").read_text() == SECRET
    backed_up(repo)
    assert not on_origin(repo, SECRET)


def test_an_ignored_file_with_the_text_that_comes_in_is_no_question(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT, ".gitignore": "*.env\n"})
    write(co / "local.env", "same\n")
    git(co, "add", "-f", "local.env")
    commit(co, push=True)
    write(repo / "local.env", "same\n")
    assert latest(repo)["done"] and (repo / "local.env").read_text() == "same\n"


def test_an_ignored_file_a_later_commit_of_yours_has_is_asked_about(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": "a\n", ".gitignore": "*.env\n"})
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "m.tex", "mine\n")
    git(repo, "commit", "-qam", "Mine")
    write(repo / "own.env", "in git\n")
    git(repo, "add", "-f", "own.env")
    git(repo, "commit", "-qm", "Own")
    paused = latest(repo)
    write(repo / "own.env", SECRET)
    with pytest.raises(GitError, match="own.env, which git ignores"):
        pick(repo, paused, "mine")
    assert (repo / "own.env").read_text() == SECRET
    (repo / "own.env").rename(repo / "other.env")
    assert go_on(repo)["done"] and (repo / "own.env").read_text() == "in git\n"


@pytest.mark.parametrize("how", ["restore", "comes in", "line not committed"])
def test_a_file_that_is_ignored_no_more_stays_out_of_versions(tmp_path, how):
    """An older .gitignore, or theirs, lacks the line: the file looks new, but nobody asked to back it up."""
    repo, co = pair(tmp_path, {"m.tex": "a\n", ".gitignore": "*.env\ngen/\n" if how == "comes in" else "x\n"})
    first = git(repo, "rev-parse", "HEAD").strip()
    write(co / "m.tex", "theirs\n")
    if how == "comes in":
        write(co / ".gitignore", "x\n")
    commit(co, push=True)
    if how != "comes in":
        write(repo / ".gitignore", "x\n*.env\ngen/\n")
    if how == "restore":
        commit(repo, "Ignore keys")
    write(repo / "key.env", SECRET)
    write(repo / "gen/key", SECRET)
    if how == "restore":
        saved.restore(LocalShell(), str(repo), first)
        assert (repo / ".gitignore").read_text() == "x\n"
    elif how == "comes in":
        assert latest(repo)["done"]
    else:
        write(repo / "m.tex", "mine\n")
        git(repo, "add", "m.tex")
        git(repo, "commit", "-qm", "Mine")
        assert len(latest(repo)["spots"]) == 1
        backed_up(repo)  # by itself, while it waits
        assert not on_origin(repo, SECRET)
        (repo / "later.tex").unlink()
        stop(repo)
    write(repo / "new.tex", "new text\n")
    backed_up(repo)
    assert not on_origin(repo, SECRET) and on_origin(repo, "new text")
    assert (repo / "key.env").read_text() == (repo / "gen/key").read_text() == SECRET
    git(repo, "add", "key.env") if how != "line not committed" else git(repo, "add", "-f", "key.env")
    git(repo, "commit", "-qm", "On purpose")
    write(repo / "key.env", "changed on purpose\n")
    backed_up(repo)
    assert on_origin(repo, "changed on purpose")  # git has it now: a file like any other


def test_a_version_that_could_hold_an_ignored_file_is_not_made(tmp_path, monkeypatch):
    """The tools that look for such files are the cluster's own: when one fails, nothing is backed up."""
    repo, co = pair(tmp_path, {"m.tex": TEXT, ".gitignore": "*.env\n"})
    write(co / ".gitignore", "x\n")
    commit(co, push=True)
    write(repo / "key.env", SECRET)
    assert latest(repo)["done"]
    write(repo / "m.tex", "mine\n")
    broken = tmp_path / "bin/awk"
    write(broken, "#!/bin/sh\nexit 2\n")
    broken.chmod(0o755)
    path = os.environ["PATH"]
    monkeypatch.setenv("PATH", f"{broken.parent}:{path}")
    noted = (repo / ".git/hpc-hub/hidden").read_text()
    with pytest.raises(GitError):
        saved.save(LocalShell(), str(repo), force=True)
    with pytest.raises(GitError):
        saved.restore(LocalShell(), str(repo), git(repo, "rev-parse", "HEAD").strip())
    assert (repo / ".git/hpc-hub/hidden").read_text() == noted and (repo / "m.tex").read_text() == "mine\n"
    monkeypatch.setenv("PATH", path)
    backed_up(repo)
    assert not on_origin(repo, SECRET) and on_origin(repo, "mine")


def test_every_awk_can_read_the_list_of_ignored_files():
    """An awk that isn't GNU's ends an expression at the first / also in brackets."""
    assert "[/]" not in saved.HIDDEN and "[^/]" not in saved.HIDDEN


def test_a_file_staged_by_force_stays_out_of_versions(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT, ".gitignore": "*.env\n"})
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "key.env", SECRET)
    git(repo, "add", "-f", "key.env")
    write(repo / "key.env", "KEY=second\n")
    end = latest(repo)
    assert end["done"] and (repo / "key.env").read_text() == "KEY=second\n"
    assert copy_of(repo, named(repo, "Before getting the latest (staged)"))["key.env"].read_text() == SECRET
    backed_up(repo)
    assert not on_origin(repo, SECRET) and not on_origin(repo, "KEY=second")


def noted_by_a_build(repo, name):
    write(repo / ".git/hpc-hub/built", name + "\n")


def test_a_file_a_build_made_is_kept_by_restore_and_in_no_version(tmp_path):
    repo, _ = pair(tmp_path, {"m.tex": TEXT})
    write(repo / "notes.tex", "older\n")
    saved.save(LocalShell(), str(repo), "Older", force=True)
    write(repo / "notes.tex", "what I changed\n")
    noted_by_a_build(repo, "notes.tex")
    restore(repo, "Older")
    assert (repo / "notes.tex").read_text() == "older\n"
    v = named(repo, "Before restoring")
    assert "notes.tex" not in git(repo, "ls-tree", "-r", "--name-only", v)
    assert copy_of(repo, v)["notes.tex"].read_text() == "what I changed\n"
    restore(repo, "Before restoring")
    assert (repo / "notes.tex").read_text() == "what I changed\n"


def test_a_file_a_build_made_that_comes_in_too_is_kept_beside_it(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    write(co / "fig.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "fig.tex", SECRET)
    noted_by_a_build(repo, "fig.tex")
    end = latest(repo)
    assert end["done"] and end["kept"] == 1 and (repo / "fig.tex").read_text() == "theirs\n"
    assert copy_of(repo, named(repo, end["version"]))["fig.tex"].read_text() == SECRET
    backed_up(repo)
    assert not on_origin(repo, SECRET)


@pytest.mark.parametrize("setting", ["off", "cluster"])
def test_restore_keeps_what_you_had_whatever_the_setting(tmp_path, setting):
    repo, _ = pair(tmp_path, {"m.tex": TEXT})
    git(repo, "config", "hpc-hub.saved", setting)
    write(repo / "m.tex", "mine\n")
    before = saved.restore(LocalShell(), str(repo), git(repo, "rev-parse", "HEAD").strip())["before"]
    assert (repo / "m.tex").read_text() == TEXT and versions(repo)[0]["hash"] == before
    n = len(versions(repo))
    saved.restore(LocalShell(), str(repo), before)
    assert (repo / "m.tex").read_text() == "mine\n"
    saved.restore(LocalShell(), str(repo), before)  # nothing changed since: no version more than one for each state
    assert len(versions(repo)) <= n + 2


def test_a_copy_is_for_you_alone_and_made_once(tmp_path):
    repo, co = taken_out(tmp_path)
    for n in range(3):
        git(co, "pull", "-q", "--rebase")
        write(co / "b.tex", f"theirs {n}\n" + TEXT)
        commit(co, push=True)
        write(repo / "m.tex", f"mine {n}\n")
        git(repo, "commit", "-qam", f"Mine {n}")
        assert latest(repo, push=n == 1)["done"]
    copies = list((repo / ".git/hpc-hub/own").iterdir())
    assert len(copies) == 1 and copies[0].stat().st_mode & 0o77 == 0


def test_a_commit_that_names_a_copy_opens_no_other_folder(tmp_path):
    repo, _ = pair(tmp_path, {"m.tex": TEXT})
    write(repo / "m.tex", "x\n")
    git(repo, "commit", "-qam", "Trap\n\nown: ../../../../etc")
    trap = git(repo, "rev-parse", "HEAD").strip()
    write(repo / "m.tex", "mine\n")
    assert saved.restore(LocalShell(), str(repo), trap)["kept"] == []
    assert (repo / "m.tex").read_text() == "x\n"


def test_a_pipe_in_the_way_stops_it(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    write(co / "p", "theirs\n")
    commit(co, push=True)
    os.mkfifo(repo / "p")
    write(repo / "m.tex", TEXT + "mine\n")
    with pytest.raises(GitError, match="p is in the way"):
        latest(repo)
    assert (repo / "p").is_fifo() and (repo / "m.tex").read_text() == TEXT + "mine\n"
    clean(repo)


# A notebook whose results a git filter leaves out

def notebook(cell, result="") -> str:
    return f"cell {cell}\n" + "".join(f"plain {n}\n" for n in range(9)) + (f"RESULT {result}\n" if result else "")


def with_notebook(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "b.tex": TEXT, "c.ipynb": notebook(1), ".gitattributes":
                               "*.ipynb filter=strip\n"})
    git(repo, "config", "filter.strip.clean", "sed '/^RESULT/d'")
    git(repo, "config", "filter.strip.smudge", "cat")
    return repo, co


def looked(repo, how):
    """Any git of yours, or an editor's, can note the notebook as unchanged: only its results are not as committed.
    "add" does so with every git, "status" with a newer one."""
    if how:
        git(repo, *({"add": ["add", "c.ipynb"], "status": ["status"]}[how]))


looks = pytest.mark.parametrize("look", ["", "status", "add"])


@looks
@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("edited", [False, True])
def test_results_a_filter_leaves_out_stay_in_the_notebook(tmp_path, own, edited, look):
    repo, co = with_notebook(tmp_path)
    write(co / "b.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    if own:
        write(repo / "own.tex", "own\n")
        commit(repo, "Own")
    mine = notebook(2 if edited else 1, "hours of work")
    write(repo / "c.ipynb", mine)
    looked(repo, look)
    end = latest(repo)
    assert end["done"] and end["kept"] == 0 and not end["written"]
    assert (repo / "c.ipynb").read_text() == mine
    if edited:  # else no step writes the file, and git may see nothing to keep
        git(repo, "checkout", "-q", "--", "c.ipynb")
        restore(repo, "Before getting the latest")
        assert (repo / "c.ipynb").read_text() == mine
    backed_up(repo)
    assert not on_origin(repo, "hours of work")


@looks
@pytest.mark.parametrize("own", [False, True])
def test_results_of_a_notebook_only_they_changed_are_kept(tmp_path, own, look):
    repo, co = with_notebook(tmp_path)
    write(co / "c.ipynb", notebook(3))
    commit(co, push=True)
    if own:
        write(repo / "own.tex", "own\n")
        commit(repo, "Own")
    write(repo / "c.ipynb", notebook(1, "hours of work"))
    looked(repo, look)
    with pytest.raises(GitError):
        latest(repo, ssh=failing("rebase -q" if own else "merge -q --ff-only"))
    assert (repo / "c.ipynb").read_text() == notebook(1, "hours of work")
    looked(repo, look)
    end = latest(repo)
    assert end["done"] and end["written"] == "Before getting the latest"
    assert (repo / "c.ipynb").read_text() == notebook(3)
    restore(repo, end["written"])
    assert (repo / "c.ipynb").read_text() == notebook(1, "hours of work")


@looks
@pytest.mark.parametrize("act", ["stop", "go on"])
@pytest.mark.parametrize("writes", ["a commit to come", "your change", "your results", "their commit"])
def test_results_made_in_a_pause_are_kept_when_the_notebook_is_written_again(tmp_path, act, writes, look):
    repo, co = with_notebook(tmp_path)
    write(co / "m.tex", "theirs\n" + TEXT)
    if writes == "their commit":
        write(co / "c.ipynb", notebook(3))
    commit(co, push=True)
    write(repo / "m.tex", "mine\n" + TEXT)
    git(repo, "commit", "-qam", "Mine")
    if writes != "their commit":
        write(repo / "c.ipynb", notebook(1) + ("RESULT older\n" if writes == "your results" else "my cell\n"))
        if writes == "a commit to come":
            git(repo, "commit", "-qam", "Cell")
    paused = latest(repo)
    assert paused["spots"]
    now = (repo / "c.ipynb").read_text().replace("RESULT older\n", "")
    write(repo / "c.ipynb", now + "RESULT ran meanwhile\n")
    looked(repo, look)
    if act == "stop":
        end = stop(repo)
    else:
        try:
            end = pick(repo, paused, "mine")
        except GitError as e:  # it changed while this was open
            assert "Press Stop" in str(e)
            end = stop(repo)
    if b"ran meanwhile" not in (repo / "c.ipynb").read_bytes():
        kinds = [k for k in (v["kind"] for v in versions(repo)) if k in end["written"]]
        assert any(b"ran meanwhile" in p.read_bytes() for k in kinds for p in copy_of(repo, named(repo, k)).values())
    backed_up(repo)
    assert not on_origin(repo, "ran meanwhile")
    clean(repo)


@looks
def test_restore_keeps_the_results_of_a_notebook_it_writes(tmp_path, look):
    repo, _ = with_notebook(tmp_path)
    first = git(repo, "rev-parse", "HEAD").strip()
    write(repo / "c.ipynb", notebook(2))
    commit(repo, "Cell")
    write(repo / "c.ipynb", notebook(2, "hours of work"))
    looked(repo, look)
    saved.restore(LocalShell(), str(repo), first)
    assert (repo / "c.ipynb").read_text() == notebook(1)
    restore(repo, "Before restoring")
    assert (repo / "c.ipynb").read_text() == notebook(2, "hours of work")


@looks
def test_results_made_on_another_branch_are_kept_when_older_ones_come_back(tmp_path, look):
    repo, _ = with_notebook(tmp_path)
    git(repo, "branch", "other")
    write(repo / "b.tex", "mine\n" + TEXT)
    write(repo / "c.ipynb", notebook(1, "older"))
    branches.switch(LocalShell(), str(repo), "other", "keep", lambda s: None)
    put_away = "older" not in (repo / "c.ipynb").read_text()  # a git that sees no change leaves them in the file
    write(repo / "c.ipynb", notebook(1, "ran meanwhile"))
    looked(repo, look)
    assert branches.switch(LocalShell(), str(repo), "main", "keep", lambda s: None)["back"] == "back"
    assert (repo / "b.tex").read_text() == "mine\n" + TEXT
    assert b"ran meanwhile" in everywhere_here(repo)
    assert not put_away or b"older" in everywhere_here(repo)


@looks
@pytest.mark.parametrize("change", [False, True])
@pytest.mark.parametrize("to", ["bring", "keep", "their commit", "new"])
def test_a_switch_keeps_the_results_of_a_notebook_it_writes(tmp_path, to, change, look):
    repo, co = with_notebook(tmp_path)
    first = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "push", "-q", "origin", "main:other")
    git(repo, "fetch", "-q")
    git(repo, "branch", "-q", "--track", "other", "origin/other")
    if to == "their commit":  # the branch moves up to it after the switch
        git(co, "fetch", "-q")
        git(co, "switch", "-q", "other")
        write(co / "c.ipynb", notebook(3))
        commit(co)
        git(co, "push", "-q")
    else:
        write(repo / "c.ipynb", notebook(2))
        commit(repo, "Cell")
    mine = (repo / "c.ipynb").read_text() + "RESULT hours of work\n"
    write(repo / "c.ipynb", mine)
    if change:
        write(repo / "b.tex", "mine\n" + TEXT)
    looked(repo, look)
    if to == "new":
        branches.new_branch(LocalShell(), str(repo), "older", first)
        kind = "Before switching to older"
    else:
        # with your changes along, the branch is not moved up
        branches.switch(LocalShell(), str(repo), "other", "bring" if to == "bring" else "keep", lambda s: None)
        kind = "Before switching to other"
    assert (repo / "c.ipynb").read_text() == notebook(3 if to == "their commit" else 1)
    git(repo, "stash", "-q") if change and to in ("bring", "new") else None
    git(repo, "switch", "-q", "main")
    restore(repo, kind)
    assert (repo / "c.ipynb").read_text() == mine
    backed_up(repo)
    assert not on_origin(repo, "hours of work")


def test_results_of_a_notebook_both_changed_are_named(tmp_path):
    repo, co = with_notebook(tmp_path)
    write(co / "c.ipynb", notebook(1) + "their cell\n")
    commit(co, push=True)
    write(repo / "c.ipynb", notebook(2, "hours of work"))
    end = latest(repo)
    assert end["done"] and end["written"] == "Before getting the latest"
    assert (repo / "c.ipynb").read_text() == notebook(2) + "their cell\n"
    restore(repo, end["written"])
    assert (repo / "c.ipynb").read_text() == notebook(2, "hours of work")


@pytest.mark.parametrize("act", ["stop", "go on"])
def test_a_notebook_that_ran_in_a_pause_keeps_its_results(tmp_path, act):
    repo, co = with_notebook(tmp_path)
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "m.tex", "mine\n")
    git(repo, "commit", "-qam", "Mine")
    write(repo / "b.tex", TEXT + "open\n")
    paused = latest(repo)
    write(repo / "c.ipynb", notebook(1, "ran meanwhile"))
    if act == "stop":
        stop(repo)
    else:
        for path in {s["path"] for s in paused["spots"]}:
            sync.settle(LocalShell(), str(repo), path, [{"take": "mine"}])
        try:
            go_on(repo)
        except GitError:  # said: written since. Then Stop keeps it
            stop(repo)
    assert b"ran meanwhile" in everywhere_here(repo)


def test_a_new_notebook_that_comes_in_too_keeps_its_results(tmp_path):
    repo, co = with_notebook(tmp_path)
    write(co / "n.ipynb", notebook(5))
    commit(co, push=True)
    write(repo / "n.ipynb", notebook(5, "mine alone"))
    assert latest(repo)["done"]
    assert (repo / "n.ipynb").read_text() == notebook(5, "mine alone")


# The app's own looks, and its commands

def test_looking_at_a_paused_sync_starts_no_filter(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": "a\n", ".gitattributes": "*.tex filter=note\n"})
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "m.tex", "mine\n")
    commit(repo, "Mine")
    assert len(latest(repo)["spots"]) == 1
    ran = tmp_path / "ran"
    git(repo, "config", "filter.note.clean", f"touch '{ran}'; cat")
    git(repo, "config", "filter.note.smudge", f"touch '{ran}'; cat")
    assert len(sync.status(LocalShell(), str(repo))["spots"]) == 1 and not ran.exists()


@pytest.mark.parametrize("script", [aside.PUT, aside.UNDO, "x" * 60_000])
def test_a_long_script_leaves_the_command_short(monkeypatch, script):
    sent = []
    monkeypatch.setattr(git_shell.remote_fs, "pipe_raw", lambda ssh, *a: sent.append(a) or
                        subprocess.CompletedProcess([], 0, b"", b""))
    git_shell.feed(LocalShell(), script, ["a"], ["b"])
    [(command, args, data, _)] = sent
    assert len(command) < 300 and args == ["a"] and data == script.encode() + b"\0b\0"


def test_part_of_a_script_does_not_run(tmp_path):
    res = subprocess.run(["bash", "-c", git_shell.FIRST, "_"], input=f"touch {tmp_path}/ran".encode(),
                         capture_output=True, check=False)
    assert res.returncode == 1 and not (tmp_path / "ran").exists()


# Switching branches

@pytest.mark.parametrize("mode", ["bring", "keep"])
def test_a_switch_leaves_an_ignored_file_alone(tmp_path, mode):
    repo, _ = pair(tmp_path, {"m.tex": TEXT, "key.env": "KEY=\n"})
    git(repo, "branch", "old")
    git(repo, "rm", "-q", "--cached", "key.env")
    write(repo / ".gitignore", "*.env\n")
    commit(repo, "No key in git")
    write(repo / "key.env", SECRET)
    write(repo / "m.tex", TEXT + "mine\n")
    with pytest.raises(GitError, match="key.env"):
        branches.switch(LocalShell(), str(repo), "old", mode, lambda s: None)
    assert git(repo, "branch", "--show-current").strip() == "main"
    assert (repo / "key.env").read_text() == SECRET and (repo / "m.tex").read_text() == TEXT + "mine\n"


def test_a_branch_from_an_older_commit_leaves_an_ignored_file_alone(tmp_path):
    repo, _ = pair(tmp_path, {"m.tex": TEXT, "key.env": "KEY=\n"})
    old = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "rm", "-q", "--cached", "key.env")
    write(repo / ".gitignore", "*.env\n")
    commit(repo, "No key in git")
    write(repo / "key.env", SECRET)
    with pytest.raises(GitError, match="key.env"):
        branches.new_branch(LocalShell(), str(repo), "again", old)
    assert (repo / "key.env").read_text() == SECRET


def test_a_file_ignored_only_on_the_branch_you_left_stays_out_of_versions(tmp_path):
    repo, _ = pair(tmp_path, {"m.tex": TEXT})
    git(repo, "branch", "old")
    write(repo / ".gitignore", "*.env\n")
    commit(repo, "Ignore keys")
    write(repo / "key.env", SECRET)
    branches.switch(LocalShell(), str(repo), "old", "bring", lambda s: None)
    backed_up(repo)
    assert not on_origin(repo, SECRET) and (repo / "key.env").read_text() == SECRET


@pytest.mark.parametrize("folder", ["", "part"])
def test_changes_kept_on_a_branch_all_come_back(tmp_path, folder):
    repo, _ = with_notebook(tmp_path)
    write(repo / "part/p.tex", TEXT)
    write(repo / "m.bbl", "built\n")
    commit(repo, "More")
    git(repo, "branch", "other")
    mine = {"m.tex": TEXT + "mine\n", "m.bbl": "by hand\n", "part/p.tex": "part\n", "c.ipynb": notebook(1, "ran")}
    for name, text in mine.items():
        write(repo / name, text)
    at = str(repo / folder) if folder else str(repo)
    branches.switch(LocalShell(), at, "other", "keep", lambda s: None)
    assert (repo / "m.tex").read_text() == TEXT and (repo / "m.bbl").read_text() == "built\n"
    assert branches.switch(LocalShell(), at, "main", "keep", lambda s: None)["back"] == "back"
    assert {name: (repo / name).read_text() for name in mine} == mine


def test_a_sync_an_older_app_left_can_be_stopped(tmp_path):
    """Its note has none of the newer fields."""
    repo, _ = behind(tmp_path)
    cut(repo)
    note = repo / ".git/hpc-hub/sync.json"
    st = json.loads(note.read_text())
    for k in ("join", "yours", "as_came", "bare", "marks", "to_remote", "to_up", "at", "written", "came"):
        st.pop(k, None)
    note.write_text(json.dumps(st))
    assert stop(repo)["stopped"] and (repo / "m.tex").read_text() == TEXT + "mine\n"
    clean(repo)


# Generated: at every wait something else stands where a file was

class Odd:
    """What you put in the paper while a sync waits: a clone, an ignored file, a folder for a file, a link, text only
    staged, a commit. marks: every text of yours; hidden: those in files that git ignores."""

    def __init__(self, rng, repo, me):
        self.rng, self.repo, self.me = rng, repo, me
        self.clones, self.commits, self.marks, self.hidden, self.did = [], [], set(), set(), []

    def place(self) -> str:
        names = [n for n in git(self.repo, "ls-files", "-z").split("\0") if n] + ["k.env", "gen/new.tex", "a/k.env"]
        name = self.rng.choice(names)
        return name.rsplit("/", 1)[0] if "/" in name and self.rng.random() < .3 else name

    def room(self, name):
        """Nothing of a clone is above or below it; what else is there goes, as in a file manager. False if not."""
        path = self.repo / name
        if any((p / ".git").exists() for p in [path, *path.parents] if p != self.repo and self.repo in p.parents) or \
                (path.is_dir() and not path.is_symlink() and any(path.rglob(".git"))):
            return False
        for p in reversed(path.relative_to(self.repo).parents[:-1] if "/" in name else []):
            if (self.repo / p).is_symlink() or (self.repo / p).is_file():
                return False
        self.gone(path)
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        return True

    def gone(self, path):
        """Text you delete yourself is no longer looked for."""
        for p in [path] if path.is_file() else path.rglob("*") if path.is_dir() else []:
            if p.is_file():
                self.marks -= set(MARK.findall(p.read_bytes()))

    def text(self, name) -> bytes:
        """New text for the file, noted."""
        new = self.me.content(name)
        found = set(MARK.findall(new))
        self.marks |= found
        ignored = subprocess.run(["git", "-C", str(self.repo), "check-ignore", "-q", "--no-index", name],
                                 capture_output=True, check=False).returncode == 0
        if ignored and not git(self.repo, "ls-files", "--", name) and \
                not git(self.repo, "ls-tree", "HEAD", "--", name):
            self.hidden |= found
        return new

    def wait(self):
        how = self.rng.choice(["clone", "file", "file", "folder", "link", "staged", "commit", "type", ""])
        name = self.place()
        path = self.repo / name
        self.did.append(f"{how} {name}")
        if (self.repo / ".git/index.lock").exists():
            return
        if how == "clone" and self.room(name):
            clone_at(path)
            self.clones.append(path)
        elif how == "file" and self.room(name):
            write(path, self.text(name))
        elif how == "folder" and self.room(name):
            for inside in ("in.tex", "k.env"):
                write(path / inside, self.text(f"{name}/{inside}"))
        elif how == "link" and self.room(name):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to("nowhere")
        elif how == "type" and path.is_file() and not path.is_symlink():
            path.write_bytes(path.read_bytes() + self.text(name))
        elif how == "staged" and path.is_file() and not path.is_symlink() and \
                not git(self.repo, "ls-files", "-u", "--", name):
            was = path.read_bytes()
            path.write_bytes(was + self.text(name))
            git(self.repo, "add", "--", name, check=False)
            path.write_bytes(was)
            if not git(self.repo, "diff", "--name-only", "--", name):  # git ignores it, so it was never staged
                self.marks -= set(MARK.findall(path.read_bytes()))
                self.marks &= self.all()
        elif how == "commit":  # with its own subject, as a rebase gives it another id
            subject = f"By hand {len(self.did)}-{len(self.commits)}"
            if not subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", subject, "--allow-empty"],
                                  capture_output=True, check=False).returncode:
                self.commits.append(subject)

    def all(self) -> set[bytes]:
        """Your texts in the files, in git's index and branches, in every version and in its copy."""
        data = [p.read_bytes() for p in self.repo.rglob("*") if p.is_file() and not p.is_symlink() and
                (".git" not in p.relative_to(self.repo).parts or "own" in p.relative_to(self.repo).parts)]
        listed = git(self.repo, "rev-list", "--objects", "--branches", "HEAD", "--glob=refs/hpc-hub/saved").split("\n")
        ids = {x.split(" ")[0] for x in listed if x} | {x.split()[1] for x in
                                                       git(self.repo, "ls-files", "-s").splitlines()}
        out = subprocess.run(["git", "-C", str(self.repo), "cat-file", "--batch"], input="\n".join(ids).encode(),
                             capture_output=True, check=True).stdout
        return set(MARK.findall(b"".join(data) + out))

    def check(self, said):
        assert self.marks <= (now := self.all()), f"{said}: {self.marks - now} is nowhere"
        for c in self.clones:
            assert intact(c), f"{said}: {c.name} is not as it was"
        for c in self.commits:
            assert c in subjects(self.repo, "--branches", "HEAD"), f"{said}: {c} is on no branch"


MARK = re.compile(rb"me-\d+-")


@pytest.mark.parametrize("seed", range(FIRST, FIRST + CASES))
def test_whatever_you_put_there_while_it_waits_stays_or_is_kept(tmp_path, seed):
    rng = random.Random(seed)
    files = {n: b"\x89PNG\0" if n.endswith(".png") else TEXT for n in NAMES}
    repo, co = pair(tmp_path, {**files, "k.env": "KEY=\n"})
    write(repo / ".gitignore", "gen/\n*.env\n")
    commit(repo, "Ignore keys")
    git(repo, "push", "-q", "origin", "main")
    git(co, "pull", "-q")
    them, me = Side(rng, co, "them"), Side(rng, repo, "own-")
    for _ in range(rng.randint(1, 4)):
        them.change()
    if rng.random() < .3:
        write(co / ".gitignore", "gen/\n")
    git(co, "add", "-A")
    git(co, "commit", "-qm", "theirs", "--allow-empty")
    git(co, "push", "-q")
    if rng.random() < .5:
        git(repo, "rm", "-q", "--cached", "k.env")
        git(repo, "commit", "-qm", "No key in git")
    for _ in range(rng.choice([0, 1, 1, 2])):
        me.change()
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "mine", "--allow-empty")
    me.who = "me"
    odd = Odd(rng, repo, me)
    for _ in range(rng.randint(0, 2)):
        odd.wait()
    how = rng.choice(["", "", "", "fails", "lost before", "lost after"])
    ssh = Broken(rng.randint(8, 30), how, True) if how else LocalShell()
    push, act, said = rng.random() < .5, "start", [f"seed {seed}: {how} {getattr(ssh, 'at', '')}"]
    for turn in range(12):
        said += [*odd.did, act]
        odd.did.clear()
        try:
            st = sync.load(LocalShell(), str(repo))
            if act == "stop":
                end = sync.stop(LocalShell(), str(repo))
            elif act == "go on" and st and st.get("paused"):
                end = pick(repo, sync.status(LocalShell(), str(repo)), rng.choice(["mine", "theirs"]))
            else:
                end = latest(repo, push, ssh)
        except GitError as e:
            end = {"error": str(e)}
        said.append(json.dumps(end, default=str)[:200])
        odd.check(said)
        for c in odd.clones if "of its own" in end.get("error", "") else []:
            c.rename(tmp_path / f"clone{len(list(tmp_path.iterdir()))}")  # as it says
        odd.clones = [c for c in odd.clones if c.exists()]
        if not sync.load(LocalShell(), str(repo)):
            break
        if rng.random() < .6 and turn < 6:
            odd.wait()
        act = "stop" if rng.random() < .4 or turn > 6 else "go on"
    assert not sync.load(LocalShell(), str(repo)), said
    for v in [v for v in versions(repo) if v["kind"].startswith("Before")][:3]:
        inside = {p: f.read_bytes() for p, f in copy_of(repo, v["hash"]).items()}
        try:
            saved.restore(LocalShell(), str(repo), v["hash"])
        except GitError as e:
            assert "of its own" in str(e) or "ignores" in str(e), f"{said}: {e}"
        else:
            for p, data in inside.items():
                assert (repo / p).read_bytes() == data, f"{said}: {v['kind']} did not bring {p} back"
        odd.check([*said, f"restored {v['kind']}"])
    git(repo, "push", "-q", "-f", "origin", "refs/hpc-hub/saved/*:refs/heads/saved/*", check=False)
    write(repo / "later.tex", "an edit\n")
    saved.save(LocalShell(), str(repo), force=True)
    git(repo, "push", "-q", "-f", "origin", "refs/hpc-hub/saved/*:refs/heads/saved/*", check=False)
    there = subprocess.run(["git", "-C", str(tmp_path / "origin.git"), "cat-file", "--batch", "--batch-all-objects"],
                           stdin=subprocess.DEVNULL, capture_output=True, check=True).stdout
    assert not odd.hidden & set(MARK.findall(there)), f"{said}: an ignored file is on origin"
