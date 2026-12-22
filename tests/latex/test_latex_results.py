"""What a build of a paper says at its end, that Stop ends it on the cluster, and the PDF of a version."""

import os
import re
import shutil
import subprocess
import sys
import time

import pytest

from hpc_hub.api.methods.latex import build as api
from hpc_hub.api.methods.latex import version_pdf
from hpc_hub.core import remote
from hpc_hub.core.config import LatexSettings
from hpc_hub.core.text import t
from hpc_hub.latex import box, build, git, history, pdfdiff
from hpc_hub.latex.git import GitError
from tests.helpers import LocalShell

HAS_TEX = bool(shutil.which("latexmk") and shutil.which("pdflatex") and shutil.which("bibtex"))
needs_tex = pytest.mark.skipif(not HAS_TEX, reason="needs latexmk, pdflatex and bibtex")
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the build runs on the cluster, never on Windows")
DOC = "\\documentclass{article}\n\\usepackage{graphicx}\n\\begin{document}\n%s\n\\end{document}\n"


@pytest.fixture
def paper(tmp_path, monkeypatch):
    home, folder = tmp_path / "home", tmp_path / "repo"
    home.mkdir()
    folder.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    for args in (["init", "-q"], ["config", "user.name", "jdoe"], ["config", "user.email", "j@example.edu"]):
        g(folder, *args)
    return folder


def g(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True).stdout


def made(folder, text, engine="pdf"):
    (folder / "main.tex").write_text(text)
    script = build.build_script(str(folder / "main.tex"), LatexSettings(engine=engine))
    res = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=300)
    return res.returncode, build.issues(res.stdout + res.stderr)


def errors(found):
    return [(i["file"], i["line"], i["message"]) for i in found if i["level"] == "error"]


@needs_tex
def test_warnings_that_a_later_pass_solved_are_not_shown(paper):
    (paper / "r.bib").write_text("@misc{a, title={A}, author={B}}\n")
    code, found = made(paper, DOC % ("\\section{X}\\label{x} See \\ref{x} and \\cite{a}, not \\ref{nowhere}."
                                     "\\bibliographystyle{plain}\\bibliography{r}"))
    said = [i["message"] for i in found if i["level"] == "warning"]
    assert code == 0 and len(said) == 2 and "nowhere" in said[0] and "undefined references" in said[1], said


@needs_tex
def test_a_missing_end_of_the_document_is_an_error(paper):
    code, found = made(paper, "\\documentclass{article}\\begin{document}Hi\n")
    assert code and errors(found) == [("main.tex", 0, str(t("backend.latex.build.noEnd")))]


@needs_tex
def test_a_broken_bib_file_is_an_error_with_its_line(paper):
    (paper / "r.bib").write_text("@misc{a,\n  title={A}\n  author={B}\n}\n")
    code, found = made(paper, DOC % "\\cite{a}\\bibliographystyle{plain}\\bibliography{r}")
    assert code and errors(found) == [("r.bib", 3, "I was expecting a `,' or a `}'")]


@needs_tex
def test_a_bib_file_that_is_not_there_is_an_error(paper):
    code, found = made(paper, DOC % "\\cite{a}\\bibliographystyle{plain}\\bibliography{gone}")
    assert any("gone.bib" in m for _, _, m in errors(found)) or code == 0, found


def test_bibtex_and_biber_errors():
    log = ("I couldn't open style file odd.bst\n---line 4 of file main.aux\n"
           "Repeated entry---line 8 of file refs.bib\n : @misc{a\n"
           "Warning--empty journal in a\n--line 5 of file refs.bib\n"
           "I found no \\citation commands---while reading file main.aux\n"
           "ERROR - BibTeX subsystem: /tmp/biber_tmp_x1/refs.bib_4711.utf8, line 5, syntax error: found \"a\"\n"
           "INFO - ERRORS: 1\n[12] Biber.pm:1> ERROR - Cannot find 'gone.bib'!\n")
    assert errors(build.issues(log)) == [
        ("main.aux", 4, "I couldn't open style file odd.bst"), ("refs.bib", 8, "Repeated entry"),
        ("main.aux", 0, "I found no \\citation commands"),
        ("refs.bib", 5, "syntax error: found \"a\""), ("", 0, "Cannot find 'gone.bib'!")]


