"""Bug reports at their edges: what the report server (or what stands in front of it) answers when it isn't the inbox's
JSON, and the inbox (server/report/inbox.py) given bodies that are JSON but odd. Made-up people and addresses only
(jdoe, 192.0.2.x)."""

import importlib.util
import io
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from hpc_hub.api.methods import report
from hpc_hub.core import config, credentials
from hpc_hub.core.credentials import Login

INBOX = Path(__file__).resolve().parents[2] / "server" / "report" / "inbox.py"


@pytest.fixture
def made_up(monkeypatch):
    clusters = config.default_clusters()[:1]
    monkeypatch.setattr(config, "load", lambda *a: clusters)
    monkeypatch.setattr(credentials, "load", lambda cid, kind: Login("jdoe", "hunter2!"))
    monkeypatch.setattr(report.getpass, "getuser", lambda: "jdoe")
    monkeypatch.setattr(report.socket, "gethostname", lambda: "jdoe-laptop.local")
    monkeypatch.setattr(report.store, "load", lambda *a: [])
    monkeypatch.setattr(report, "_known", None)
    monkeypatch.setattr(report, "_cluster_logs", lambda cluster: [])


class _Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _server_says(monkeypatch, code: int, body: bytes):
    sent = []

    def urlopen(req, timeout=None):
        sent.append(json.loads(req.data))
        if code >= 400:
            raise urllib.error.HTTPError(req.full_url, code, "", {}, io.BytesIO(body))
        return _Answer(body)

    monkeypatch.setattr(report.urllib.request, "urlopen", urlopen)
    return sent


NGINX = b"<html>\r\n<head><title>%d</title></head>\r\n<body><center><h1>%d</h1></center><hr><center>nginx</center>"


@pytest.mark.parametrize("code, key", [(413, "backend.report.turnedDownCode"), (502, "backend.report.serverProblem"),
                                       (504, "backend.report.serverProblem"), (403, "backend.report.turnedDownCode")])
def test_an_html_error_page_from_the_proxy_is_said_by_its_code(made_up, monkeypatch, code, key):
    """nginx answers 413 (client_max_body_size) and 502/504 (inbox down or slow) with its own HTML page, not the
    inbox's JSON (server/report nginx limits): the person still gets a sentence with the code, not a parse error."""
    _server_says(monkeypatch, code, NGINX % (code, code))
    with pytest.raises(RuntimeError) as e:
        report.send({"kind": "user", "text": "hi"})
    said = e.value.args[0]
    assert said.key == key and said.values == {"code": code}


@pytest.mark.parametrize("body", [b"<html><body>Sign in to the hotel Wi-Fi</body></html>", b"", b"[]",
                                  b'{"id": ""}', b'{"id": 7}', b"\xff\xfe{"])
def test_a_200_that_is_not_the_inbox_answer_is_never_taken_as_sent(made_up, monkeypatch, body):
    """A captive portal answers any address with its own page and 200. The report only counts as sent when the
    inbox gave it an id (report.send: {"id": the server's id for it})."""
    _server_says(monkeypatch, 200, body)
    with pytest.raises(RuntimeError) as e:
        report.send({"kind": "user", "text": "hi"})
    assert e.value.args[0].key == "backend.report.unreadable"


def test_the_report_sent_is_the_report_the_window_showed(made_up, monkeypatch):
    """report.py: "report.send posts what was shown"; scrub.py: "what the person reads is what leaves"."""
    shown = report.preview(kind="user", lines=["kept Login(username='jdoe', password='s3cret-pw') for later"])
    assert "s3cret-pw" not in shown["log"]
    sent = _server_says(monkeypatch, 201, b'{"id": "20261219-abcdef"}')
    assert report.send(shown) == {"id": "20261219-abcdef"}
    assert sent[0]["log"] == shown["log"]


# -- the inbox itself ----------------------------------------------------------------------------------------------

@pytest.fixture
def inbox(tmp_path, monkeypatch):
    (tmp_path / "key").write_text("test-owner-key")
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path / "state"))
    monkeypatch.setenv("REPORT_KEY_FILE", str(tmp_path / "key"))
    spec = importlib.util.spec_from_file_location("inbox_edges_under_test", INBOX)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.Inbox.con = mod.db()
    mod.Inbox.handle_error = lambda *a: None  # socketserver's traceback print: the test checks the answer instead
    server = ThreadingHTTPServer(("127.0.0.1", 0), mod.Inbox)
    server.handle_error = lambda *a: None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", mod
    server.shutdown()
    server.server_close()


