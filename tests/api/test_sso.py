"""Web sign-in from the backend's side: where to sign in, the app's window and our Chrome window. Fakes only: no
Chrome, no VPN server."""

import json
import re
import threading
import time
from pathlib import Path

import pytest

from hpc_hub.api.hub import Hub
from hpc_hub.connect import chrome_window
from hpc_hub.connect.session import SSO_PASS, SSO_USER
from hpc_hub.connect.vpn_sso import SsoStart
from hpc_hub.core import browser, config, paths
from hpc_hub.core.credentials import Login

START = SsoStart("https://vpn.example.edu", "https://vpn.example.edu/+CSCOE+/saml/sp/login?tgname=x",
                 "https://vpn.example.edu/+CSCOE+/saml_ac_login.html", "acSamlv2Token", "acSamlv2Error", "<opaque/>")
SECRET = "hunter2-not-real"


class FakeAskpass:
    path = Path("/run/user/1000/hpc-hub/askpass-app.sock")
    address = str(path)  # where the sign-in window connects (a "tcp:127.0.0.1:<port>" on Windows)

    def __init__(self):
        self.handlers = {}

    def register(self, handler):
        token = f"t{len(self.handlers)}"
        self.handlers[token] = handler
        return token

    def unregister(self, token):
        self.handlers.pop(token, None)


class Session:
    def __init__(self, cfg):
        self.cfg = cfg


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))  # the sign-in window's folder: never yours
    events = []
    h = Hub.__new__(Hub)  # no askpass socket, no config from disk
    h.emit = lambda name, data: events.append((name, data))
    h.askpass = FakeAskpass()
    h._questions = {}
    h.events = events
    return h


def wulver():
    return Session(config.default_clusters()[0])