def test_an_error_with_its_line_is_not_said_again_without_one():
    log = ("./main.tex:3: Undefined control sequence.\nl.3 \\oops\n!  ==> Fatal error occurred, no output PDF file "
           "produced!\n")
    assert errors(build.issues(log)) == [("main.tex", 3, "Undefined control sequence.")]
    assert errors(build.issues("!pdfTeX error: pdflatex (file a.png): cannot find image file\n"
                               " ==> Fatal error occurred\n")) \
        == [("", 0, "pdfTeX error: pdflatex (file a.png): cannot find image file")]


def test_a_warning_of_a_package_on_two_lines_is_whole():
    log = ("(./main.tex\nPackage hyperref Warning: Token not allowed in a PDF string (Unicode):\n"
           "(hyperref)                removing `\\cite' on input line 5.\n\n"
           "Class odd Warning: one\n(odd)     two\n(odd)     three.\nplain text\n(other) x)\n")
    assert [(i["file"], i["line"], i["message"]) for i in build.issues(log)] == [
        ("main.tex", 5, "Token not allowed in a PDF string (Unicode): removing `\\cite'"),
        ("main.tex", 0, "one two three")]


def test_only_the_end_of_a_very_long_log_is_kept(monkeypatch):
    said = []
    monkeypatch.setattr(api, "LOG_LIMIT", 1000)
    monkeypatch.setattr(api, "hub", lambda: type("H", (), {"emit": lambda self, *a: said.append(a)})())
    b = api.Build("x", "c", "/p/main.tex")
    prints = f"print({box.WARNING!r})\nfor i in range(500): print(f'line {{i}}')"
    b.proc = subprocess.Popen([sys.executable, "-c", prints], text=True, stdout=subprocess.PIPE)
    api._stream_log(b)
    log = "".join(b.log)
    assert log.endswith("line 499\n") and len(log) <= 1000 and b.warned == [box.WARNING + "\n"]


@pytest.mark.parametrize("log", [
    "a line\n" * 170_000, "-" * 1_200_000, "a.tex" * 240_000, "! e\n" * 300_000, "(" * 300_000,
    "".join(f"! e{i}\n" for i in range(100_000)), "ERROR - " * 150_000,
    "Package a Warning: x\n" + "(a) b\n" * 200_000, "main.tex:" + "1" * 10_000 + ": x\n",
    "(" * 500_000 + "\n" + "".join(f"LaTeX Warning: {i}.\n" for i in range(20_000)),
], ids=lambda log: log[:9].strip())
def test_an_odd_log_is_read_in_seconds(log):
    start = time.process_time()
    build.issues(log)
    assert time.process_time() - start < 10  # under 1 s here; minutes when the time grows with the square


