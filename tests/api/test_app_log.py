"""app.log: the window's error lines go to HPC Hub's own log (core/applog.py), so a tester's problems outlive a crash
or a restart. Scrubbed on the way in. The log goes to the test run's own cache folder (tests/conftest.py), or to
tmp_path for the test that starts a backend."""

import io
import json
import os
import re
import subprocess
import sys
import threading

import pytest

from hpc_hub.api import server
from hpc_hub.api.methods import app
from hpc_hub.core import applog


def _logged(capsys, line) -> str:
    app.log(line)
    assert applog.written(60)  # a thread of its own writes it
    return capsys.readouterr().err


def test_a_window_line_goes_to_the_log_with_its_prefix(capsys):
    err = _logged(capsys, "Could not list the places: timed out")
    assert err.rstrip().endswith("window: Could not list the places: timed out")
    assert err.count("\n") == 1


def test_the_method_is_registered_for_the_window():
    assert server.METHODS["app.log"] is app.log
    assert "app.log" not in server.SLOW


@pytest.mark.parametrize("line, secret", [
    ("Sign in failed: password=hunter2xyz", "hunter2xyz"),
    ('Request failed {"token": "s3cr3t-t0ken-value"}', "s3cr3t-t0ken-value"),
    ("Fetch failed\nAuthorization: Bearer abcdefgh12345678", "abcdefgh12345678"),
    ("Cookie: session=deadbeefcafe0001", "deadbeefcafe0001"),
    ("Could not open https://jdoe:pa55word@login.example.edu/x", "pa55word"),
])
def test_secrets_never_reach_the_log(capsys, line, secret):
    err = _logged(capsys, line)
    assert secret not in err
    assert "<hidden>" in err and "window: " in err


def test_many_lines_become_one(capsys):
    err = _logged(capsys, "Could not save\n  at save (main.js:1)\n\n  at click (main.js:2)\n")
    assert err.count("\n") == 1
    assert "window: Could not save | at save (main.js:1) | at click (main.js:2)" in err


def test_a_long_line_is_cut(capsys):
    err = _logged(capsys, "n0042 " + "x" * 50_000)
    line = err.strip()
    assert line.endswith("(cut)")
    assert len(line) < app.WINDOW_LINE_MAX + 100


@pytest.mark.parametrize("bad", [None, 42, ["a"], {"line": "a"}, b"bytes"])
def test_anything_but_text_is_turned_down(capsys, bad):
    with pytest.raises(TypeError, match="must be text"):
        app.log(bad)
    assert "window: " not in capsys.readouterr().err


def test_a_call_with_no_text_gets_an_error_back(capsys):
    out = io.StringIO()
    server.Server(out=out)._call({"jsonrpc": "2.0", "id": 7, "method": "app.log", "params": {"line": 5}})
    answer = json.loads(out.getvalue())
    assert answer["id"] == 7 and "must be text" in json.dumps(answer["error"])
    assert "window: " not in capsys.readouterr().err


def test_the_line_lands_in_the_log_file(tmp_path):
    """The whole way: a running backend (its log in tmp_path, never the real cache) gets the window's notification."""
    env = {**os.environ, "XDG_RUNTIME_DIR": str(tmp_path / "run"), "XDG_CACHE_HOME": str(tmp_path / "c"),
           "APPDATA": str(tmp_path / "c")}
    note = json.dumps({"jsonrpc": "2.0", "method": "app.log",
                       "params": {"line": "Could not reach login.example.edu: api_key=abc123secret"}})
    res = subprocess.run([sys.executable, "-m", "hpc_hub.api"], input=note + "\n", capture_output=True, text=True,
                         timeout=60, env=env)
    assert res.returncode == 0, res.stderr  # it ran at all: one that couldn't start says why here
    found = list((tmp_path / "c").rglob(applog.NAME))
    assert len(found) == 1, found
    text = found[0].read_text(encoding="utf-8")
    assert "window: Could not reach login.example.edu: api_key=<hidden>" in text
    assert "abc123secret" not in text


