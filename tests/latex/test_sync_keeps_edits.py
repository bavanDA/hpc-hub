"""Get the latest, Push and Stop never lose a change that isn't committed yet: after any end (done, an error, a lost
connection, a killed process) it is in the files, or in a saved version the app names and can bring back. Real git
against real repositories: you (jdoe), a co-author (asmith) and a bare "origin"."""

import json
import os
import random
import re
import shutil
import subprocess

import pytest

from hpc_hub.latex import saved, sync
from hpc_hub.latex.git import GitError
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
    return saved.versions(LocalShell(), str(repo))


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
    assert git(repo, "for-each-ref", "refs/hpc-hub/sync") == ""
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

@pytest.mark.parametrize("ignored", [False, True])
def test_a_new_file_of_yours_that_came_in_too(tmp_path, ignored):
    """git refuses the pull for a new file, and silently writes over one it ignores."""
    repo, co = pair(tmp_path, {"m.tex": TEXT, ".gitignore": "gen/\n"})
    name = "gen/fig.tex" if ignored else "fig.tex"
    write(co / name, "theirs\n")
    git(co, "add", "-f", name)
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
    assert (repo / name).read_text() == "mine\n"  # also when git ignores it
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
    return now, kept


class Broken(LocalShell):
    """The command number `at` fails, is killed half way, or loses the connection before or after it ran."""

    def __init__(self, at, how):
        self.at, self.how, self.n = at, how, 0

    def argv(self, command, tty=False):
        self.n += 1
        if self.n != self.at:
            return super().argv(command)
        if self.how == "killed":  # git is killed at its first write in a file
            return ["bash", "-c", f"ulimit -f 0; {command}"]
        return ["bash", "-c", {"fails": "echo 'fatal: no' >&2; exit 1", "lost before": "echo closed >&2; exit 255",
                               "lost after": f"({command}) >/dev/null 2>&1; echo closed >&2; exit 255"}[self.how]]


@pytest.mark.parametrize("seed", range(FIRST, FIRST + CASES))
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
    head = git(repo, "rev-parse", "HEAD").strip()
    me.who = "me"
    for _ in range(rng.randint(1, 5)):
        me.change(staged=rng.random() < .25)
    before = wrote(repo)
    edits = set().union(*[marks_in(d) for d in before.values()])
    push, how = rng.random() < .5, rng.choice(["", "", "fails", "killed", "lost before", "lost after"])
    ssh = Broken(rng.randint(1, 30), how) if how else LocalShell()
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
        assert edits <= now | kept, f"{said}: {edits - now - kept} is nowhere"
        state = sync.load(LocalShell(), str(repo))
        if not end.get("done") and state and turn and rng.random() < .3:  # you write while it waits
            path = repo / ("m.tex" if (repo / "m.tex").is_file() else "late.tex")
            write(path, late := me.content("m.tex", path.read_bytes() if path.exists() else b""))
            edits |= marks_in(late)
        if end.get("done") or "stopped" in end or not state:
            break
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
    now, kept = everywhere(repo)
    if (lock := repo / ".git/index.lock").exists():  # the killed git's: said, and the changes are safe (above)
        assert how == "killed", said
        os.utime(lock, (1, 1))
        end = sync.stop(LocalShell(), str(repo))
        now, kept = everywhere(repo)
        assert edits <= now | kept, said
        return
    if "done" in end and sync.load(LocalShell(), str(repo)):  # the connection broke at the very end: it can go on
        assert "lost" in how or how == "fails", said
        sync.go_on(LocalShell(), str(repo), lambda s: None)
        now, kept = everywhere(repo)
        assert edits <= now | kept, said
    clean(repo)
    if "error" in end:  # no sync is left: everything is as it was
        assert edits <= now or took_theirs or "Saved versions" in end["error"], said
        if edits <= now and "Nothing was pushed" not in end["error"]:
            assert git(repo, "rev-parse", "HEAD").strip() == head, said
            assert wrote(repo) == before or edits != set().union(*[marks_in(d) for d in before.values()]), said
    elif not edits <= now:  # only in a saved version: the app said so, or you chose it
        assert end.get("kept") or end.get("written") or took_theirs or stopped, f"{said}: {edits - now}"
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
