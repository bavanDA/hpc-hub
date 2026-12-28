"""What a build of a paper says at its end, that Stop ends it on the cluster, and the PDF of a version."""

import os
import re
import secrets
import shlex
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
from tests.helpers import LocalShell, counted_ps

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
@pytest.mark.usefixtures("kills_soon")
@pytest.mark.alone_on_macos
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
@pytest.mark.alone_on_macos
def test_a_program_that_got_the_number_of_another_is_left_alone(monkeypatch, same):
    other = subprocess.Popen(["sleep", "300"])
    # as if an earlier look had seen this number, with its own start time or another program's
    known = f'at {other.pid}; left=" {other.pid}:$began"' if same else f'left=" {other.pid}:1"'
    monkeypatch.setattr(remote, "_STOP", remote._STOP.replace("\nleft= n=0", f"\n{known} n=0"))
    try:
        code = stopped(secrets.token_hex(6))
        # without /proc, none of the run was seen: that is not the same as "nothing of it is left"
        assert code == (0 if same or os.path.exists("/proc/self/stat") else 1)
        assert (other.poll() is not None) == same
    finally:
        other.kill()
        other.wait(10)


def stopped(token):
    code = subprocess.run(["bash", "-c", remote.stop_script(token)], timeout=60).returncode
    if code and not os.path.exists("/proc/self/stat"):  # Stop can't tell whose these are: a failed test names them
        rows = subprocess.run(["ps", "-A", "-o", "ppid=,uid=,pid=,etime=,comm="], capture_output=True, text=True).stdout
        print("yours without a parent:", *(r for r in rows.splitlines() if r.split()[:2] == ["1", str(os.getuid())]),
              sep="\n")
    return code


def stop_waits(monkeypatch, kill, most):
    """Stop ends what doesn't listen after kill seconds, not 10, and gives up after most, not 15."""
    script = remote._STOP
    assert script.count("$SECONDS -lt 10 ") == script.count("$SECONDS -lt 15 ") == 1
    monkeypatch.setattr(remote, "_STOP", script.replace("$SECONDS -lt 10 ", f"$SECONDS -lt {kill} ").replace(
        "$SECONDS -lt 15 ", f"$SECONDS -lt {most} "))


@pytest.fixture
def kills_soon(monkeypatch):
    stop_waits(monkeypatch, 3, 15)


@pytest.fixture
def gives_up_early(monkeypatch):
    stop_waits(monkeypatch, 3, 5)


@pytest.fixture
def token():
    """New for each test: they run at the same time, also those of others on this computer."""
    return secrets.token_hex(6)


@pytest.fixture
def pids(tmp_path):
    """Files that programs of the test write their numbers to; what is still there is ended."""
    path = tmp_path / "pids"
    path.touch()
    yield path
    for pid in path.read_text().split():
        if not gone(pid):
            os.kill(int(pid), 9)


@pytest.mark.skipif(not os.path.exists("/proc/self/environ"), reason="the mark is read from /proc (Linux clusters)")
def test_a_program_that_left_its_parent_is_stopped_by_its_mark(pids, token):
    leaves = f"(setsid bash -c 'echo $$ >> {pids}; exec sleep 300' >/dev/null 2>&1 &) ; sleep 0.5"
    subprocess.run(["bash", "-c", remote.stoppable(leaves, token)], timeout=20)
    subprocess.Popen(["bash", "-c", remote.stoppable(leaves, secrets.token_hex(6))]).wait(20)  # of another build
    first, other = pids.read_text().split()
    assert stopped(token) == 0
    assert gone(first) and not gone(other)


def without_proc(monkeypatch, adopts="0"):
    """As on macOS, where ps tells. adopts: which program gets the ones that left their parent (there: 1)."""
    script = remote._STOP.replace("/proc/self/stat", "/nowhere")
    if sys.platform != "darwin":
        assert "$2 == 1 &&" in script
        script = script.replace("$2 == 1 &&", f"$2 == {adopts} &&")
    monkeypatch.setattr(remote, "_STOP", script)


LEAVES = ("import subprocess, sys; n = subprocess.DEVNULL; print(subprocess.Popen(['sleep', '300'], "
          "start_new_session=True, stdin=n, stdout=n, stderr=n).pid)")


def test_without_a_mark_to_read_a_program_that_left_its_parent_is_not_called_ended(pids, token, monkeypatch):
    """macOS doesn't show another program's environment: Stop can't tell whose it is, and says that some may be left."""
    stays = f"echo $$ >> {pids}; {shlex.quote(sys.executable)} -c {shlex.quote(LEAVES)} >> {pids}; sleep 300; :"
    p = subprocess.Popen(["bash", "-c", remote.stoppable(f"bash -c {shlex.quote(stays)}", token)])
    assert until(lambda: len(pids.read_text().split()) == 2)
    first, left = pids.read_text().split()
    adopts = subprocess.run(["ps", "-o", "ppid=", "-p", left], capture_output=True, text=True).stdout.strip()
    without_proc(monkeypatch, adopts)
    assert stopped(token) == 1
    p.wait(10)
    assert gone(first) and not gone(left)


@pytest.fixture
def launchd(token, pids, monkeypatch, tmp_path):
    """As on macOS, with a run, and a program that isn't the run's and has no parent. launchd(label) puts a launchctl in
    place that gives it this label, and then does what the text after it says."""
    run = subprocess.Popen(["bash", "-c", remote.stoppable("sleep 300", token)])
    left = subprocess.run([sys.executable, "-c", LEAVES], capture_output=True, text=True, check=True).stdout.strip()
    pids.write_text(f"{left}\n")
    without_proc(monkeypatch, f"$2 && $1 == {left}")  # only that one is looked at where others run beside this test
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")

    def put(label, then="exit 0"):
        (tmp_path / "launchctl").write_text(f"#!/bin/sh\nprintf 'PID\\tStatus\\tLabel\\n{left}\\t0\\t{label}\\n"
                                            f"-\\t0\\tcom.apple.other\\n'\n{then}\n")
        (tmp_path / "launchctl").chmod(0o755)
    yield put
    run.wait(10)
    assert not gone(left)


