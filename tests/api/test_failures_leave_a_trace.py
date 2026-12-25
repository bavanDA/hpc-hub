"""2026-12-06, owner: "silent is bad, log or show an error whenever something bad happens", and the app must not
crash. The background threads started from api/ (the connection checks, the wait for the lock, the Chrome sign-in,
terminal output) ended at an error nobody expected, so from then on nothing checked the connections, the window
stayed blocked, a sign-in waited 10 minutes for nothing, or no terminal showed output. And an answer that couldn't
be sent went nowhere, so the window waited for it for good. Each fails without its fix."""

import io
import json
import threading
import time
from types import SimpleNamespace

import pytest

from hpc_hub.api import health
from hpc_hub.api import hub as hub_module
from hpc_hub.api.hub import Hub
from hpc_hub.api.methods import terminals
from hpc_hub.api.server import Server, method
from hpc_hub.connect import chrome_window
from hpc_hub.core import single
from tests.helpers import until


def test_the_connection_checks_go_on_after_a_pass_that_breaks(capsys):
    looked = threading.Event()
    calls = []

    def sessions():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("dictionary changed size during iteration")
        looked.set()
        return []

    h = health.Health(sessions, every=0.01, tick=0.01)
    t = threading.Thread(target=h.run, daemon=True)
    t.start()
    try:
        assert looked.wait(30), "the loop ended at the first error"
    finally:
        h.stop.set()
        t.join(30)
    err = capsys.readouterr().err
    assert "Connection checks: a pass failed" in err and "dictionary changed size" in err


def test_a_chrome_sign_in_that_breaks_answers_at_once_with_why(monkeypatch, capsys):
    """sign_in's error ended its thread, so the question waited QUESTION_SECONDS (10 minutes) and then said
    Sign-in cancelled, which it wasn't."""
    def broken(start, cancelled, timeout):
        raise KeyError("targetInfos")

    monkeypatch.setattr(chrome_window, "sign_in", broken)
    monkeypatch.setattr(hub_module, "QUESTION_SECONDS", 120)
    h = Hub.__new__(Hub)
    h.emit, h._questions, h.sessions = (lambda name, data: None), {}, {}
    began = time.monotonic()
    token, err = h._chrome_window_login({"cluster": "t", "name": "Test"}, SimpleNamespace())
    assert time.monotonic() - began < 40
    assert token == "" and "targetInfos" in str(err) and "Chrome" in str(err)
    assert "The Chrome window's sign-in failed" in capsys.readouterr().err


def test_a_lock_that_cant_be_tried_doesnt_leave_the_window_blocked_for_good(monkeypatch, capsys):
    tries = []

    def take(wait=0.0):
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError(13, "Permission denied", "app.lock")
        return True

    monkeypatch.setattr(single, "take", take)
    h = Hub.__new__(Hub)
    events = []
    h.emit = lambda name, data: events.append(name)
    began = threading.Event()
    monkeypatch.setattr(h, "_begin", began.set)
    t = threading.Thread(target=h._wait_for_lock, args=(0.01,), daemon=True)
    t.start()
    assert began.wait(30)
    t.join(30)
    assert events == ["unblocked"]
    assert capsys.readouterr().err.count("The lock that makes this the only HPC Hub couldn't be taken") == 1


class Unsayable:
    """A value json.dumps can't write even with default=str: its str() fails."""

    def __str__(self):
        raise ValueError("no words for this")


@method("test.unsayable")
def _unsayable():
    return {"value": Unsayable()}


def test_an_answer_that_cant_be_sent_is_an_error_not_a_silence(capsys):
    """json.dumps refused it inside the pool's worker: no answer, no log, and the window waited for good."""
    out = io.StringIO()
    Server(out=out).serve(iter(['{"jsonrpc":"2.0","id":7,"method":"test.unsayable"}\n']))
    got = [json.loads(x) for x in out.getvalue().splitlines()]
    assert len(got) == 1 and got[0]["id"] == 7 and got[0]["error"]["code"] == -32603
    assert "no words for this" in json.dumps(got[0]["error"]["message"])
    assert "rpc: the answer to test.unsayable couldn't be sent" in capsys.readouterr().err


