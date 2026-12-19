"""Papers edge cases: notes files in shapes HPC Hub didn't write, git output for non-ASCII names, TeX logs, and the
build command for odd file names. Expected behavior: plans/feature-test-plan.md A16 and the cross-cutting rule
"Damaged state files: missing, empty, null, a list, truncated, from a newer version. Never read as empty and written
over", the 2026-12-07 fix in notes._read, git-diff(1) and git-config(1) core.quotePath, and TeX's log format."""

import os
import random
import subprocess
import sys

import pytest

from hpc_hub.core.config import LatexSettings
from hpc_hub.latex import build, notes
from hpc_hub.latex.git import GitError
from hpc_hub.latex.git_shell import rev
from hpc_hub.latex.history import commits, diff
from hpc_hub.latex.history.diff_parse import parse_diff
from tests.helpers import CASES, SHELL_CHARS, LocalShell, on_linux_cluster, random_text


class Quiet(LocalShell):
    def __init__(self):
        self.lines = []

    def log(self, line):
        self.lines.append(line)


NOTE = {"id": "a1b2c3d4", "text": "Say where Section 2 starts", "done": False}
SHAPES = [
    pytest.param("null", id="null"),
    pytest.param("[]", id="a-list"),
    pytest.param('{"version": 1, "notes": [{"id": "a1b2c3d4", "text": "Say wh', id="cut-off"),
    pytest.param('{"version": 1, "notes": null}', id="notes-null"),
    pytest.param('{"version": 2, "notes": {"a1b2c3d4": {"id": "a1b2c3d4", "text": "Say where"}}}',
                 id="newer-version-dict"),
    pytest.param('{"version": 2, "pins": [{"id": "a1b2c3d4", "text": "Say where"}]}', id="newer-version-key"),
    pytest.param('{"version": 2, "notes": [{"id": "a1b2c3d4", "text": "Say where", "new": 1}]}',
                 id="newer-version-list"),
    pytest.param('{"version": 1, "notes": [{"id": "a1b2c3d4", "text": "Say where"}]}\r\n', id="crlf"),
    pytest.param('"notes"', id="a-string"),
]


@on_linux_cluster
@pytest.mark.parametrize("raw", SHAPES)
def test_notes_hpc_hub_cannot_read_are_kept_before_a_new_note_replaces_them(tmp_path, raw):
    """2026-12-07 (notes._read): a notes file that isn't HPC Hub's is kept as notes.json.bad before the next note
    writes over it. The same holds for every shape a newer HPC Hub or a hand edit could leave."""
    path = tmp_path / "hpc-hub" / "notes.json"
    path.parent.mkdir()
    path.write_text(raw)
    sh = Quiet()
    read, digest = notes._read(sh, str(path))
    assert notes._write(sh, str(path), [{**NOTE, "id": "e5f6a7b8"}], digest)
    kept = path.with_name("notes.json.bad")
    assert read or (kept.exists() and kept.read_text() == raw)


@on_linux_cluster
@pytest.mark.parametrize("raw", ["", "\n"], ids=["empty", "newline"])
def test_an_empty_notes_file_takes_a_new_note(tmp_path, raw):
    """An empty notes file holds no notes: adding one just works (nothing is lost by replacing it)."""
    path = tmp_path / "hpc-hub" / "notes.json"
    path.parent.mkdir()
    path.write_text(raw)
    sh = Quiet()
    read, digest = notes._read(sh, str(path))
    assert read == [] and notes._write(sh, str(path), [NOTE], digest)
    assert notes._read(sh, str(path))[0][0]["id"] == NOTE["id"]


def git(repo, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "jdoe",
           "GIT_AUTHOR_EMAIL": "jdoe@example.edu", "GIT_COMMITTER_NAME": "jdoe",
           "GIT_COMMITTER_EMAIL": "jdoe@example.edu"}
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, check=True).stdout


