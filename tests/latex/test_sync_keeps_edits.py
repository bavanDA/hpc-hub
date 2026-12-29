"""Get the latest, Push and Stop never lose a change that isn't committed yet: after any end (done, an error, a lost
connection, a killed process) it is in the files, or in a saved version the app names and can bring back. Real git
against real repositories: you (jdoe), a co-author (asmith) and a bare "origin"."""

import json
import os
import random
import re
import shutil
import subprocess
import time

import pytest

from hpc_hub.latex import branches, saved, sync
from hpc_hub.latex.git import GitError
from hpc_hub.latex.sync import aside, push
from tests.helpers import LocalShell, on_linux_cluster

pytestmark = on_linux_cluster
CASES = int(os.environ.get("HPCHUB_SYNC_CASES", "24"))  # more of them by hand: HPCHUB_SYNC_CASES=400
FIRST = int(os.environ.get("HPCHUB_SYNC_FIRST", "0"))
PNG = b"\x89PNG\0\x01"
TEXT = "".join(f"line {i}\n" for i in range(1, 13))


def git(repo, *args, check=True) -> str:
    who = "asmith" if repo.name == "co" else "jdoe"
    env = {**os.environ, "GIT_AUTHOR_NAME": who, "GIT_AUTHOR_EMAIL": f"{who}@example.edu", "GIT_COMMITTER_NAME": who,
           "GIT_COMMITTER_EMAIL": f"{who}@example.edu"}
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, errors="surrogateescape",
                         env=env, check=False)
    assert not check or res.returncode == 0, f"git {args}: {res.stderr}"
    return res.stdout


def commit(repo, message="change", push=False) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    if push:
        git(repo, "push", "-q")
    return git(repo, "rev-parse", "HEAD").strip()


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())


def pair(tmp_path, files):
    """Your paper and the co-author's clone of it."""
    repo, origin, co = tmp_path / "paper", tmp_path / "origin.git", tmp_path / "co"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "jdoe")
    git(repo, "config", "user.email", "jdoe@example.edu")
    for name, data in files.items():
        write(repo / name, data)
    commit(repo, "First draft")
    git(repo, "clone", "-q", "--bare", str(repo), str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "fetch", "-q")
    git(repo, "branch", "-q", "--set-upstream-to=origin/main")
    git(repo, "clone", "-q", str(origin), str(co))
    return repo, co


def latest(repo, push=False, ssh=None, **kw):
    return sync.start(ssh or LocalShell(), str(repo), push, lambda s: None, **kw)


def versions(repo) -> list[dict]:
    return saved.versions(LocalShell(), str(repo), "main")


def named(repo, kind) -> str:
    return next(v["hash"] for v in versions(repo) if v["kind"] == kind)


def pick(repo, paused, take) -> dict:
    """Settle every spot one way, then go on."""
    for path in {s["path"] for s in paused["spots"]}:
        n = sum(s["path"] == path for s in paused["spots"])
        sync.settle(LocalShell(), str(repo), path, [{"take": take}] * n)
    return sync.go_on(LocalShell(), str(repo), lambda s: None)


def clean(repo):
    """No sync under way, and git is in the middle of nothing."""
    assert sync.load(LocalShell(), str(repo)) is None
    assert git(repo, "branch", "--show-current").strip() and not (repo / ".git/rebase-merge").exists()
    assert git(repo, "for-each-ref", "refs/worktree") == ""
    assert not list((repo / ".git").glob("hpc-hub-tmp*"))


# A file the co-author deleted, renamed or replaced

@pytest.mark.parametrize("how", ["deleted", "renamed"])
def test_a_file_gone_on_the_other_side_keeps_your_edits_to_every_file(tmp_path, how):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "s1.tex": TEXT, "s2.tex": TEXT})
    git(co, "rm", "-q", "s2.tex") if how == "deleted" else git(co, "mv", "s2.tex", "part2.tex")
    commit(co, push=True)
    for name in ("m.tex", "s1.tex", "s2.tex"):
        write(repo / name, TEXT + f"mine in {name}\n")
    end = latest(repo)
    assert (repo / "m.tex").read_text() == TEXT + "mine in m.tex\n"
    assert (repo / "s1.tex").read_text() == TEXT + "mine in s1.tex\n"
    if how == "renamed":  # your edit goes with the file
        assert end["done"] and end["back"] == 3 and end["kept"] == 0
        assert (repo / "part2.tex").read_text() == TEXT + "mine in s2.tex\n" and not (repo / "s2.tex").exists()
        return
    [spot] = end["spots"]
    assert spot["path"] == "s2.tex" and spot["whole"]["theirs"]["is"] == "deleted" and "mine in s2.tex" in spot["mine"]
    with pytest.raises(GitError, match="Settle every spot"):
        sync.go_on(LocalShell(), str(repo), lambda s: None)
    assert pick(repo, end, "mine")["done"]
    assert (repo / "s2.tex").read_text() == TEXT + "mine in s2.tex\n"
    clean(repo)


@pytest.mark.parametrize("take", ["mine", "theirs", "stop"])
def test_a_figure_both_changed_is_asked_about(tmp_path, take):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "f.png": PNG + b"base"})
    write(co / "f.png", PNG + b"theirs")
    commit(co, push=True)
    write(repo / "f.png", PNG + b"mine")
    write(repo / "m.tex", TEXT + "mine\n")
    end = latest(repo)
    [spot] = end["spots"]
    assert spot["path"] == "f.png" and spot["whole"]["mine"]["is"] == spot["whole"]["theirs"]["is"] == "binary"
    assert (repo / "m.tex").read_text() == TEXT + "mine\n"
    if take == "stop":
        assert sync.stop(LocalShell(), str(repo))["kept"]
    else:
        assert pick(repo, end, take)["done"]
    assert (repo / "f.png").read_bytes() == PNG + (b"mine" if take == "mine" else b"theirs")
    saved.restore(LocalShell(), str(repo), named(repo, "Before getting the latest"))
    assert (repo / "f.png").read_bytes() == PNG + b"mine"
    clean(repo)


# A new file of yours that the co-author pushed too

def test_a_new_file_of_yours_that_came_in_too(tmp_path):
    """git refuses the pull for a new file."""
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    name = "fig.tex"
    write(co / name, "theirs\n")
    commit(co, push=True)
    write(repo / name, "mine\n")
    write(repo / "m.tex", TEXT + "mine\n")
    paused = latest(repo)
    assert (repo / "m.tex").read_text() == TEXT + "mine\n"
    [spot] = paused["spots"]
    assert (spot["path"], spot["mine"], spot["theirs"]) == (name, ["mine"], ["theirs"])
    assert sync.stop(LocalShell(), str(repo))["kept"]
    assert (repo / name).read_text() == "theirs\n"
    saved.restore(LocalShell(), str(repo), named(repo, "Before getting the latest"))
    assert (repo / name).read_text() == "mine\n"
    clean(repo)


