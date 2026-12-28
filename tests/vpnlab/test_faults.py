"""What goes wrong on the way, through gw-a: a tunnel that carries nothing, the server ending the session, the Wi-Fi
dropping, a gateway that can't be reached, the campus DNS down, DTLS blocked, an old sign-in used again, another
window picking up the VPN. The main assertion of many: HPC Hub never sends a Duo push by itself."""

import time

import pytest

from hpc_hub.connect import session as session_mod
from hpc_hub.connect import vpn_android
from hpc_hub.connect.session import State
from hpc_hub.connect.vpn import VpnError
from hpc_hub.core import tunnels

from .helpers import Session, key, wait_for


@pytest.fixture
def quick(monkeypatch):
    """Shorter waits than the app's (it waits 4 minutes for a login from before a drop, 60 s for a tunnel), so a
    flow takes seconds; what is decided after each wait stays the same."""
    monkeypatch.setattr(session_mod, "RIDE_OUT", 20.0)
    monkeypatch.setattr(session_mod, "RIDE_POLL", 2.0)
    monkeypatch.setattr(vpn_android, "UP_TIMEOUT", 25)


def connected(lab, hub, **more) -> Session:
    s = Session(hub, hub.cluster(**more))
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(60)
    assert [p["origin"] for p in lab.pushes()] == ["vpn", "ssh"]
    return s


def reconnect_by_itself(s: Session, password: str) -> State:
    """What the app does when the health check fails (api/reconnect.py): lost, then a quiet try of its own, with
    the saved login."""
    s.s.mark_lost()
    return s.connect(password, auto=True, quiet=True)


def test_a_tunnel_that_carries_nothing_is_found_and_restarted_with_the_same_sign_in(lab, hub, quick):
    """vpn-up-but-no-data, vpn-up-but-dead: the VPN looks up (TLS and DPD answered) but no data passes. The health
    check finds it; the quiet try sends no push; Reconnect starts the tunnel again with the sign-in it had (no VPN
    push) and only SSH signs in again."""
    s = connected(lab, hub)
    lab.no_data()
    assert not s.s.healthy()
    assert s.s.vpn.is_active()  # openconnect itself sees nothing wrong
    assert reconnect_by_itself(s, lab.secrets.password) == State.ERROR and s.app.held_count == 1
    assert len(lab.pushes()) == 2, "a push went out by itself"
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(60)
    assert [p["origin"] for p in lab.pushes()] == ["vpn", "ssh", "ssh"]
    assert any("same sign-in" in line for line in s.app.lines), s.said(40)
    assert len(lab.wait_users(1)) == 1


def test_told_to_reconnect_a_silent_vpn_gives_the_login_back_with_no_push(lab, hub, quick, monkeypatch):
    """vpn-up-but-no-data, where a new link cures it: the real openconnect takes SIGUSR2, gets back in with its cookie
    and the same address, and the SSH login inside it goes on. Nothing is pushed and nothing is signed out."""
    monkeypatch.setattr(session_mod, "RIDE_OUT", 120.0)
    monkeypatch.setattr(session_mod, "VPN_SILENT", 10.0)
    s = connected(lab, hub)
    lab.no_data()
    assert reconnect_by_itself(s, lab.secrets.password) == State.CONNECTED, s.said(60)
    assert any("Told the VPN to reconnect" in line for line in s.app.lines), s.said(40)
    assert len(lab.pushes()) == 2 and len(lab.wait_users(1)) == 1


def test_a_try_by_itself_stops_at_a_silent_vpn_and_keeps_the_sign_ins(lab, hub, quick, monkeypatch):
    """vpn-up-but-no-data: the try by itself tells openconnect once to reconnect; still nothing comes through, so it
    says so. openconnect lives through that, nobody is signed out, nothing is pushed. Data again: Reconnect finds the
    login from before, with no Duo at all."""
    monkeypatch.setattr(session_mod, "RIDE_OUT", 120.0)
    monkeypatch.setattr(session_mod, "VPN_SILENT", 10.0)
    s = connected(lab, hub)
    lab.no_data(until_restart=False)
    assert reconnect_by_itself(s, lab.secrets.password) == State.ERROR
    assert key(s.s.lost_why) == "backend.connect.lostWhy.vpnSilent", s.said(40)
    assert any("Told the VPN to reconnect" in line for line in s.app.lines), s.said(40)
    assert s.s.vpn.is_active() and len(lab.wait_users(1)) == 1
    lab.iptables("gw-a", "-F", "LAB")
    assert wait_for(lambda: s.connect(lab.secrets.password, auto=True, quiet=True) == State.CONNECTED, 120, every=5), \
        s.said(60)
    assert len(lab.pushes()) == 2, "a push went out"