@pytest.mark.parametrize("label,then,code", [
    ("com.apple.cloudphotod", "exit 0", 0), ("com.apple.cloudphotod", "exit 1", 1), ("org.example.helper", "exit 0", 1),
    ("application.com.apple.Terminal.1.2", "exit 0", 1), ("com.apple.xpc.launchd.oneshot.0x1.helper", "exit 0", 1)])
@pytest.mark.alone_on_macos
def test_what_macos_starts_meanwhile_is_not_the_runs(token, launchd, label, then, code):
    """Some of its own programs show only a name in ps, as the run's do: launchd tells them apart."""
    launchd(label, then)
    assert stopped(token) == code


@pytest.mark.alone_on_macos
def test_a_launchd_that_hangs_holds_nothing_up(token, launchd, pids):
    launchd("com.apple.cloudphotod", f"echo $$ >> {pids}; exec sleep 300")
    assert stopped(token) == 1  # within the 60 seconds it has there


@pytest.mark.parametrize("slow", ["sleep 3; exec {} \"$@\"", "{} \"$@\"; sleep 3"])
@pytest.mark.usefixtures("gives_up_early")
@pytest.mark.alone_on_macos
def test_with_a_slow_ps_what_may_be_the_runs_is_not_called_ended(token, launchd, tmp_path, slow):
    """It began just after the run: its age is compared with the run's, which ps said earlier."""
    launchd("org.example.helper")
    real = shutil.which("ps")
    (tmp_path / "ps").write_text(
        f'#!/bin/sh\ncase "$*" in *etime*) {slow.format(real)}; exit;; esac\nexec {real} "$@"\n')
    (tmp_path / "ps").chmod(0o755)
    assert stopped(token) == 1


@pytest.mark.alone_on_macos
def test_launchd_is_asked_after_the_programs_were_listed(token, launchd, tmp_path):
    """The other way round, a program of the run could get the number of one of macOS's own that ended in between."""
    asked, real = tmp_path / "asked", shutil.which("ps")
    launchd("com.apple.cloudphotod", f"echo launchctl >> {asked}")
    (tmp_path / "ps").write_text(f'#!/bin/sh\necho "$*" >> {asked}\nexec {real} "$@"\n')
    (tmp_path / "ps").chmod(0o755)
    assert stopped(token) == 0
    said = asked.read_text().splitlines()
    assert "launchctl" in said and all("etime" in said[i - 1] for i, x in enumerate(said) if x == "launchctl")


def test_without_a_mark_to_read_nothing_seen_is_not_called_ended(token, monkeypatch):
    without_proc(monkeypatch)
    assert stopped(token) == 1


@pytest.mark.alone_on_macos
def test_without_a_mark_to_read_hundreds_are_asked_at_once(pids, token, monkeypatch, tmp_path):
    without_proc(monkeypatch)
    many = f"echo $$ >> {pids}; for i in $(seq 300); do sleep 300 & echo $! >> {pids}; done; wait"
    p = subprocess.Popen(["bash", "-c", remote.stoppable(f"bash -c {shlex.quote(many)}", token)])
    assert until(lambda: len(pids.read_text().split()) == 301)
    looks = counted_ps(tmp_path, monkeypatch)
    assert stopped(token) == 0 and 0 < looks() < 100  # not one for each
    p.wait(10)
    assert all(gone(pid) for pid in pids.read_text().split())


@pytest.mark.skipif(not os.path.exists("/proc/self/comm"), reason="a program's name is set through /proc")
@pytest.mark.alone_on_macos
def test_a_program_with_an_odd_name_is_stopped_with_what_it_started(pids, token):
    """The name is in the line that says its parent and start: with a line's end, brackets and numbers here."""
    odd = ("import os, subprocess, time; open('/proc/self/comm', 'w').write('a) S 1 \\n9 (b) Z')\n"
           f"p = subprocess.Popen(['sleep', '300'], env={{}})\n"
           f"open({str(pids)!r}, 'a').write(f'{{os.getpid()}} {{p.pid}}\\n')\ntime.sleep(300)")
    run = f"{shlex.quote(sys.executable)} -c {shlex.quote(odd)}"
    p = subprocess.Popen(["bash", "-c", remote.stoppable(run, token)])
    assert until(lambda: len(pids.read_text().split()) == 2)
    assert stopped(token) == 0
    p.wait(10)
    assert all(gone(pid) for pid in pids.read_text().split())


@pytest.mark.skipif(not (shutil.which("setsid") and os.path.exists("/proc/self/environ")), reason="needs setsid, /proc")
@pytest.mark.alone_on_macos
def test_what_the_setup_leaves_running_is_not_the_builds(paper, latexmk, monkeypatch, tmp_path):
    """A tmux server, say, that the person's own setup began; the same from the build ends with it."""
    latexmk("(setsid sleep 300 >/dev/null 2>&1 & echo $! > left); echo > pid; sleep 300")
    (paper / "main.tex").write_text("x")
    h = Hub()
    h.cfg.latex.setup = (f'export PATH="{os.environ["PATH"]}"; '
                         f"(setsid sleep 300 >/dev/null 2>&1 </dev/null & echo $! > {tmp_path}/helper)")
    monkeypatch.setattr(api, "hub", lambda: h)
    id_ = api.build("c", str(paper / "main.tex"))["id"]
    assert until((paper / "pid").exists)
    helper, left = (tmp_path / "helper").read_text().strip(), (paper / "left").read_text().strip()
    try:
        api.stop(id_)
        assert until(lambda: any(e[0] == "latex-build" for e in h.said))
        assert next(e[1] for e in h.said if e[0] == "latex-build")["stopped"]
        assert gone(left) and not gone(helper)
    finally:
        for pid in (helper, left):
            if not gone(pid):
                os.kill(int(pid), 9)


@pytest.mark.parametrize("proc", [True, False])
@pytest.mark.alone_on_macos
def test_all_that_a_run_started_in_turn_is_stopped(pids, token, monkeypatch, proc):
    if not proc:  # with /proc, as on a cluster, Stop keeps its real times: the 10 seconds until KILL too
        stop_waits(monkeypatch, 3, 15)
        without_proc(monkeypatch)
    tree = (f"echo $$ >> {pids}; (trap '' TERM; sleep 300 & echo $! >> {pids}; wait) & "
            f"sleep 300 & echo $! >> {pids}; wait")
    p = subprocess.Popen(["bash", "-c", remote.stoppable(f"bash -c {shlex.quote(tree)}", token)])
    assert until(lambda: len(pids.read_text().split()) == 3)
    assert stopped(token) == 0
    p.wait(10)
    assert all(gone(pid) for pid in pids.read_text().split())