def test_the_same_new_file_on_both_sides_is_no_question(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    write(co / "fig.tex", "same\n")
    commit(co, push=True)
    write(repo / "fig.tex", "same\n")
    assert latest(repo)["done"] and (repo / "fig.tex").read_text() == "same\n"
    assert git(repo, "status", "--porcelain") == ""


# What you write between an error and Stop

def failing(match, code=1, run_it=False):
    """A cluster where the command that matches fails (the first time), or loses the connection once it ran."""
    class Shell(LocalShell):
        hits = 0

        def argv(self, command, tty=False):
            if re.search(match, command) and not self.hits:
                self.hits += 1
                then = f"({command}) >/dev/null 2>&1; " if run_it else ""
                return ["bash", "-c", f"{then}echo 'fatal: it broke' >&2; exit {code}"]
            return super().argv(command)
    return Shell()


def test_an_error_puts_everything_back_and_stop_keeps_what_was_written_after(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "m.tex", TEXT + "mine\n")
    with pytest.raises(GitError, match="Could not get the latest: it broke"):
        latest(repo, ssh=failing("merge -q --ff-only"))
    assert (repo / "m.tex").read_text() == TEXT + "mine\n"
    clean(repo)
    write(repo / "m.tex", TEXT + "mine\nwritten after\n")
    sync.stop(LocalShell(), str(repo))
    assert (repo / "m.tex").read_text() == TEXT + "mine\nwritten after\n"


@pytest.mark.parametrize("ran", [False, True])
def test_stop_after_a_lost_connection_keeps_what_was_written_since(tmp_path, ran):
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "m.tex", TEXT + "mine\n")
    with pytest.raises(GitError, match="Your changes are safe"):
        latest(repo, ssh=failing("merge -q --ff-only", 255, ran))
    assert sync.status(LocalShell(), str(repo))["cut"]
    write(repo / "m.tex", "written after\n")
    end = sync.stop(LocalShell(), str(repo))
    assert (repo / "m.tex").read_text() == TEXT + "mine\n"
    assert git(repo, "show", f"{named(repo, end['written'])}:m.tex") == "written after\n"
    clean(repo)


def test_a_cut_off_pull_goes_on(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "m.tex", TEXT + "mine\n")
    with pytest.raises(GitError):
        latest(repo, ssh=failing("merge -q --ff-only", 255))
    assert sync.go_on(LocalShell(), str(repo), lambda s: None)["done"]
    assert (repo / "m.tex").read_text() == "theirs\n" + TEXT + "mine\n"
    clean(repo)


def test_a_file_that_cannot_be_read_stops_it_before_a_file_is_touched(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root reads every file")
    repo, co = pair(tmp_path, {"m.tex": TEXT, "s.tex": TEXT})
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "m.tex", TEXT + "mine\n")
    write(repo / "s.tex", TEXT + "mine\n")
    (repo / "s.tex").chmod(0)
    with pytest.raises(GitError):
        latest(repo)
    (repo / "s.tex").chmod(0o644)
    assert (repo / "m.tex").read_text() == (repo / "s.tex").read_text() == TEXT + "mine\n"
    clean(repo)


# Your commit and a file that the co-author deleted

@pytest.mark.parametrize("take", ["mine", "theirs"])
def test_your_commit_to_a_deleted_file_is_asked_about(tmp_path, take):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "old.tex": TEXT})
    git(co, "rm", "-q", "old.tex")
    commit(co, push=True)
    write(repo / "old.tex", TEXT + "mine\n")
    write(repo / "b.tex", "with it\n")
    commit(repo, "Mine")
    paused = latest(repo, push=True)
    [spot] = paused["spots"]
    assert spot["path"] == "old.tex" and spot["whole"]["theirs"]["is"] == "deleted"
    assert spot["mine_commit"]["subject"] == "Mine"
    end = pick(repo, paused, take)
    assert end["done"] and end["pushed"] == 1
    there = git(repo, "ls-tree", "--name-only", "origin/main").split()
    assert "b.tex" in there and ("old.tex" in there) == (take == "mine")
    clean(repo)


def test_your_commit_to_a_figure_they_changed_is_asked_about(tmp_path):
    repo, co = pair(tmp_path, {"f.png": PNG})
    write(co / "f.png", PNG + b"theirs")
    commit(co, push=True)
    write(repo / "f.png", PNG + b"mine")
    commit(repo, "Mine")
    paused = latest(repo, push=True)
    assert [s["whole"]["mine"]["is"] for s in paused["spots"]] == ["binary"]
    assert pick(repo, paused, "mine")["pushed"] == 1 and (repo / "f.png").read_bytes() == PNG + b"mine"


def test_a_spot_settled_in_the_editor_counts(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": "a\n"})
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "m.tex", "mine\n")
    commit(repo, "Mine")
    assert len(latest(repo, push=True)["spots"]) == 1
    write(repo / "m.tex", "theirs and mine\n")
    assert sync.status(LocalShell(), str(repo))["spots"] == []
    assert sync.go_on(LocalShell(), str(repo), lambda s: None)["pushed"] == 1
    assert git(repo, "show", "origin/main:m.tex") == "theirs and mine\n"


@pytest.mark.parametrize("end", ["\n", "\r\n"])
def test_settling_a_file_that_is_not_utf8_keeps_its_bytes(tmp_path, end):
    nl = end.encode()
    repo, co = pair(tmp_path, {"m.tex": b"caf\xe9" + nl + b"a" + nl})
    write(co / "m.tex", b"caf\xe9" + nl + b"theirs" + nl)
    commit(co, push=True)
    write(repo / "m.tex", b"caf\xe9" + nl + b"mine" + nl)
    paused = latest(repo)
    assert pick(repo, paused, "mine")["done"]
    assert (repo / "m.tex").read_bytes() == b"caf\xe9" + nl + b"mine" + nl


# Build files that are in git

@pytest.mark.parametrize("ahead", [False, True])
def test_a_build_file_in_git_that_a_build_changed(tmp_path, ahead):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "m.bbl": "old\n"})
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    if ahead:
        write(repo / "x.tex", "x\n")
        commit(repo, "x")
    write(repo / "m.bbl", "new\n")
    assert latest(repo)["done"]
    assert (repo / "m.bbl").read_text() == "new\n" and (repo / "m.tex").read_text() == "theirs\n" + TEXT
    write(repo / "m.bbl", "newer\n")
    saved.restore(LocalShell(), str(repo), named(repo, "Before getting the latest"))
    assert (repo / "m.bbl").read_text() == "new\n"
    assert git(repo, "show", f"{named(repo, 'Before restoring')}:m.bbl") == "newer\n"


# Where a push goes

