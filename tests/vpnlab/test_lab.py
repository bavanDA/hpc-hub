"""The lab itself is what it claims to be, before any flow leans on it: real ocserv 1.6 on both gateways, the
browser sign-in served as Cisco's sso-v2 (what HPC Hub's own code reads), the campus reachable only through a VPN,
and off campus a login.example.edu whose port 22 opens and stays silent."""

import os
import re
import socket
import subprocess
from pathlib import Path

import pytest

from hpc_hub.connect import vpn_sso
from hpc_hub.core import ssh, tunnels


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


@pytest.mark.parametrize("how", ["verbose", "quiet", "loglevel-verbose", "loglevel-debug1", "hpc-hub-master"])
@pytest.mark.parametrize("mode, said", [("deny", "Login request denied."), ("disabled", "Your account is disabled")])
def test_the_login_node_shows_why_duo_refused_to_plain_openssh(lab, hub, tmp_path, mode, said, how):
    """What the login node sends when Duo refuses (pam_duo shows it, image/login.sh does the same), as plain OpenSSH
    prints it, without HPC Hub: through a tunnel of HPC Hub's own, answering the password and "1". how: with -v;
    without; with the options HPC Hub's own login uses (core/ssh.py SshMaster.start)."""
    vpn = hub.vpn(hub.cluster())
    vpn.up(vpn.authenticate("jdoe", lab.secrets.password, ask=lambda p: None, on_duo=lambda: None))
    port = tunnels.local_port("login.example.edu", 22)
    lab.duo_mode(mode, "ssh")
    answers = tmp_path / "answers"
    answers.write_text(
        '#!/bin/sh\ncase "$1" in *assword*) printf "%s\\n" "$LAB_SSH_PASSWORD";; *) echo 1;; esac\n')
    answers.chmod(0o700)
    env = {**os.environ, "SSH_ASKPASS": str(answers), "SSH_ASKPASS_REQUIRE": "force", "DISPLAY": ":0",
           "LAB_SSH_PASSWORD": lab.secrets.password}
    flags = {"verbose": ["-v"], "quiet": [], "loglevel-verbose": ["-o", "LogLevel=VERBOSE"],
             "loglevel-debug1": ["-o", "LogLevel=DEBUG1"],
             "hpc-hub-master": ["-M", "-N", "-o", "ControlMaster=yes", "-o", "ControlPersist=no", *ssh.COMMON,
                                "-S", str(tmp_path / "cm")]}[how]
    res = subprocess.run(
        ["ssh", *flags, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
         "-o", "PreferredAuthentications=keyboard-interactive", "-o", "NumberOfPasswordPrompts=1",
         "-o", "HostName=127.0.0.1", "-p", str(port), "-l", "jdoe", "login.example.edu",
         *([] if how == "hpc-hub-master" else ["true"])],
        env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    if os.environ.get("HPC_HUB_VPNLAB_LOGS"):  # kept with the lab's logs: how Duo's words came
        folder = Path(os.environ["HPC_HUB_VPNLAB_LOGS"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"plain-ssh-{mode}-{how}.txt").write_text(res.stderr)
    assert res.returncode != 0 and said in res.stderr, res.stderr[-3000:]
