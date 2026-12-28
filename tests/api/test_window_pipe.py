"""2026-12-08: the backend quit with the window still open ("HPC Hub stopped working in the background"). A Claude
chat copy started ssh without its own stdin; ssh shared the window's pipe and made it non-blocking while it ran;
reading the pipe then found it empty, which Python takes as its end, so serve() returned and the backend exited 0.
Now the window's pipe is on a handle of the backend's own, and fd 0 is the null device."""

import ast
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from hpc_hub.api.server import Server

ROOT = Path(__file__).resolve().parents[2]
# a child that does to its stdin what ssh did: non-blocking, until it is ended. It says when that is done
GRAB = ("import os, fcntl, time; fl = fcntl.fcntl(0, fcntl.F_GETFL); "
        "fcntl.fcntl(0, fcntl.F_SETFL, fl | os.O_NONBLOCK); print('held', flush=True); time.sleep(120)")


def backend(reader: str, writes: bool) -> str:
    """A stand-in backend: reads the window with reader while a child it started holds its stdin. Answers what the
    backend read. writes: the window writes one line a second after the backend is about to read, else nothing: only a
    pipe that reads as ended gives an answer then."""
    script = f"""
import subprocess, sys, time
from hpc_hub.api.server import server_input
window = {reader}
child = subprocess.Popen([sys.executable, "-c", {GRAB!r}], stdout=subprocess.PIPE, text=True)
assert child.stdout.readline() == "held\\n"
print("reads", flush=True)
try:
    print("GOT " + repr(window.readline()), flush=True)
finally:
    child.kill()
    child.wait()
"""
    with subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                          cwd=ROOT) as p:
        late = threading.Timer(60, p.stdin.close)  # a read that waits for the window ends here, and says so
        late.daemon = True  # a test that fails before it is cancelled is not held up by it
        late.start()
        assert p.stdout.readline() == "reads\n"
        if writes:
            time.sleep(1)
            p.stdin.write("hello\n")
            p.stdin.flush()
        got, waited = p.stdout.readline(), not late.is_alive()
        late.cancel()
        assert not waited, "it waited for the window's next line"
        return got


@pytest.mark.skipif(sys.platform == "win32", reason="no fcntl: the pipe can't be made non-blocking this way")
def test_a_program_started_by_the_backend_cannot_end_its_window_pipe():
    assert "GOT 'hello\\n'" in backend("server_input()", writes=True)


@pytest.mark.skipif(sys.platform == "win32", reason="no fcntl")
def test_without_it_the_window_pipe_reads_as_ended():
    # what happened at 01:41: the shared stdin read as empty, so serve() ended
    assert "GOT ''" in backend("sys.stdin", writes=False)


@pytest.mark.source_scan
def test_the_backend_reads_the_window_through_its_own_handle():
    main = (ROOT / "hpc_hub" / "api" / "__main__.py").read_text()
    assert "window = server_input()" in main and "server.serve(window)" in main


@pytest.mark.skipif(sys.platform == "win32", reason="fd 0 checked through /proc")
def test_programs_started_later_get_the_null_device_as_stdin():
    script = """
import subprocess, sys
from hpc_hub.api.server import server_input
server_input()
print(subprocess.run(["readlink", "/proc/self/fd/0"], capture_output=True, text=True).stdout.strip())
"""
    if not Path("/proc/self/fd/0").exists():
        pytest.skip("no /proc")
    out = subprocess.run([sys.executable, "-c", script], stdin=subprocess.PIPE, capture_output=True, text=True,
                         cwd=ROOT, timeout=20).stdout
    assert out.strip() == "/dev/null"


MUTMUT_ONLY = re.compile(r"__mutmut_(?:\d+|orig)$")  # the mutation job's copies of a function, next to it


def _check_run_ssh(src: str) -> None:
    # the mutation job's copy of the file keeps the function under its own name and again as x_<name>__mutmut_orig,
    # with each mutant as x_<name>__mutmut_<n>: the check reads the function under its own name only
    lines = src.split("\n")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and MUTMUT_ONLY.search(node.name):
            first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            lines[first - 1:node.end_lineno] = [""] * (node.end_lineno - first + 1)
    src = "\n".join(lines)
    helper = src.split("def _run_ssh(")[1].split("\ndef ")[0]
    assert ('kwargs["input" if data is not None else "stdin"] = data if data is not None else subprocess.DEVNULL'
            in helper)
    assert src.count("subprocess.run(") == 1 and "subprocess.run(argv, **kwargs)" in helper


@pytest.mark.source_scan
def test_the_chat_copy_gives_ssh_its_own_stdin():
    # every ssh of the copy goes through _run_ssh: a read gets DEVNULL, a write its data, never the window's pipe
    _check_run_ssh((ROOT / "hpc_hub" / "agents" / "chat_copy.py").read_text())


MUTMUT_COPY = '''import subprocess
from mutmut.mutation.trampoline import wrap_in_trampoline as _mutmut_mutated, MutantDict
mutants_x__run_ssh__mutmut: MutantDict = {}  # type: ignore # mutmut generated


@_mutmut_mutated(mutants_x__run_ssh__mutmut)
def _run_ssh(argv, data=None, **kwargs):
    kwargs["input" if data is not None else "stdin"] = data if data is not None else subprocess.DEVNULL
    return subprocess.run(argv, **kwargs)


def x__run_ssh__mutmut_orig(argv, data=None, **kwargs):
    kwargs["input" if data is not None else "stdin"] = data if data is not None else subprocess.DEVNULL
    return subprocess.run(argv, **kwargs)


def x__run_ssh__mutmut_1(argv, data=None, **kwargs):
    kwargs["XXinputXX" if data is not None else "stdin"] = data if data is not None else subprocess.DEVNULL
    return subprocess.run(argv, **kwargs)
'''


def test_the_stdin_check_reads_the_mutation_jobs_copy_too():
    """As mutmut 3.10 writes a changed file: the function under its own name (wrapped), its original again as
    x_<name>__mutmut_orig, and each mutant as x_<name>__mutmut_<n>."""
    _check_run_ssh(MUTMUT_COPY)


@pytest.mark.parametrize("first", ["", "sys.__stdout__ = None"], ids=["as it starts", "nothing else holds stdout"])
def test_answers_and_what_is_printed_go_two_ways(first):
    """As python -m hpc_hub.api starts: the window's stream gets the answers only, stderr (the log) all the rest. Also
    when nothing holds the old sys.stdout any more: Python then closes it, and the answers' pipe must stay open."""
    script = f"""
import gc, sys
from hpc_hub.api.server import Server, server_output
{first}
print("before", end=";")
out = server_output()
sys.stdout = sys.stderr
gc.collect()
print("stray")
Server(out).send({{"id": 1, "result": "typed-word"}})
print("stray again")
"""
    res = subprocess.run([sys.executable, "-c", script], capture_output=True, cwd=ROOT, timeout=60)
    assert res.stdout == b'before;{"id":1,"result":"typed-word"}\n', res.stderr  # no \r, on Windows neither
    assert res.stderr.split() == [b"stray", b"stray", b"again"]


@pytest.mark.source_scan
def test_the_backend_answers_on_the_windows_own_stream():
    main = (ROOT / "hpc_hub" / "api" / "__main__.py").read_text()
    assert "protocol = server_output()\nsys.stdout = sys.stderr" in main and "Server(out=protocol)" in main
    with pytest.raises(TypeError):
        Server()  # no way of its own to stdout: the one who makes it says where answers go