@pytest.mark.skipif(not os.path.exists("/proc/self/environ"), reason="the mark is read from /proc (Linux clusters)")
@pytest.mark.alone_on_macos
def test_programs_started_all_the_time_are_stopped(pids, token, monkeypatch):
    """Each of them is asked to end, also one that began meanwhile: all are gone without a KILL, however long a busy
    computer takes."""
    assert remote._STOP.count("tell -KILL $left") == remote._STOP.count("$SECONDS -lt 15") == 1
    monkeypatch.setattr(remote, "_STOP", remote._STOP.replace("tell -KILL $left", ":").replace(
        "$SECONDS -lt 15", "$SECONDS -lt 45"))
    many = f"echo $$ >> {pids}; while [ $SECONDS -lt 150 ]; do sleep 300 & echo $! >> {pids}; sleep 0.05; done"
    p = subprocess.Popen(["bash", "-c", remote.stoppable(f"bash -c {shlex.quote(many)}", token)])
    assert until(lambda: len(pids.read_text().split()) > 20)
    assert stopped(token) == 0
    p.wait(10)
    assert all(gone(pid) for pid in pids.read_text().split())


@pytest.mark.parametrize("proc", [True, False])
@pytest.mark.usefixtures("gives_up_early")
def test_a_number_given_again_while_it_is_looked_at_is_left_alone(pids, token, monkeypatch, proc):
    """The programs with the mark are listed, and one of the numbers is another program's than in the table."""
    other = subprocess.Popen(["sleep", "300"])
    if not proc:
        without_proc(monkeypatch)
    reads_ps = not proc or not os.path.exists("/proc/self/stat")  # a Mac has no /proc at all
    script = remote._STOP.replace("\nleft= n=0", f"\nmarked() {{ echo {other.pid} read; }}\n"
                                  f"table() {{ printf 'all %s 1 1\\n' $$ {other.pid}; }}\nleft= n=0")
    if reads_ps:  # there at() reads the table: this one stays the real one
        script = script.replace("  at() { began=$(table |", "  at() { began=$(ps_table |").replace(
            "  table() {\n    LC_ALL=C ps", "  ps_table() {\n    LC_ALL=C ps")
        assert script.count("ps_table") == 2
    monkeypatch.setattr(remote, "_STOP", script)
    try:
        assert stopped(token) == 1 and other.poll() is None
    finally:
        other.kill()
        other.wait(10)


@pytest.mark.parametrize("proc", [True, False])
def test_a_number_given_again_after_it_was_seen_is_left_alone(token, monkeypatch, proc):
    """With the system's own list of programs: one that has the number of a program of the run, but began at another
    time, is neither counted nor asked to end. By its own time it is both."""
    if not proc:
        without_proc(monkeypatch)
    other = subprocess.Popen(["sleep", "300"])
    parts = remote._STOP.partition("\nleft= n=0")[0]

    def after(told):
        lines = (f"{parts}\nat {other.pid}; left={other.pid}:{told}; seen=$left; look; echo \"[$left]\"\n"
                 "tell -TERM $seen; tell -KILL $seen")
        res = subprocess.run(["bash", "-c", lines], env={**os.environ, "SEEN": f"hpc-hub-run-[{token[0]}]{token[1:]}"},
                             capture_output=True, text=True, timeout=60)
        assert res.returncode == 0, res.stderr
        return res.stdout.strip()
    try:
        assert after("${began}1") == "[]"
        time.sleep(0.5)
        assert other.poll() is None
        assert after("$began").startswith(f"[ {other.pid}:")
        assert other.wait(10) in (-15, -9)
    finally:
        if other.poll() is None:
            other.kill()
            other.wait(10)


def orphans_go_to():
    """The process that a program gets as its parent when its own has ended."""
    out = subprocess.run(["bash", "-c", "(setsid sleep 30 >/dev/null 2>&1 & echo $!)"], capture_output=True,
                         text=True)
    time.sleep(0.3)
    out = subprocess.run(["ps", "-o", "ppid=", "-p", out.stdout.strip()], capture_output=True, text=True)
    return out.stdout.strip()


@pytest.mark.parametrize("proc,fails", [
    (True, "awk"), (True, "cat"), (True, "grep"), (True, "sed"), (False, "awk"), (False, "ps"), (False, "id"),
    (False, "date")])
@pytest.mark.usefixtures("gives_up_early")
def test_without_a_list_of_programs_none_is_called_ended(pids, token, tmp_path, monkeypatch, proc, fails):
    if proc and not os.path.exists("/proc/self/stat"):
        pytest.skip("the list is read from /proc (Linux clusters)")
    if not proc:
        without_proc(monkeypatch, orphans_go_to())
    # with one that left its parent: only its mark tells, or that it is yours
    p = subprocess.Popen(["bash", "-c", remote.stoppable(
        f"echo $$ >> {pids}; (setsid sleep 300 & echo $! >> {pids}); sleep 300 & echo $! >> {pids}; wait", token)])
    assert until(lambda: len(pids.read_text().split()) == 3)
    (tmp_path / "none").mkdir()
    (tmp_path / "none" / fails).write_text("#!/bin/bash\nexit 127\n")
    (tmp_path / "none" / fails).chmod(0o755)
    path = os.environ["PATH"]
    monkeypatch.setenv("PATH", f"{tmp_path / 'none'}{os.pathsep}{path}")
    try:
        assert stopped(token) == 1
    finally:
        monkeypatch.setenv("PATH", path)
        if p.poll() is None:
            p.kill()
        p.wait(10)


@pytest.mark.parametrize("ends", ["TERM", "KILL"])
@pytest.mark.usefixtures("kills_soon")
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
    assert until(lambda: list((paper / ".git/hpc-hub").glob("wt-*/pid")))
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


@pytest.mark.gnu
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
    assert files == ["./p/fig.png", "./p q/o'x.png", "./-x.dat", "./data/1.dat", "./data/2.dat", "./data/4.dat"]
    assert chosen("p q/main.tex")[0][0] == "./p q/o'x.png"
    monkeypatch.setattr(pdfdiff, "USED_FILE", 5000)
    monkeypatch.setattr(pdfdiff, "USED_ALL", 5000)
    files, said = chosen("main.tex")
    assert len(files) == 9 and not said
    assert "500 MB" in str(pdfdiff.explain(1, pdfdiff.LEFT_OUT + "\n", "c", False))