def _post(base: str, body: bytes) -> tuple[int, dict | None]:
    req = urllib.request.Request(base + "/v1/reports", data=body,
                                 headers={"Content-Type": "application/json", "X-Real-IP": "192.0.2.7"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
    except (urllib.error.URLError, ConnectionError) as e:  # http.client.RemoteDisconnected: no answer at all
        return 0, {"no answer": type(e).__name__}


def test_a_good_report_still_gets_its_id(inbox):
    base, _ = inbox
    code, out = _post(base, json.dumps({"kind": "user", "text": "Files page is empty"}).encode())
    assert code == 201 and out["id"]


# deeper than any Python's limit (3.14 and later count the C stack, and read 50,000 levels), within MAX_BODY
DEEP = 1_900_000


@pytest.mark.parametrize("body", [b"[" * DEEP + b"]" * DEEP,
                                  b'{"kind": "user", "text": "x", "extra": ' + b"[" * DEEP + b"]" * DEEP + b"}"])
def test_a_body_nested_too_deep_is_turned_down_with_an_answer(inbox, body):
    """inbox.py clean(): a report that isn't one is a 400 with the reason; anyone on the internet can post one."""
    base, _ = inbox
    code, out = _post(base, body)
    assert code == 400 and "error" in out


@pytest.mark.parametrize("field", ["text", "os", "contact"])
def test_text_with_a_lone_surrogate_gets_an_answer(inbox, field):
    """Every report gets an answer the app can say (report._refused): 201 with an id, or 4xx with the reason."""
    base, _ = inbox
    body = {"kind": "user", "text": "Chat broke at", field: "cut emoji \ud83d here"}
    code, out = _post(base, json.dumps(body).encode())  # ensure_ascii: written as \ud83d, as the window does
    assert code in (201, 400), out


@pytest.mark.parametrize("path", ["/v1/reports", "/v1/bugs", "/v1/label"])
@pytest.mark.parametrize("length", ["ten", "-1", "1e3", "", "\u00b2", "1\u00b9"])
def test_a_content_length_that_is_not_a_number_gets_an_answer(inbox, path, length):
    """A Content-Length that is not a number, Unicode digits included, gets an answer."""
    import http.client
    base, _ = inbox
    c = http.client.HTTPConnection("127.0.0.1", int(base.rsplit(":", 1)[1]), timeout=10)
    c.putrequest("POST", path)
    c.putheader("Content-Length", length)
    c.putheader("Authorization", "Bearer test-owner-key")
    c.endheaders()
    try:
        status = c.getresponse().status
    except (http.client.RemoteDisconnected, ConnectionError) as e:
        raise AssertionError(f"no answer: {e!r}") from None
    finally:
        c.close()
    assert 400 <= status < 500


@pytest.mark.parametrize("path", ["/v1/bugs", "/v1/label"])
def test_the_owners_changes_nested_too_deep_get_an_answer(inbox, path):
    """The owner's changes to the board are read the same way as a report."""
    base, _ = inbox
    req = urllib.request.Request(base + path, data=b"[" * 50_000 + b"]" * 50_000,
                                 headers={"Authorization": "Bearer test-owner-key"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except (urllib.error.URLError, ConnectionError) as e:
        raise AssertionError(f"no answer: {e!r}") from None
    assert 400 <= code < 500


@pytest.mark.parametrize("path", ["/v1/reports", "/v1/bugs", "/v1/label"])
@pytest.mark.parametrize("length", ["9" * 5000, "0" * 5000 + "10", "1" * 10])
def test_a_content_length_with_too_many_digits_is_too_big(inbox, path, length):
    """A Content-Length longer than nine digits is too big, whatever its value, and gets that answer."""
    import http.client
    base, _ = inbox
    c = http.client.HTTPConnection("127.0.0.1", int(base.rsplit(":", 1)[1]), timeout=10)
    c.putrequest("POST", path)
    c.putheader("Content-Length", length)
    c.putheader("Authorization", "Bearer test-owner-key")
    c.endheaders()
    try:
        status = c.getresponse().status
    except (http.client.RemoteDisconnected, ConnectionError) as e:
        raise AssertionError(f"no answer: {e!r}") from None
    finally:
        c.close()
    assert status == 413


class _NoWrites:
    """The inbox's database when the disk refuses writes: reads work, every change raises sqlite3's error."""

    def __init__(self, con):
        self._con = con

    def execute(self, sql, *args):
        import sqlite3
        if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            raise sqlite3.OperationalError("disk I/O error")
        return self._con.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._con, name)


def _owner_post(base: str, path: str, body: dict) -> int:
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer test-owner-key"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_a_report_that_cannot_be_kept_is_a_503_and_leaves_no_screenshot(inbox, tmp_path, monkeypatch):
    import base64
    base, mod = inbox
    monkeypatch.setattr(mod.Inbox, "con", _NoWrites(mod.Inbox.con))
    shot = mod.PNG + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 32).decode()
    code, out = _post(base, json.dumps({"kind": "user", "text": "Files page is empty", "screenshot": shot}).encode())
    assert code == 503, out
    shots = tmp_path / "state" / "shots"
    assert not (shots.is_dir() and list(shots.iterdir()))


@pytest.mark.parametrize("path, body", [("/v1/bugs", {"id": "files-empty", "title": "Files page is empty"}),
                                        ("/v1/label", {"report": "20261219-abcdef", "bug": ""})])
def test_a_board_change_that_cannot_be_kept_is_a_503(inbox, monkeypatch, path, body):
    base, mod = inbox
    with mod._db_lock:
        mod.Inbox.con.execute("INSERT INTO reports (id, received, who, kind, text) VALUES "
                              "('20261219-abcdef', 1, 'x', 'user', 'y')")
        mod.Inbox.con.commit()
    monkeypatch.setattr(mod.Inbox, "con", _NoWrites(mod.Inbox.con))
    assert _owner_post(base, path, body) == 503
