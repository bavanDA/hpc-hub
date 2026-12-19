"""Flows through gw-a (vpn.example.edu): ocserv asking the password, and Duo through RADIUS as a Duo authentication
proxy does it, then the login node's real sshd asking the password and Duo's menu through PAM. HPC Hub's real code
on the laptop: openconnect --authenticate, then openconnect --script-tun into hpc-hub-vpn-tunnel, then OpenSSH.
Each test names the board bug it guards (README.md)."""

import socket

from hpc_hub.connect.session import State
from hpc_hub.core import tunnels

from .helpers import Session, wait_for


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