def test_only_so_many_files_are_copied(paper, monkeypatch):
    monkeypatch.setattr(pdfdiff, "USED_COUNT", 3)
    (paper / ".gitignore").write_text("*.dat\n")
    for name in ("a/1.dat", "a/2.dat", "a/3.dat", "p/1.dat"):
        (paper / name).parent.mkdir(exist_ok=True)
        (paper / name).write_text("x")
    res = subprocess.run(["bash", "-c", pdfdiff.ignored(str(paper), "p/main.tex", "cat")], capture_output=True,
                         text=True)
    assert res.stdout.split("\0")[:-1] == ["./p/1.dat", "./a/1.dat", "./a/2.dat"] and pdfdiff.LEFT_OUT in res.stderr
    assert f"{3000:,} files" in str(pdfdiff.explain(1, pdfdiff.LEFT_OUT + "\n", "c", False))


@pytest.mark.parametrize("tex,first", [
    ("no names", ["./figures/z.png", "./some/a.dat", "./data/1.dat"]),  # figures, then folders with few files
    ("\\includegraphics{data/7}", ["./data/7.dat", "./figures/z.png", "./some/a.dat"]),
    ("\\input{ data/7.dat }", ["./data/7.dat", "./figures/z.png", "./some/a.dat"]),
    ("\\usepackage[x]{a,b}\n\\bibliography{refs,my data}", ["./some/a.dat", "./data/my data.dat", "./figures/z.png"]),
])
def test_what_the_paper_names_and_figures_come_before_a_big_folder_of_data(paper, monkeypatch, tex, first):
    monkeypatch.setattr(pdfdiff, "USED_COUNT", 3)
    (paper / ".gitignore").write_text("*.dat\n*.png\n")
    for name in [f"data/{i}.dat" for i in range(1, 10)] + ["data/my data.dat", "figures/z.png", "some/a.dat"]:
        (paper / name).parent.mkdir(exist_ok=True)
        (paper / name).write_text("x")
    (paper / "sections").mkdir()
    (paper / "sections/one.tex").write_text(tex + "\n")
    res = subprocess.run(["bash", "-c", pdfdiff.ignored(str(paper), "main.tex", "cat")], capture_output=True, text=True)
    assert res.stdout.split("\0")[:-1] == first and res.stderr == pdfdiff.LEFT_OUT + "\n"


def test_a_pdf_without_some_files_is_not_kept_as_the_whole_one(paper, latexmk, monkeypatch):
    latexmk("echo PDF > main.pdf")
    monkeypatch.setattr(pdfdiff, "USED_FILE", 10)
    (paper / ".gitignore").write_text("*.bib\n")
    (paper / "main.tex").write_text("x")
    commit(paper)
    (paper / "a.bib").write_text("a")
    whole = pdf(paper)
    assert whole["note"] == "" and pdf(paper)["cached"]
    (paper / "b.bib").write_text("more than ten")
    part = pdf(paper)
    assert not part["cached"] and part["pdf"] != whole["pdf"] and "were left out of this PDF" in part["note"]
    again = pdf(paper)
    assert again["cached"] and again["pdf"] == part["pdf"] and again["note"] == part["note"]  # said each time
    (paper / "b.bib").write_text("few")
    assert not pdf(paper)["cached"] and pdf(paper)["note"] == ""


@pytest.mark.parametrize("large", [True, False])
def test_the_app_is_told_what_a_pdf_was_made_without(paper, latexmk, monkeypatch, large):
    latexmk("echo PDF > main.pdf")
    monkeypatch.setattr(pdfdiff, "USED_FILE", 10)
    (paper / ".gitignore").write_text("*.bib\n")
    (paper / "main.tex").write_text("x")
    (paper / "a.bib").write_text("x" * (20 if large else 1))
    commit(paper)
    h = Hub()
    h.ssh.run = lambda command, timeout=60, fast=None: LocalShell.run(h.ssh, command, timeout)
    monkeypatch.setattr(version_pdf, "hub", lambda: h)
    monkeypatch.setattr(api, "hub", lambda: h)

    def ask():
        return version_pdf.git_pdf("c", str(paper), str(paper / "main.tex"))
    id_ = ask()["id"]
    assert until(lambda: h.said)
    end = h.said[0][1]
    assert end["ok"] and end["id"] == id_ and ("left out" in end["note"]) == large
    kept = ask()
    assert kept["path"] == end["path"] and kept.get("note", "") == end["note"]


def built_after(paper, monkeypatch, change):
    """The end of a build for which the files were looked at, then changed."""
    h = Hub()
    h.ssh.run = lambda command, timeout=60, fast=None: LocalShell.run(h.ssh, command, timeout)
    monkeypatch.setattr(version_pdf, "hub", lambda: h)
    monkeypatch.setattr(api, "hub", lambda: h)
    plan = pdfdiff.plan

    def looks(*args):
        p = plan(*args)
        change()
        return p
    with monkeypatch.context() as m:
        m.setattr(pdfdiff, "plan", looks)
        version_pdf.git_pdf("c", str(paper), str(paper / "main.tex"))
    assert until(lambda: h.said)
    return h.said[0][1]


@pytest.mark.parametrize("change,note", [
    ("grows", "were left out of this PDF"), ("another too large", "were left out of this PDF"),
    ("moved away", "changed while"), ("unreadable", "changed while"), ("folder unreadable", "changed while"),
    ("half written", "changed while"), ("one more", "changed while")])