@pytest.fixture
def paper(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)  # the default core.quotePath, whatever this machine sets
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    r = tmp_path / "paper"
    git(tmp_path, "init", "-q", "-b", "main", str(r))
    (r / "caf\u00e9.tex").write_text("one\n")
    (r / "main.tex").write_text("\\input{caf\u00e9}\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "R\u00e9sum\u00e9 first")
    return r


@on_linux_cluster
def test_changes_name_non_ascii_files_as_they_are(paper):
    """git quotes non-ASCII names (core.quotePath, git-config(1)); History shows the real name."""
    (paper / "caf\u00e9.tex").write_text("one\ntwo\n")
    (paper / "na\u00efve.tex").write_text("new\n")
    files = {f["path"]: f for f in diff.changes(LocalShell(), str(paper))["files"]}
    assert set(files) == {"caf\u00e9.tex", "na\u00efve.tex"}
    assert files["caf\u00e9.tex"]["added"] == 1 and files["na\u00efve.tex"]["status"] == "A"


@on_linux_cluster
@pytest.mark.xfail(strict=True, reason='commits.numstat keeps git\'s quoting: the log lists "caf\\303\\251.tex" '
                                       "(with the quotes) for caf\u00e9.tex; git log runs without "
                                       "-c core.quotePath=false and numstat doesn't unquote like diff_parse does")
def test_the_log_names_non_ascii_files_as_they_are(paper):
    """The log's file list (History, each commit's files) names caf\u00e9.tex as caf\u00e9.tex, as changes() does."""
    (entry,) = commits.log(LocalShell(), str(paper))
    assert entry["subject"] == "R\u00e9sum\u00e9 first"
    assert sorted(f["path"] for f in entry["files"]) == ["caf\u00e9.tex", "main.tex"]


def test_rev_never_lets_a_name_reach_git_as_an_option_or_a_range():
    """git_shell.rev: what the app passes on to git as a branch, tag or commit. A name starting with '-' would be an
    option (git log --output=x writes a file) and 'a..b' a range, so both are refused. (A final newline gets past
    REV_RE's '$', but every caller quotes the name, so git just finds no such version.)"""
    rng = random.Random(1601)
    for case in range(CASES * 3):
        name = random_text(rng, 10, chars=SHELL_CHARS.replace("\n", "") + "-./@^~{}")
        try:
            got = rev(name)
        except GitError:
            continue
        assert got == name and not name.startswith("-") and ".." not in name, (case, name)
        assert not any(c in name for c in " \t\n'\"$`\\;&|<>()*?!#"), (case, name)
    for good in ("main", "v1.2", "HEAD~3", "origin/main", "a1b2c3d", "HEAD^{commit}"):
        assert rev(good) == good
    for bad in ("main..HEAD", "a...b", "-n", "--output=x", "", " main"):
        with pytest.raises(GitError):
            rev(bad)


def test_parse_diff_reads_back_random_hunks_with_their_line_numbers():
    """git-diff(1): a hunk '@@ -o,c +n,c @@' then lines starting ' ', '-' or '+'. Every row comes back with its
    text and its old and new line numbers, whatever the text looks like (even '--- a/x' or '@@' or 'diff --git')."""
    rng = random.Random(1602)
    tricky = ["--- a/x.tex", "+++ b/x.tex", "@@ -1 +1 @@", "diff --git a/y b/y", "", "\\ No newline", "rename to z"]
    for case in range(CASES):
        lines, want = ["diff --git a/x.tex b/x.tex", "--- a/x.tex", "+++ b/x.tex"], []
        o, n = rng.randint(1, 50), rng.randint(1, 50)
        lines.append(f"@@ -{o},9 +{n},9 @@ \\section{{A}}")
        for _ in range(rng.randint(1, 12)):
            k = rng.choice(" -+")
            text = rng.choice(tricky) if rng.random() < 0.3 else random_text(rng, 15, least=0).replace("\n", "")
            lines.append(k + text)
            want.append((k, o if k != "+" else None, n if k != "-" else None, text))
            o, n = o + (k != "+"), n + (k != "-")
        (f,) = parse_diff("\n".join(lines) + "\n")
        got = [(r["k"], r["o"], r["n"], r["t"]) for r in f["hunks"][0]["rows"]]
        assert f["path"] == "x.tex" and got == want, case
        assert f["added"] == sum(k == "+" for k, *_ in want) and f["removed"] == sum(k == "-" for k, *_ in want)


LOG = """This is pdfTeX, Version 3.141592653-2.6-1.40.26 (TeX Live 2024) (preloaded format=pdflatex)
(./main.tex
LaTeX2e <2023-11-01>
(/usr/share/texlive/texmf-dist/tex/latex/base/article.cls
Document Class: article 2023/05/17 v1.4n Standard LaTeX document class
) (./sections/intro.tex
LaTeX Warning: Citation `knuth84' on page 1 undefined on input line 7.
Overfull \\hbox (12.3pt too wide) in paragraph at lines 9--10
) (./sections/proof.tex) [1]
LaTeX Warning: Reference `fig:a' on page 2 undefined on input line 31.
Package hyperref Warning: Token not allowed in a PDF string (Unicode):
)
"""


def test_warnings_and_boxes_name_the_file_tex_was_reading():
    """TeX writes '(' and the file's name when it opens a file and ')' when it closes it; a warning belongs to the
    innermost file open at that point (A16: issues point at the right file and line)."""
    got = [(i["level"], i["file"], i["line"]) for i in build.issues(LOG)]
    assert got == [("warning", "intro.tex", 7), ("box", "intro.tex", 9), ("warning", "main.tex", 31),
                   ("warning", "main.tex", 0)]


def test_issues_take_any_log_without_a_traceback():
    """A build killed half way leaves any text in the log; issues() reads what it can: at most 200, each a file
    name, a line number and a message."""
    rng = random.Random(1603)
    bits = ["(", ")", "(./a.tex", "./a.tex:", "12: ", "LaTeX Warning: ", " on input line ", "Overfull \\hbox (1pt)",
            " at lines 3--4", "\n", ":", "\u00e9", "\x00"]
    for case in range(CASES):
        log = "".join(rng.choice(bits) if rng.random() < 0.6 else random_text(rng, 6) for _ in range(80))
        out = build.issues(log)
        assert len(out) <= 200, case
        for i in out:
            assert isinstance(i["line"], int) and i["line"] >= 0 and i["level"] in ("error", "warning", "box"), case
            assert "/" not in i["file"] and isinstance(i["message"], str), case
    many = "".join(f"./main.tex:{n}: Undefined control sequence.\n" for n in range(1, 500))
    assert len(build.issues(many)) == 200


@on_linux_cluster
def test_the_build_runs_latexmk_on_exactly_the_main_file_named(tmp_path):
    """build_script quotes the folder and the file (CONTRIBUTING.md: quote paths with shlex.quote): latexmk gets the
    main file's name as one word, run in its folder, and nothing in the name runs."""
    tools = tmp_path / "bin"
    tools.mkdir()
    fake = tools / "latexmk"
    fake.write_text('#!/bin/bash\nprintf "%s\\n" "$PWD" "${@: -1}" > "$OUT"\n')
    fake.chmod(0o755)
    rng = random.Random(1604)
    chars = "".join(c for c in SHELL_CHARS if c not in "/\n")
    for case in range(30):
        folder = tmp_path / "papers" / f"{case} {random_text(rng, 6, chars=chars)}."  # cd_part strips end spaces
        folder.mkdir(parents=True)
        name = random_text(rng, 10, chars=chars) + ".tex"
        out = tmp_path / f"out{case}"
        cmd = build.build_script(str(folder / name), LatexSettings())
        env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "OUT": str(out)}
        subprocess.run(["bash", "-c", cmd], env=env, capture_output=True, timeout=30)
        assert out.read_text() == f"{folder}\n{name}\n", (case, name)
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(["bin", "papers"] + [f"out{c}" for c in range(30)])


