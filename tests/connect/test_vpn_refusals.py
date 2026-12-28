"""openconnect's sign-in, with a script in its place: a wrong VPN password says so, ocserv's Duo menu asked as
"Password2:" is answered as Duo, a browser that can't be started ends the sign-in at once, and the app's
own sign-in page takes ocserv's session cookie. The VPN lab (tests/vpnlab) checks the same against real
ocserv in CI."""

import sys
import textwrap
import time

import pytest

from hpc_hub.connect import prompts, vpn, vpn_sso
from hpc_hub.core import config

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for openconnect")

MENU = ("Duo two-factor login for jdoe\\n\\nEnter a passcode or select one of the following options:\\n\\n"
        " 1. Duo Push to XXX-XXX-1234\\n 2. Phone call to XXX-XXX-1234\\n 3. SMS passcodes to XXX-XXX-1234\\n\\n"
        "Passcode or option (1-3): ")

OCSERV = textwrap.dedent(f"""
    import os, sys, time
    def ask(label):
        sys.stderr.write(label); sys.stderr.flush()
        return sys.stdin.readline().strip()
    mode = os.environ.get("FAKE_OC_MODE", "")
    if mode == "spawn":  # openconnect 9.12 (hpke.c): it says so, then waits for the browser anyway
        sys.stderr.write("Failed to spawn external browser for https://vpn.example.edu/+CSCOE+/saml\\n")
        sys.stderr.flush()
        time.sleep(300)
        sys.exit(1)
    if mode == "spawn-windows":  # HPC Hub's Windows build (packaging/vpn/openconnect-windows-external-browser.patch)
        sys.stderr.write("Failed to spawn browser: The system cannot find the file specified.\\n")
        sys.stderr.flush()
        time.sleep(300)
        sys.exit(1)
    sys.stderr.write("Please enter your username and password.\\n")
    if mode == "mentions-duo":  # a refused password, a notice that only names Duo, then the password field again
        ask("Password:")
        sys.stderr.write("Login failed. Approve the Duo push next time, or use a passcode.\\n")
        got = ask("Password:")
        open(os.environ["FAKE_VPN_LOG"], "a").write(got + "\\n")
        sys.exit(1)
    pw = ask("Password:")
    while pw != "pw":  # ocserv shows the form again after a wrong password
        sys.stderr.write("Login failed.\\nPlease enter your username and password.\\n")
        pw = ask("Password:")
    if mode.startswith("challenge"):  # a RADIUS Access-Challenge: Duo's menu is the form's message, then a field
        sys.stderr.write("{MENU}\\n")
        got = ask("Password:" if mode == "challenge-plain" else "Password2:")
        open(os.environ["FAKE_VPN_LOG"], "a").write(got + "\\n")
        if got not in ("1", "push"):
            sys.stderr.write("Login failed.\\n"); sys.exit(1)
    if mode == "deny":  # an automatic push you said no to: the form again, with Duo's words
        sys.stderr.write("Login request denied.\\nPlease enter your username and password.\\n")
        ask("Password:")
        sys.exit(1)
    if mode == "deny-quiet":  # Duo's menu answered, then the form again with no word from Duo
        sys.stderr.write("{MENU}\\n")
        ask("Password2:")
        sys.stderr.write("Please enter your username and password.\\n")
        ask("Password:")
        sys.exit(1)
    if mode == "expired":
        ask("New Password:")
        sys.exit(1)
    print("COOKIE='abc=123'")
    print("HOST='1.2.3.4'")
""")


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    script = tmp_path / "ocserv.py"
    script.write_text(OCSERV)
    monkeypatch.setenv("FAKE_VPN_LOG", str(tmp_path / "duo.log"))
    cfg = config.ClusterConfig(id="t", name="Test", host="fake")
    cfg.vpn.gateway = "vpn.example.edu"
    v = vpn.Vpn(cfg, lambda line: None)
    v.external_browser = ""
    wrapper = tmp_path / "openconnect"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {script}\n")
    wrapper.chmod(0o755)
    v.openconnect = str(wrapper)
    return v, tmp_path / "duo.log"


def sign_in(v, password="pw"):
    return v.authenticate("jdoe", password, ask=lambda p: None, on_duo=lambda: None)


def key(e: BaseException) -> str:
    return getattr(e.args[0], "key", "") if e.args else ""


def test_a_wrong_vpn_password_says_the_vpn_refused_it(gateway):
    v, _ = gateway
    with pytest.raises(vpn.VpnError) as e:
        sign_in(v, "not-the-password")
    assert key(e.value) == "backend.vpn.rejectedPassword", e.value
    assert v.password_refused


def test_a_denied_vpn_push_says_duo_said_no(monkeypatch, gateway):
    monkeypatch.setenv("FAKE_OC_MODE", "deny")
    v, _ = gateway
    with pytest.raises(vpn.VpnError) as e:
        sign_in(v)
    assert key(e.value) == "backend.vpn.duoDenied", e.value
    assert not v.password_refused