def test_a_branch_that_follows_another_name_asks_where_to_push(tmp_path):
    repo, _ = pair(tmp_path, {"m.tex": TEXT})
    first = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "switch", "-q", "-c", "work", "--track", "origin/main")
    write(repo / "m.tex", TEXT + "mine\n")
    mine = commit(repo, "Mine")
    with pytest.raises(GitError) as e:
        latest(repo, push=True)
    assert e.value.kind == "push-where" and e.value.details == {"branch": "work", "target": "main", "remote": "origin"}
    assert git(repo, "ls-remote", "origin").count(mine) == 0
    assert latest(repo, push=True, to="own")["pushed"] == 1
    there = dict(reversed(x.split("\t")) for x in git(repo, "ls-remote", "origin").splitlines())
    assert there["refs/heads/work"] == mine and there["refs/heads/main"] == first
    assert git(repo, "rev-parse", "--abbrev-ref", "@{u}").strip() == "origin/work"  # not asked again
    write(repo / "m.tex", TEXT + "more\n")
    commit(repo, "More")
    assert latest(repo, push=True)["pushed"] == 1


def test_pushing_to_the_branch_it_follows_is_remembered(tmp_path):
    repo, _ = pair(tmp_path, {"m.tex": TEXT})
    git(repo, "switch", "-q", "-c", "work", "--track", "origin/main")
    for n, to in enumerate(("upstream", "")):
        write(repo / "m.tex", TEXT + f"mine {n}\n")
        mine = commit(repo, "Mine")
        assert latest(repo, push=True, to=to)["pushed"] == 1
        assert git(repo, "ls-remote", "origin", "refs/heads/main").split()[0] == mine
    assert "refs/heads/work" not in git(repo, "ls-remote", "origin")
    assert git(repo, "status", "-sb").splitlines()[0] == "## work...origin/main"


def test_a_refused_push_with_a_spot_says_so_and_ends_with_the_error(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": "a\n"})
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "x.tex", "x\n")
    commit(repo, "x")
    write(repo / "m.tex", "mine\n")
    hook = tmp_path / "origin.git/hooks/pre-receive"
    hook.write_text("#!/bin/sh\necho no pushes today >&2\nexit 1\n")
    hook.chmod(0o755)
    paused = latest(repo, push=True)
    assert len(paused["spots"]) == 1 and paused["push_error"].startswith("Nothing was pushed")
    with pytest.raises(GitError, match="Nothing was pushed: .*Your changes are back"):
        pick(repo, paused, "mine")
    assert (repo / "m.tex").read_text() == "mine\n"
    clean(repo)


# What you do in a terminal while a sync waits

def cut(repo, push=False, ran=False, at="merge -q --ff-only|rebase -q"):
    """A sync whose connection broke at a command."""
    with pytest.raises(GitError, match="The connection broke"):
        latest(repo, push, failing(at, 255, ran))


def go_on(repo):
    return sync.go_on(LocalShell(), str(repo), lambda s: None)


def subjects(repo, *args) -> list[str]:
    return git(repo, "log", "--format=%s", *args).splitlines()


def behind(tmp_path, own=False):
    """One commit of the co-author to get, an edit of yours in m.tex, and with own a commit of yours."""
    repo, co = pair(tmp_path, {"m.tex": TEXT, "b.tex": TEXT})
    write(co / "b.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    if own:
        write(repo / "own.tex", "own\n")
        commit(repo, "Own")
    write(repo / "m.tex", TEXT + "mine\n")
    return repo, co


def let_go(repo, how):
    """The sync ended without a change to git or the files; what it said."""
    files = {p.name: p.read_bytes() for p in repo.glob("*.tex")}
    head, branch = git(repo, "rev-parse", "HEAD"), git(repo, "branch", "--show-current")
    if how == "stop":
        said = sync.stop(LocalShell(), str(repo))["said"]
    else:
        with pytest.raises(GitError) as e:
            latest(repo) if how == "again" else go_on(repo)
        said = str(e.value)
    assert "only it moved the branch" in said
    assert (git(repo, "rev-parse", "HEAD"), git(repo, "branch", "--show-current")) == (head, branch)
    assert {p.name: p.read_bytes() for p in repo.glob("*.tex")} == files
    assert sync.load(LocalShell(), str(repo)) is None and git(repo, "for-each-ref", "refs/worktree") == ""
    return said


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("ran", [False, True])
@pytest.mark.parametrize("how", ["stop", "again", "continue"])
def test_a_commit_made_while_a_cut_off_pull_waits_stays(tmp_path, how, ran, own):
    repo, _ = behind(tmp_path, own)
    cut(repo, ran=ran)
    write(repo / "later.tex", "later\n")
    commit(repo, "Later")
    said = let_go(repo, how)
    assert subjects(repo)[0] == "Later"
    version = re.search('of main, as "(.*)"', said)[1]
    saved.restore(LocalShell(), str(repo), named(repo, version))
    assert (repo / "m.tex").read_text() == TEXT + "mine\n"
    assert latest(repo)["done"]  # and the next one works


def test_a_commit_made_while_a_cut_off_push_waits_stays_and_is_not_pushed(tmp_path):
    for n, how in enumerate(("stop", "continue")):
        repo, _ = behind(tmp_path / str(n), own=True)
        cut(repo, push=True, at="push -q")
        write(repo / "later.tex", "later\n")
        commit(repo, "Later")
        if how == "stop":
            let_go(repo, how)
        else:
            end = go_on(repo)
            assert end["pushed"] == 1 and (repo / "m.tex").read_text() == TEXT + "mine\n"
        assert subjects(repo)[0] == "Later"
        assert "Later" not in subjects(repo, "origin/main")


@pytest.mark.parametrize("how", ["stop", "again", "continue"])
def test_only_the_branch_the_push_began_on_is_pushed(tmp_path, how):
    repo, _ = behind(tmp_path, own=True)
    cut(repo, push=True, at="push -q")
    git(repo, "switch", "-q", "-c", "draft")
    write(repo / "secret.tex", "not for main\n")
    commit(repo, "Draft")
    there = git(repo, "ls-remote", "origin")
    let_go(repo, how)
    assert git(repo, "ls-remote", "origin") == there


def clash(tmp_path):
    """A push paused in git's rebase, on a spot in your commit, with an edit put aside."""
    repo, co = pair(tmp_path, {"m.tex": "a\n", "b.tex": TEXT})
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "m.tex", "mine\n")
    commit(repo, "Mine")
    write(repo / "b.tex", TEXT + "open\n")
    assert len(latest(repo, push=True)["spots"]) == 1
    return repo


def test_commits_after_you_finished_the_rebase_yourself_stay(tmp_path):
    repo = clash(tmp_path)
    write(repo / "m.tex", "both\n")
    git(repo, "add", "-A")
    git(repo, "-c", "core.editor=true", "rebase", "--continue")
    write(repo / "later.tex", "later\n")
    commit(repo, "Later")
    let_go(repo, "stop")
    assert subjects(repo)[:2] == ["Later", "Mine"]


