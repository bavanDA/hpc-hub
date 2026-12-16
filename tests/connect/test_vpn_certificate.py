"""openconnect's "Enter 'yes' to accept" about a server certificate it couldn't check by itself. 2026-12-16, the
owner: "when I wanted to connect Yale VPN, I had to write yes": the question went to the prompt box. HPC Hub answers
it from its own check of the server (vpn_sso.server_pin), and only for exactly the key that check vouches for."""

import sys
import textwrap

import pytest

from hpc_hub.connect import vpn, vpn_sso
from hpc_hub.core import config

PIN = "pin-sha256:Q2VydGlmaWNhdGVPZlRoZVJlYWxTZXJ2ZXJFeGFtcGxl="

# openconnect's own words (main.c validate_peer_cert), then the session cookie once it is told yes
OPENCONNECT = textwrap.dedent(f"""
    import sys
    sys.stderr.write("POST https://vpn.example.edu/\\n")
    sys.stderr.write('\\nCertificate from VPN server "vpn.example.edu" failed verification.\\n')
    sys.stderr.write("Reason: signer not found\\n")
    sys.stderr.write("To trust this server in future, perhaps add this to your command line:\\n")
    sys.stderr.write("    --servercert {PIN}\\n")
    sys.stderr.write("Enter 'yes' to accept, 'no' to abort; anything else to view: ")
    sys.stderr.flush()
    if sys.stdin.readline().strip() != "yes":
        sys.stderr.write("SSL connection failure\\n"); sys.exit(1)
    print("COOKIE='abc=123'")
""")

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for openconnect")


@pytest.fixture
def gateway(tmp_path):
    script = tmp_path / "openconnect.py"
    script.write_text(OPENCONNECT)
    wrapper = tmp_path / "openconnect"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {script}\n")
    wrapper.chmod(0o755)
    cfg = config.ClusterConfig(id="t", name="Test", host="login.example.edu", org="Example")
    cfg.vpn.gateway = "vpn.example.edu"
    logged: list[str] = []
    v = vpn.Vpn(cfg, logged.append)
    v.external_browser = ""
    v.openconnect = str(wrapper)
    return v, logged


def sign_in(v):
    asked = []

    def ask(prompt):
        asked.append(prompt)
        return "yes"  # what the owner typed: never asked any more
    try:
        return v.authenticate("", "", ask=ask, on_duo=lambda: None)
    finally:
        assert asked == []


def test_a_certificate_our_own_check_vouches_for_is_taken_without_asking(gateway, monkeypatch):
    v, logged = gateway
    checked = []
    monkeypatch.setattr(vpn_sso, "server_pin", lambda host, port=443: checked.append((host, port)) or PIN)
    assert sign_in(v)["COOKIE"] == "abc=123"
    assert checked == [("vpn.example.edu", 443)]
    assert any("signer not found" in line and "HPC Hub's own check of it passed" in line for line in logged)


def test_a_certificate_with_another_key_is_refused_and_said(gateway, monkeypatch):
    v, logged = gateway
    monkeypatch.setattr(vpn_sso, "server_pin", lambda host, port=443: "pin-sha256:QW5vdGhlcktleQ==")
    with pytest.raises(vpn.VpnError) as e:
        sign_in(v)
    assert str(e.value) == ("HPC Hub couldn't verify the security certificate of vpn.example.edu, so it didn't "
                            "connect to the Example VPN.")
    assert any("its key is another one" in line for line in logged)


def test_a_certificate_our_own_check_fails_on_is_refused(gateway, monkeypatch):
    v, logged = gateway

    def fails(host, port=443):
        raise vpn_sso.SsoError("certificate verify failed: unable to get local issuer certificate")
    monkeypatch.setattr(vpn_sso, "server_pin", fails)
    with pytest.raises(vpn.VpnError, match="couldn't verify the security certificate of vpn.example.edu"):
        sign_in(v)
    assert any("unable to get local issuer certificate" in line for line in logged)