@pytest.mark.parametrize("large", [False, True])  # another one is left out from the start
def test_a_file_that_changes_before_the_build_is_said_and_that_pdf_is_not_kept(paper, latexmk, monkeypatch, change,
                                                                                note, large):
    latexmk("grep -q '^whole$' gen/a.bib 2>/dev/null && [ $(ls gen | wc -l) = 1 ] && echo WHOLE > main.pdf "
            "|| echo PART > main.pdf; echo TEX > main.synctex.gz")
    monkeypatch.setattr(pdfdiff, "USED_FILE", 10)
    (paper / ".gitignore").write_text("*.bib\n")
    (paper / "main.tex").write_text("x")
    (paper / "gen").mkdir()
    a, new = paper / "gen" / "a.bib", paper / "gen" / "b.bib"
    a.write_text("whole\n")
    if large:
        (paper / "large.bib").write_text("more than ten")
    commit(paper)
    changes = {"grows": lambda: a.write_text("whole\nmore than ten"), "moved away": lambda: a.rename(paper / "a.old"),
               "unreadable": lambda: a.chmod(0), "folder unreadable": lambda: a.parent.chmod(0),
               "half written": lambda: a.write_text("who"), "one more": lambda: new.write_text("x"),
               "another too large": lambda: new.write_text("more than ten")}
    end = built_after(paper, monkeypatch, changes[change])
    a.parent.chmod(0o755)
    if a.exists():
        a.chmod(0o644)
    if large and change == "another too large":  # it was said before, and that PDF lacks the same kind of file
        return
    assert end["ok"] and (note if not large else "PDF") in end["note"] and "-part.pdf" in end["path"]
    assert os.path.basename(end["path"]).startswith("new-") and os.path.exists(end["path"][:-4] + ".synctex.gz")
    if change != "folder unreadable" and change != "unreadable":
        assert not pdf(paper)["cached"]
    if new.exists():
        new.rename(paper / "b.old")
    a.write_text("whole\n")
    whole = pdf(paper)
    assert not whole["cached"] and bool(whole["note"]) == large and open(whole["pdf"]).read() == "WHOLE\n"
    assert pdf(paper)["cached"]


MISSING = {  # the paper, the files git ignores, what is committed too, whether the paper lacks one
    "without ending": ("\\includegraphics{figures/plot}", ["figures/plot.pdf"], [], True),
    "with options": ("\\includegraphics[width=.5\\textwidth, angle={90}]{plot.pdf}", ["plot.pdf"], [], True),
    "star": ("\\includegraphics*{plot}", ["plot.png"], [], True),
    "dot in the name": ("\\includegraphics{plot.v2}", ["plot.v2.pdf"], [], True),
    "another file": ("\\includegraphics{figures/plot}", ["figures/other.pdf"], [], False),
    "bib": ("\\bibliography{other,refs}", ["refs.bib"], ["other.bib"], True),
    "biblatex": ("\\addbibresource[label=a]{lib/refs.bib}", ["lib/refs.bib"], [], True),
    "if it is there": ("\\IfFileExists{gen/a.tex}{\\input{gen/a.tex}}{}", ["gen/a.tex"], [], True),
    "input without braces": ("\\input gen/a", ["gen/a.tex"], [], True),
    "accent": ("\\includegraphics{figures/plöt}", ["figures/plöt.pdf"], [], True),
    "space": ("\\includegraphics{figures/my plot}", ["figures/my plot.pdf"], [], True),
    "graphicspath": ("\\graphicspath{{old/}{figures/}}\\includegraphics{plot}", ["figures/plot.pdf"], [], True),
    "graphicspath, there": ("\\graphicspath{{old/}{figures/}}\\includegraphics{plot}", ["figures/plot.pdf"],
                            ["old/plot.png"], False),
    "macro": ("\\newcommand\\fig[2][x]{\\includegraphics{figures/#2}}\\fig{plot}", ["figures/plot.pdf"], [], True),
    "macro nobody uses": ("\\newcommand{\\logo}{\\includegraphics{logo}}", ["logo.pdf"], [], False),
    "folder in a macro": ("\\def\\figs{figures}\\includegraphics{\\figs/plot}", ["figures/plot.pdf"], [], True),
    "import": ("\\import{parts/}{one}", ["parts/plot.pdf"], [("parts/one.tex", "\\includegraphics{plot}")], True),
    "in a chapter": ("\\include{ch/one}", ["plot.pdf"], [("ch/one.tex", "\\includegraphics{plot}")], True),
    "in a package": ("\\usepackage{a4,own}\\logo", ["logo.pdf"],
                     [("own.sty", "\\newcommand{\\logo}{\\includegraphics{logo}}")], True),
    "in a file of another paper": ("x", ["plot.pdf"], [("other.tex", "\\includegraphics{plot}")], False),
    "class": ("x", ["article.cls"], [], True),
    "data": ("\\begin{tikzpicture}\\addplot[red] table[x=a] {data/a.csv};\\end{tikzpicture}", ["data/a.csv"], [], True),
    "listing": ("\\lstinputlisting[language=C]{a.txt}", ["a.txt"], [], True),
    "after 5\\%": ("5\\% \\includegraphics{figures/plot}", ["figures/plot.pdf"], [], True),
    "comment": ("x\n%\\includegraphics{figures/plot}\ny", ["figures/plot.pdf"], [], False),
    "comment after text": ("x \\\\% old: \\includegraphics{figures/plot}\ny", ["figures/plot.pdf"], [], False),
    "comment environment": ("\\begin{comment}\n\\includegraphics{plot}\n\\end{comment}", ["plot.pdf"], [], False),
    "iffalse": ("\\iffalse\\includegraphics{plot}\\fi", ["plot.pdf"], [], False),
    "iffalse around another if": (
        "\\iffalse\\ifx\\a\\b x\\else y\\fi\\includegraphics{plot}\\fi", ["plot.pdf"], [], False),
    "after an iffalse": ("\\iffalse\\ifnum1<2 x\\fi\\fi\\includegraphics{plot}", ["plot.pdf"], [], True),
    "else of iffalse": ("\\iffalse a\\else\\includegraphics{plot}\\fi", ["plot.pdf"], [], True),
    "iftrue": ("\\iftrue\\includegraphics{plot}\\else x\\fi", ["plot.pdf"], [], True),
    "else of iftrue": ("\\iftrue x\\else\\includegraphics{plot}\\fi", ["plot.pdf"], [], False),
    "if0": ("\\if0 \\includegraphics{plot}\\fi", ["plot.pdf"], [], False),
    "newif": ("\\newif\\iflong\\longfalse\\iflong\\includegraphics{plot}\\fi", ["plot.pdf"], [], False),
    "after a newif": ("\\newif\\iflong\\longfalse\\iflong x\\fi\\includegraphics{plot}", ["plot.pdf"], [], True),
    "let": ("\\let\\iflong\\iffalse\\iflong\\includegraphics{plot}\\fi\\includegraphics{b}", ["b.pdf"], [], True),
    "let, inside": ("\\let\\iflong\\iffalse\\iflong\\includegraphics{plot}\\fi", ["plot.pdf"], [], False),
    "ifthenelse": ("\\ifthenelse{\\equal{a}{b}}{\\includegraphics{plot}}{x}", ["plot.pdf"], [], False),
    "after ifthenelse": ("\\ifthenelse{\\equal{a}{b}}{y}{x} \\includegraphics{plot}", ["plot.pdf"], [], True),
    "iff": ("$a\\iff b$ \\includegraphics{plot}", ["plot.pdf"], [], True),
    "ifx of an if": ("\\ifx\\iflong\\undefined x\\fi\\includegraphics{plot}", ["plot.pdf"], [], True),
    "loop": ("\\loop\\ifnum\\i<3 x\\repeat \\includegraphics{plot}", ["plot.pdf"], [], True),
    "never closed": ("\\ifdraft x \\includegraphics{plot}", ["plot.pdf"], [], False),
    "half a name": ("\\includegraphics{\\ifdraft low\\else high\\fi plot}", ["plot.pdf"], [], False),
    "folder that depends": ("\\newcommand\\d{a}\\ifdraft\\renewcommand\\d{b}\\fi\\includegraphics{\\d/plot}",
                            ["a/plot.pdf"], [], False),
    "graphicspath that depends": ("\\ifdraft\\graphicspath{{a/}}\\fi\\includegraphics{plot}",
                                  ["plot.pdf"], ["a/plot.pdf"], False),
    "chapters that depend": ("\\ifdraft\\includeonly{b}\\fi\\include{a}", ["a.tex"], [], False),
    "end that depends": ("\\ifdraft\\endinput\\fi\\includegraphics{plot}", ["plot.pdf"], [], False),
    "excluded environment": (
        "\\excludecomment{long}\\begin{long}\\includegraphics{plot}\\end{long}", ["plot.pdf"], [], False),
    "macro that drops it": ("\\newcommand{\\hide}[1]{}\\hide{\\includegraphics{plot}}", ["plot.pdf"], [], False),
    "macro that drops it, inside others": (
        "\\newcommand{\\hide}[1]{}\\newcommand\\f[1]{\\hide{\\includegraphics{#1}}}\\newcommand\\one[2]{#2}"
        "\\f{plot}\\one{x}{\\hide{\\includegraphics{plot}}}", ["plot.pdf"], [], False),
    "macro that drops one": ("\\newcommand{\\one}[2]{#2}\\one{x}{\\includegraphics{plot}}", ["plot.pdf"], [], True),
    "verbatim": ("\\verb|\\includegraphics{plot}|", ["plot.pdf"], [], False),
    "prose": ("We plot the results of the test {results}.", ["out/results.csv", "results.csv"], [], False),
    "label": ("\\label{data}\\ref{data}", ["data.csv"], [], False),
    "written by the paper itself": ("\\begin{filecontents*}[overwrite]{refs.bib}\n@misc{a}\n\\end{filecontents*}\n"
                                    "\\bibliography{refs}", ["refs.bib"], [], False),
    "names nothing": ("Hello", ["figures/plot.pdf"], [], False),
    "chapter built alone": ("\\include{ch1}", ["ch1.pdf"], ["ch1.tex"], False),
    "another ending": ("\\includegraphics{figures/plot.png}", ["figures/plot.pdf"], ["figures/plot.png"], False),
    "another ending, none given": ("\\includegraphics{figures/plot}", ["figures/plot.pdf"],
                                   ["figures/plot.png"], False),
    "same name elsewhere": ("\\includegraphics{figures/plot.png}", ["old/plot.png"], ["figures/plot.png"], False),
    "put together by TeX": ("\\foreach \\i in {1,2}{\\includegraphics{figures/p\\i}}", ["figures/p1.pdf"], [], False),
}