def next_question(h, after=0, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for name, data in h.events[after:]:
            if name == "question":
                return data
        time.sleep(0.01)
    raise AssertionError("no question")


def wait_done(h, qid, timeout=30.0):
    """Index of the question-done event for qid, once it is out."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if ("question-done", {"id": qid}) in h.events:
            return h.events.index(("question-done", {"id": qid}))
        time.sleep(0.01)
    raise AssertionError("question not done")


def run(fn, *args):
    out = {}
    t = threading.Thread(target=lambda: out.update(result=fn(*args)), daemon=True)
    t.start()
    return t, out


def no_secret_in(events):
    assert SECRET not in json.dumps(events, default=str)


def test_pick_browser_uses_the_saved_choice_and_never_asks(hub, monkeypatch):
    s = wulver()
    monkeypatch.setattr(browser, "chrome", lambda: "/usr/bin/google-chrome")
    assert hub.pick_browser(s) == ""  # nothing saved: the app's window
    s.cfg.vpn.browser = chrome_window.CHOICE
    assert hub.pick_browser(s) == chrome_window.CHOICE
    monkeypatch.setattr(browser, "chrome", lambda: "")
    assert hub.pick_browser(s) == ""  # Chrome gone: the app's window
    assert hub.events == []  # never a question while connecting


@pytest.fixture
def window(monkeypatch):
    """Our Chrome window; it signs in when result["token"] is set, and records that it was stopped."""
    result, seen = {}, {}

    def sign_in(start, cancelled, timeout=600):
        seen["start"] = start
        while not cancelled():
            if "token" in result:
                return result["token"], result.get("err", "")
            time.sleep(0.01)
        seen["stopped"] = True
        return "", "Sign-in cancelled"
    monkeypatch.setattr(chrome_window, "sign_in", sign_in)
    return result, seen


def test_chrome_window_picks_up_the_token(hub, window):
    result, seen = window
    t, out = run(hub.web_login, wulver(), START, Login("jdoe", SECRET), chrome_window.CHOICE)
    q = next_question(hub)
    assert q["kind"] == "chrome-window" and q["cluster"] == "wulver"
    result["token"] = "tok-from-window"
    t.join(30)
    assert out["result"] == ("tok-from-window", "") and seen["start"] is START
    wait_done(hub, q["id"])
    no_secret_in(hub.events)

    hub.events.clear()
    result.update(token="", err="Account locked")
    assert hub.web_login(wulver(), START, Login("jdoe", ""), chrome_window.CHOICE) == ("", "Account locked")


def test_chrome_window_can_switch_to_the_app_window_or_cancel(hub, window):
    _, seen = window
    t, out = run(hub.web_login, wulver(), START, Login("jdoe", SECRET), chrome_window.CHOICE)
    q = next_question(hub)
    hub.answer(q["id"], "in-app")
    q2 = next_question(hub, wait_done(hub, q["id"]))
    assert q2["kind"] == "web-login"
    hub.answer(q2["id"], json.dumps({"token": "tok-in-app"}))
    t.join(30)
    assert out["result"] == ("tok-in-app", "")

    hub.events.clear()
    t, out = run(hub.web_login, wulver(), START, Login("jdoe", SECRET), chrome_window.CHOICE)
    hub.answer(next_question(hub)["id"], None)
    t.join(30)
    assert out["result"] == ("", "Sign-in cancelled")
    end = time.monotonic() + 30
    while "stopped" not in seen and time.monotonic() < end:
        time.sleep(0.01)
    assert seen["stopped"]  # the window is closed, not left open


def test_app_window_gets_the_login_from_askpass_not_the_ui(hub):
    t, out = run(hub.web_login, wulver(), START, Login("jdoe", SECRET))
    q = next_question(hub)
    assert q["kind"] == "web-login" and q["login_url"] == START.login_url and q["final_url"] == START.final_url
    assert (q["token_cookie"], q["error_cookie"]) == ("acSamlv2Token", "acSamlv2Error")
    fill = q["fill"]
    assert fill["socket"] == str(FakeAskpass.path)
    handler = hub.askpass.handlers[fill["token"]]
    assert handler(SSO_USER) == "jdoe" and handler(SSO_PASS) == SECRET and handler("Password:") is None
    no_secret_in(hub.events)
    hub.answer(q["id"], json.dumps({"token": "tok123"}))
    t.join(30)
    assert out["result"] == ("tok123", "")
    assert hub.askpass.handlers == {}  # the password is only there while the window is open
    assert hub.events[-1] == ("question-done", {"id": q["id"]})


def test_with_no_password_known_the_app_window_fills_in_the_username_only(hub):
    """Remember password off and none typed yet (2026-12-03): the username goes in, you type the password there."""
    t, out = run(hub.web_login, wulver(), START, Login("jdoe", ""))
    q = next_question(hub)
    handler = hub.askpass.handlers[q["fill"]["token"]]
    assert handler(SSO_USER) == "jdoe" and handler(SSO_PASS) == ""
    hub.answer(q["id"], json.dumps({"token": "tok123"}))
    t.join(30)
    assert out["result"] == ("tok123", "")


def test_the_fill_script_fills_the_username_only_without_a_password():
    """Each window stops after the username when it has no password (sso.rs, sso.py, the phone's websignin.rs)."""
    js = _rust_const("STEP_JS")
    assert "if (pw && !p && user && u && !doneUser) { if (!user.value) set(user, u); return 'user'; }" in js
    root = Path(__file__).parents[2]
    rs = (root / "app/src-tauri/src/sso.rs").read_text()
    assert "!r.done_pass && (!r.password.is_empty() || (!r.username.is_empty() && !r.done_user))" in rs
    assert "user_only: password.is_empty()," in (root / "mobile/src-tauri/src/websignin.rs").read_text()
    assert "def _fills(self) -> bool:" in (root / "hpc_hub/connect/sso.py").read_text()


@pytest.mark.skipif(paths.WINDOWS, reason="Windows keeps %LOCALAPPDATA% private by itself")
def test_the_app_windows_cookies_are_yours_alone_before_it_opens(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(paths.sys, "platform", "linux")
    t, out = run(hub.web_login, wulver(), START, Login("jdoe", SECRET))
    q = next_question(hub)
    assert (tmp_path / "share" / paths.WINDOW_ID / "sign-in").stat().st_mode & 0o777 == 0o700
    hub.answer(q["id"], None)
    t.join(30)


@pytest.mark.parametrize("answer, want", [
    (json.dumps({"token": "", "error": "Your account is locked"}), ("", "Your account is locked")),
    (None, ("", "Sign-in cancelled")),
    ("not json", ("", "Sign-in cancelled")),
    (json.dumps(["x"]), ("", "Sign-in cancelled")),
])
def test_app_window_errors(hub, answer, want):
    t, out = run(hub.web_login, wulver(), START, Login("", ""))
    q = next_question(hub)
    assert q["fill"] is None  # nothing saved to fill in: you type it
    hub.answer(q["id"], answer)
    t.join(30)
    assert out["result"] == want


def test_a_portal_sign_in_says_what_it_is(hub):
    t, out = run(hub.web_login, wulver(), START, Login("", ""), "", "Wulver (NJIT) portal sign-in", "No password")
    q = next_question(hub)
    assert q["kind"] == "web-login" and q["title"] == "Wulver (NJIT) portal sign-in" and q["note"] == "No password"
    hub.answer(q["id"], json.dumps({"token": "session-1"}))
    t.join(30)
    assert out["result"] == ("session-1", "")


def _rust_const(name: str, path: str = "app/src-tauri/src/sso.rs") -> str:
    rs = (Path(__file__).parents[2] / path).read_text()
    m = re.search(rf'const {name}: &str = r#"(.*?)"#;', rs, re.S)
    assert m, f"{name} not found in {path}"
    return m.group(1)


def test_sign_in_window_uses_the_same_fill_script():
    """sso.rs carries a copy of STEP_JS, with the four values as %s like here."""
    pytest.importorskip("gi")
    from hpc_hub.connect.sso import STEP_JS
    assert _rust_const("STEP_JS").strip() == STEP_JS.strip()


def test_phone_sign_in_page_uses_the_desktop_scripts():
    """The phone's sign-in page (mobile websignin.rs) fills in and notes your own clicks as the desktop's does."""
    phone = "mobile/src-tauri/src/websignin.rs"
    for name in ("STEP_JS", "CLICKS_JS"):
        assert _rust_const(name, phone).strip() == _rust_const(name).strip(), name


def test_the_saved_password_is_never_left_to_be_seen():
    """Owner, 2026-12-02: while the sign-in window is open, someone at the computer could show the password the app
    typed in (a page's "show password" eye). The fill script (all three copies, checked above) takes it out of the
    box after Sign in, empties any box that holds it and stops being a password box, and when you click or type in
    that box yourself it empties it and the filling in stops. Only boxes the app typed into: what you typed, and a
    box you send with Sign in or Enter, stay (2026-12-04). Run in Chrome: test_sso_fill_in_chrome.py."""
    js = _rust_const("STEP_JS")
    assert js.count("%s") == 4  # the four values, filled in by each copy's caller
    assert "setTimeout(wipe, 3000)" in js  # 1: out of the box after Sign in, even if the page stays
    assert "if (ours(el) && el.type !== 'password') clear(el);" in js  # 2: shown as text: emptied
    assert "if (v === p && el.type !== 'password') return;" in js  # ... and never typed back in while shown
    assert "e.isTrusted" in js and "window.hpchubYours = true;" in js  # 3: your own click or key in that box
    assert "const ours = el => filled.has(el) && el.value === p;" in js  # ... only what the app typed
    assert "if (window.hpchubYours) return 'off';" in js  # ... and the filling in stops
    assert js.index("guard(); set(pw, p)") > 0  # the guard is on before the password goes in


def test_every_window_stops_filling_in_when_you_use_the_page():
    rs = (Path(__file__).parents[2] / "app/src-tauri/src/sso.rs").read_text()
    assert '"off" => r.off = true' in rs
    py = (Path(__file__).parents[2] / "hpc_hub/connect/sso.py").read_text()
    assert 'if did == "off":' in py and "self.off = True" in py
    kt = (Path(__file__).parents[2] / "mobile/src-tauri/gen/android/app/src/main/java/io/github/bavanda/hpchub"
          / "WebSignInPlugin.kt")
    if kt.exists():
        assert '"off" -> off = true' in kt.read_text()


def test_the_sign_in_window_knows_duos_page():
    """2026-12-11: it tells HPC Hub when Duo's push is on its way, so it can be sent again (session.py SSO_PUSH)."""
    pytest.importorskip("gi")
    from hpc_hub.connect.sso import is_duo
    assert is_duo("https://api-0a1b2c3d.duosecurity.com/frame/v4/auth/prompt?sid=x")
    for other in ("https://login.microsoftonline.com/common", "https://duosecurity.com.example.org/", "about:blank", "",
                  "https://notduosecurity.com/"):
        assert not is_duo(other), other


def test_the_sign_in_window_tells_of_the_push_once(monkeypatch):
    pytest.importorskip("gi")
    from types import SimpleNamespace

    from hpc_hub.connect import sso
    from hpc_hub.connect.session import SSO_PUSH
    told = []
    monkeypatch.setattr(sso, "ask_app", told.append)
    window = SimpleNamespace(told=False)
    for _ in range(3):  # Duo's page loads again, and the wait after the password runs out
        assert sso.SsoWindow.push_sent(window) is False  # a timer that doesn't run again
    assert told == [SSO_PUSH]
