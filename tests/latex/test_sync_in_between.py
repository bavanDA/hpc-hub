"""What happens between two steps of Get the latest, Push, Stop or a switch: a file that only your own .gitignore names,
written while it waits; text saved just as a step writes; what an older app left; files git shows as something else."""

import json
import os
import shutil

import pytest

from hpc_hub.latex import branches, files_now, git_shell, saved, sync
from hpc_hub.latex.git import GitError
from tests.helpers import LocalShell, on_linux_cluster
from tests.latex.test_sync_keeps_edits import (
    TEXT,
    clash,
    clean,
    commit,
    git,
    latest,
    named,
    pair,
    pick,
    versions,
    write,
)
from tests.latex.test_sync_leaves_alone import SECRET, backed_up, everywhere_here, on_origin, restore, stop

pytestmark = [on_linux_cluster, pytest.mark.gnu]  # its scripts: sort -z, stat -c, sha256sum


def kept_somewhere(repo, text) -> bool:
    """In a file, a private copy or a saved version."""
    return text.encode() in everywhere_here(repo) or any(
        text in git(repo, "grep", "-h", "-F", text, v["hash"], check=False) for v in versions(repo))


# A file ignored by your .gitignore only, while the paper is at a commit without that line

@pytest.mark.parametrize("name", ["key.env", "prod.env", "conf/prod.env"])
@pytest.mark.parametrize("open_edit", [False, True])
@pytest.mark.parametrize("end", ["stop", "mine"])
def test_an_ignored_file_written_at_an_older_commit_of_yours_stays_here(tmp_path, name, open_edit, end):
    repo, co = pair(tmp_path, {"m.tex": "a\n", "b.tex": TEXT, "key.env": "KEY=\n"})
    write(co / "b.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "b.tex", "mine\n" + TEXT)
    commit(repo, "Text")
    git(repo, "rm", "-q", "key.env")
    write(repo / ".gitignore", "*.env\n")
    commit(repo, "No key in git")
    if open_edit:
        write(repo / "m.tex", "open\n")
    paused = latest(repo)
    assert len(paused["spots"]) == 1 and not (repo / ".gitignore").exists()
    write(repo / name, SECRET)
    backed_up(repo)
    assert not on_origin(repo, SECRET) and on_origin(repo, "an edit")
    (repo / "later.tex").unlink()
    if end == "mine" and name != "key.env":  # a change in a file git has there stops git, as any other
        assert pick(repo, paused, "mine")["done"]
    else:
        assert stop(repo)["stopped"]
    clean(repo)
    backed_up(repo)
    assert not on_origin(repo, SECRET) and SECRET.encode() in everywhere_here(repo)
    assert not (repo / ".git/hpc-hub/rules").exists()


def test_a_version_begun_before_a_sync_ended_holds_no_ignored_file(tmp_path):
    """It took the file in while .gitignore had no such line, and looks once more at the end."""
    repo, _ = pair(tmp_path, {"m.tex": "a\n", ".gitignore": "*.env\n"})
    write(repo / "key.env", SECRET)
    write(repo / "new.tex", "new\n")
    script = (f"cd {repo} && gd=$(git rev-parse --absolute-git-dir) && head=$(git rev-parse HEAD) && "
              'export GIT_INDEX_FILE="$gd/late" && git read-tree HEAD && git add -f key.env new.tex && '
              + saved.LEAVE_HIDDEN + '[ ! -e "$bad" ] && git ls-files')
    assert git_shell.run(LocalShell(), script).split() == [".gitignore", "m.tex", "new.tex"]


def test_a_file_that_a_rule_takes_back_is_in_versions(tmp_path):
    repo, _ = pair(tmp_path, {"m.tex": "a\n", ".gitignore": "*.txt\n!notes.txt\n"})
    write(repo / "notes.txt", "my notes\n")
    write(repo / "other.txt", SECRET)
    backed_up(repo)
    assert on_origin(repo, "my notes") and not on_origin(repo, SECRET)


def test_settling_a_file_with_no_spot_adds_nothing(tmp_path):
    """The app never asks for it, but git add -f would take an ignored file."""
    repo = clash(tmp_path)
    write(repo / ".git/info/exclude", "*.env\n")
    write(repo / "key.env", SECRET)
    with pytest.raises(GitError, match="Nothing to settle"):
        sync.settle(LocalShell(), str(repo), "key.env", [])
    assert git(repo, "ls-files", "key.env") == ""
    stop(repo)


def test_a_sync_that_something_else_ended_keeps_a_version_of_the_files(tmp_path):
    repo = clash(tmp_path)
    write(repo / "b.tex", TEXT + "typed in the pause\n")
    git(repo, "rebase", "--quit")
    git(repo, "switch", "-q", "-C", "mine", "main", check=False)
    git(repo, "checkout", "-q", "-f", "-B", "mine")
    write(repo / "b.tex", TEXT + "typed in the pause\n")
    assert "left everything as it is now" in str(stop(repo)["said"])
    ref = git(repo, "for-each-ref", "--format=%(refname)", "refs/hpc-hub/saved/mine").strip()
    assert ref and "typed in the pause" in git(repo, "show", f"{ref}:b.tex")


# With other tools than GNU's

@pytest.mark.parametrize("tool", ["awk", "sed", "sort", "comm", "tr"])
def test_a_tool_that_fails_makes_no_version(tmp_path, monkeypatch, tool):
    """What must stay out can't be told then: better no version than one with a key in it."""
    repo, co = pair(tmp_path, {"m.tex": "a\n", ".gitignore": "*.env\n"})
    write(co / ".gitignore", "x\n")
    commit(co, push=True)
    write(repo / "key.env", SECRET)
    assert latest(repo)["done"]
    git(repo, "config", "hpc-hub.saved", "backup")
    write(tmp_path / "bin" / tool, "#!/bin/sh\ncat > /dev/null\nexit 2\n")
    (tmp_path / "bin" / tool).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}/bin:{os.environ['PATH']}")
    write(repo / "m.tex", "mine\n")
    with pytest.raises(GitError):
        saved.save(LocalShell(), str(repo), force=True)
    assert not versions(repo) or all(SECRET.strip() not in git(repo, "grep", "-h", "KEY", v["hash"], check=False)
                                     for v in versions(repo))