@pytest.mark.parametrize("case", MISSING)
@pytest.mark.parametrize("folder", ["", "my paper/"])
def test_a_committed_version_says_when_it_lacks_a_file_that_git_ignores(paper, latexmk, case, folder):
    tex, ignored, kept, lacks = MISSING[case]
    latexmk("echo PDF > main.pdf")

    def put(name, text="x"):
        (paper / folder / name).parent.mkdir(parents=True, exist_ok=True)
        (paper / folder / name).write_text(text)
    put("main.tex", DOC % tex)
    for f in kept:
        put(*(f if isinstance(f, tuple) else (f,)))
    (paper / ".gitignore").write_text("".join(f"/{folder}{f}\n" for f in ignored))
    commit(paper)
    for f in ignored:
        put(f)
    for cached in (False, True):  # said each time it is shown
        p = pdf(paper, folder + "main.tex", version="HEAD")
        assert p["cached"] == cached and ("only files that git keeps" in p["note"]) == lacks
    assert pdf(paper, folder + "main.tex")["note"] == ""


def test_what_a_version_lacks_goes_by_that_versions_files(paper, latexmk):
    latexmk("echo PDF > main.pdf")
    (paper / ".gitignore").write_text("*.bib\n")
    (paper / "a.bib").write_text("x")
    (paper / "main.tex").write_text("\\bibliography{a}")
    commit(paper)
    g(paper, "add", "-f", "a.bib")
    g(paper, "commit", "-qm", "with it")
    (paper / "main.tex").write_text("no list")
    commit(paper)
    now = g(paper, "rev-parse", "--abbrev-ref", "HEAD").strip()
    g(paper, "checkout", "-q", "HEAD~2")
    g(paper, "checkout", "-q", "-b", "without")
    (paper / "a.bib").write_text("x")  # there, and git ignores it here
    assert [bool(pdf(paper, version=v)["note"]) for v in ("HEAD", f"{now}~1", now)] == [True, False, False]


@pytest.mark.parametrize("tex,ignored,said", [
    ("\\input{gen}", "gen.tex", True), ("\\includegraphics{plot}", "plot.pdf", False), ("x", "gen.tex", False)])