class OnLogin(LocalShell):
    """The login node, with a job on another computer: what goes there finds nothing of what runs here."""

    def __init__(self):
        self.elsewhere = []

    def run(self, command, timeout=60, fast=None):
        self.elsewhere.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    def on_login(self, command, timeout=60, fast=None):
        there = subprocess.Popen(self.argv(command), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = there.communicate(timeout=timeout)  # too long: only the local ssh ends, not what it started there
        return subprocess.CompletedProcess(command, there.returncode, out, err)


class Hub:
    def __init__(self):
        self.said, self.ssh = [], OnLogin()
        self.cfg = type("C", (), {"latex": LatexSettings()})()
        self.allocation = None

    def connected(self, _cluster):
        return self

    def emit(self, *event):
        self.said.append(event)


def until(what, seconds=60):
    end = time.monotonic() + seconds
    while not what() and time.monotonic() < end:
        time.sleep(0.1)
    return what()


def gone(pid):
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
    return state.strip()[:1] in "Z"


@pytest.fixture
def latexmk(tmp_path, monkeypatch):
    """Puts a latexmk with this text in place of the real one."""
    def put(text):
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin/latexmk").write_text(f'#!/bin/bash\ncase "$*" in *-dir-report*) exit 0;; esac\n{text}\n')
        (tmp_path / "bin/latexmk").chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    return put


SLOW = {"asks once": "sleep 300 & echo $! $$ > pid; wait",
        "ignores it": "trap '' TERM; sleep 300 & echo $! $$ > pid; wait; wait",
        "a child ignores it": "(trap '' TERM; exec sleep 300 >/dev/null 2>&1) & echo $! $$ > pid; wait"}


@pytest.mark.parametrize("setup", ["", "true"])
@pytest.mark.parametrize("kind", SLOW)
def test_stop_ends_the_build_on_the_cluster(paper, latexmk, monkeypatch, kind, setup):
    latexmk(SLOW[kind])
    pid = paper / "pid"  # in the paper: a build writes nowhere else
    (paper / "main.tex").write_text("x")
    h = Hub()
    h.cfg.latex.setup = setup and f'export PATH="{os.environ["PATH"]}"'
    monkeypatch.setattr(api, "hub", lambda: h)
    other = subprocess.Popen(["bash", "-c", ": hpc-hub-run-ffffffffffff; sleep 300; exit $?"])
    try:
        id_ = api.build("c", str(paper / "main.tex"))["id"]
        assert until(lambda: pid.exists() and pid.read_text().strip())
        api.stop(id_)
        assert until(lambda: any(e[0] == "latex-build" for e in h.said))
        end = next(e[1] for e in h.said if e[0] == "latex-build")
        assert end["stopped"] and not end["ok"] and not h.ssh.elsewhere
        assert all(gone(p) for p in pid.read_text().split()) and other.poll() is None
    finally:
        subprocess.run(["pkill", "-P", str(other.pid)])
        other.wait(10)


@pytest.mark.parametrize("why", ["some is left", "no connection"])
def test_a_build_that_may_still_run_is_not_called_stopped(paper, latexmk, monkeypatch, why):
    latexmk("echo > pid; sleep 5")
    (paper / "main.tex").write_text("x")
    h = Hub()
    monkeypatch.setattr(api, "hub", lambda: h)
    id_ = api.build("c", str(paper / "main.tex"))["id"]
    assert until((paper / "pid").exists)

    def on_login(command, timeout=60, fast=None):
        if why == "no connection":
            raise OSError("not connected")
        return subprocess.CompletedProcess(command, 1, "", "")
    h.ssh.on_login = on_login
    api.stop(id_)
    assert until(lambda: any(e[0] == "latex-build" for e in h.said))
    end = next(e[1] for e in h.said if e[0] == "latex-build")
    assert not end["stopped"] and not end["ok"] and end["issues"][0]["message"] == t("backend.latex.build.mayRun")


@pytest.mark.parametrize("same", [False, True])
def test_a_program_that_got_the_number_of_another_is_left_alone(monkeypatch, same):
    other = subprocess.Popen(["sleep", "300"])
    # as if an earlier look had seen this number, with its own start time or another program's
    known = f'left=" {other.pid}:$(at {other.pid})"' if same else f'left=" {other.pid}:1"'
    monkeypatch.setattr(remote, "_STOP", remote._STOP.replace("\nleft= n=0", f"\n{known} n=0"))
    try:
        res = subprocess.run(["bash", "-c", remote.stop_script("abcdef012345")], timeout=60)
        assert res.returncode == 0 and (other.poll() is not None) == same
    finally:
        other.kill()
        other.wait(10)


@pytest.mark.parametrize("ends", ["TERM", "KILL"])
def test_a_version_that_takes_too_long_leaves_nothing(paper, latexmk, monkeypatch, ends):
    latexmk("trap '' TERM; echo $$ > pid; sleep 300; sleep 300" if ends == "KILL" else "echo $$ > pid; sleep 300")
    (paper / "main.tex").write_text("x")
    commit(paper)
    h = Hub()
    h.ssh.run = lambda command, timeout=60, fast=None: LocalShell.run(h.ssh, command, timeout)
    monkeypatch.setattr(version_pdf, "hub", lambda: h)
    monkeypatch.setattr(api, "hub", lambda: h)
    monkeypatch.setattr(version_pdf, "BUILD_SECONDS", 5)
    version_pdf.git_pdf("c", str(paper), str(paper / "main.tex"), "HEAD")
    assert until(lambda: list((paper / ".git/hpc-hub").glob("wt-*/pid")), 5)
    pid = next((paper / ".git/hpc-hub").glob("wt-*/pid")).read_text()
    assert until(lambda: h.said) and not h.said[0][1]["ok"] and "not ready after" in h.said[0][1]["error"]
    assert gone(pid.strip()) and not list((paper / ".git/hpc-hub").glob("wt-*"))


def commit(folder):
    g(folder, "add", "-A")
    g(folder, "commit", "-qm", "x")


def pdf(folder, main="main.tex", version="", against=None, **kw):
    p = pdfdiff.plan(LocalShell(), str(folder), str(folder / main), version, against, LatexSettings(**kw))
    if not p["cached"]:
        res = subprocess.run(["bash", "-c", p["script"]], capture_output=True, text=True, timeout=300)
        assert res.returncode == 0, res.stdout[-2500:] + res.stderr[-1500:]
    return p


@needs_tex
@pytest.mark.parametrize("name", ["gen/part", "./gen/part"])
def test_the_pdf_of_the_files_now_has_files_git_ignores(paper, name):
    (paper / ".gitignore").write_text("gen/\n*.log\n")
    (paper / "gen").mkdir()
    (paper / "gen/part.tex").write_text("one\n")
    (paper / "main.tex").write_text(DOC % f"\\input{{{name}}}")
    commit(paper)
    first = pdf(paper)
    assert not first["cached"] and pdf(paper)["cached"]
    (paper / "gen/part.tex").write_text("another text\n")  # git can't see it change, the PDF does
    assert not pdf(paper)["cached"]
    assert g(paper, "status", "--porcelain") == "" and (paper / "gen/part.tex").read_text() == "another text\n"
    then = (paper / "gen/part.tex").stat()
    pdf(paper)
    (paper / "gen/part.tex").write_text("anotherXtext\n")
    os.utime(paper / "gen/part.tex", ns=(then.st_atime_ns, then.st_mtime_ns))
    assert not pdf(paper)["cached"]


def test_only_you_can_enter_the_folder_a_version_is_built_in(paper, latexmk):
    latexmk("cd ../..; perl -e 'printf qq(mode=%o\\n), (stat)[2] & 0777 for @ARGV' "
            ". notes/key.txt notes/open.txt; exit 1")
    (paper / ".gitignore").write_text("notes/\n")
    (paper / "a/b").mkdir(parents=True)
    (paper / "a/b/main.tex").write_text("x")
    commit(paper)
    (paper / "notes").mkdir()
    for name, mode in (("key", 0o600), ("open", 0o644)):
        (paper / f"notes/{name}.txt").write_text("k")
        (paper / f"notes/{name}.txt").chmod(mode)
    plan = pdfdiff.plan(LocalShell(), str(paper), str(paper / "a/b/main.tex"), "", None, LatexSettings())
    res = subprocess.run(["bash", "-c", plan["script"]], capture_output=True, text=True, timeout=60)
    assert re.findall("mode=(.+)", res.stdout + res.stderr) == ["700", "600", "644"], res.stdout + res.stderr


def test_the_papers_own_files_are_copied_first(paper, monkeypatch):
    monkeypatch.setattr(pdfdiff, "USED_FILE", 300)
    monkeypatch.setattr(pdfdiff, "USED_ALL", 1000)
    (paper / ".gitignore").write_text("*.dat\n*.png\n*.pdf\n")
    for name, size in (("data/1.dat", 300), ("data/2.dat", 300), ("data/3.dat", 300), ("data/4.dat", 100),
                       ("p/fig.png", 200), ("p/big.png", 301), ("p/main.pdf", 5), ("-x.dat", 1), ("p q/o'x.png", 1)):
        (paper / name).parent.mkdir(exist_ok=True)
        (paper / name).write_bytes(b"x" * size)

    def chosen(main):
        res = subprocess.run(["bash", "-c", pdfdiff.ignored(str(paper), main, "cat")], capture_output=True, text=True)
        return res.stdout.split("\0")[:-1], pdfdiff.LEFT_OUT in res.stderr
    files, said = chosen("p/main.tex")
    assert said
    assert files == ["./p/fig.png", "./-x.dat", "./data/1.dat", "./data/2.dat", "./data/4.dat", "./p q/o'x.png"]
    assert chosen("p q/main.tex")[0][0] == "./p q/o'x.png"
    monkeypatch.setattr(pdfdiff, "USED_FILE", 5000)
    monkeypatch.setattr(pdfdiff, "USED_ALL", 5000)
    files, said = chosen("main.tex")
    assert len(files) == 9 and not said
    assert "500 MB" in str(pdfdiff.explain(1, pdfdiff.LEFT_OUT + "\n", "c", False))


def test_a_folder_left_by_a_build_that_was_cut_off_goes(paper, latexmk):
    latexmk("exit 1")
    (paper / "main.tex").write_text("x")
    commit(paper)
    at = paper / ".git/hpc-hub"
    for name in ("wt-old", "wt-running"):
        (at / name).mkdir(parents=True)
    os.utime(at / "wt-old", (time.time() - 7200,) * 2)
    plan = pdfdiff.plan(LocalShell(), str(paper), str(paper / "main.tex"), "HEAD", None, LatexSettings())
    subprocess.run(["bash", "-c", plan["script"]], capture_output=True, timeout=60)
    assert [p.name for p in at.glob("wt-*")] == ["wt-running"]


@needs_tex
def test_a_kept_pdf_is_of_the_same_paper_and_engine(paper):
    for name in ("main.tex", "other.tex"):
        (paper / name).write_text(DOC % name)
    commit(paper)
    kept = pdf(paper, version="HEAD")["pdf"]
    assert pdf(paper, version="HEAD")["cached"]
    assert pdf(paper, "other.tex", "HEAD")["pdf"] != kept
    plan = pdfdiff.plan(LocalShell(), str(paper), str(paper / "main.tex"), "HEAD", None, LatexSettings("", "xelatex"))
    assert not plan["cached"] and plan["pdf"] != kept


def test_a_version_that_fails_without_a_line_says_the_error():
    said = str(pdfdiff.explain(12, "! Emergency stop.\n<*> main.tex\n", "c", False))
    assert "\\end{document}" in said and "line 0" not in said


def test_compare_says_when_new_files_are_left_out(paper):
    (paper / "main.tex").write_text("x\n")
    commit(paper)
    for i in range(100):
        (paper / f"n{i}.txt").write_text("a\n")
    assert history.changes(LocalShell(), str(paper))["truncated"] is False
    (paper / "one more.txt").write_text("a\n")
    c = history.changes(LocalShell(), str(paper))
    assert len(c["files"]) == 100 and c["truncated"] is True


def test_a_repository_of_someone_else_is_said(paper, tmp_path, monkeypatch):
    assert history.state(LocalShell(), str(tmp_path))["root"] == "" and git.info(LocalShell(), str(tmp_path)).root == ""
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    for read in (history.state, git.info):
        with pytest.raises(GitError, match="safe.directory"):
            read(LocalShell(), str(paper))


def test_with_no_name_set_the_login_is_shown(paper):
    g(paper, "config", "--unset", "user.name")
    st = history.state(LocalShell(), str(paper))
    assert (st["user"], st["email"]) == (st["login"], "j@example.edu")