# A folder of yours that came in as a link

def test_a_link_in_the_place_of_a_folder_with_an_ignored_file_ends(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "data/t.tex": "t\n", ".gitignore": "*.log\n"})
    shutil.rmtree(co / "data")
    (co / "data").symlink_to(tmp_path / "scratch")
    commit(co, push=True)
    (tmp_path / "scratch").mkdir()
    write(repo / "data/run.log", "my run\n")
    write(repo / "m.tex", TEXT + "mine\n")
    end = latest(repo)
    assert end["done"] and end["kept"] == 1 and end["version"] == "Before getting the latest"
    assert (repo / "m.tex").read_text() == TEXT + "mine\n" and (repo / "data").is_symlink()
    assert not list((tmp_path / "scratch").iterdir())
    clean(repo)
    restore(repo, "Before getting the latest")
    assert (repo / "data/run.log").read_text() == "my run\n" and (repo / "data/t.tex").read_text() == "t\n"


# Files that git is told not to look at, or that only its index has

def test_text_in_a_file_marked_unchanged_is_kept_in_a_pause(tmp_path):
    repo = clash(tmp_path)
    stop(repo)
    git(repo, "update-index", "--assume-unchanged", "b.tex")
    write(repo / "b.tex", TEXT + "open\n")
    paused = latest(repo)
    write(repo / "b.tex", TEXT + "typed in the pause\n")
    assert pick(repo, paused, "mine")["done"]
    assert kept_somewhere(repo, "typed in the pause") and kept_somewhere(repo, "open")
    clean(repo)


