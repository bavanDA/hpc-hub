"""The Papers' git readers against a real local git: file names, commit messages and file contents are untrusted
text (a collaborator's repository chooses them), and what the app shows is what git holds.

git quotes a path in double quotes with C escapes when it has to (core.quotePath, git-config(1): a TAB, a newline,
a quote or a backslash always; bytes over 0x7f unless core.quotePath is false), and ends a ---/+++ name that holds a
space with a TAB (git-diff(1), the GNU diff convention). The readers split several outputs, and the fields of one
commit, on markers: no text in the repository may move those splits.

Seeded random cases (tests/helpers.random_text), so a failure names its seed and repeats. Ledger rows: PB-01 to
PB-06 (experiments/property-testing.md BUG-1 to BUG-6), VA-gq1, VA-gq2, VA-p11, VA-p20 and H11."""

import os
import random
import re
import subprocess
import time
import types

import pytest

from hpc_hub.latex import branches, saved
from hpc_hub.latex import git as latex_git
from hpc_hub.latex.git import BUILD_FILES
from hpc_hub.latex.history import commits, diff
from hpc_hub.latex.history.refs import refs as read_refs
from hpc_hub.latex.history.state import state
from tests.helpers import LocalShell, on_linux_cluster, random_text

ENV = {"GIT_AUTHOR_NAME": "jdoe", "GIT_AUTHOR_EMAIL": "jdoe@example.edu", "GIT_COMMITTER_NAME": "jdoe",
       "GIT_COMMITTER_EMAIL": "jdoe@example.edu"}
NAME_CHARS = " \t\n\"\\'$`;&|<>(){}*?!#~=%^,.:@+-_aZ09\u00e9\u00fc\u4e2d\U0001f642"
CASES = 12  # each case is a repository and a few git runs


@pytest.fixture(autouse=True)
def plain_git(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)  # git's defaults, whatever this machine sets
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)


def git(repo, *args, inp: bytes | None = None) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True,
                          input=inp).stdout.decode()


def repo(tmp_path, quotepath: bool = True, name: str = "paper"):
    tmp_path.mkdir(parents=True, exist_ok=True)
    r = tmp_path / name
    git(tmp_path, "init", "-q", "-b", "main", str(r))
    if not quotepath:
        git(r, "config", "core.quotePath", "false")
    (r / "main.tex").write_text("x\n")
    git(r, "config", "user.email", "jdoe@example.edu")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "first")
    return r


def head(r) -> str:
    return git(r, "rev-parse", "HEAD").strip()


def a_name(rng) -> str:
    """A one-level file name git can hold (anything but NUL and /), not a build file the readers leave out."""
    while True:
        n = random_text(rng, 8, chars=NAME_CHARS)
        if n not in (".", "..") and n.lower() != ".git" and not n.endswith(tuple("." + e for e in BUILD_FILES)):
            return n


NAMED = ["my paper.tex", "caf\u00e9.png", 'r\u00e9sum\u00e9 "final".tex', "\t\u4e2d", "\t\u00e9", "a\\b.tex",
         "line\nbreak.tex", ' b/x', "a/ b", '"quoted"', "\U0001f642 fig.pdf"]


def test_unquote_reads_every_form_git_prints():
    from hpc_hub.latex.git import unquote
    assert unquote("main.tex") == "main.tex"
    assert unquote('"caf\\303\\251.tex"') == "caf\u00e9.tex"  # core.quotePath true: octal bytes
    assert unquote('"r\u00e9sum\u00e9 \\"final\\".tex"') == 'r\u00e9sum\u00e9 "final".tex'  # quotePath false
    assert unquote('"\\t\u4e2d"') == "\t\u4e2d"
    assert unquote('"a\\\\b\\n\\a\\b\\f\\v\\r"') == "a\\b\n\a\b\f\v\r"
    assert unquote('"') == '"' and unquote("") == ""


@on_linux_cluster
@pytest.mark.parametrize("quotepath", [True, False])
@pytest.mark.parametrize("binary", [False, True])
def test_a_new_file_in_a_commit_is_listed_by_its_own_name(tmp_path, quotepath, binary):
    """PB-01 (a space: git's trailing TAB), PB-02 (binary files keep the header's quoting), PB-03 (quotePath false
    with non-Latin-1 letters)."""
    rng = random.Random(4101 + 2 * quotepath + binary)
    for case, name in enumerate(NAMED + [a_name(rng) for _ in range(CASES)]):
        r = repo(tmp_path / f"{case}", quotepath)
        a = head(r)
        (r / name).parent.mkdir(exist_ok=True)  # " b/x": a folder " b"
        (r / name).write_bytes(b"\x00\x01bin\n" if binary else b"line\n")
        git(r, "add", "-A")
        git(r, "commit", "-qm", "add")
        got = diff.changes(LocalShell(), str(r), frm=a, to=head(r))["files"]
        assert [(f["path"], f["status"]) for f in got] == [(name, "A")], (case, name, got)


