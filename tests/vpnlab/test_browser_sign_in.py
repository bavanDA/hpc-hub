"""Flows through the browser sign-in: gw-sso (vpn4.example.edu, ocserv's OIDC sign-in in Cisco's sso-v2 form, as
SAML gateways do it) and the ASA quirks gateway in front of it (asa.example.edu). Two ways HPC Hub does it:

- Linux: openconnect --authenticate --external-browser opens HPC Hub's sign-in window (here the lab's browser in
  its place), which fills in the saved login and hands the result back to openconnect.
- Windows, macOS and the phone: openconnect can't, so the app does the sign-in itself (vpn_sso: start, the app's
  sign-in page, finish) and starts the tunnel with the session cookie it got."""

import time

import pytest

from hpc_hub.connect import vpn as vpn_mod
from hpc_hub.connect import vpn_local
from hpc_hub.connect.session import State
from hpc_hub.connect.vpn import NeedsWebLogin

from .helpers import Session, key, wait_for

GW = "vpn4.example.edu"


SSO_COOKIE = pytest.mark.xfail(strict=True, reason=(
    "vpn-sso-ignores-webvpn-cookie (new): ocserv answers the sign-in's last POST with the session cookie in "
    "Set-Cookie: webvpn=... only (worker-auth.c, as openconnect reads it); an ASA also puts <session-token> in the "
    "XML. vpn_sso.parse_session reads only <session-token>, so the app's own sign-in page ends with \"VPN server did "
    "not accept the sign-in\" on an ocserv gateway, though ocserv took it (sec-mod: issue cookie)."))


@pytest.fixture
def app_page(monkeypatch):
    """The app's own sign-in page (vpn_sso), as for an ASA that offers only the embedded sign-in (Yale's): there
    openconnect has no web view, says "No SSO handler" and ends (openconnect 9.12 library.c), and Vpn.authenticate
    raises NeedsWebLogin. ocserv offers openconnect its external-browser mode instead, so here authenticate says it
    straight away."""
    def no_sso_handler(self, *args, **kwargs):
        self.log("vpn: No SSO handler")
        raise NeedsWebLogin("VPN wants web sign-in")
    monkeypatch.setattr(vpn_local.LocalVpn, "authenticate", no_sso_handler)


@pytest.fixture(params=["sign-in-window", "app-page"])
def way(request):
    """Both ways a browser sign-in goes: openconnect with HPC Hub's sign-in window (Linux), the app's own page."""
    if request.param == "app-page":
        request.getfixturevalue("app_page")
    return request.param


@pytest.mark.parametrize("family", ["two-step", "one-box"])
def test_the_sign_in_window_fills_the_login_in_and_the_vpn_comes_up(lab, hub, family):
    """Linux, openconnect's external browser: both page shapes (a username page then a password page; one box at a
    time with "Stay signed in?"), the web Duo push, then the tunnel and SSH. One push for each sign-in."""
    lab.idp("/ctl/family", {"family": family})
    s = Session(hub, hub.cluster(GW))
    assert s.connect(lab.secrets.password) == State.CONNECTED, f"{s.s.detail}\n{s.said(50)}\n{hub.browser_said()}"
    assert [p["origin"] for p in lab.pushes()] == ["web", "ssh"]
    assert any("handed back" in line for line in hub.browser_said()), hub.browser_said()
    assert len(lab.users("gw-sso")) == 1
    assert State.DUO in s.app.states


@SSO_COOKIE
def test_the_apps_own_sign_in_page_signs_in_where_openconnect_cant(lab, hub, app_page):
    """Windows, macOS, the phone (yale-vpn-default-browser): openconnect has no browser, so the app signs in on its
    own page (vpn_sso), and the tunnel starts with the cookie it got."""
    s = Session(hub, hub.cluster(GW))
    assert s.connect(lab.secrets.password) == State.CONNECTED, f"{s.s.detail}\n{s.said(50)}"
    assert len(s.app.web) == 1 and s.app.web[0].startswith("https://idp.example.edu/authorize?")
    assert [p["origin"] for p in lab.pushes()] == ["web", "ssh"]
    assert len(lab.users("gw-sso")) == 1


