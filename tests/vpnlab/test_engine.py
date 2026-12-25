"""The server engine's VPN sign-in (hpc_hub/engine/hub.py): a server has no browser, so openconnect is given one that
isn't there, and the sign-in goes on in a browser somewhere else, which brings back the token."""

import pytest

from hpc_hub.connect.session import State

from .helpers import Session


@pytest.fixture
def engine_session(hub):
    from hpc_hub.engine.hub import EngineSession

    def make(gateway):
        s = Session(hub, hub.cluster(gateway))
        s.s = EngineSession(s.s.cfg, s.askpass, s.app)
        return s
    return make


def test_the_web_sign_in_is_done_in_a_browser_elsewhere(lab, hub, engine_session):
    s = engine_session("vpn4.example.edu")
    assert s.connect(lab.secrets.password) == State.CONNECTED, f"{s.s.detail}\n{s.said(50)}"
    assert len(s.app.web) == 1 and hub.browser_said() == []  # no window opened on the server
    assert len(lab.users("gw-sso")) == 1
    s.disconnect()


def test_a_password_vpn_signs_in_as_in_the_app(lab, engine_session):
    s = engine_session("vpn.example.edu")
    assert s.connect(lab.secrets.password) == State.CONNECTED, s.said(50)
    assert s.s.vpn_used and s.app.web == []
    assert s.s.ssh.on_login("id -un").stdout.strip() == "jdoe"
    s.disconnect()