@pytest.mark.parametrize("setting", ["cluster", "off"])
def test_a_switch_that_keeps_changes_keeps_text_only_staged(tmp_path, setting):
    repo, _ = pair(tmp_path, {"m.tex": "a\n", "b.tex": TEXT})
    git(repo, "config", "hpc-hub.saved", setting)
    git(repo, "branch", "other")
    write(repo / "m.tex", "only staged\n")
    git(repo, "add", "m.tex")
    write(repo / "m.tex", "a\n")
    write(repo / "b.tex", TEXT + "open\n")
    branches.switch(LocalShell(), str(repo), "other", "keep", lambda s: None)
    assert git(repo, "show", f"{named(repo, 'Kept on main (staged)')}:m.tex") == "only staged\n"


# What a filter left out, when the filter or the file goes

@pytest.mark.parametrize("how", ["no filter", "outside the sparse checkout"])
def test_text_that_leaves_a_file_is_named(tmp_path, how):
    repo, co = pair(tmp_path, {"m.tex": "a\n", "far/c.txt": "cell\n", ".gitattributes": "*.txt filter=cut\n"})
    for r in (repo, co):
        git(r, "config", "filter.cut.clean", "grep -v '^result' || true")
    write(co / ".gitattributes" if how == "no filter" else co / "m.tex", "# none\n")
    write(co / "far/c.txt", "cell two\n")
    commit(co, push=True)
    if how != "no filter":
        git(repo, "sparse-checkout", "set", "--no-cone", "/*", "!/far/")
        git(repo, "config", "core.sparseCheckout", "true")
    write(repo / "far/c.txt", "cell\nresult 7\n")
    end = latest(repo)
    assert end["done"] and kept_somewhere(repo, "result 7")
    file = repo / "far/c.txt"
    if not file.exists() or "result 7" not in file.read_text():
        assert "Before getting the latest" in (end["written"], end["version"])
    clean(repo)


def test_a_file_outside_the_sparse_checkout_holds_up_no_stop(tmp_path):
    """git calls it changed all the time, also when the copy has it."""
    repo, co = pair(tmp_path, {"m.tex": TEXT, "far/c.txt": "cell\n"})
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "m.tex", "mine\n" + TEXT)
    commit(repo, "Mine")
    git(repo, "sparse-checkout", "set", "--no-cone", "/*", "!/far/")
    write(repo / "far/c.txt", "typed\n")
    assert len(latest(repo)["spots"]) == 1
    assert stop(repo)["stopped"] and kept_somewhere(repo, "typed")
    clean(repo)


# Text saved just as a step writes over the files

def saves_late(tmp_path, monkeypatch, file):
    """At git's last look before the files are written an editor saves the file, once."""
    late, real = tmp_path / "bin/git", shutil.which("git")
    write(late, f"""#!/bin/bash
if [ "$*" = "diff-files --quiet --ignore-submodules=all" ] && [ ! -e {tmp_path}/late ]; then
  : > {tmp_path}/late; echo "saved just now" >> {file}
fi
exec {real} "$@"
""")
    late.chmod(0o755)
    monkeypatch.setenv("PATH", f"{late.parent}:{os.environ['PATH']}")


@pytest.mark.parametrize("step", ["stop in the pull", "stop after it", "settle"])
def test_text_saved_as_a_step_writes_is_kept(tmp_path, monkeypatch, step):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "b.tex": TEXT})
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "m.tex", "mine\n" + TEXT)
    if step == "stop in the pull":
        commit(repo, "Mine")
    if step == "settle":
        (repo / "m.tex").unlink()
    paused = latest(repo)
    assert len(paused["spots"]) == 1
    saves_late(tmp_path, monkeypatch, repo / "m.tex")
    if step == "settle":
        assert pick(repo, paused, "mine")["done"]
    else:
        assert stop(repo)["stopped"]
    assert (tmp_path / "late").exists() and kept_somewhere(repo, "saved just now")
    clean(repo)