def test_a_commit_made_inside_the_rebase_stays(tmp_path):
    repo = clash(tmp_path)
    write(repo / "m.tex", "both\n")
    made = commit(repo, "By hand")
    let_go(repo, "stop")
    assert git(repo, "rev-parse", "HEAD").strip() == made


@pytest.mark.parametrize("how", ["stop", "continue"])
def test_a_rebase_you_took_back_yourself(tmp_path, how):
    repo = clash(tmp_path)
    git(repo, "rebase", "--abort")
    if how == "stop":
        assert not sync.stop(LocalShell(), str(repo))["said"]
        assert (repo / "b.tex").read_text() == TEXT + "open\n"
        clean(repo)
    else:
        assert len(go_on(repo)["spots"]) == 1  # from the start again


def test_a_rebase_of_your_own_is_left_alone(tmp_path):
    repo, _ = behind(tmp_path)
    cut(repo)
    write(repo / "m.tex", "x\n" + TEXT)
    commit(repo, "A")
    git(repo, "switch", "-q", "-c", "side", "HEAD~1")
    write(repo / "m.tex", "y\n" + TEXT)
    commit(repo, "B")
    git(repo, "rebase", "main", check=False)
    write(repo / "m.tex", "by hand\n")
    let_go(repo, "stop")
    assert (repo / ".git/rebase-merge").exists() and subjects(repo, "main")[0] == "A"


def test_a_spot_is_not_settled_on_another_branch(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": "a\n"})
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "m.tex", "mine\n")
    assert len(latest(repo)["spots"]) == 1
    text = (repo / "m.tex").read_text()
    git(repo, "switch", "-q", "-c", "draft")
    with pytest.raises(GitError, match="only it moved the branch"):
        sync.settle(LocalShell(), str(repo), "m.tex", [{"take": "mine"}])
    assert (repo / "m.tex").read_text() == text


def test_a_spot_whose_file_changed_since_is_not_written_over(tmp_path, monkeypatch):
    repo, co = pair(tmp_path, {"m.tex": "a\n"})
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "m.tex", "mine\n")
    paused = latest(repo)
    read = push.remote_fs.read_bytes

    def slow(ssh, path, *args):
        was = read(ssh, path, *args)
        (repo / "m.tex").write_bytes(was + b"typed just now\n")
        return was
    now = sync.status(LocalShell(), str(repo))
    monkeypatch.setattr(push, "status", lambda *a: now)
    monkeypatch.setattr(push.remote_fs, "read_bytes", slow)
    with pytest.raises(GitError, match="keeps changing"):
        pick(repo, paused, "mine")
    assert (repo / "m.tex").read_text().endswith("typed just now\n")


@pytest.mark.parametrize("ran", [False, True])
@pytest.mark.parametrize("how", ["again", "continue"])
def test_text_typed_after_the_error_is_named(tmp_path, how, ran):
    repo, _ = behind(tmp_path)
    cut(repo, ran=ran)
    write(repo / "m.tex", (repo / "m.tex").read_text() + "typed since\n")
    end = latest(repo) if how == "again" else go_on(repo)
    assert end["done"] and end["written"] == "Before stopping"
    assert "typed since" in git(repo, "show", f"{named(repo, end['written'])}:m.tex")


def test_an_error_names_the_text_typed_since_too(tmp_path):
    repo, _ = behind(tmp_path)
    cut(repo)
    write(repo / "m.tex", "typed since\n")
    git(repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    with pytest.raises(GitError, match='no file now is in Saved versions, as "Before stopping". Could not reach'):
        latest(repo)
    assert (repo / "m.tex").read_text() == TEXT + "mine\n"


@pytest.mark.parametrize("own", [False, True])
def test_files_that_keep_changing_stay_as_they_are(tmp_path, monkeypatch, own):
    repo, _ = behind(tmp_path, own)

    class Typing(LocalShell):
        n = 0
    ssh, feed = Typing(), aside.feed

    def typing(ssh, script, *args, **kw):
        if script in (aside.PUT, aside.CLEAR):
            ssh.n += 1
            with open(repo / "m.tex", "a", encoding="utf-8") as f:
                f.write(f"typed {ssh.n}\n")
        return feed(ssh, script, *args, **kw)
    monkeypatch.setattr(aside, "feed", typing)
    with pytest.raises(GitError, match="keeps changing"):
        latest(repo, ssh=ssh)
    assert ssh.n >= 3
    assert (repo / "m.tex").read_text() == TEXT + "mine\n" + "".join(f"typed {n}\n" for n in range(1, ssh.n + 1))
    clean(repo)


# Another git at work

@pytest.mark.parametrize("age", [0, 300])
def test_the_lock_of_a_commit_with_its_editor_open_stays(tmp_path, age):
    repo, _ = behind(tmp_path)
    done, editor = tmp_path / "done", tmp_path / "editor.sh"
    editor.write_text(f'#!/bin/sh\nwhile [ ! -e "{done}" ]; do sleep 0.1; done\necho "My commit" > "$1"\n')
    editor.chmod(0o755)
    lock = repo / ".git/index.lock"
    env = {**os.environ, "GIT_EDITOR": str(editor)}
    with subprocess.Popen(["git", "-C", str(repo), "commit", "-qa"], env=env) as p:
        try:
            for _ in range(200):
                if lock.exists():
                    break
                time.sleep(0.05)
            os.utime(lock, (time.time() - age,) * 2)
            with pytest.raises(GitError, match="index.lock is there"):
                latest(repo)
            assert lock.exists()
        finally:
            done.write_text("")
    assert p.returncode == 0 and subjects(repo)[0] == "My commit"
    assert sync.load(LocalShell(), str(repo)) is None
    assert git(repo, "status", "--porcelain") == "" and "mine" in (repo / "m.tex").read_text()


@pytest.mark.parametrize(("disk", "git_runs", "goes"), [("xfs", False, True), ("xfs", True, False),
                                                        ("nfs", False, False), ("gpfs", False, False)])
def test_an_old_lock_goes_only_when_no_git_can_hold_it(tmp_path, disk, git_runs, goes):
    repo, _ = behind(tmp_path)
    lock = repo / ".git/index.lock"
    lock.write_text("")
    os.utime(lock, (1, 1))
    running = "bash" + ("\\ngit" if git_runs else "")

    class Cluster(LocalShell):
        def argv(self, command, tty=False):  # its disk and its programs
            fake = (f'stat() {{ if [ "$1" = -f ]; then echo {disk}; else command stat "$@"; fi; }}; '
                    f'ps() {{ if [ "$1" = -p ]; then echo systemd; else printf "{running}\\n"; fi; }}; '
                    "export -f stat ps; ")
            return super().argv(fake + command)
        node_argv = argv
    if goes:
        assert latest(repo, ssh=Cluster())["done"]
    else:
        with pytest.raises(GitError, match="index.lock is there"):
            latest(repo, ssh=Cluster())
    assert lock.exists() != goes
    assert (repo / "m.tex").read_text() == TEXT + "mine\n"


# Text that is only staged

@pytest.mark.parametrize("how", ["incoming", "own commit", "new file"])
def test_text_only_staged_is_kept_when_the_files_are_as_committed(tmp_path, how):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "b.tex": TEXT})
    write(co / ("m.tex" if how == "incoming" else "b.tex"), "theirs\n" + TEXT)
    commit(co, push=True)
    if how == "own commit":
        write(repo / "x.tex", "x\n")
        commit(repo, "x")
    name = "new.tex" if how == "new file" else "m.tex"
    write(repo / name, TEXT + "only staged\n")
    git(repo, "add", name)
    write(repo / name, TEXT)
    if how == "new file":
        (repo / name).unlink()
    end = latest(repo)
    assert end["done"] and end["written"] == "Before getting the latest (staged)"
    assert "only staged" in git(repo, "show", f"{named(repo, end['written'])}:{name}")
    clean(repo)


