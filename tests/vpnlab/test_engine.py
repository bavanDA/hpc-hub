"""The server engine's VPN sign-in (hpc_hub/engine/hub.py). A server has no browser: the link goes to a browser
somewhere else, whose last page comes back to openconnect's port through "ssh -L", or whose token is pasted."""

import os
import threading
import urllib.parse
import urllib.request

import pytest

from hpc_hub.connect.session import State

from .browser import Browser
from .helpers import Session


@pytest.fixture
def engine_session(hub, tmp_path, monkeypatch):
    """With the engine's own SSH login (serve.py), and no keys, agent, config or known_hosts of anyone's."""
    from hpc_hub.core import ssh_async
    from hpc_hub.engine.hub import EngineSession
    monkeypatch.setenv("HPC_HUB_SSH", "asyncssh")
    monkeypatch.setenv("HPC_HUB_SSH_PERSIST", "0")
    monkeypatch.setattr(ssh_async, "BRIDGE", False)
    monkeypatch.setattr(ssh_async, "KNOWN_HOSTS", tmp_path / "ssh" / "known_hosts")
    monkeypatch.setattr(ssh_async, "SYSTEM_KNOWN_HOSTS", tmp_path / "etc" / "ssh_known_hosts")
    monkeypatch.setattr(ssh_async, "OPTIONS", {"client_keys": None, "agent_path": None, "config": []})

    def make(gateway):
        s = Session(hub, hub.cluster(gateway))
        s.s = EngineSession(s.s.cfg, s.askpass, s.app)
        return s
    return make


def test_the_sign_in_comes_back_to_the_port_of_openconnect(lab, hub, engine_session):
    """The tests run where openconnect does, so its port is the one that a person forwards."""
    s, came = engine_session("vpn4.example.edu"), []

    def elsewhere(url: str) -> None:
        b = Browser(os.environ.get("LAB_CA", ""), "jdoe", lab.secrets.password, log=s.app.lines.append)
        end = b.open(url, lambda u: urllib.parse.urlsplit(u).hostname in ("localhost", "127.0.0.1"))
        came.append(urllib.parse.urlsplit(end).port)
        # the address that the engine tells to forward to: openconnect listens on no other
        with urllib.request.urlopen(end.replace("localhost", "[::1]", 1), timeout=30):
            pass

    def open_page(_session, url: str) -> bool:
        threading.Thread(target=elsewhere, args=(url,), daemon=True).start()
        return True
    s.app.open_page = open_page
    assert s.connect(lab.secrets.password) == State.CONNECTED, f"{s.s.detail}\n{s.said(50)}"
    assert came == [29786] and s.app.web == [] and hub.browser_said() == []  # no window opened on the server
    assert len(lab.users("gw-sso")) == 1
    s.disconnect()


def test_the_token_is_pasted_when_the_port_cant_be_forwarded(lab, hub, engine_session):
    s = engine_session("vpn4.example.edu")
    s.s.paste = True
    assert s.connect(lab.secrets.password) == State.CONNECTED, f"{s.s.detail}\n{s.said(50)}"
    assert len(s.app.web) == 1 and hub.browser_said() == []
    assert len(lab.users("gw-sso")) == 1
    s.disconnect()


def test_a_password_vpn_signs_in_as_in_the_app(lab, engine_session):
    s = engine_session("vpn.example.edu")
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(50)
    assert s.s.vpn_used and s.app.web == []
    assert s.s.ssh.on_login("id -un").stdout.strip() == "jdoe"
    s.disconnect()