@pytest.mark.parametrize("step", ["get the latest", "switch"])
def test_text_saved_as_your_changes_are_put_aside_is_kept(tmp_path, monkeypatch, step):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "b.tex": TEXT})
    write(co / "b.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    git(repo, "branch", "other")
    write(repo / "m.tex", "mine\n" + TEXT)
    saves_late(tmp_path, monkeypatch, repo / "m.tex")
    if step == "switch":
        with pytest.raises(GitError):
            branches.switch(LocalShell(), str(repo), "other", "keep", lambda s: None)
    else:
        assert latest(repo)["done"]
    assert (tmp_path / "late").exists() and (repo / "m.tex").read_text().endswith("saved just now\n")


@pytest.mark.skipif(getattr(os, "geteuid", int)() == 0, reason="root reads every file")
def test_rules_that_cant_be_read_make_no_version(tmp_path):
    """git only warns, and takes the file for one that no rule names."""
    repo, _ = pair(tmp_path, {"m.tex": "a\n"})
    write(repo / ".git/info/exclude", "*.env\n")
    write(repo / "key.env", SECRET)
    (repo / ".git/info/exclude").chmod(0)
    with pytest.raises(GitError):
        backed_up(repo)
    assert not versions(repo)
    (repo / ".git/info/exclude").chmod(0o600)
    write(repo / "m.tex", "b\n")
    backed_up(repo)
    assert versions(repo) and not on_origin(repo, SECRET)


def test_a_gitignore_that_is_a_link_stops_no_version(tmp_path):
    """git never reads such a one, and warns each time."""
    repo, _ = pair(tmp_path, {"m.tex": "a\n", "rules": "*.env\n"})
    (repo / ".gitignore").symlink_to("rules")
    backed_up(repo)
    assert on_origin(repo, "an edit")


@pytest.mark.skipif(getattr(os, "geteuid", int)() == 0, reason="root reads every file")
def test_a_folder_named_like_that_warning_hides_nothing(tmp_path):
    repo, _ = pair(tmp_path, {"m.tex": "a\n"})
    write(tmp_path / "symbolic links/ignore", "*.env\n")
    git(repo, "config", "core.excludesFile", str(tmp_path / "symbolic links/ignore"))
    write(repo / "key.env", SECRET)
    (tmp_path / "symbolic links/ignore").chmod(0)
    with pytest.raises(GitError):
        backed_up(repo)
    assert not versions(repo)


def test_a_remote_branch_that_moves_meanwhile_is_not_what_comes_in(tmp_path, monkeypatch):
    """Something else fetches after the files were looked at: its commit has a file that you ignore."""
    repo, co = pair(tmp_path, {"m.tex": TEXT, ".gitignore": "*.env\n"})
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "own.tex", "own\n")
    commit(repo, "Own")
    write(repo / "key.env", SECRET)
    marks = sync.push.aside.marks

    def fetch_now(ssh, st):
        write(co / "key.env", "in git\n")
        git(co, "add", "-f", "key.env")
        commit(co, "A key", push=True)
        git(repo, "fetch", "-q")
        return marks(ssh, st)
    monkeypatch.setattr(sync.push.aside, "marks", fetch_now)
    write(repo / "m.tex", TEXT + "open\n")
    assert latest(repo)["done"] and (repo / "key.env").read_text() == SECRET
    clean(repo)


# Files that are not what their text or name says