# A git repository inside the paper

@pytest.mark.parametrize("comes", ["template", "template/main.tex", "template/deep/x.tex"])
@pytest.mark.parametrize("own", [False, True])
def test_a_repository_inside_the_paper_is_never_touched(tmp_path, comes, own):
    repo, co = behind(tmp_path, own)
    write(co / comes, "theirs\n")
    commit(co, push=True)
    inner = repo / "template"
    write(inner / "main.tex", "one\n")
    git(inner, "init", "-q")
    git(inner, "config", "user.name", "jdoe")
    commit(inner, "Inner")
    write(inner / "main.tex", "not committed\n")
    with pytest.raises(GitError, match="template, which is a git repository of its own"):
        latest(repo)
    assert (inner / "main.tex").read_text() == "not committed\n" and subjects(inner) == ["Inner"]
    assert (repo / "m.tex").read_text() == TEXT + "mine\n"
    clean(repo)
    git(repo, "fetch", "-q")
    with pytest.raises(GitError, match="template, which is a git repository of its own"):
        saved.restore(LocalShell(), str(repo), git(repo, "rev-parse", "origin/main").strip())  # nor by a restore
    assert (inner / "main.tex").read_text() == "not committed\n" and subjects(inner) == ["Inner"]


# What the paper's own settings and history ask for