def test_the_password_asked_again_after_duo_with_no_word_from_duo_blames_neither(monkeypatch, gateway):
    """Without Duo's words, the password asked again may be a refused push, or the password refused by a server that
    asks Duo even after a wrong one: neither is called wrong, the message says both, and nothing is tried again."""
    monkeypatch.setenv("FAKE_OC_MODE", "deny-quiet")
    v, _ = gateway
    with pytest.raises(vpn.VpnError) as e:
        sign_in(v)
    assert key(e.value) == "backend.vpn.duoOrPassword", e.value
    assert not v.password_refused


def test_a_notice_that_only_names_duo_is_not_answered_as_duo(monkeypatch, gateway):
    """Only Duo's menu makes the password field after it Duo's question; a line that only names Duo or a passcode
    leaves it the password, which isn't sent a second time."""
    monkeypatch.setenv("FAKE_OC_MODE", "mentions-duo")
    v, log = gateway
    with pytest.raises(vpn.VpnError) as e:
        sign_in(v)
    assert key(e.value) == "backend.vpn.rejectedPassword", e.value
    assert not log.exists() or log.read_text() == "", log.read_text()


@pytest.mark.parametrize(("text", "menu"), [
    (MENU.replace("\\n", "\n"), True),
    ("Passcode or option (1-3): ", True),
    (" 1. Duo Push to XXX-XXX-1234", True),
    ("Login failed. Approve the Duo push next time, or use a passcode.", False),
    ("Your Duo passcode expired", False),
    ("Please enter your username and password.", False),
])
def test_duos_menu_is_told_from_a_line_that_only_names_duo(text, menu):
    assert prompts.duo_menu(text) is menu


def test_an_expired_vpn_password_says_so(monkeypatch, gateway):
    monkeypatch.setenv("FAKE_OC_MODE", "expired")
    v, _ = gateway
    with pytest.raises(vpn.VpnError) as e:
        sign_in(v)
    assert key(e.value) == "backend.vpn.passwordExpired", e.value


def test_a_vpn_that_wants_a_username_says_so(gateway):
    v, _ = gateway
    with open(v.openconnect, "w") as fh:
        fh.write("#!/bin/sh\nprintf 'Username:' >&2\nread u\nexit 1\n")
    with pytest.raises(vpn.VpnError) as e:
        v.authenticate("", "pw", ask=lambda p: None, on_duo=lambda: None)
    assert key(e.value) == "backend.vpn.needsUsername", e.value


def test_the_vpns_duo_menu_asked_as_password2_is_answered_as_duo(monkeypatch, gateway):
    monkeypatch.setenv("FAKE_OC_MODE", "challenge")
    v, log = gateway
    assert sign_in(v)["COOKIE"] == "abc=123"
    assert log.read_text() == "1\n"  # the menu's push line, as Settings' Duo method says


def test_the_vpns_duo_menu_asked_as_a_plain_password_is_answered_as_duo(monkeypatch, gateway):
    monkeypatch.setenv("FAKE_OC_MODE", "challenge-plain")
    v, log = gateway
    assert sign_in(v)["COOKIE"] == "abc=123"
    assert log.read_text() == "1\n"


@pytest.mark.parametrize("label", ["Password2:", "Password 2:", "password2:"])
def test_a_numbered_second_password_field_is_duo(label):
    assert prompts.classify(label) == prompts.DUO


@pytest.mark.parametrize("mode", ["spawn", "spawn-windows"])
def test_a_browser_that_cant_start_ends_the_sign_in_at_once(monkeypatch, gateway, mode):
    monkeypatch.setenv("FAKE_OC_MODE", mode)
    v, _ = gateway
    began = time.monotonic()
    with pytest.raises(vpn.NeedsWebLogin):
        sign_in(v)
    assert time.monotonic() - began < 60


OCSERV_FINISH = ('<?xml version="1.0" encoding="UTF-8"?>\n<config-auth client="vpn" type="complete" '
                 'aggregate-auth-version="2"><auth id="success"><title>Success</title></auth></config-auth>')


def openconnect_sends(cookie: str) -> str | None:
    """What openconnect (cstp.c, http.c internal_split_cookies) puts after "Cookie: webvpn=" for a cookie given
    with --cookie-on-stdin: split on ';', then each part on its first '=' (none: the whole part is webvpn's)."""
    found = {}
    for part in cookie.split(";"):
        part = part.strip()
        name, eq, value = part.partition("=")
        if eq:
            found.setdefault(name, value)
        else:
            found.setdefault("webvpn", part)
    return found.get("webvpn")


def test_the_app_page_takes_ocservs_webvpn_cookie():
    cookies = ["webvpn=; Secure; HttpOnly", "webvpn=AbC+123/session==; Secure; HttpOnly",
               "webvpncontext=x; Secure"]
    assert openconnect_sends(vpn_sso.parse_session(OCSERV_FINISH, cookies)) == "AbC+123/session=="


def test_the_session_token_still_comes_first():
    xml = OCSERV_FINISH.replace("</auth>", "</auth><session-token>tok-1</session-token>")
    assert openconnect_sends(vpn_sso.parse_session(xml)) == "tok-1"


def test_no_token_and_no_cookie_is_still_refused():
    with pytest.raises(vpn_sso.SsoError):
        vpn_sso.parse_session(OCSERV_FINISH)