if sys.platform == "win32":
    pytestmark = pytest.mark.skip(reason="git and bash stand in for the cluster")


@on_linux_cluster
def test_the_papers_tree_never_lists_a_file_that_isnt_there(tmp_path, monkeypatch):
    """VA-nl1 (variant of H01): the Papers file tree lists each file under its own name, a newline or CR in it too."""
    import types

    from hpc_hub.api.methods.latex import files as latex_files
    (tmp_path / "main.tex").write_text("\\documentclass{article}\n")
    (tmp_path / "x\nf ghost.tex").write_text("")
    (tmp_path / "sub\r").mkdir()
    (tmp_path / "sub\r" / "a.tex").write_text("")
    fake = types.SimpleNamespace(connected=lambda cluster: types.SimpleNamespace(ssh=LocalShell()))
    monkeypatch.setattr(latex_files, "hub", lambda: fake)
    listed = latex_files.tree("wulver", str(tmp_path))
    assert sorted((e["kind"], e["path"]) for e in listed) == [
        ("d", "sub\r"), ("f", "main.tex"), ("f", "sub\r/a.tex"), ("f", "x\nf ghost.tex")], listed


@pytest.mark.xfail(strict=True, reason="sibling of VA-ts1: the GitHub sign-in tab is named hpchub-gh-%H%M%S, so two "
                   "in one second (or the same second another day) attach to the first one")
def test_two_github_sign_in_tabs_in_the_same_second_are_two_sessions(monkeypatch):
    import types

    from hpc_hub.api.methods.latex import github as gh_api
    s = types.SimpleNamespace(ssh=types.SimpleNamespace(argv=lambda line, tty=False: [line]))
    monkeypatch.setattr(gh_api, "hub", lambda: types.SimpleNamespace(connected=lambda c: s))
    monkeypatch.setattr(gh_api.time, "strftime", lambda fmt, *a: "141500")
    assert gh_api.gh_sign_in("wulver")["name"] != gh_api.gh_sign_in("wulver")["name"]
