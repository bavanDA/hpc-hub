"""The app-level messages (updates, bug reports, reset, a cluster's own sign-in steps) come from the words file by
key, and reach the app as {"$t": key, ...} so it can say them in its language (core/text.py)."""

import io
import json
import urllib.error
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_module
from hpc_hub.api.methods import app, report, reset, updates
from hpc_hub.api.server import METHODS, Server
from hpc_hub.clusters import sdsc
from hpc_hub.core import quickfix, scrub, text
from hpc_hub.core.text import Text
from tests.helpers import closed_port


def _said(error: BaseException) -> Text:
    said = error.args[0]
    assert isinstance(said, Text), said
    return said


def test_no_newer_quick_fix_is_said_by_key(monkeypatch):
    monkeypatch.setattr(quickfix, "check", lambda: None)
    with pytest.raises(RuntimeError) as got:
        updates.quick_fix_install()
    said = _said(got.value)
    assert said.key == "backend.updates.noNewerFix" and said == "There is no newer quick fix for this version"
    assert text.wire(said) == {"$t": "backend.updates.noNewerFix", "en": said}


def test_a_quick_fix_that_failed_its_checks_says_why_in_a_slot(monkeypatch):
    monkeypatch.setattr(quickfix, "check", lambda: {"number": 3, "notes": ""})

    def bad(fix):
        raise quickfix.BadFix("The quick fix is empty")
    monkeypatch.setattr(quickfix, "install", bad)
    with pytest.raises(RuntimeError) as got:
        updates.quick_fix_install()
    said = _said(got.value)
    assert said == "The quick fix wasn't installed: The quick fix is empty"
    assert said.wire() == {"$t": "backend.updates.notInstalled", "en": str(said),
                           "v": {"error": "The quick fix is empty"}}


def _refused(code: int, body: dict) -> Text:
    e = urllib.error.HTTPError("https://example.org/report", code, "", None, io.BytesIO(json.dumps(body).encode()))
    return report._refused(e)


@pytest.mark.parametrize("code, body, key, values", [
    (429, {"error": "slow down"}, "backend.report.tooMany", {}),
    (400, {"error": "text is too long"}, "backend.report.turnedDown", {"reason": "text is too long"}),
    (413, {}, "backend.report.turnedDownCode", {"code": 413}),
    (502, {}, "backend.report.serverProblem", {"code": 502}),
])
def test_the_report_server_saying_no_is_said_by_key(code, body, key, values):
    said = _refused(code, body)
    assert said.key == key and said.values == values


def test_an_offline_report_reaches_the_app_as_a_key(monkeypatch):
    monkeypatch.setattr(report, "URL", f"http://127.0.0.1:{closed_port()}/report")
    monkeypatch.setattr(report, "known", lambda: scrub.Known())
    out = io.StringIO()
    # called directly, not through serve(): that gives a call only a moment once its input ends, and on Windows
    # an offline connection takes longer to fail than that (CI, 2026-12-02)
    monkeypatch.setitem(METHODS, "test.report_offline", lambda: report.send({"kind": "user", "text": "hi"}))
    Server(out=out)._call({"id": 1, "method": "test.report_offline"})
    message = json.loads(out.getvalue())["error"]["message"]
    assert message == {"$t": "backend.report.unreachable",
                       "en": "Could not reach the report server. Check that you are online and try again."}


def test_a_screenshot_too_big_is_said_by_key():
    with pytest.raises(ValueError) as got:
        report._shot(report.SHOT_PREFIX + "A" * 3_400_000)
    assert _said(got.value).key == "backend.report.tooBig"


def test_what_a_reset_keeps_is_said_by_key(monkeypatch):
    monkeypatch.setattr(hub_module, "hub", lambda: SimpleNamespace(clusters=[]))
    monkeypatch.setattr(reset.reset, "places", lambda: [])
    kept = reset.info()["kept"]
    assert kept == ["Your SSH keys and known hosts (~/.ssh)", "Your files and jobs on the clusters"]
    assert text.wire(kept) == [
        {"$t": "backend.reset.keptKeys", "en": "Your SSH keys and known hosts (~/.ssh)", "v": {"path": "~/.ssh"}},
        {"$t": "backend.reset.keptFiles", "en": "Your files and jobs on the clusters"}]


def test_a_clusters_own_sign_in_steps_reach_the_app_by_key():
    got = text.wire(app.cluster_json(sdsc.cluster()))
    assert got["code_sign_in"]["$t"] == "backend.app.sdscCodeSignIn"
    assert got["code_sign_in"]["en"].startswith("Choose Log In Using Globus")