@on_linux_cluster
@pytest.mark.parametrize("quotepath", [True, False])
def test_a_renamed_file_keeps_both_its_names(tmp_path, quotepath):
    """PB-03: a rename to a name git must quote, with letters beyond Latin-1, crashed _unquote with quotePath
    false; a Latin-1 one came back as U+FFFD."""
    rng = random.Random(4202 + quotepath)
    pairs = [("old.tex", "\t\u4e2d"), ("old.tex", "\t\u00e9"), ("my paper.tex", 'r\u00e9sum\u00e9 "final".tex')]
    pairs += [(a_name(rng), a_name(rng)) for _ in range(CASES)]
    for case, (old, new) in enumerate(pairs):
        if old == new:
            continue
        r = repo(tmp_path / f"{case}", quotepath)
        (r / old).write_text("same text in both\n" * 5)
        git(r, "add", "-A")
        git(r, "commit", "-qm", "add")
        a = head(r)
        git(r, "mv", "--", old, new)
        git(r, "commit", "-qm", "mv")
        got = diff.changes(LocalShell(), str(r), frm=a, to=head(r))["files"]
        assert [(f["old_path"], f["path"], f["status"]) for f in got] == [(old, new, "R")], (case, old, new, got)
        (entry, *_) = commits.log(LocalShell(), str(r))
        assert [f["path"] for f in entry["files"]] == [new], (case, old, new, entry["files"])