class Gone:
    """The window's stream once the window is gone."""

    def write(self, s):
        raise BrokenPipeError("the window is gone")


def test_a_method_nobody_knows_is_not_named_in_the_log(capsys):
    """The log gets a method's name as it is registered: any other word is the window's own, and may be typed text."""
    Server(out=Gone())._call({"id": 7, "method": "hunter2-no-method"})
    err = capsys.readouterr().err
    assert err == "rpc: the window no longer reads: no answer to an unknown method\n"  # no traceback: no fault


@pytest.mark.parametrize("system, quiet", [("win32", True), ("linux", False)])
def test_windows_says_invalid_argument_for_a_window_that_closed(capsys, monkeypatch, system, quiet):
    class Closed:
        def write(self, s):
            raise OSError(22, "Invalid argument")
    monkeypatch.setattr("hpc_hub.api.server.sys.platform", system)
    Server(out=Closed())._call({"id": 7, "method": "hunter2-no-method"})
    assert ("Traceback" not in capsys.readouterr().err) == quiet


def test_an_answer_that_fails_while_the_window_is_there_keeps_its_traceback(capsys):
    class Broken:
        def write(self, s):
            raise OSError("no room")
    Server(out=Broken())._call({"id": 7, "method": "hunter2-no-method"})
    err = capsys.readouterr().err
    assert "rpc: the answer to an unknown method couldn't be sent" in err and "Traceback" in err and "no room" in err
    assert "hunter2" not in err


def test_a_line_that_isnt_json_is_logged_without_its_words(capsys):
    """It may be a password the window sent: its length goes in the log, never the line."""
    out = io.StringIO()
    Server(out=out).serve(iter(["hunter2-not-json\n"]))
    err = capsys.readouterr().err
    assert "rpc: a line from the window (17 characters) isn't JSON" in err and "hunter2" not in err


def test_terminal_output_goes_on_after_a_pass_that_breaks(monkeypatch, capsys):
    """An error there ended the thread that sends every terminal's output: no tab showed anything again."""
    sent = []
    got = threading.Event()

    def emit(name, data):
        sent.append(data["id"])
        got.set()

    real = terminals._Outbox.merge
    calls = []

    def merge(items):
        calls.append(1)
        if len(calls) == 1:
            raise ValueError("a chunk that isn't bytes")
        return real(items)

    monkeypatch.setattr(terminals._Outbox, "merge", staticmethod(merge))
    box = terminals._Outbox(emit)
    box.data(1, b"lost")
    assert until(lambda: calls)  # it was on its way alone
    box.data(2, b"shown")
    assert got.wait(30) and sent == [2]
    assert "terminals: output couldn't be sent" in capsys.readouterr().err


@method("test.nan_keys")
def _nan_keys():
    return {float("nan"): 1, float("inf"): [float("-inf")], 2.5: "ok"}


def test_a_line_nested_too_deep_is_a_parse_error_and_the_next_line_still_runs(capsys):
    """A line nested deeper than json can read is answered as a parse error, and the next line is read as usual."""
    out = io.StringIO()
    deep = "[" * 1_900_000 + "]" * 1_900_000  # deeper than any Python's limit (3.14 counts the C stack)
    Server(out=out).serve(iter([deep + "\n", '{"jsonrpc":"2.0","id":8,"method":"test.nan_keys"}\n']))
    got = [json.loads(x) for x in out.getvalue().splitlines()]
    assert got[0]["error"]["code"] in (-32700, -32600)
    assert got[-1]["id"] == 8 and "result" in got[-1], got


def test_an_answer_with_nan_keys_is_sent_as_json_stringify_would(capsys):
    """Float keys NaN and Infinity are sent as JSON.stringify names them."""
    out = io.StringIO()
    Server(out=out).serve(iter(['{"jsonrpc":"2.0","id":9,"method":"test.nan_keys"}\n']))
    (got,) = [json.loads(x) for x in out.getvalue().splitlines()]
    assert got["result"] == {"NaN": 1, "Infinity": [None], "2.5": "ok"}, got