def test_a_big_file_both_changed_is_settled_as_a_whole(tmp_path):
    def note(c):
        return f"version https://git-lfs.github.com/spec/v1\noid sha256:{c * 64}\nsize 12345\n"
    repo, co = pair(tmp_path, {"m.tex": TEXT, "f.bin": note("a")})
    write(co / "f.bin", note("b"))
    commit(co, push=True)
    write(repo / "f.bin", note("c"))
    paused = latest(repo)
    [spot] = paused["spots"]
    assert spot["whole"]["mine"] == spot["whole"]["theirs"] == {"is": "binary", "size": 12345}
    assert (repo / "f.bin").read_text() == note("b")
    assert pick(repo, paused, "mine")["done"] and (repo / "f.bin").read_text() == note("c")
    commit(repo, "Mine")
    write(co / "f.bin", note("d"))
    commit(co, push=True)
    paused = latest(repo)  # the same in a commit of yours
    assert paused["spots"][0]["whole"]["mine"]["is"] == "binary"
    assert pick(repo, paused, "mine")["done"] and (repo / "f.bin").read_text() == note("c")
    clean(repo)


def test_a_line_end_in_the_name_of_a_folder_you_made_a_file_keeps_your_text(tmp_path):
    name = "a\nb/f.png"
    repo, co = pair(tmp_path, {"m.tex": TEXT, name: b"\x89PNG\0base"})
    write(co / name, b"\x89PNG\0theirs")
    commit(co, push=True)
    write(repo / name, b"\x89PNG\0mine")
    paused = latest(repo)
    shutil.rmtree(repo / "a\nb")
    write(repo / "a\nb", "typed since\n")
    with pytest.raises(GitError, match="is a file now"):
        pick(repo, paused, "mine")
    assert (repo / "a\nb").read_text() == "typed since\n"


def test_a_file_named_like_the_line_of_a_copy_is_only_a_file(tmp_path):
    repo, co = pair(tmp_path, {"m.tex": TEXT})
    write(co / "own: 0123456789abcdef", "theirs\n")
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    assert latest(repo)["done"]
    write(repo / "own: 0123456789abcdef", "mine\n")
    assert saved.save(LocalShell(), str(repo), force=True)["saved"]
    version = versions(repo)[0]["hash"]
    assert files_now.own_id(git(repo, "log", "-1", "--format=%b", version)) == ""
    write(repo / "m.tex", "later\n")
    saved.restore(LocalShell(), str(repo), version)
    assert (repo / "m.tex").read_text() == "theirs\n" + TEXT


@pytest.mark.parametrize("theirs", ["m.tex", "b.tex"])
def test_a_file_only_you_can_open_stays_so(tmp_path, theirs):
    repo, co = pair(tmp_path, {"m.tex": TEXT, "b.tex": TEXT})
    write(co / theirs, "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "m.tex", TEXT + "mine\n")
    (repo / "m.tex").chmod(0o600)
    assert latest(repo)["done"] and (repo / "m.tex").read_text().endswith("mine\n")
    assert (repo / "m.tex").stat().st_mode & 0o777 == 0o600


# A sync that an HPC Hub from before left waiting

@pytest.mark.parametrize("do", ["settle", "stop", "again"])
def test_a_pause_an_older_app_left_goes_on_and_stops(tmp_path, do):
    """Its note says nothing of a pause: the files with a spot do."""
    repo, co = pair(tmp_path, {"m.tex": TEXT, "b.tex": TEXT})
    write(co / "m.tex", "theirs\n" + TEXT)
    commit(co, push=True)
    write(repo / "m.tex", "mine\n" + TEXT)
    latest(repo)
    note = repo / ".git/hpc-hub/sync.json"
    old = ("push", "root", "git_dir", "branch", "remote", "upstream", "tracking", "orig", "aside", "stage", "changes",
           "pulled", "pulled_by", "pulled_at", "pushed", "files")
    note.write_text(json.dumps({k: v for k, v in json.loads(note.read_text()).items() if k in old}))
    state = sync.status(LocalShell(), str(repo))
    assert len(state["spots"]) == 1 and not state["cut"]
    if do == "again":
        assert len(latest(repo)["spots"]) == 1
    if do == "stop":
        assert stop(repo)["kept"] and (repo / "m.tex").read_text() == "theirs\n" + TEXT
    else:
        assert pick(repo, state, "mine")["done"] and (repo / "m.tex").read_text() == "mine\n" + TEXT
    clean(repo)
