"""Flows through gw-a (vpn.example.edu): ocserv asking the password, and Duo through RADIUS as a Duo authentication
proxy does it, then the login node's real sshd asking the password and Duo's menu through PAM. HPC Hub's real code
on the laptop: openconnect --authenticate, then openconnect --script-tun into hpc-hub-vpn-tunnel, then OpenSSH.
Each test names the board bug it guards (README.md)."""

import socket

import pytest

from hpc_hub.connect.session import State
from hpc_hub.core import tunnels

from .helpers import Session, key, wait_for


def greeting(port: int) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
        c.settimeout(10)
        return c.recv(64)


def test_vpn_password_and_duo_push_then_the_tunnel_reaches_the_login_node(lab, hub):
    """Baseline (duo-pushes-unlimited): one sign-in, one push, a tunnel whose far end is the campus sshd, and
    nothing secret in HPC Hub's log."""
    cfg = hub.cluster()
    vpn = hub.vpn(cfg)
    vpn.ensure_profile()
    auth = vpn.authenticate("jdoe", lab.secrets.password, ask=lambda p: None, on_duo=lambda: None)
    assert auth.get("COOKIE")
    vpn.up(auth)
    port = tunnels.local_port("login.example.edu", 22)
    assert port and greeting(port).startswith(b"SSH-2.0-OpenSSH")
    assert [p["origin"] for p in lab.pushes()] == ["vpn"]
    assert [t["ok"] for t in lab.tries("vpn")] == [True]
    assert len(lab.wait_users(1)) == 1
    log = "\n".join(hub.lines)
    assert auth["COOKIE"] not in log and lab.secrets.password not in log
    vpn.down()
    assert lab.wait_users(0) == []  # it logged out: the gateway holds no session for it


def test_connect_signs_in_to_the_vpn_then_ssh_with_duo_through_it(lab, hub):
    """openssh-skips-own-vpn, duo-every-connect: Connect brings up HPC Hub's own VPN, OpenSSH goes through it to the
    campus sshd, and each sign-in costs exactly one push."""
    s = Session(hub, hub.cluster())
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(60)
    assert s.s.vpn_used and tunnels.local_port("login.example.edu", 22)
    assert [p["origin"] for p in lab.pushes()] == ["vpn", "ssh"]
    assert State.DUO in s.app.states and not s.app.asked
    assert s.s.healthy()
    assert len(lab.users()) == 1
    s.disconnect()
    assert s.s.state == State.DISCONNECTED
    wait_for(lambda: lab.users() == [], 20, what="the VPN session stayed on the gateway after Disconnect")


# -- Duo's answers on the cluster's sign-in --------------------------------------------------------------------

def test_a_push_approved_after_31_seconds_still_signs_in(lab, hub):
    """windows-duo-30s: a push approved late (31 s) is not given up on."""
    lab.duo_mode("after:31", "ssh")
    s = Session(hub, hub.cluster())
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(40)
    assert [p["result"] for p in lab.pushes("ssh")] == ["approved"]


def test_a_duo_passcode_is_asked_from_you_and_no_push_goes_out(lab, hub):
    """Settings' Duo method "passcode": the code you type, once; no push to the phone."""
    lab.duo_mode("passcode:246810", "ssh")
    s = Session(hub, hub.cluster(duo_answer="passcode"))
    s.app.codes = ["246810"]
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(40)
    assert lab.pushes("ssh") == []


def test_texted_passcodes_then_one_of_them(lab, hub):
    """Settings' Duo method "sms": Duo texts the codes and asks again; HPC Hub asks you for one."""
    lab.duo_mode("passcode:135790", "ssh")
    s = Session(hub, hub.cluster(duo_answer="sms"))
    s.app.codes = ["135790"]
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(40)
    assert [p["kind"] for p in lab.pushes("ssh")] == ["sms"]


@pytest.mark.xfail(strict=True, reason=(
    "duo-denied-said-wrong-password (new; the other side of duo-blamed-before-asked): you deny the push, sshd asks "
    "the password again, and the session takes that for a wrong password (session.py:490, wrong_password), so the "
    "card says the cluster didn't accept the password and the saved one is forgotten. Duo's menu came after the "
    "password, so the password was right; nothing handles Duo's \"Login request denied.\""))
def test_a_denied_push_is_not_called_a_wrong_password(lab, hub):
    """duo-blamed-before-asked (its other side): you said no on the phone; the password was right."""
    lab.duo_mode("deny", "ssh")
    s = Session(hub, hub.cluster())
    assert s.connect(lab.secrets.password) == State.ERROR
    assert key(s.s.detail) != "backend.connect.loginRefused", s.said(30)
    assert not s.s.wrong_password
    assert len(lab.pushes("ssh")) == 1  # and never a second push by itself