def test_no_part_of_a_secret_the_first_cut_goes_through_is_logged(capsys):
    """A long line is cut at the end of a word before it is scrubbed, so every token in what is logged is whole."""
    jwt = "eyJ" + "a" * 40 + "." + "b" * 40 + "." + "c" * 40
    cut = app.WINDOW_LINE_MAX * 4
    for at in range(cut - 130, cut + 5):
        err = _logged(capsys, "Could not sign in\n" + " " * at + "\n" + jwt + " after")
        assert "aaaaaaaa" not in err and "bbbbbbbb" not in err and "cccccccc" not in err and "eyJaaa" not in err, at


LINES = 3000  # more than wait for the log's writer, and than a pipe takes


def _answers_with_a_log_that_hangs(tmp_path, stderr) -> subprocess.Popen:
    """A real backend whose log takes nothing any more, asked something after many lines for that log."""
    env = {**os.environ, "XDG_RUNTIME_DIR": str(tmp_path / "run"), "XDG_CACHE_HOME": str(tmp_path / "c"),
           "APPDATA": str(tmp_path / "c")}
    p = subprocess.Popen([sys.executable, "-m", "hpc_hub.api"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=stderr, env=env, text=True, encoding="utf-8")
    try:
        answered = threading.Event()

        def read() -> None:
            for line in p.stdout:
                if json.loads(line).get("id") == 1:
                    answered.set()

        def ask() -> None:
            for i in range(LINES):
                p.stdin.write(json.dumps({"method": "app.log", "params": {"line": f"line {i} " + "x" * 200}}) + "\n")
            p.stdin.write('{"method": "app.log", "params": {"line": 5}}\nnot JSON\n')  # errors go to the log as well
            p.stdin.write('{"method": "app.version", "id": 1}\n')
            p.stdin.flush()
        for fn in (read, ask):
            threading.Thread(target=fn, daemon=True).start()
        assert answered.wait(60), "the log held the backend up"
    except BaseException:
        p.kill()
        raise
    return p


def test_a_log_nobody_reads_never_holds_the_window_up(tmp_path):
    """stderr of a terminal whose output is paused: the backend read no more, and the window stood still."""
    p = _answers_with_a_log_that_hangs(tmp_path, subprocess.PIPE)
    got: list[str] = []
    reader = threading.Thread(target=lambda: got.extend(p.stderr), daemon=True)
    reader.start()  # it goes on
    p.stdin.write('{"method": "app.bye"}\n')
    p.stdin.close()
    assert p.wait(60) == 0
    reader.join(60)
    text = "".join(got)
    lines = [int(x) for x in re.findall(r"window: line (\d+) ", text)]
    left = sum(int(x) for x in re.findall(r"(\d+) lines are left out here", text))
    assert left and len(lines) + left in (LINES, LINES + 1, LINES + 2)  # the two errors may be among them
    assert lines == sorted(lines)


def test_a_backend_ends_though_nobody_reads_its_log(tmp_path):
    """Its last steps too (one of them ends a VPN's tunnels), and the log file still says how the run ended."""
    p = _answers_with_a_log_that_hangs(tmp_path, subprocess.PIPE)
    p.stdin.write('{"method": "app.bye"}\n')
    p.stdin.close()
    try:
        assert p.wait(60) == 0
    finally:
        p.kill()
    log = (tmp_path / "c" / "hpc-hub" / applog.NAME).read_text(encoding="utf-8")
    assert log.rstrip().endswith(applog.ENDED)


@pytest.mark.skipif(sys.platform == "win32", reason="a named pipe stands in for a disk that hangs")
def test_a_log_file_on_a_disk_that_hangs_never_holds_the_window_up(tmp_path):
    log = tmp_path / "c" / "hpc-hub" / applog.NAME
    log.parent.mkdir(parents=True)
    os.mkfifo(log)
    unread = os.open(log, os.O_RDONLY | os.O_NONBLOCK)  # open, so the backend can open it: then full for good
    try:
        p = _answers_with_a_log_that_hangs(tmp_path, subprocess.DEVNULL)
        p.stdin.close()
        try:
            assert p.wait(60) == 0
        finally:
            p.kill()
    finally:
        os.close(unread)