def test_edits_in_a_submodule_stay(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "b.tex": TEXT})
    inner = tmp_path / "inner"
    inner.mkdir()
    git(inner, "init", "-q")
    write(inner / "s.tex", "one\n")
    git(inner, "add", "-A")
    git(inner, "commit", "-qm", "Inner")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "sub")
    commit(repo, "Sub", push=True)
    git(co, "pull", "-q")
    write(co / "b.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    git(repo, "config", "submodule.recurse", "true")
    write(repo / "sub/s.tex", "mine\n")
    write(repo / "m.tex", TEXT + "mine\n")
    assert latest(repo)["done"] and (repo / "m.tex").read_text() == TEXT + "mine\n"
    assert (repo / "sub/s.tex").read_text() == "mine\n"
    git(repo, "branch", "other")
    branches.switch(LocalShell(), str(repo), "other", "keep", lambda s: None)
    assert (repo / "sub/s.tex").read_text() == "mine\n"


def merged(tmp_path, mine=TEXT + "written in the merge\n", theirs=None):
    """A merge of yours that isn't pushed yet, with text of its own, and an edit; the co-author pushed too."""
    repo, co = pair(tmp_path, {"m.tex": TEXT, "b.tex": TEXT})
    git(repo, "switch", "-q", "-c", "part")
    write(repo / "part.tex", "part\n")
    commit(repo, "Part")
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "--no-commit", "part")
    write(repo / "m.tex", mine)
    head = commit(repo, "Merge part")
    write(co / "m.tex" if theirs else co / "b.tex", theirs or "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "part.tex", "part\nopen\n")
    return repo, head


def test_text_written_in_a_merge_is_pushed_with_it(tmp_path):
    repo, head = merged(tmp_path)
    assert latest(repo, push=True)["done"]
    assert git(repo, "show", "origin/main:m.tex") == TEXT + "written in the merge\n"
    assert git(repo, "show", "origin/main:b.tex") == "theirs\n" + TEXT
    assert head in git(repo, "rev-list", "origin/main").split()  # the commits stay the ones you made
    assert (repo / "part.tex").read_text() == "part\nopen\n"
    clean(repo)


@pytest.mark.parametrize("take", ["mine", "theirs", "both", "stop", "by hand", "cut"])
def test_a_clash_with_a_merge_of_yours(tmp_path, take):
    repo, head = merged(tmp_path, "mine\n" + TEXT, "theirs\n" + TEXT)
    paused = latest(repo, push=True)
    [spot] = paused["spots"]
    assert (spot["mine"], spot["theirs"]) == (["mine"], ["theirs"])
    if take == "stop":
        end = sync.stop(LocalShell(), str(repo))
        assert end["stopped"] and not end["said"] and git(repo, "rev-parse", "HEAD").strip() == head
        assert (repo / "m.tex").read_text() == "mine\n" + TEXT
    elif take == "by hand":
        write(repo / "m.tex", "by hand\n" + TEXT)
        git(repo, "commit", "-qam", "Mine")
        assert go_on(repo)["pushed"] and git(repo, "show", "origin/main:m.tex") == "by hand\n" + TEXT
    elif take == "cut":
        sync.settle(LocalShell(), str(repo), "m.tex", [{"take": "mine"}])
        with pytest.raises(GitError, match="The connection broke"):
            sync.go_on(failing("commit -q --no-edit", 255, True), str(repo), lambda s: None)
        assert sync.stop(LocalShell(), str(repo))["said"] == ""
        assert git(repo, "rev-parse", "HEAD").strip() == head
    else:
        assert pick(repo, paused, take)["pushed"]
        top = {"both": "mine\ntheirs\n"}.get(take, take + "\n")
        assert git(repo, "show", "origin/main:m.tex") == top + TEXT
    assert (repo / "part.tex").read_text() == "part\nopen\n"
    clean(repo)


@pytest.mark.parametrize("take", ["mine", "theirs"])
def test_a_merge_of_yours_and_a_file_they_deleted(tmp_path, take):
    repo, _ = merged(tmp_path, "mine\n" + TEXT)
    co = tmp_path / "co"
    git(co, "rm", "-q", "m.tex")
    commit(co, push=True)
    paused = latest(repo, push=True)
    [spot] = paused["spots"]
    assert spot["whole"]["theirs"]["is"] == "deleted" and spot["whole"]["mine"]["is"] == "text"
    assert pick(repo, paused, take)["pushed"]
    assert ("m.tex" in git(repo, "ls-tree", "--name-only", "origin/main").split()) == (take == "mine")


@pytest.mark.parametrize("key", ["branch.main.pushRemote", "remote.pushDefault"])
def test_a_push_goes_to_the_remote_you_set_for_it(tmp_path, key):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "b.tex": TEXT})
    fork = tmp_path / "fork.git"
    git(repo, "clone", "-q", "--bare", str(repo), str(fork))
    git(repo, "remote", "add", "fork", str(fork))
    git(repo, "config", key, "fork")
    there = git(repo, "ls-remote", "origin")
    write(repo / "m.tex", TEXT + "mine\n")
    first = commit(repo, "Mine")
    assert latest(repo, push=True)["pushed"] == 1
    assert git(repo, "ls-remote", "origin") == there
    assert git(repo, "ls-remote", "fork", "refs/heads/main").split()[0] == first
    assert latest(repo, push=True)["pushed"] == 0  # they are there already
    write(co / "b.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "m.tex", TEXT + "mine\nmore\n")
    commit(repo, "More")
    assert latest(repo, push=True)["pushed"] >= 1  # what the fork has stays as it is, so the push isn't refused
    assert first in git(repo, "rev-list", "fork/main").split()
    assert git(repo, "show", "fork/main:b.tex") == "theirs\n" + TEXT
    assert git(repo, "rev-parse", "--abbrev-ref", "@{u}").strip() == "origin/main"
    git(co, "commit", "-qm", "Only there", "--allow-empty")
    git(co, "push", "-q", "-f", str(fork), "main")  # the fork moved on without you
    write(repo / "m.tex", TEXT + "again\n")
    commit(repo, "Again")
    with pytest.raises(GitError, match=r"Nothing was pushed: \[rejected\]"):
        latest(repo, push=True)


@pytest.mark.parametrize("line", ["=======", "=========", "<<<<<<< a", ">>>>>>> b", "||||||| c", "=======\r"])
@pytest.mark.parametrize("how", ["open edit", "commit", "merge"])
@pytest.mark.parametrize("take", ["mine", "theirs"])
def test_lines_that_look_like_git_marks_are_text(tmp_path, line, how, take):
    theirs, mine = f"Title one\n{line}\ntheirs\n", f"My title\n{line}\nmine\n"
    if how == "merge":
        repo, _ = merged(tmp_path, mine + TEXT, theirs + TEXT)
    else:
        repo, co = pair(tmp_path, {"m.tex": "one\n" + TEXT})
        write(co / "m.tex", theirs + TEXT)
        commit(co, push=True)
        write(repo / "m.tex", mine + TEXT)
        if how == "commit":
            commit(repo, "Mine")
    end = latest(repo)
    assert end["spots"]
    end = pick(repo, end, take)
    assert end["done"]
    assert (repo / "m.tex").read_bytes().decode() == (theirs if take == "theirs" else mine) + TEXT


def test_a_folder_that_is_a_link_to_somewhere_else(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    out = tmp_path / "scratch"
    write(out / "tab.tex", "outside\n")
    (repo / "gen").symlink_to(out)
    write(co / "gen/tab.tex", "theirs\n")
    commit(co, push=True)
    write(repo / "m.tex", TEXT + "mine\n")
    end = latest(repo)
    if "spots" in end:
        end = pick(repo, end, "theirs")
    assert end["done"] and (repo / "gen/tab.tex").read_text() == "theirs\n"
    assert (out / "tab.tex").read_text() == "outside\n" and (repo / "m.tex").read_text() == TEXT + "mine\n"
    assert git(repo, "ls-tree", named(repo, "Before getting the latest"), "gen").startswith("120000")


def test_an_edit_in_a_folder_they_made_a_link(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "a/s.tex": TEXT})
    out = tmp_path / "outside"
    write(out / "s.tex", "outside\n")
    shutil.rmtree(co / "a")
    (co / "a").symlink_to(out)
    commit(co, push=True)
    write(repo / "a/s.tex", TEXT + "mine\n")
    paused = latest(repo)
    with pytest.raises(GitError, match="a is a link now"):
        pick(repo, paused, "mine")
    assert pick(repo, paused, "theirs")["done"]
    assert (out / "s.tex").read_text() == "outside\n" and (repo / "a").is_symlink()


def test_two_worktrees_of_a_paper_do_not_end_each_other(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": "a\n"})
    write(co / "m.tex", "theirs\n")
    commit(co, push=True)
    other = tmp_path / "second"
    git(repo, "worktree", "add", "-q", "-b", "second", str(other), "origin/main")
    write(repo / "m.tex", "mine\n")
    write(other / "m.tex", "other\n")
    paused = latest(repo)
    assert paused["spots"] and latest(other)["spots"]
    sync.stop(LocalShell(), str(other))
    assert git(repo, "for-each-ref", "refs/worktree") != ""
    assert pick(repo, paused, "mine")["done"] and (repo / "m.tex").read_text() == "mine\n"


@pytest.mark.parametrize("change", ["yours", "theirs", "both"])
def test_text_that_a_git_filter_leaves_out_is_kept(tmp_path, change):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "nb.txt": "code\n", ".gitattributes": "nb.txt filter=strip\n"})
    write(co / "m.tex", "theirs\n" + TEXT)
    if change != "yours":
        write(co / "nb.txt", "theirs\ncode\n")
    commit(co, push=True)
    git(repo, "config", "filter.strip.clean", "grep -v OUTPUT")
    git(repo, "config", "filter.strip.smudge", "cat")
    text = ("code\nmore\n" if change != "theirs" else "code\n") + "OUTPUT of a long run\n"
    write(repo / "nb.txt", text)
    end = latest(repo)
    if "spots" in end:
        end = pick(repo, end, "mine")
    assert bool(end["written"]) == (change != "yours")  # what came in took its place: said
    if change == "yours":
        assert (repo / "nb.txt").read_text() == text
    saved.restore(LocalShell(), str(repo), named(repo, "Before getting the latest"))
    assert (repo / "nb.txt").read_text() == text


@pytest.mark.parametrize(("old", "new"), [("main", "main/two"), ("main/two", "main")])
def test_a_renamed_branch_keeps_its_versions(tmp_path, old, new):
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    if old != "main":
        git(repo, "branch", "-m", "main", old)
    write(repo / "m.tex", TEXT + "kept\n")
    kept = saved.save(LocalShell(), str(repo), force=True)["saved"]
    git(repo, "branch", "-m", old, new)
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    assert latest(repo)["done"] and (repo / "m.tex").read_text() == "theirs\n" + TEXT + "kept\n"
    assert kept in [v["hash"] for v in saved.versions(LocalShell(), str(repo), new)]


# Generated: both sides change files at random, the sync ends in every way

NAMES = ["m.tex", "s1.tex", "a/s2.tex", "a/b/s3.tex", "f.png", "m.bbl", "it's \"odd\" é.tex", "-dash.tex", "win.tex"]
NEW = ["new.tex", "gen/tab.tex", "a/new.tex", "x.log", "a/b", "s4"]  # gen/ is ignored; a/b is a folder in git


