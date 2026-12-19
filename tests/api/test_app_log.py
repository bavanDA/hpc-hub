"""app.log: the window's error lines go to HPC Hub's own log (core/applog.py), so a tester's problems outlive a crash
or a restart. Scrubbed on the way in. The log goes to the test run's own cache folder (tests/conftest.py), or to
tmp_path for the test that starts a backend."""

import io
import json
import os
import subprocess
import sys

import pytest

from hpc_hub.api import server
from hpc_hub.api.methods import app
from hpc_hub.core import applog


def _logged(capsys, line) -> str:
    app.log(line)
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
    subprocess.run([sys.executable, "-m", "hpc_hub.api"], input=note + "\n", capture_output=True, text=True,
                   timeout=60, env=env)
    found = list((tmp_path / "c").rglob(applog.NAME))
    assert len(found) == 1, found
    text = found[0].read_text(encoding="utf-8")
    assert "window: Could not reach login.example.edu: api_key=<hidden>" in text
    assert "abc123secret" not in text


def test_no_part_of_a_secret_the_first_cut_goes_through_is_logged(capsys):
    """VA-p14's sibling here: the line was cut to 4 x WINDOW_LINE_MAX before it was scrubbed, so a token through the
    cut kept a part too short to look like a token; blank lines then fall away and it is inside what is logged."""
    jwt = "eyJ" + "a" * 40 + "." + "b" * 40 + "." + "c" * 40
    cut = app.WINDOW_LINE_MAX * 4
    for at in range(cut - 130, cut + 5):
        err = _logged(capsys, "Could not sign in\n" + " " * at + "\n" + jwt + " after")
        assert "aaaaaaaa" not in err and "bbbbbbbb" not in err and "cccccccc" not in err and "eyJaaa" not in err, at