@SSO_COOKIE
def test_a_gateway_that_answers_302_hands_the_sign_in_to_another_host(lab, hub, app_page):
    """yale-vpn-helper-vpn4: access.example.edu answers the sign-in's POST with 302 to vpn4 (a load balancer). The
    sign-in goes on there with the same POST (vpn_sso._KeepPostRedirect) and the tunnel goes to vpn4."""
    lab.asa_mode("redirect")
    s = Session(hub, hub.cluster("asa.example.edu"))
    assert s.connect(lab.secrets.password) == State.CONNECTED, f"{s.s.detail}\n{s.said(50)}"
    assert len(lab.users("gw-sso")) == 1


def test_a_302_with_openconnects_own_sign_in_reaches_vpn4_too(lab, hub):
    """yale-vpn-helper-vpn4, Linux: openconnect follows the 302 itself, then opens the sign-in window for vpn4."""
    lab.asa_mode("redirect")
    s = Session(hub, hub.cluster("asa.example.edu"))
    assert s.connect(lab.secrets.password) == State.CONNECTED, f"{s.s.detail}\n{s.said(50)}\n{hub.browser_said()}"
    assert len(lab.users("gw-sso")) == 1


def test_the_gateways_error_cookie_is_shown(lab, hub, way):
    """The gateway's sign-in ends with its error cookie (acSamlv2Error) instead of the token: its words are shown,
    and nothing else is tried."""
    lab.asa_mode("error-cookie")
    s = Session(hub, hub.cluster("asa.example.edu"))
    assert s.connect(lab.secrets.password) == State.ERROR
    assert "Account locked" in str(s.s.detail), f"{s.s.detail}\n{s.said(30)}"
    assert lab.pushes() == []


@pytest.mark.parametrize("mode", ["malformed-xml", "portal-html"])
def test_a_gateway_answer_that_isnt_the_sign_in_says_so_without_a_crash(lab, hub, way, mode):
    lab.asa_mode(mode)
    s = Session(hub, hub.cluster("asa.example.edu"))
    assert s.connect(lab.secrets.password) == State.ERROR
    assert key(s.s.detail) != "backend.connect.unexpected", f"{s.s.detail}\n{s.said(30)}"
    assert not any("Traceback" in line for line in s.app.lines), s.said(40)


def test_a_web_duo_push_denied_ends_the_sign_in(lab, hub, app_page):
    lab.duo_mode("deny", "web")
    s = Session(hub, hub.cluster(GW))
    assert s.connect(lab.secrets.password) == State.ERROR
    assert len(lab.pushes("web")) == 1 and lab.users("gw-sso") == []


def test_reconnecting_by_itself_never_opens_a_sign_in_page(lab, hub):
    """auto-reconnect-surprise-duo: after the gateway ended the session, the quiet try neither opens the web
    sign-in nor sends a push; it waits for you. Through the sign-in window (Linux): the app's page can't finish on
    ocserv (vpn-sso-ignores-webvpn-cookie)."""
    s = Session(hub, hub.cluster(GW))
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(50)
    lab.kick(gateway="gw-sso")
    wait_for(lambda: not s.s.vpn.is_active(), 60, what="openconnect kept running after the server ended it")
    s.s.mark_lost()
    assert s.connect(lab.secrets.password, auto=True, quiet=True) == State.ERROR
    assert s.app.web == [] and len(lab.pushes()) == 2
    assert len([line for line in hub.browser_said() if "handed back" in line]) == 1  # the window opened once


@pytest.mark.xfail(strict=True, reason=(
    "vpn-browser-spawn-fail-waits (new): openconnect 9.12 says \"Failed to spawn external browser\" and then keeps "
    "waiting for the browser (hpke.c handle_external_browser, cancellable_accept). Vpn.authenticate looks for that "
    "line only after openconnect ends (vpn.py:356), so the sign-in waits out its 300 s instead of turning to the "
    "app's own sign-in page or saying why."))
def test_a_sign_in_window_that_cant_start_ends_the_sign_in_within_a_minute(lab, hub, tmp_path, monkeypatch):
    """Linux with the sign-in window not runnable (or Windows and macOS with a browser profile whose launcher is
    gone): the connect ends, or goes on in the app's page, within a minute."""
    cant = tmp_path / "hpc-hub-sso"
    cant.write_text("not a program\n")
    cant.chmod(0o644)
    monkeypatch.setattr(vpn_local, "SSO_BIN", cant)
    monkeypatch.setattr(vpn_mod, "SSO_BIN", cant)
    s = Session(hub, hub.cluster(GW))
    began = time.monotonic()
    s.connect(lab.secrets.password, wait=60)
    assert time.monotonic() - began < 60
