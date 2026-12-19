"""The lab itself is what it claims to be, before any flow leans on it: real ocserv 1.6 on both gateways, the
browser sign-in served as Cisco's sso-v2 (what HPC Hub's own code reads), the campus reachable only through a VPN,
and off campus a login.example.edu whose port 22 opens and stays silent."""

import re
import socket

import pytest

from hpc_hub.connect import vpn_sso


def test_both_gateways_run_ocserv_1_6(lab):
    for gw in ("gw-a", "gw-sso"):
        res = lab.exec(gw, "ocserv", "--version")
        said = res.stdout + res.stderr  # ocserv prints it on stderr
        found = re.search(r"\b(\d+)\.(\d+)\.\d+", said)
        assert found and (int(found[1]), int(found[2])) >= (1, 6), said


def test_the_browser_gateway_answers_hpc_hubs_web_sign_in_with_sso_v2(lab, hub):
    """ocserv's auth = "oidc[...,mode=browser]" (1.6.0 and later) answers the request vpn_sso.start makes, as an
    ASA does for a SAML sign-in: the identity provider's page to open, the final page, the cookie names."""
    start = vpn_sso.start("vpn4.example.edu", "AnyConnect Linux_64 4.10.07061")
    assert start is not None
    assert start.login_url.startswith("https://idp.example.edu/authorize?")
    assert "code_challenge=" in start.login_url and "nonce=" in start.login_url  # PKCE and the nonce, by ocserv
    assert start.final_url.startswith("https://vpn4.example.edu/")
    assert (start.token_cookie, start.error_cookie) == ("acSamlv2Token", "acSamlv2Error")


def test_off_campus_the_login_node_is_out_of_reach_and_its_name_answers_nothing(lab):
    with pytest.raises(OSError):
        socket.create_connection(("10.20.0.11", 22), timeout=3).close()
    with socket.create_connection(("login.example.edu", 22), timeout=5) as s:  # the firewall takes it
        s.settimeout(3)
        with pytest.raises(TimeoutError):
            s.recv(10)
