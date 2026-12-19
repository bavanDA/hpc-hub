"""Edge cases for Globus (feature-test-plan A13): task documents as the Transfer API describes them, error bodies
that aren't Globus's JSON, a refresh that fails for other reasons than a refused sign-in, and collection paths."""

import io
import json
import random
import urllib.error

import pytest

from hpc_hub.files import status
from hpc_hub.globus import api as globus
from tests.helpers import CASES, random_text

# docs.globus.org/api/transfer/task: status is ACTIVE, INACTIVE, SUCCEEDED or FAILED ("failed, expired, or was
# canceled"); nice_status is for ACTIVE and INACTIVE tasks ("For completed tasks, this will always be empty or null");
# fatal_error: "For tasks with FAILED status, this is an object with code and description strings from the fatal
# event", else null.
TASK_FIELDS = ("status", "nice_status", "bytes_transferred", "files_transferred", "files_skipped", "files",
               "effective_bytes_per_second", "fatal_error")


def test_a_task_document_with_null_or_missing_fields_reads():
    """Fields the Transfer API documents as nullable (nice_status, fatal_error, effective_bytes_per_second while
    counting) come as null or not at all; the transfer row still shows, as numbers."""
    rng = random.Random(1301)
    for i in range(CASES):
        doc = {}
        for k in TASK_FIELDS:
            pick = rng.random()
            if pick < 0.3:
                continue
            doc[k] = None if pick < 0.6 else {
                "status": rng.choice(["ACTIVE", "INACTIVE", "SUCCEEDED", "FAILED"]),
                "nice_status": rng.choice(["OK", "Queued", "PERMISSION_DENIED", "Creds Expired", ""]),
                "fatal_error": {"code": rng.choice(["CANCELED", "EXPIRED"]), "description": "x"},
                "effective_bytes_per_second": rng.choice([0, 1.5, 10 ** 9]),
            }.get(k, rng.randrange(10 ** 9))
        info = globus.task_info(doc)
        assert all(isinstance(v, int) for v in (info.bytes, info.files_done, info.files)), (i, doc)
        assert isinstance(info.rate, float) and isinstance(info.problem, str), (i, doc)
        assert str(status.task_line(info)), (i, doc)


def test_a_cancelled_task_says_cancelled_not_failed():
    """A cancelled task ends FAILED (Transfer API); the row says Cancelled, as the Stop button promised."""
    info = globus.task_info({"status": "FAILED", "nice_status": None,
                             "fatal_error": {"code": "CANCELED", "description": "canceled"}})
    assert info.finished and info.cancelled and str(status.task_line(info)) == "Cancelled"


@pytest.mark.parametrize("code", ["PERMISSION_DENIED", "ENDPOINT_ERROR", "EXPIRED"])
@pytest.mark.xfail(strict=True, reason="task_info reads the problem only from nice_status, which the Transfer API "
                   "leaves empty or null for completed tasks; a FAILED task's reason is in fatal_error.code, so the "
                   "row says only 'Failed' and the user can't tell a permission problem from an expired task")
def test_a_failed_task_says_why(code):
    """Feature-test-plan A13 "Task states ... FAILED with faults (PERMISSION_DENIED ...)" and past bug
    globus-raw-errors: a failed copy says why, from the task document's fatal_error."""
    info = globus.task_info({"status": "FAILED", "nice_status": None,
                             "fatal_error": {"code": code, "description": "The task failed"}})
    assert info.finished and not info.cancelled
    assert str(status.task_line(info)) != "Failed" and code.replace("_", " ").lower() in str(status.task_line(info))


def _http_error(monkeypatch, code: int, body: bytes):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, code, "no", {}, io.BytesIO(body))
    monkeypatch.setattr(globus.urllib.request, "urlopen", urlopen)


def test_error_bodies_that_arent_globus_json_still_say_the_http_code(monkeypatch):
    """A13 "Error bodies that are HTML, empty, or JSON without message": a proxy's page or a cut-off answer is a
    GlobusError naming the HTTP code, never a parser's words or the page's markup."""
    rng = random.Random(1302)
    bodies = [b"", b"<html><body><h1>502 Bad Gateway</h1></body></html>", b"Service Unavailable", b'{"code": "X"',
              b'{"code": "EndpointError", "request_id": "abc"}', b'{"message": null}', b"\xff\xfe\x00junk"]
    for i in range(60):
        code = rng.choice([400, 401, 403, 404, 409, 429, 500, 502, 503, 504])
        body = rng.choice(bodies + [random_text(rng, 40).encode()])
        _http_error(monkeypatch, code, body)
        with pytest.raises(globus.GlobusError) as e:
            globus._http("GET", "https://transfer.api.globus.org/v0.10/task_list")
        said = str(e.value)
        assert "<" not in said and "Expecting" not in said and "Traceback" not in said, (i, body, said)
        if b"message" not in body and b"error_description" not in body:
            assert said == f"HTTP {code}", (i, body, said)