class Side:
    """One person's random changes. text: what they wrote in files, not deleted by them since."""

    def __init__(self, rng, root, who):
        self.rng, self.root, self.who, self.n = rng, root, who, 0

    def content(self, name, old=b""):
        self.n += 1
        mark = f"{self.who}-{self.n}-".encode()
        if name.endswith(".png"):
            return PNG + mark
        end = b"\r\n" if name == "win.tex" else b"\n"
        rows = old.split(end)
        rows.insert(self.rng.choice([0, len(rows) // 2, max(0, len(rows) - 1)]), mark)
        return end.join(rows) if old else mark + end

    def files(self):
        return [n for n in NAMES if (self.root / n).is_file()]

    def change(self, staged=False):
        rng, root = self.rng, self.root
        how = rng.choice(["edit"] * 5 + ["new"] * 3 + ["delete", "rename", "mode", "folder", "file"])
        name = rng.choice(self.files() or ["m.tex"])
        path = root / name
        if how == "new":
            name = rng.choice(NEW)
            path = root / name
            if path.is_dir() or any(p.is_file() for p in path.parents):
                return
            write(path, self.content(name))
        elif not path.is_file():
            write(path, self.content(name))
        elif how == "edit":
            write(path, self.content(name, path.read_bytes()))
        elif how == "delete":
            path.unlink()
        elif how == "rename":
            path.rename(path.with_name(f"{self.who}{self.n}{path.name.strip('-')}"))
        elif how == "mode":
            path.chmod(0o755)
        elif how == "folder":  # a folder where a file was
            path.unlink()
            write(path / "in.tex", self.content("in.tex"))
        elif how == "file" and (root / "a").is_dir() and rng.random() < .5:  # a file where a folder was
            shutil.rmtree(root / "a")
            write(root / "a", self.content("a"))
        if staged:
            git(root, "add", "-A", "-f")


def wrote(repo) -> dict[str, bytes]:
    """{file: its bytes} for everything not committed: changed, new, ignored, and what is only staged."""
    out = {}
    listed = git(repo, "ls-files", "-z", "-o") + git(repo, "diff", "HEAD", "-z", "--no-renames", "--name-only")
    for name in set(listed.split("\0")) - {""}:
        path = repo / name
        if path.is_file():
            out[name] = path.read_bytes()
    return out


def marks_in(data: bytes) -> set[bytes]:
    return set(re.findall(rb"me-\d+-", data))


def everywhere(repo) -> tuple[set[bytes], set[bytes]]:
    """Your marks: in the files now, and in the saved versions the app lists (with the files of the commits)."""
    now = set()
    for path in repo.rglob("*"):
        if ".git" not in path.relative_to(repo).parts and path.is_file():
            now |= marks_in(path.read_bytes())
    kept = set()
    for v in versions(repo):
        for name in git(repo, "ls-tree", "-r", "-z", "--name-only", v["hash"]).split("\0")[:-1]:
            data = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"{v['hash']}:{name}"],
                                  capture_output=True, check=True).stdout
            kept |= marks_in(data)
        for path in copy_of(repo, v["hash"]).values():
            kept |= marks_in(path.read_bytes())
    return now, kept


def copy_of(repo, version) -> dict:
    """{name: file} of what a version leaves out: its copy, which only this clone has."""
    body = git(repo, "log", "-1", "--format=%b", version)
    found = re.search("^own: (.*)$", body, re.M)
    if not found:
        return {}
    files = repo / ".git/hpc-hub/own" / found[1] / "files"
    return {str(p.relative_to(files)): p for p in files.rglob("*") if p.is_file()}


class Broken(LocalShell):
    """The command number `at` fails, is killed half way, or loses the connection before or after it ran. With
    scripts the ones that get their input piped count too."""

    def __init__(self, at, how, scripts):
        self.at, self.how, self.scripts, self.n = at, how, scripts, 0

    def node_argv(self, command, tty=False):
        return self.argv(command) if self.scripts else super().argv(command)

    def argv(self, command, tty=False):
        self.n += 1
        if self.n != self.at:
            return super().argv(command)
        if self.how == "killed":  # git is killed at its first write in a file
            return ["bash", "-c", f"ulimit -f 0; {command}"]
        return ["bash", "-c", {"fails": "echo 'fatal: no' >&2; exit 1", "lost before": "echo closed >&2; exit 255",
                               "lost after": f"({command}) >/dev/null 2>&1; echo closed >&2; exit 255"}[self.how]]


class Hand:
    """What you do by hand in a terminal, in every second case: text only staged, a repository inside the paper,
    and while the sync waits a commit or another branch."""

    def __init__(self, seed, repo, me):
        self.rng = random.Random(-seed)
        self.repo, self.me, self.on = repo, me, seed % 2 == 0
        self.inner, self.commits, self.drafts = None, [], []

    def merge(self) -> bool:
        """A merge of your own, with text of its own."""
        repo = self.repo
        if not self.on or self.rng.random() < .7:
            return False
        git(repo, "switch", "-q", "-c", "part")
        write(repo / "part.tex", "part\n")
        commit(repo, "Part")
        git(repo, "switch", "-q", "main")
        git(repo, "merge", "-q", "--no-ff", "--no-commit", "part")
        self.me.change()
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "Merge part")
        git(repo, "branch", "-q", "-D", "part")
        return True

    def before(self):
        rng, repo = self.rng, self.repo
        if not self.on:
            return
        if rng.random() < .3 and (repo / "m.tex").is_file():
            was = (repo / "m.tex").read_bytes()
            write(repo / "m.tex", self.me.content("m.tex", was))
            git(repo, "add", "m.tex")
            write(repo / "m.tex", was)
        if rng.random() < .15 and not (repo / "gen").exists():
            self.inner = repo / "gen"
            write(self.inner / "tab.tex", "inner\n")
            git(self.inner, "init", "-q")

    def waiting(self):
        """Something in a terminal; what it was."""
        rng, repo = self.rng, self.repo
        if not self.on or rng.random() < .5 or (repo / ".git/index.lock").exists():
            return ""
        how = rng.choice(["commit", "commit all", "draft"])
        if how == "draft":
            if subprocess.run(["git", "-C", str(repo), "switch", "-q", "-c", f"draft{len(self.drafts)}"],
                              capture_output=True, check=False).returncode:
                return ""
        name = f"hand{len(self.commits)}.tex"
        write(repo / name, "by hand\n")
        git(repo, "add", "-A" if how == "commit all" else name, check=False)
        if subprocess.run(["git", "-C", str(repo), "commit", "-qm", f"Hand {name}"], capture_output=True,
                          check=False).returncode:
            return ""  # git has files to settle first
        self.commits.append(git(repo, "rev-parse", "HEAD").strip())
        self.drafts += [self.commits[-1]] if how == "draft" else []
        return how

    def check(self, said):
        repo = self.repo
        for c in self.commits:
            assert git(repo, "for-each-ref", "--contains", c, "refs/heads").strip() or \
                subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", c, "HEAD"],
                               check=False).returncode == 0, f"{said}: a commit made by hand is gone"
        for c in self.drafts:
            assert not git(repo, "for-each-ref", "--contains", c, "refs/remotes").strip(), f"{said}: pushed a draft"
        if self.inner:
            assert (self.inner / "tab.tex").read_text() == "inner\n" and (self.inner / ".git").is_dir(), said


