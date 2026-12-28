"""HPC Hub's own log file (core/applog.py). 2026-12-06: the owner's window closed by itself after 16 hours, and
nothing said why: the copy started after an update had its output thrown away. Each test runs the backend's start
in a process of its own, as it replaces that process's stderr."""

import json
import os
import subprocess
import sys
import tempfile

import pytest

from hpc_hub.api import server
from hpc_hub.api.methods import app, report  # noqa: F401 - app: its methods registered
from hpc_hub.core import applog


def _run(code: str, cache, **extra) -> subprocess.CompletedProcess:
    env = {**os.environ, "XDG_CACHE_HOME": str(cache), "APPDATA": str(cache), **extra}
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, env=env)


def _log(cache) -> str:
    found = list(cache.rglob(applog.NAME))
    assert len(found) == 1, found
    return found[0].read_text(encoding="utf-8")


def test_what_goes_to_stderr_goes_to_the_log_as_well(tmp_path):
    res = _run("from hpc_hub.core import applog; applog.start('9.9.9'); import sys; "
               "sys.stderr.write('Traceback: something broke\\n')", tmp_path)
    assert "something broke" in res.stderr  # still where it went before
    text = _log(tmp_path)
    assert f"{applog.STARTED} 9.9.9" in text and "something broke" in text


def test_a_window_that_said_bye_closed_and_one_that_did_not_went_away(tmp_path):
    _run("from hpc_hub.core import applog; applog.start('1'); applog.bye()", tmp_path / "a")
    assert _log(tmp_path / "a").rstrip().endswith(applog.ENDED)
    _run("from hpc_hub.core import applog; applog.start('1')", tmp_path / "b")
    assert _log(tmp_path / "b").rstrip().endswith(applog.DIED)


# the crash below is on purpose: not dumpable (PR_SET_DUMPABLE 0), so Linux's crash reporter isn't told of it
# (2026-12-11 owner: "I keep getting crash in my system": Fedora kept a crash for each run of the tests)
QUIET = "import ctypes; ctypes.CDLL(None).prctl(4, 0, 0, 0, 0); " if sys.platform == "linux" else ""


def test_python_dying_leaves_its_last_words(tmp_path):
    res = _run(QUIET + "from hpc_hub.core import applog; applog.start('1'); import faulthandler; "
               "faulthandler._sigsegv()", tmp_path)
    assert res.returncode != 0
    assert "Fatal Python error" in _log(tmp_path)


def test_a_big_log_moves_aside_at_the_start(tmp_path):
    _run("from hpc_hub.core import applog; applog.start('1')", tmp_path)
    log = next(tmp_path.rglob(applog.NAME))
    log.write_text("old run\n" * (applog.MAX // 8 + 10), encoding="utf-8")
    _run("from hpc_hub.core import applog; applog.start('2')", tmp_path)
    assert log.with_name(applog.NAME + ".1").read_text(encoding="utf-8").startswith("old run")
    assert "old run" not in log.read_text(encoding="utf-8")


def test_the_backend_says_how_it_ended(tmp_path):
    """The window says bye before it closes (app/src-tauri/src/backend.rs BYE): the log says closed. A window that
    went away without it crashed or was killed."""
    # a short path: a socket file's may have about 100 characters, and pytest's folders can be longer
    with tempfile.TemporaryDirectory(prefix="hh", dir=None if os.name == "nt" else "/tmp") as run:
        env = {**os.environ, "XDG_RUNTIME_DIR": run, "XDG_CACHE_HOME": str(tmp_path / "c"),
               "APPDATA": str(tmp_path / "c")}
        bye = json.dumps({"jsonrpc": "2.0", "method": "app.bye"}) + "\n"
        res = subprocess.run([sys.executable, "-m", "hpc_hub.api"], input=bye, capture_output=True, text=True,
                             timeout=60, env=env)
        assert res.returncode == 0, res.stderr  # it ran at all: one that couldn't start says why here
        assert _log(tmp_path / "c").rstrip().endswith(applog.ENDED)
        res = subprocess.run([sys.executable, "-m", "hpc_hub.api"], input="", capture_output=True, text=True,
                             timeout=60, env=env)
        assert res.returncode == 0, res.stderr
        text = _log(tmp_path / "c")
        assert text.count(applog.STARTED) == 2 and text.rstrip().endswith(applog.DIED)
        assert "app.bye" in server.METHODS


@pytest.mark.parametrize("said_bye", [True, False])
def test_closed_stays_the_last_line_whatever_still_writes(tmp_path, said_bye):
    """Something that still runs as Python ends (atexit runs it after the log's own end) writes to stderr."""
    code = ("import atexit, logging, sys\nfrom hpc_hub.core import applog\n"
            "atexit.register(lambda: (applog.note('late words'), print('late print', file=sys.stderr),\n"
            "                         kept.write('late kept\\n'), logging.getLogger('k').error('late logged')))\n"
            f"applog.start('t')\n{'applog.bye()' if said_bye else ''}\n"
            # what keeps the writer from before the end: a logging handler made then (keyring's), a thread's own
            "kept = sys.stderr\nlogging.getLogger('k').addHandler(logging.StreamHandler())\napplog.note('during')\n")
    env = {**os.environ, "XDG_CACHE_HOME": str(tmp_path / "c"), "APPDATA": str(tmp_path / "c")}
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, env=env)
    text = _log(tmp_path / "c")
    assert "during" in text and text.rstrip().endswith(applog.ENDED if said_bye else applog.DIED)
    assert all(w in res.stderr for w in ("late words", "late print", "late kept", "late logged"))  # said, not in file
    assert "late" not in text


def test_a_bug_report_sends_the_end_of_both_logs(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    folder = applog.path().parent
    (folder / applog.NAME).write_text("\n".join(f"line {i}" for i in range(200)) + "\n", encoding="utf-8")
    (folder / applog.WINDOW).write_text("unix time 1 HPC Hub's window panicked: oh no\n", encoding="utf-8")
    parts = report._app_logs()
    assert parts[0].startswith("HPC Hub's log\n") and "line 199" in parts[0] and "line 100" not in parts[0]
    assert parts[1].startswith("Window log\n") and "panicked" in parts[1]
    assert "panicked" in report._log("", [])


def test_tail_reaches_into_the_file_before(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    folder = applog.path().parent
    (folder / (applog.NAME + ".1")).write_text("a\nb\n", encoding="utf-8")
    (folder / applog.NAME).write_text("c\n", encoding="utf-8")
    assert applog.tail(2) == ["b", "c"]
    assert applog.tail(5, "missing.log") == []
