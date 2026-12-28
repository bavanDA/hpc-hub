"""Signing in to the community site from the app (core/community.py), against a local stand-in for the site: the
token lives only in the (test's in-memory) keyring, never in an error or the log, and a token the site forgot is
forgotten here too. Made-up people only."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from hpc_hub.api.server import METHODS
from hpc_hub.core import applog, community, credentials
from tests.helpers import closed_port

TOKEN = "tok-jdoe-0123456789abcdef"  # made up
CODE = "246810"


class Site:
    """The community API as far as the app uses it: join, resend, app/verify, me, app/signout."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.known = set()  # tokens the site knows
        self.state = "verified"
        self.down: dict[str, tuple[int, object]] = {}  # path: (status, body) to answer instead
        site = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, code, body):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def route(self, path, body):
                site.calls.append((path, body))
                if path in site.down:
                    return self.reply(*site.down[path])
                if path == "join":
                    if not body.get("email", "").endswith(".edu"):
                        return self.reply(400, {"error": "Please use an email ending in .edu."})
                    site.known.add(TOKEN)
                    return self.reply(202, {"token": TOKEN, "state": "code_sent", "masked": "j***@example.edu"})
                if path == "resend":
                    return self.reply(202, {"state": "code_sent", "masked": "j***@example.edu"})
                if path == "app/verify":
                    if body.get("code") != CODE:
                        return self.reply(400, {"error": "That code doesn't match. Please check it and try again."})
                    return self.reply(200, {"state": site.state, "masked": "j***@example.edu", "name": None,
                                            "credit": None, "is_admin": False})
                if path == "me":
                    if body.get("token") not in site.known:
                        return self.reply(404, {"error": "We don't know that link. Please check it was copied whole."})
                    return self.reply(200, {"state": "approved", "masked": "j***@example.edu", "name": "jdoe",
                                            "credit": True, "is_admin": False})
                if path == "app/signout":
                    site.known.discard(body.get("token"))
                    return self.reply(200, {"ok": True})
                self.reply(404, {"error": "gone"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.route(self.path.removeprefix("/community/api/"), body)

            def do_GET(self):
                u = urlparse(self.path)
                self.route(u.path.removeprefix("/community/api/"), {k: v[0] for k, v in parse_qs(u.query).items()})

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/community"
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()


@pytest.fixture
def site(monkeypatch):
    s = Site()
    monkeypatch.setattr(community, "SITE", s.url)
    community._pending.clear()
    yield s
    s.server.shutdown()
    s.server.server_close()


@pytest.fixture
def notes(monkeypatch):
    got: list[str] = []
    monkeypatch.setattr(applog, "note", got.append)
    return got


def sign_in(site):
    assert community.join("jdoe@example.edu") == {"masked": "j***@example.edu"}
    return community.verify(CODE)


def test_the_email_code_signs_the_app_in_and_the_token_stays_in_the_keyring(site):
    assert community.status() == {"signed_in": False}
    assert community.token() == ""
    assert community.join("jdoe@example.edu") == {"masked": "j***@example.edu"}
    assert community.token() == ""  # not until the code matches
    assert community.resend() == {"masked": "j***@example.edu"}
    out = community.verify(f" {CODE} ")
    assert out == {"signed_in": True, "masked": "j***@example.edu", "state": "verified", "name": None, "credit": None}
    assert credentials.load(*community.KEY) == credentials.Login("j***@example.edu", TOKEN)
    assert community.token() == TOKEN
    assert community.status() == {"signed_in": True, "masked": "j***@example.edu", "state": "approved",
                                  "name": "jdoe", "credit": True}
    assert community.page_url() == f"{site.url}/mine#{TOKEN}"
    assert [p for p, _ in site.calls] == ["join", "resend", "app/verify", "me"]


def test_a_wrong_code_says_the_sites_words_and_saves_nothing(site):
    community.join("jdoe@example.edu")
    with pytest.raises(community.SiteError, match="That code doesn't match") as e:
        community.verify("111111")
    assert TOKEN not in str(e.value) and community.token() == ""
    assert community.verify(CODE)["signed_in"]  # the same email's code still works after a typo


def test_no_code_asked_for_yet(site):
    with pytest.raises(ValueError, match="Ask for a code first"):
        community.verify(CODE)
    with pytest.raises(ValueError, match="Ask for a code first"):
        community.resend()
    with pytest.raises(ValueError, match="university email"):
        community.join("  ")
    with pytest.raises(community.SiteError, match="ending in .edu"):
        community.join("jdoe@example.com")


def test_sign_out_ends_the_token_on_the_site_and_here(site):
    sign_in(site)
    community.sign_out()
    assert ("app/signout", {"token": TOKEN}) in site.calls
    assert TOKEN not in site.known and community.token() == ""
    assert community.status() == {"signed_in": False}
    assert community.page_url() == f"{site.url}/mine"


def test_offline_sign_out_still_forgets_here_and_the_log_never_has_the_token(site, notes):
    sign_in(site)
    site.down["app/signout"] = (502, b"<html>bad gateway</html>")
    community.sign_out()
    assert community.token() == ""
    assert notes and all(TOKEN not in n for n in notes)


def test_a_token_the_site_forgot_is_forgotten_and_offline_keeps_you_signed_in(site):
    sign_in(site)
    site.down["me"] = (503, {"error": "busy"})
    assert community.status() == {"signed_in": True, "masked": "j***@example.edu", "state": "", "name": None,
                                  "credit": None}
    del site.down["me"]
    site.known.clear()  # the site no longer knows it
    assert community.status() == {"signed_in": False}
    assert community.token() == ""


@pytest.mark.parametrize("answer, said", [
    ((429, b"<html>slow down</html>"), "a lot of tries"),
    ((429, {"error": "That's a lot of codes for today. Please try again tomorrow."}), "a lot of codes"),
    ((500, {"error": "boom"}), "has a problem right now"),
    ((202, b"[1, 2]"), "could not read"),
    ((202, {"state": "code_sent"}), "could not read"),  # no token in it
])
def test_the_sites_failures_are_said_plainly(site, answer, said):
    site.down["join"] = answer
    with pytest.raises(community.SiteError, match=said):
        community.join("jdoe@example.edu")


def test_offline_and_too_slow(site, monkeypatch):
    monkeypatch.setattr(community, "SITE", f"http://127.0.0.1:{closed_port()}/community")
    with pytest.raises(community.SiteError, match="Could not reach the community site"):
        community.join("jdoe@example.edu")


def test_a_keyring_that_cant_be_read_means_signed_out(monkeypatch, notes):
    def locked(*a):
        raise RuntimeError("the keyring is locked")
    monkeypatch.setattr(credentials, "load", locked)
    assert community.token() == "" and community.status() == {"signed_in": False}
    assert notes and "keyring" in notes[0]


def test_the_window_can_call_it():
    import hpc_hub.api.methods.community  # noqa: F401 - registers the methods
    assert {"community.status", "community.join", "community.resend", "community.verify", "community.sign_out",
            "community.page"} <= set(METHODS)