def in_git(repo) -> set[bytes]:
    """Your marks in git's index and on your branches."""
    out = set()
    blobs = {x.split()[1] for x in git(repo, "ls-files", "-s").splitlines()}
    for b in git(repo, "for-each-ref", "--format=%(refname)", "refs/heads").split() + ["HEAD"]:
        blobs |= {x.split()[2] for x in git(repo, "ls-tree", "-r", b).splitlines()}
    for b in blobs:
        out |= marks_in(subprocess.run(["git", "-C", str(repo), "cat-file", "blob", b], capture_output=True,
                                       check=True).stdout)
    return out


# 24405: text typed after the connection broke was in no file and named nowhere
@pytest.mark.parametrize("seed", [*range(FIRST, FIRST + CASES), 24405])
def test_whatever_happens_every_edit_is_in_the_files_or_in_a_saved_version(tmp_path, seed):
    rng = random.Random(seed)
    files = {n: PNG if n.endswith(".png") else TEXT.replace("\n", "\r\n") if n == "win.tex" else TEXT for n in NAMES}
    repo, co = pair(tmp_path, {**files, ".gitignore": "gen/\n"})
    them, me = Side(rng, co, "them"), Side(rng, repo, "mine-in-a-commit-")
    for _ in range(rng.randint(1, 5)):
        them.change()
    git(co, "add", "-A", "-f")
    git(co, "commit", "-qm", "theirs", "--allow-empty")
    git(co, "push", "-q")
    for _ in range(rng.choice([0, 0, 1, 2])):
        me.change()
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "mine", "--allow-empty")
    hand = Hand(seed, repo, me)
    joined = hand.merge()
    head = git(repo, "rev-parse", "HEAD").strip()
    me.who = "me"
    for _ in range(rng.randint(1, 5)):
        me.change(staged=rng.random() < .25)
    hand.before()
    before = wrote(repo)
    edits = set().union(*[marks_in(d) for d in before.values()])
    push, how = rng.random() < .5, rng.choice(["", "", "fails", "killed", "lost before", "lost after"])
    ssh = Broken(rng.randint(1, 30), how, seed % 2 == 0) if how else LocalShell()
    if hand.on:
        edits |= in_git(repo)
    said = [f"seed {seed}: push={push} {how or 'no fault'} {getattr(ssh, 'at', '')}"]  # what each turn did
    ends = [lambda: latest(repo, push, ssh)]
    took_theirs = stopped = False
    for turn in range(8):
        try:
            end = ends.pop()()
        except Exception as e:  # noqa: BLE001 (every error counts as an end)
            end = {"error": str(e)}
        said.append(json.dumps(end, default=str)[:300])
        now, kept = everywhere(repo)
        if hand.on:  # text you staged or committed yourself is where you put it
            kept |= in_git(repo)
        assert edits <= now | kept, f"{said}: {edits - now - kept} is nowhere"
        hand.check(said)
        state = sync.load(LocalShell(), str(repo))
        if not end.get("done") and state and turn and rng.random() < .3:  # you write while it waits
            path = repo / ("m.tex" if (repo / "m.tex").is_file() else "late.tex")
            write(path, late := me.content("m.tex", path.read_bytes() if path.exists() else b""))
            edits |= marks_in(late)
        if end.get("done") or "stopped" in end or not state:
            break
        said.append(hand.waiting())
        if rng.random() < .35 or turn > 5:
            stopped = True
            ends = [lambda: sync.stop(LocalShell(), str(repo))]
        elif end.get("spots"):
            take = rng.choice(["mine", "theirs"])
            said.append(f"every spot settled as {take}")
            took_theirs |= take == "theirs"
            ends = [lambda e=end, x=take: pick(repo, e, x)]
        else:
            ends = [lambda: latest(repo, push)]
    hand.check(said)
    if joined:
        assert head in git(repo, "rev-list", "HEAD").split(), f"{said}: the merge is gone"
    if hand.commits:  # a sync that let go says so, and leaves git as you had it: the rest is about the usual ends
        assert end.get("done") or end.get("said") or "error" in end or end.get("stopped"), said
        return
    now, kept = everywhere(repo)
    if hand.on:
        kept |= in_git(repo)
    if (lock := repo / ".git/index.lock").exists():  # the killed git's: said, and the changes are safe (above)
        assert how == "killed", said
        lock.unlink()  # as the message says
        end = sync.stop(LocalShell(), str(repo))
        now, kept = everywhere(repo)
        assert edits <= now | kept | (in_git(repo) if hand.on else set()), said
        return
    if "done" in end and sync.load(LocalShell(), str(repo)):  # the connection broke at the very end: it can go on
        assert "lost" in how or how == "fails", said
        sync.go_on(LocalShell(), str(repo), lambda s: None)
        now, kept = everywhere(repo)
        assert edits <= now | kept, said
    if git(repo, "for-each-ref", "refs/worktree"):  # clearing what an ended sync left broke: Stop clears it
        assert how, said
        end = {**end, **sync.stop(LocalShell(), str(repo))}
        now, kept = everywhere(repo)
        assert edits <= now | kept | (in_git(repo) if hand.on else set()), said
        stopped = True
    clean(repo)
    if "error" in end:  # no sync is left: everything is as it was
        assert edits <= (now | in_git(repo) if hand.on else now) or took_theirs or \
            "Saved versions" in end["error"], said
        if edits <= now and "Nothing was pushed" not in end["error"]:
            assert git(repo, "rev-parse", "HEAD").strip() == head, said
            assert wrote(repo) == before or edits != set().union(*[marks_in(d) for d in before.values()]), said
    elif not edits <= (now | in_git(repo) if hand.on else now):
        # only in a saved version: the app said so, or you chose it
        named_it = end.get("kept") or end.get("written") or took_theirs or stopped
        assert named_it, f"{said}: {edits - now}"
    for v in versions(repo):  # and each one comes back, with what is there now kept first
        if not v["kind"].startswith("Before") or "restoring" in v["kind"]:
            continue
        listed = git(repo, "ls-tree", "-r", "-z", "--name-only", v["hash"]).split("\0")[:-1]
        inside = set().union(*[marks_in(git(repo, "cat-file", "blob", f"{v['hash']}:{n}").encode("utf-8", "replace"))
                               for n in listed])
        here = everywhere(repo)[0]
        saved.restore(LocalShell(), str(repo), v["hash"])
        now, kept = everywhere(repo)
        assert inside <= now, f"{said}: {v['kind']} did not bring {inside - now} back"
        assert here <= now | kept, f"{said}: restoring lost {here - now - kept}"