@on_linux_cluster
def test_the_working_tree_view_names_odd_files_as_they_are(tmp_path):
    """PB-01 in the files-now view: a changed tracked file and a new one, both with a space and a quote."""
    r = repo(tmp_path)
    for name in ("my paper.tex", 'r\u00e9sum\u00e9 "final".tex'):
        (r / name).write_text("one\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "two")
    (r / "my paper.tex").write_text("one\ntwo\n")
    (r / "new \u4e2d.tex").write_text("new\n")
    got = {f["path"]: f for f in diff.changes(LocalShell(), str(r))["files"]}
    assert set(got) == {"my paper.tex", "new \u4e2d.tex"}, got
    assert got["my paper.tex"]["added"] == 1 and got["new \u4e2d.tex"]["status"] == "A"


TEXT_LINES = ["a", "b", "@@hpchub@@", "x@@hpchub@@", ""]


@on_linux_cluster
def test_a_files_text_never_changes_which_files_the_working_tree_lists(tmp_path):
    """PB-04: a line '@@hpchub@@' in a tracked file split changes()'s three outputs: wrong counts, the next file
    shown as new, a new file gone."""
    rng = random.Random(4303)
    cases = [([], ["@@hpchub@@", "a"])] + [([rng.choice(TEXT_LINES) for _ in range(rng.randint(0, 4))],
                                            [rng.choice(TEXT_LINES) for _ in range(rng.randint(0, 4))])
                                           for _ in range(CASES)]
    for case, (before, after) in enumerate(cases):
        r = repo(tmp_path / f"{case}")
        (r / "main.tex").write_text("".join(x + "\n" for x in before))
        (r / "z.tex").write_text("z\n")
        git(r, "add", "-A")
        git(r, "commit", "-qm", "base")
        (r / "main.tex").write_text("".join(x + "\n" for x in after))
        (r / "z.tex").write_text("z\nzz\n")
        (r / "new.tex").write_text("@@hpchub@@\nnew\n")
        want = {}
        for line in git(r, "diff", "--numstat").splitlines():
            a, d, p = line.split("\t")
            want[p] = (int(a), int(d), "M")
        want["new.tex"] = (2, 0, "A")
        got = {f["path"]: (f["added"], f["removed"], f["status"]) for f in diff.changes(LocalShell(), str(r))["files"]}
        assert got == want, (case, before, after, got)


MSG_PARTS = ["fix", " ", "\n", "\x1e", "\x1d", "\x1f", "\t", "@@hpchub@@", "\u00e9", "%x1f"]


def a_message(rng) -> str:
    while True:
        m = "".join(rng.choice(MSG_PARTS) for _ in range(rng.randint(1, 8)))
        if m.strip(" \n\t"):
            return m


SPOOF = ("Fix typo\x1d\x1e" + "f" * 40 + "\x1ffffffff\x1fAdvisor Name\x1fadvisor@example.edu\x1f0\x1f\x1f\x1f"
         "Approved\x1f")


@on_linux_cluster
def test_every_commit_reads_back_once_with_its_own_subject(tmp_path):
    """PB-05: a commit message holding \\x1e, \\x1d or \\x1f split commits.parse_log's records: the real commit was
    dropped and a made-up one (any hash, author, subject) could be shown."""
    rng = random.Random(4404)
    cases = [["\x1e"], [SPOOF]] + [[a_message(rng) for _ in range(rng.randint(1, 3))] for _ in range(CASES)]
    for case, msgs in enumerate(cases):
        r = repo(tmp_path / f"{case}")
        for k, m in enumerate(msgs):
            (r / "main.tex").write_text(f"{k}\n")
            git(r, "add", "-A")
            git(r, "commit", "-q", "--cleanup=verbatim", "-F", "-", inp=m.encode())
        n = len(msgs) + 1
        want = [git(r, "log", "-1", "--format=%H%n%an%n%s", f"HEAD~{k}").rstrip("\n").split("\n", 2)
                for k in range(n)]
        got = commits.log(LocalShell(), str(r))
        assert [[c["hash"], c["author"], c["subject"]] for c in got] == want, (case, msgs, got)
        assert all(c["files"] == [{"path": "main.tex", "added": 1, "removed": 1 if k < n - 1 else 0,
                                   "binary": False}] for k, c in enumerate(got)), (case, msgs, got)
        lanes = commits.lanes(LocalShell(), str(r), "HEAD", "HEAD~1")
        assert [c["hash"] for c in lanes["only_a"]] == [want[0][0]] and lanes["only_b"] == [], (case, msgs, lanes)
        mine = read_refs(LocalShell(), str(r))
        # for-each-ref's %(subject) keeps the spaces at the end that log's %s drops
        assert mine["branches"][0]["subject"].rstrip() == want[0][2].rstrip(), (case, msgs, mine)
        assert mine["mine"]["hash"] == want[0][0], (case, msgs, mine)


@on_linux_cluster
def test_info_history_has_every_commit_whatever_its_message(tmp_path):
    """PB-06: a commit subject '@@hpchub@@' split latex.git.info's five outputs: the history cut short."""
    rng = random.Random(4505)
    for case, msg in enumerate(["@@hpchub@@", "@@hpchub@@\n\nbody"] + [a_message(rng) for _ in range(CASES)]):
        r = repo(tmp_path / f"{case}")
        (r / "main.tex").write_text("y\n")
        git(r, "add", "-A")
        git(r, "commit", "-q", "--cleanup=verbatim", "-F", "-", inp=msg.encode())
        info = latex_git.info(LocalShell(), str(r))
        want = git(r, "log", "-1", "--format=%s").rstrip("\n")
        assert info.branch == "main" and len(info.history) == 2, (case, msg, info)
        assert info.history[0].subject == want and info.history[0].author == "jdoe", (case, msg, info)


@pytest.fixture
def paper(tmp_path):
    r = tmp_path / "paper"
    git(tmp_path, "init", "-q", "-b", "main", str(r))
    (r / "caf\u00e9.tex").write_text("one\n")
    (r / "my paper.tex").write_text("one\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "first")
    return r


@on_linux_cluster
def test_the_switch_check_names_a_non_ascii_file_as_it_is(paper):
    """VA-gq1: branches.check listed '"caf\\303\\251.tex"' (quotes included) and found no clash line for it."""
    git(paper, "checkout", "-q", "-b", "other")
    (paper / "caf\u00e9.tex").write_text("other\n")
    (paper / "na\u00efve.tex").write_text("theirs\n")
    git(paper, "add", "-A")
    git(paper, "commit", "-qm", "other")
    git(paper, "checkout", "-q", "main")
    (paper / "caf\u00e9.tex").write_text("mine\n")
    (paper / "na\u00efve.tex").write_text("new\n")
    got = branches.check(LocalShell(), str(paper), "other")
    assert sorted(c["path"] for c in got["changes"]) == ["caf\u00e9.tex", "na\u00efve.tex"], got["changes"]
    assert sorted((s["path"], s["line"]) for s in got["clash"]) == [("caf\u00e9.tex", 1), ("na\u00efve.tex", 1)]


@on_linux_cluster
def test_the_repo_info_names_a_changed_non_ascii_file_as_it_is(paper):
    """VA-gq2: latex.git.info's changes list kept git status's quoted form."""
    (paper / "caf\u00e9.tex").write_text("two\n")
    git(paper, "mv", "my paper.tex", "new \u4e2d.tex")
    (paper / "\tnew.tex").write_text("new\n")
    info = latex_git.info(LocalShell(), str(paper))
    assert sorted(info.changes) == sorted([" M caf\u00e9.tex", "R  my paper.tex -> new \u4e2d.tex", "?? \tnew.tex"]), \
        info.changes


@on_linux_cluster
def test_the_state_lists_odd_names_as_they_are(paper):
    """The Papers' state (Git panel): the changes not committed, tracked and new, by their own names."""
    (paper / "caf\u00e9.tex").write_text("two\n")
    (paper / "line\nbreak.tex").write_text("a\nb\n")
    got = {c["path"]: c for c in state(LocalShell(), str(paper))["changes"]}
    assert set(got) == {"caf\u00e9.tex", "line\nbreak.tex"}, got
    assert got["line\nbreak.tex"]["new"] and got["line\nbreak.tex"]["added"] == 2


@on_linux_cluster
def test_a_saved_versions_files_are_named_as_they_are(paper):
    """VA-p11: the saved version's "files:" message listed git's quoted names, and split names on spaces."""
    (paper / "caf\u00e9.tex").write_text("two\n")
    (paper / "my paper.tex").write_text("two\n")
    assert saved.save(LocalShell(), str(paper), force=True)["saved"]
    (v,) = saved.versions(LocalShell(), str(paper))
    assert sorted(v["files"]) == ["caf\u00e9.tex", "my paper.tex"], v


def test_a_saved_version_made_before_still_lists_its_files():
    """Versions saved by an older HPC Hub carry "files: a.tex b.tex" on one line."""
    assert saved.files_of("files: a.tex b.tex \n") == ["a.tex", "b.tex"]


def test_two_github_sign_ins_in_one_second_are_two_terminals(monkeypatch):
    """VA-p20: the sign-in terminal was named from the clock to the second (hpchub-gh-%H%M%S), so a second one in
    the same second (two clicks, the laptop and the phone) attached to the first's shell."""
    from hpc_hub.api.methods.latex import github as gh_methods
    ssh = types.SimpleNamespace(argv=lambda line, tty=False: [line])
    monkeypatch.setattr(gh_methods, "hub", lambda: types.SimpleNamespace(
        connected=lambda c: types.SimpleNamespace(ssh=ssh)))
    monkeypatch.setattr(time, "strftime", lambda fmt, *a: "141500")
    a, b = gh_methods.gh_sign_in("wulver"), gh_methods.gh_sign_in("wulver")
    assert a["name"] != b["name"] and a["name"].startswith("hpchub-gh-")


class Seen(LocalShell):
    """The stand-in cluster, keeping every command it ran: what another user on a shared login node sees in ps."""

    def __init__(self):
        self.commands = []

    def run(self, command, timeout=60, fast=None):
        self.commands.append(command)
        return super().run(command, timeout, fast)


@on_linux_cluster
@pytest.mark.parametrize("marker", ["@@hpchub@@", "seen"])
def test_branch_and_folder_names_never_move_the_splits(tmp_path, marker):
    """N3 (PR #65 review): a branch or folder name ending in '@@hpchub@@' shifted the fields of state(), push's
    start and notes: a false "middle of a merge", the wrong root folder, a crash. "seen": a marker read off the
    process list of a shared login node (ps shows the scripts) is never the next call's: each call has its own."""
    if marker == "seen":
        sh = Seen()
        state(sh, str(repo(tmp_path / "first")))
        found = re.findall(r"@@hpchub[^ ;'\"]*@@", " ".join(sh.commands))
        assert found, sh.commands
        marker = found[0]
    r = repo(tmp_path, name="paper" + marker)
    git(r, "checkout", "-q", "-b", "x" + marker)
    (r / "main.tex").write_text(f"x\n{marker}\n")
    (r / f"new{marker}.tex").write_text(f"{marker}\n")
    git(r, "commit", "-qam", marker)
    (r / "main.tex").write_text(f"y\n{marker}\n")
    got = state(LocalShell(), str(r))
    assert got["root"] == str(r) and got["branch"] == "x" + marker and got["head"] == head(r), got
    assert {c["path"] for c in got["changes"]} == {"main.tex", f"new{marker}.tex"}, got["changes"]
    assert [c.subject for c in latex_git.info(LocalShell(), str(r)).history] == [marker, "first"]
    assert [c["subject"] for c in commits.log(LocalShell(), str(r))] == [marker, "first"]
    assert {f["path"] for f in diff.changes(LocalShell(), str(r))["files"]} == {"main.tex", f"new{marker}.tex"}