@pytest.mark.parametrize("body", [b"[]", b"null", b'"Bad gateway"', b"42", b'{"message": {"text": "x"}}',
                                  b'{"authorization_parameters": [1]}'])
@pytest.mark.xfail(strict=True, reason="VA-gh1: _http calls err.get on whatever JSON the error body holds, so a "
                   "list, null or string body raises AttributeError, not GlobusError")
def test_an_error_body_that_is_json_of_another_shape_says_globus_error(monkeypatch, body):
    """VA-gh1 (variant of the JSON-shape bugs): a proxy's or gateway's error body that is JSON but not Globus's
    object is a GlobusError, never AttributeError; its message is always words."""
    _http_error(monkeypatch, 502, body)
    with pytest.raises(globus.GlobusError) as e:
        globus._http("GET", "https://transfer.api.globus.org/v0.10/task_list")
    assert isinstance(e.value.args[0] if e.value.args else "", str), e.value.args


@pytest.mark.parametrize("body", [b"[]", b"null", b'"ok"'])
@pytest.mark.xfail(strict=True, reason="VA-gh1 sibling: a 200 answer that is JSON but not an object is returned as "
                   "it is, and the caller's .get raises AttributeError")
def test_an_answer_that_is_json_of_another_shape_says_globus_error(monkeypatch, body):
    class Page(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.close()
    monkeypatch.setattr(globus.urllib.request, "urlopen", lambda req, timeout=60: Page(body))
    with pytest.raises(globus.GlobusError):
        globus._http("GET", "https://transfer.api.globus.org/v0.10/task_list")


@pytest.fixture
def keyring(monkeypatch):
    saved = {}
    monkeypatch.setattr(globus.credentials, "load", lambda *k: saved.get(k))
    monkeypatch.setattr(globus.credentials, "save", lambda *a: saved.__setitem__(a[:2], a[2]))
    monkeypatch.setattr(globus.credentials, "clear", lambda *k: saved.pop(k, None))
    return saved


def _expired(keyring) -> globus.Globus:
    keyring[globus.KEY] = globus.credentials.Login("globus", json.dumps(
        {"access_token": "a1", "refresh_token": "r1", "expires_at": 0}))
    return globus.Globus("cid")


@pytest.mark.parametrize("failure", [
    globus.GlobusError("Cannot reach Globus: [Errno -3] Temporary failure in name resolution"),
    globus.GlobusError("HTTP 503"), globus.GlobusError("HTTP 502"),
    globus.GlobusError("Cannot reach Globus: TimeoutError: The read operation timed out")])
def test_a_refresh_that_fails_for_other_reasons_keeps_the_sign_in(keyring, monkeypatch, failure):
    """A13 "Token expired, refresh refused": only a refused refresh (invalid_grant, 400, 401) signs you out. The
    laptop offline or Globus down for a minute keeps the sign-in, so the copy works again once it is back."""
    g = _expired(keyring)

    def http(method, url, token="", body=None, form=None):
        raise failure
    monkeypatch.setattr(globus, "_http", http)
    with pytest.raises(globus.GlobusError):
        g.tasks()
    assert g.logged_in and globus.Globus("cid").logged_in and g.tokens["refresh_token"] == "r1"


def test_a_refused_refresh_signs_out_and_says_sign_in(keyring, monkeypatch):
    """The other side of the rule: Globus refusing the refresh token (invalid_grant) asks for a new sign-in."""
    g = _expired(keyring)

    def http(method, url, token="", body=None, form=None):
        raise globus.GlobusError("invalid_grant")
    monkeypatch.setattr(globus, "_http", http)
    with pytest.raises(globus.GlobusError, match="Sign in to Globus first"):
        g.tasks()
    assert not g.logged_in and not globus.Globus("cid").logged_in


def test_collection_path_keeps_the_path_below_the_collections_top():
    """collection_path: Expanse's collection starts at /expanse/lustre, so /expanse/lustre/scratch/you is
    /scratch/you there. For any path the answer starts at a name the collection has at its / and ends the same as
    the real path; a path with none of them raises NotInCollection naming the path."""
    rng = random.Random(1303)
    names = ["scratch", "projects", "home", "expanse", "lustre", "jdoe", "abc123", "data"]
    for i in range(CASES):
        top = set(rng.sample(names[:4], rng.randint(1, 3)))
        parts = [rng.choice(names + [random_text(rng, 6, "abc-_.")]) for _ in range(rng.randint(0, 6))]
        real = "/" + "/".join(parts) + rng.choice(["", "/"])
        if not any(p in top for p in parts):
            with pytest.raises(globus.NotInCollection) as e:
                globus.collection_path(real, top)
            assert e.value.path == real, (i, real)
            continue
        got = globus.collection_path(real, top)
        assert got.startswith("/") and got.split("/")[1] in top, (i, real, got)
        assert real.rstrip("/").endswith(got.rstrip("/")) and got.endswith("/") == real.endswith("/"), (i, real, got)