def test_only_campus_to_laptop_lost_is_found_too(lab, hub, quick):
    """vpn-up-but-no-data, the half case: the laptop's packets get there, nothing comes back."""
    s = connected(lab, hub)
    lab.no_data(one_way=True)
    assert not s.s.healthy()
    assert len(lab.pushes()) == 2


def test_the_server_ending_the_session_never_brings_a_push_by_itself(lab, hub, quick):
    """auto-reconnect-surprise-duo: an admin (or a session limit) ends the VPN session and its cookie. The quiet
    try sends nothing; Reconnect, pressed by you, signs in again (one push each)."""
    s = connected(lab, hub)
    lab.kick()
    wait_for(lambda: not s.s.vpn.is_active(), 60, what="openconnect kept running after the server ended it")
    assert not s.s.healthy()
    assert reconnect_by_itself(s, lab.secrets.password) == State.ERROR and s.app.held_count == 1
    assert len(lab.pushes()) == 2, "a push went out by itself"
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(60)
    assert [p["origin"] for p in lab.pushes()] == ["vpn", "ssh", "vpn", "ssh"]


def test_after_a_wifi_blip_the_vpn_and_the_ssh_through_it_go_on_with_no_new_sign_in(lab, hub):
    """connection-drop-no-auto-reconnect, vpn-up-but-no-data: the gateway hears nothing for 70 s (past DPD, so
    openconnect reconnects; within SSH's 3 minutes); the same sign-in carries on, SSH's login with it, and the
    gateway still has one session for jdoe."""
    s = connected(lab, hub)
    lab.blip(70)
    assert wait_for(s.s.healthy, 90, every=5), s.said(30)
    assert len(lab.pushes()) == 2
    assert len(lab.wait_users(1)) == 1


@pytest.mark.parametrize("how", ["rst", "drop"])
def test_a_gateway_that_cant_be_reached_is_said_within_seconds(lab, hub, how):
    """The 8 s check before signing in (session._bring_up_vpn): refused at once, or never answered."""
    lab.unreachable(how=how)
    s = Session(hub, hub.cluster())
    began = time.monotonic()
    assert s.connect(lab.secrets.password, wait=60) == State.ERROR
    assert time.monotonic() - began < 30
    assert key(s.s.detail) == "backend.vpn.cantReachServer", f"{s.s.detail}\n{s.said(20)}"
    assert lab.pushes() == [] and lab.tries() == []


def test_the_vpns_dns_down_says_the_login_node_doesnt_answer(lab, hub, quick):
    """silent-connection-failures: the VPN is up but the campus DNS doesn't answer, so the login node's name
    can't be found through it. The card says so, and nothing hangs."""
    lab.dns(False)
    s = Session(hub, hub.cluster())
    assert s.connect(lab.secrets.password) == State.ERROR
    assert key(s.s.detail) == "backend.vpn.hostSilent", f"{s.s.detail}\n{s.said(20)}"
    assert lab.pushes("ssh") == []


def test_with_dtls_blocked_the_tunnel_runs_over_tls(lab, hub):
    lab.dtls_blocked()
    s = connected(lab, hub)
    assert s.s.healthy()


def test_an_old_sign_in_the_gateway_ended_fails_fast_and_says_why(lab, hub, quick):
    """resume-without-signin-no-logout: a VPN started again with a cookie the gateway no longer takes (it logged
    out) fails at once with openconnect's reason, and resume() says no, so a new sign-in follows."""
    cfg = hub.cluster()
    vpn = hub.vpn(cfg)
    auth = vpn.authenticate("jdoe", lab.secrets.password, ask=lambda p: None, on_duo=lambda: None)
    vpn.up(auth)
    vpn.down()  # logs out: the cookie is no good any more
    lab.wait_users(0)
    began = time.monotonic()
    with pytest.raises(VpnError) as e:
        vpn.up(auth)
    assert time.monotonic() - began < 20
    assert key(e.value.args[0]) == "backend.vpn.tunnelDownWhy", e.value
    assert not vpn.resume()


def test_a_new_window_picks_up_the_vpn_and_its_disconnect_logs_out(lab, hub):
    """vpn-dies-after-app-closed, adopted-vpn-never-force-ended: the VPN outlives the window that started it; the
    next one finds it (its note), uses it with no sign-in, and Disconnect there ends the gateway's session."""
    cfg = hub.cluster()
    first = hub.vpn(cfg)
    first.up(first.authenticate("jdoe", lab.secrets.password, ask=lambda p: None, on_duo=lambda: None))
    port = tunnels.local_port("login.example.edu", 22)
    with vpn_android._lock:  # the window closes: this process forgets it started that openconnect
        vpn_android._started.clear()
        vpn_android._signed.clear()
    tunnels.drop("login.example.edu", 22)
    second = hub.vpn(cfg)
    assert second.is_active() and tunnels.local_port("login.example.edu", 22) == port
    assert len(lab.users()) == 1 and len(lab.pushes()) == 1
    second.down()
    assert lab.wait_users(0) == []