def test_red_and_blue_says_when_the_older_side_lacks_text(paper, latexmk, monkeypatch, tmp_path, tex, ignored, said):
    latexmk("echo PDF > hpc-hub-diff.pdf")
    (tmp_path / "more").mkdir()
    (tmp_path / "more" / "latexdiff").write_text('#!/bin/bash\ncat "$3"\n')
    (tmp_path / "more" / "latexdiff").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'more'}{os.pathsep}{os.environ['PATH']}")
    (paper / ".gitignore").write_text(f"/{ignored}\n")
    (paper / "main.tex").write_text(DOC % tex)
    commit(paper)
    (paper / ignored).write_text("x")
    for _ in range(2):
        assert ("shows as new" in pdf(paper, against="HEAD")["note"]) == said


def test_the_same_version_can_be_built_twice_at_once(paper, latexmk):
    """Each waits for the other in the middle of its build; the PDF is there whole, whoever is last."""
    latexmk("echo > in; for i in $(seq 100); do set -- ../wt-*/in; [ $# -ge 2 ] && break; sleep 0.1; done; "
            "[ $# -ge 2 ] || exit 5; sleep 1; test -f main.tex && echo PDF$$ > main.pdf")
    (paper / "main.tex").write_text("x")
    commit(paper)
    plans = [pdfdiff.plan(LocalShell(), str(paper), str(paper / "main.tex"), "HEAD", None, LatexSettings())
             for _ in range(2)]
    ps = [subprocess.Popen(["bash", "-c", p["script"]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
          for p in plans]
    said = [p.communicate(timeout=60)[0] for p in ps]
    assert [p.returncode for p in ps] == [0, 0], said
    assert plans[0]["pdf"] == plans[1]["pdf"] and re.fullmatch(r"PDF\d+\n", open(plans[0]["pdf"]).read())
    assert [p.name for p in (paper / ".git/hpc-hub").iterdir()] == [os.path.basename(os.path.dirname(plans[0]["pdf"]))]
    assert len(os.listdir(os.path.dirname(plans[0]["pdf"]))) == 1 and g(paper, "worktree", "list").count("\n") == 1


@pytest.mark.parametrize("stays", [False, True])
def test_a_build_waits_while_another_ones_folder_is_half_entered(paper, latexmk, tmp_path, stays):
    """git stops at an entry whose commondir is still empty."""
    latexmk("echo PDF > main.pdf")
    (paper / "main.tex").write_text("x")
    commit(paper)
    other, entry = tmp_path / "other", paper / ".git/worktrees/other"
    g(paper, "worktree", "add", "-q", "--detach", str(other))
    (entry / "locked").write_text("initializing")
    whole = (entry / "commondir").read_text()
    (entry / "commondir").write_text("")
    plan = pdfdiff.plan(LocalShell(), str(paper), str(paper / "main.tex"), "HEAD", None, LatexSettings())
    p = subprocess.Popen(["bash", "-c", plan["script"]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if not stays:
        time.sleep(1)
        assert p.poll() is None
        (entry / "commondir").write_text(whole)
    said = p.communicate(timeout=60)[0]
    (entry / "commondir").write_text(whole)
    assert (p.returncode, "commondir" in said) == ((pdfdiff.NO_FOLDER, True) if stays else (0, False)), said
    assert os.path.exists(plan["pdf"]) == (not stays) and not list((paper / ".git/hpc-hub").glob("wt-*"))
    assert g(paper, "worktree", "list").count("\n") == 2 and other.exists()


def test_a_kept_pdf_gets_its_name_whole(paper, latexmk, tmp_path, monkeypatch):
    """The copy is made under another name: a PDF that is opened meanwhile stays the one it was."""
    latexmk("echo NEW > main.pdf; echo TEX > main.synctex.gz")
    (paper / "main.tex").write_text("x")
    commit(paper)
    plan = pdfdiff.plan(LocalShell(), str(paper), str(paper / "main.tex"), "HEAD", None, LatexSettings())
    with open(plan["pdf"], "w") as f:
        f.write("OLD")
    with open(plan["pdf"]) as opened:
        assert subprocess.run(["bash", "-c", plan["script"]], capture_output=True, timeout=60).returncode == 0
        assert opened.read() == "OLD"
    kept = os.path.dirname(plan["pdf"])
    assert open(plan["pdf"]).read() == "NEW\n" and sorted(os.path.splitext(n)[1] for n in os.listdir(kept)) \
        == [".gz", ".pdf"]


@pytest.mark.skipif(not hasattr(os, "getuid") or not os.getuid(), reason="root may write anywhere")
@pytest.mark.parametrize("why", ["file", "file above", "closed", "closed since", "closed while it builds"])
def test_a_folder_that_cant_be_made_is_said(paper, latexmk, why):
    latexmk("echo PDF > main.pdf")
    (paper / "main.tex").write_text("x")
    commit(paper)
    top = paper / ".git/hpc-hub"
    login = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
    if why == "file above":
        top.write_text("mine")
    else:
        top.mkdir()
    if why == "file":
        (top / f"pdf-{login}").write_text("mine")
    if why == "closed since":
        (top / f"pdf-{login}").mkdir()

    def make():
        return pdfdiff.plan(LocalShell(), str(paper), str(paper / "main.tex"), "HEAD", None, LatexSettings())
    try:
        if why == "closed while it builds":
            plan = make()
            top.chmod(0o500)
            res = subprocess.run(["bash", "-c", plan["script"]], capture_output=True, text=True, timeout=60)
            out = res.stdout + res.stderr + "srun: error: n0001: task 0: Exited with exit code 8\n"
            said = str(pdfdiff.explain(res.returncode, out, "c", False))
            assert "couldn't write this PDF" in said and "wt-" in said and "did not compile" not in said
            return
        if "closed" in why:
            top.chmod(0o500)
        with pytest.raises(GitError) as e:
            make()
        assert {"file": f"{top}/pdf-{login}, but there is a file", "file above": f"{top}, but there is a file",
                "closed": f"{top}, but you can't write", "closed since": f"{top}, but you can't write"}[why] \
            in str(e.value)
    finally:
        if top.is_dir():
            top.chmod(0o700)
    if "file" in why:
        assert (top if why == "file above" else top / f"pdf-{login}").read_text() == "mine"


def mode(path):
    return os.stat(path).st_mode & 0o777


@pytest.mark.parametrize("files,folder", [(0o644, 0o755), (0o600, 0o755), (0o644, 0o700)])
@pytest.mark.parametrize("version", ["", "HEAD"])
def test_a_kept_pdf_is_behind_a_folder_only_you_can_enter(paper, latexmk, files, folder, version):
    latexmk("echo PDF > main.pdf; echo TEX > main.synctex.gz")
    (paper / ".gitignore").write_text("*.dat\n*.pdf\n")
    (paper / "p").mkdir()
    for name in ("main.tex", "in.dat", "main.pdf"):
        (paper / "p" / name).write_text("x")
        (paper / "p" / name).chmod(files)
    (paper / "p").chmod(folder)
    commit(paper)
    theirs = paper / ".git/hpc-hub/pdf-asmith"  # a colleague's
    theirs.mkdir(parents=True)
    (theirs / "1.pdf").write_text("theirs")
    then = (mode(theirs), mode(theirs / "1.pdf"))
    kept = pdf(paper, "p/main.tex", version)["pdf"]
    login = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
    at = paper / ".git/hpc-hub" / f"pdf-{login}"
    assert os.path.dirname(kept) == str(at) and mode(at) == 0o700
    assert sorted(p.suffix for p in at.iterdir()) == [".gz", ".pdf"]
    assert (mode(theirs), mode(theirs / "1.pdf")) == then and not (at.parent / "pdf").exists()
    at.chmod(0o755)
    assert pdf(paper, "p/main.tex", version)["cached"] and mode(at) == 0o700


def test_the_folder_is_private_before_the_build_starts(paper, latexmk):
    (paper / "main.tex").write_text("x")
    commit(paper)
    pdfdiff.plan(LocalShell(), str(paper), str(paper / "main.tex"), "HEAD", None, LatexSettings())
    [at] = (paper / ".git/hpc-hub").iterdir()
    assert at.name.startswith("pdf-") and mode(at) == 0o700 and not list(at.iterdir())


OLD = ["0123456789abcdef.pdf", "0123456789abcdef.synctex.gz", "0123456789abcdef-0123456789ab.pdf",
       "diff-0123456789ab-0123456789ab.pdf", "diff-0123456789ab-0123456789ab-0123456789ab.synctex.gz"]


def test_your_pdfs_go_from_the_shared_folder_of_before(paper):
    (paper / "main.tex").write_text("x")
    commit(paper)
    at = paper / ".git/hpc-hub/pdf"
    at.mkdir(parents=True)
    for name in [*OLD, "mine.pdf", "0123456789abcdef.txt"]:
        (at / name).write_text("x")
    (at / "fedcba9876543210.pdf").symlink_to(at / "mine.pdf")
    (at / "1123456789abcdef.pdf").mkdir()
    pdfdiff.plan(LocalShell(), str(paper), str(paper / "main.tex"), "HEAD", None, LatexSettings())
    assert sorted(p.name for p in at.iterdir()) == ["0123456789abcdef.txt", "1123456789abcdef.pdf",
                                                    "fedcba9876543210.pdf", "mine.pdf"]


def test_a_colleagues_pdfs_stay_in_the_shared_folder(tmp_path):
    for name in OLD:
        (tmp_path / name).write_text("x")
    go = pdfdiff.OLD_GO.replace("$>", str(os.getuid() + 1))
    assert go != pdfdiff.OLD_GO
    subprocess.run(["perl", "-e", go, "--", str(tmp_path)], check=True)
    assert len(list(tmp_path.iterdir())) == len(OLD)
    subprocess.run(["perl", "-e", pdfdiff.OLD_GO, "--", str(tmp_path)], check=True)
    assert not tmp_path.exists()  # empty, so it goes too


def test_a_link_or_a_folder_of_somebody_else_is_not_used(paper, tmp_path):
    (paper / "main.tex").write_text("x")
    commit(paper)
    login = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
    (tmp_path / "open").mkdir()
    (tmp_path / "open").chmod(0o755)
    (paper / ".git/hpc-hub").mkdir()
    (paper / f".git/hpc-hub/pdf-{login}").symlink_to(tmp_path / "open")
    with pytest.raises(GitError, match="somebody else's or a link"):
        pdfdiff.plan(LocalShell(), str(paper), str(paper / "main.tex"), "HEAD", None, LatexSettings())
    assert mode(tmp_path / "open") == 0o755
    if os.getuid():
        assert subprocess.run(["bash", "-c", pdfdiff._own_folder("/usr")], capture_output=True).returncode != 0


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


@pytest.mark.gnu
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
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")  # a machine can trust every folder, for everybody
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    for read in (history.state, git.info):
        with pytest.raises(GitError, match="safe.directory"):
            read(LocalShell(), str(paper))


def test_with_no_name_set_the_login_is_shown(paper):
    g(paper, "config", "--unset", "user.name")
    st = history.state(LocalShell(), str(paper))
    assert (st["user"], st["email"]) == (st["login"], "j@example.edu")


@pytest.mark.parametrize("wrong", ["no perl", "slow", "stuck"])
def test_a_look_that_fails_or_takes_too_long_costs_only_the_note(paper, latexmk, monkeypatch, tmp_path, pids, wrong):
    latexmk("echo PDF > main.pdf")
    (paper / ".gitignore").write_text("plot.pdf\n")
    more = "\\newcommand{\\a}{" * 20_000 if wrong == "slow" else ""
    (paper / "main.tex").write_text(DOC % ("\\includegraphics{plot}" + more))
    commit(paper)
    (paper / "plot.pdf").write_text("x")
    monkeypatch.setattr(pdfdiff, "LOOK", 3)
    if wrong == "slow":
        real = pdfdiff.lacks
        monkeypatch.setattr(pdfdiff, "lacks", lambda *a: real(*a, seconds=1))
    else:
        (tmp_path / "no").mkdir()
        perl, does = shutil.which("perl"), "exit 127" if wrong == "no perl" else f"echo $$ >> {pids}; exec sleep 120"
        (tmp_path / "no" / "perl").write_text(  # only the look for the note has a time to end after
            f'#!/bin/bash\ncase "$*" in *"alarm "*) {does} ;; esac\n'
            f'exec {perl} "$@"\n')
        (tmp_path / "no" / "perl").chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path / 'no'}{os.pathsep}{os.environ['PATH']}")
    began = time.monotonic()
    p = pdf(paper, version="HEAD")
    assert p["note"] == "" and open(p["pdf"]).read() == "PDF\n" and time.monotonic() - began < 40
