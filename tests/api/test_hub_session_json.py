"""What the window gets for a session: while Duo waits, which sign-in it is for (2026-12-08, the owner couldn't tell
a VPN push from an SSH one)."""
from hpc_hub.api.hub import session_json
from hpc_hub.connect.session import ClusterSession
from hpc_hub.connect.state import State
from hpc_hub.core.config import ClusterConfig


class Quiet:
    def state_changed(self, s):
        pass

    def log(self, s, line):
        pass


def session():
    return ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), None, Quiet())


def test_while_duo_waits_the_window_is_told_vpn_or_ssh():
    s = session()
    s._set(State.DUO, "Approve the Duo push on your phone", "vpn")
    assert session_json(s)["duo_for"] == "vpn"
    s._set(State.DUO, "Approve the Duo push on your phone", "ssh")
    assert session_json(s)["duo_for"] == "ssh"


def test_any_other_step_clears_it():
    s = session()
    s._set(State.DUO, "", "vpn")
    for state in (State.SIGNING_IN, State.CONNECTED, State.ERROR, State.DISCONNECTED):
        s._set(state, "", "vpn")  # even if a caller passed one by mistake
        assert session_json(s)["duo_for"] == ""


def test_a_new_session_says_nothing():
    assert session_json(session())["duo_for"] == ""


# 2026-12-11: the Duo window has a button that sends the push again
def test_the_window_is_told_when_the_push_can_be_sent_again():
    s = session()
    s._set(State.DUO, "Approve the Duo push on your phone", "ssh")
    assert session_json(s)["duo_resend"] is None  # a sign-in page of its own: not from here
    s.resend.offer()
    told = session_json(s)["duo_resend"]
    assert told["count"] == 0 and not told["sending"] and 4 < told["in"] <= 5
    s._set(State.SIGNING_IN, "")
    assert session_json(s)["duo_resend"] is None
    s._set(State.DUO, "", "ssh")
    assert session_json(s)["duo_resend"] is None  # gone for good: that push was answered


def test_a_press_goes_to_the_session_and_may_take_its_time(monkeypatch):
    from hpc_hub.api import methods
    from hpc_hub.api.methods import clusters
    from hpc_hub.api.server import METHODS, SLOW
    methods.load_all()
    assert "clusters.resend_duo" in METHODS and "clusters.resend_duo" in SLOW  # it may ask you first
    s = session()
    s._set(State.DUO, "", "ssh")
    s.resend.offer()
    monkeypatch.setattr(clusters, "hub", lambda: type("H", (), {"session": lambda self, cluster: s})())
    answer = clusters.resend_duo("t")
    assert not answer["sent"] and 4 < answer["in"] <= 5