@pytest.mark.xfail(strict=True, reason=(
    "duo-disabled-said-wrong-password, still open with Ubuntu 24.04's OpenSSH: the login node sends Duo's words as "
    "keyboard-interactive text with no question (test_lab.py checks it does), and OpenSSH 9.6p1-3ubuntu13 shows "
    "that only at debug1 (\"kbd int inst\"); upstream 9.6 to 9.8 print it. The session looks for Duo's words in "
    "ssh's messages only (session.py ssh_log, messages.DUO_OFF), so it never sees them and says wrong password."))
def test_duo_saying_the_account_is_disabled_is_not_a_wrong_password(lab, hub):
    """duo-disabled-said-wrong-password: Duo turned the account off after the right password."""
    lab.duo_mode("disabled", "ssh")
    s = Session(hub, hub.cluster())
    assert s.connect(lab.secrets.password) == State.ERROR
    assert key(s.s.detail) == "backend.connect.duoAccountOff", f"{s.s.detail}\n{s.said(30)}"
    assert not s.s.wrong_password and lab.pushes("ssh") == []


def test_a_push_nobody_answers_ends_with_one_push_only(lab, hub):
    """duo-pushes-unlimited: Duo gives up on the push; HPC Hub doesn't send another by itself."""
    lab.duo_mode("timeout:20", "ssh")
    s = Session(hub, hub.cluster())
    assert s.connect(lab.secrets.password) == State.ERROR
    assert len(lab.pushes("ssh")) == 1
    assert key(s.s.detail) != "backend.connect.loginRefused", s.said(30)


# -- passwords -------------------------------------------------------------------------------------------------

def test_a_wrong_vpn_password_is_tried_once_and_asked_again(lab, hub):
    """Wrong password: exactly one try at the gateway (no account lock from a second), no push, and the app is
    told the password was refused, so it asks for it again."""
    s = Session(hub, hub.cluster())
    assert s.connect("not-the-password") == State.ERROR
    assert [t["ok"] for t in lab.tries("vpn")] == [False]
    assert lab.pushes() == []
    assert len(s.app.refused) == 1, s.said(30)


@pytest.mark.xfail(strict=True, reason=(
    "vpn-wrong-password-said-cancelled (new): the gateway re-asks the password; Vpn.authenticate's answer() says "
    "None, and run_interactive stops at once with backend.vpn.loginCancelled (vpn.py:130), so the "
    "rejectedPassword branch after it (vpn.py:361) is never reached. The card says \"VPN login cancelled\"."))
def test_a_wrong_vpn_password_says_the_vpn_refused_it(lab, hub):
    s = Session(hub, hub.cluster())
    assert s.connect("not-the-password") == State.ERROR
    assert key(s.s.detail) == "backend.vpn.rejectedPassword", f"{s.s.detail}\n{s.said(30)}"


@pytest.mark.xfail(strict=True, reason=(
    "vpn-duo-menu-as-password2 (new): ocserv asks a RADIUS challenge as a second password field labelled "
    "\"Password2:\", with Duo's menu as the form's message. prompts.classify sees only the label, says PASSWORD, "
    "and the second password stops the sign-in: \"VPN login cancelled\", no push. An ASA labels it differently."))
def test_the_vpns_duo_menu_is_answered_as_duo_not_as_a_second_password(lab, hub):
    """The VPN asks Duo's menu after the password (a RADIUS Access-Challenge, as a Duo proxy in challenge mode
    sends it; ocserv shows the menu as the form's message and asks "Password2:")."""
    lab.duo_style("vpn", "challenge")
    s = Session(hub, hub.cluster())
    assert s.connect(lab.secrets.password) == State.CONNECTED, f"{s.s.detail}\n{s.said(40)}"
    assert [p["origin"] for p in lab.pushes()] == ["vpn", "ssh"]


def test_maintenance_is_said_and_not_a_wrong_password(lab, hub):
    """maintenance-said-wrong-password: the banner says the cluster is out of service, then every password is
    refused."""
    lab.maintenance("Lab cluster is out of service for scheduled maintenance from 8:00 to 21:00 today.")
    s = Session(hub, hub.cluster())
    assert s.connect(lab.secrets.password) == State.ERROR
    assert key(s.s.detail) in ("backend.connect.maintenance", "backend.connect.maintenanceHours"), (
        f"{s.s.detail}\n{s.said(30)}")
    assert not s.s.wrong_password


# -- the campus check ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["silent", "close", "junk", "late-greet:7"])
def test_off_campus_an_open_port_22_doesnt_skip_the_vpn(lab, hub, mode):
    """campus-check-open-port: off campus the firewall takes port 22 and nothing (or no SSH) answers; HPC Hub
    must not take that for being on campus."""
    lab.campus22(mode)
    s = Session(hub, hub.cluster())
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(40)
    assert s.s.vpn_used and len(lab.pushes("vpn")) == 1


def test_on_campus_the_vpn_is_skipped(lab, hub):
    """On campus login.example.edu answers directly: no VPN, so no VPN push."""
    lab.campus22("campus")
    s = Session(hub, hub.cluster())
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(40)
    assert not s.s.vpn_used and lab.pushes("vpn") == [] and lab.users() == []
    assert any("reachable directly" in line for line in s.app.lines)
