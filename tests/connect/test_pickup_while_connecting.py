"""Connect pressed while HPC Hub, just started, still picks up the login from before.

2026-12-08 report "Connection lost": the old login no longer answered, so picking it up took 45 s. Connect was pressed
meanwhile and ended that login to sign in again; then the pickup finished, set the card to Connected under the
sign-in, and the next connection check found no login: "Connection lost", with a Duo push on its way."""

import threading

import pytest

from hpc_hub.connect import session as session_mod
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.core.config import ClusterConfig


class Listener:
    def __getattr__(self, name):
        return lambda *a, **k: None


class Old:
    """The login from before: its ssh runs, the cluster behind it doesn't answer."""
    work_node = ""

    def alive(self):
        return True


@pytest.fixture
def s(monkeypatch):
    old = Old()
    monkeypatch.setattr(session_mod, "new_master", lambda *a, **k: old)
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), None, Listener())
    s.old, s.lines, s.shown = old, [], []
    real = s._set
    monkeypatch.setattr(s, "_log", s.lines.append)
    monkeypatch.setattr(s, "_set", lambda state, *a, **k: (s.shown.append(state), real(state, *a, **k)))
    monkeypatch.setattr(s, "_read_limits", lambda: None)
    monkeypatch.setattr(s, "_wait_for_earlier_request", lambda: False)
    monkeypatch.setattr(s, "_reuse_running_job", lambda quiet=False: False)
    return s


def during_pickup(s, monkeypatch, what):
    """what happens while the pickup reads the cluster."""
    monkeypatch.setattr(s, "_reuse_running_job", lambda quiet=False: bool(what()))


def test_with_nothing_else_going_on_it_is_picked_up(s):
    s.adopt("jdoe")
    assert s.state == State.CONNECTED and s.ssh is s.old
    assert "Picked up running SSH session" in s.lines


def test_the_sign_in_keeps_the_card(s, monkeypatch):
    going = threading.Event()
    monkeypatch.setattr(s, "_connect", lambda *a: going.wait(10))
    during_pickup(s, monkeypatch, lambda: s.connect(None, None))
    try:
        s.adopt("jdoe")
        assert s.state.busy and State.CONNECTED not in s.shown
        assert not any("Picked up" in x for x in s.lines)
    finally:
        going.set()


def test_a_sign_in_that_failed_meanwhile_keeps_its_error(s, monkeypatch):
    during_pickup(s, monkeypatch, lambda: s._set(State.ERROR, "The sign-in took too long"))
    s.adopt("jdoe")
    assert (s.state, s.detail) == (State.ERROR, "The sign-in took too long")


def test_a_login_the_sign_in_ended_is_not_shown_as_connected(s, monkeypatch):
    """Connect pressed, then stopped: the card is back to not connected, and the old login is gone."""
    def stopped():
        s.ssh = None
    during_pickup(s, monkeypatch, stopped)
    s.adopt("jdoe")
    assert s.state == State.DISCONNECTED and State.CONNECTED not in s.shown


def test_connect_pressed_before_the_old_login_is_checked_is_left_alone(s, monkeypatch):
    s.state = State.SIGNING_IN
    s.adopt("jdoe")
    assert s.ssh is None and s.state == State.SIGNING_IN
