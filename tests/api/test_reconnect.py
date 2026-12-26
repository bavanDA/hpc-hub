"""Owner, 2026-12-01: "can you make connection more persistent, even when I turn my laptop off it would be still
connected". Nothing on a sleeping laptop can hold a connection open, so a dropped cluster now connects again by
itself once the network is back (one try, so Duo asks at most once), using the same job."""

import sys
import threading
import time
from types import SimpleNamespace

import pytest

from hpc_hub.api import reconnect
from hpc_hub.api.methods import preferences
from hpc_hub.connect import session as session_mod
from hpc_hub.connect import vpn_sso
from hpc_hub.connect.session import LOST, ClusterSession, State
from hpc_hub.connect.vpn import VpnError
from hpc_hub.core import config
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.credentials import Login


class Fake:
    """A session as reconnect.py sees it."""

    def __init__(self, cid="wulver", state=State.ERROR, detail=LOST, vpn_only=False):
        self.cfg = SimpleNamespace(id=cid, host="login.example.edu", port=22,
                                   vpn=SimpleNamespace(enabled=False, gateway=""))
        self.state, self.detail, self.vpn_only = state, detail, vpn_only
        self.waiting, self.waits, self.connects = False, [], []
        self.connected = threading.Event()

    def set_waiting(self, on):
        self.waiting = on
        self.waits.append(on)

    def connect(self, ssh, vpn, vpn_only=False, auto=False, quiet=False):
        self.connects.append((ssh, vpn, vpn_only, auto))
        self.quiet = quiet
        self.state, self.detail = State.SIGNING_IN, ""
        self.connected.set()


def logins(cfg):
    return Login("jdoe", "pw"), None


def no_blocker(s):
    return None


def go(s, back=lambda cfg: True, on=lambda: True, logins=logins, blocker=no_blocker, wait=60.0, poll=0.01,
       quiet=lambda: False):
    return reconnect.start(s, logins, blocker, on=on, back=back, wait=wait, poll=poll, quiet=quiet)


def finished(s, timeout=30.0):
    end = time.monotonic() + timeout
    while s.cfg.id in reconnect._waiting and time.monotonic() < end:
        time.sleep(0.01)
    assert s.cfg.id not in reconnect._waiting


def test_waits_for_the_network_then_connects_once_by_itself():
    s, looks = Fake(), []

    def back(cfg):
        looks.append(1)
        return len(looks) >= 3  # the Wi-Fi comes back on the third look

    assert go(s, back=back)
    assert s.connected.wait(30)
    finished(s)
    assert s.connects == [(Login("jdoe", "pw"), None, False, True)]  # auto: one try, then Reconnect is yours
    assert len(looks) == 3
    assert s.waits[0] is True and s.waiting is False  # the card said it was waiting, and no longer does


def test_a_vpn_only_connection_comes_back_as_vpn_only():
    s = Fake(vpn_only=True)
    go(s)
    assert s.connected.wait(30)
    assert s.connects[0][2] is True


def test_pressing_reconnect_or_disconnect_meanwhile_stops_the_wait():
    for state, detail in ((State.SIGNING_IN, ""), (State.DISCONNECTED, "")):
        s = Fake()
        go(s, back=lambda cfg: False)
        s.state, s.detail = state, detail
        finished(s)
        assert s.connects == [] and s.waiting is False


def test_another_error_is_not_a_drop():
    s = Fake(detail="Permission denied (publickey)")
    go(s)
    finished(s)
    assert s.connects == []


def test_turned_off_in_settings_does_nothing():
    s = Fake()
    assert go(s, on=lambda: False) is False
    assert s.waits == [] and s.connects == []


def test_a_second_drop_while_waiting_starts_no_second_wait():
    s = Fake()
    assert go(s, back=lambda cfg: False)
    assert go(s) is False
    s.state = State.DISCONNECTED
    finished(s)


def test_no_saved_login_or_another_vpn_in_the_way_leaves_it_to_you():
    def none(cfg):
        raise ValueError("Add your Wulver username in the cluster's settings first")

    for kw in ({"logins": none}, {"blocker": lambda s: object()}):
        s = Fake()
        go(s, **kw)
        finished(s)
        assert s.connects == [] and s.waiting is False


def test_gives_up_waiting_after_a_while():
    s = Fake()
    go(s, back=lambda cfg: False, wait=0.05)
    finished(s)
    assert s.connects == [] and s.waiting is False


def test_the_network_is_back_when_the_host_or_the_vpn_gateway_answers(monkeypatch):
    answers = {("login.example.edu", 22): False, ("vpn.example.edu", 443): True, ("vpn.example.edu", 8443): False}
    monkeypatch.setattr(reconnect, "reachable", lambda host, port: answers.get((host, port), False))
    cfg = SimpleNamespace(host="login.example.edu", port=22, vpn=SimpleNamespace(enabled=False, gateway=""))
    assert not reconnect.network_back(cfg)
    cfg.vpn = SimpleNamespace(enabled=True, gateway="https://vpn.example.edu")
    assert reconnect.network_back(cfg)
    cfg.vpn = SimpleNamespace(enabled=True, gateway="vpn.example.edu:8443")
    assert not reconnect.network_back(cfg)
    answers[("login.example.edu", 22)] = True  # on campus: no VPN needed
    assert reconnect.network_back(cfg)


# -- the session's side ----------------------------------------------------------------------------------------

class Listener:
    def __init__(self):
        self.states, self.lines, self.drops = [], [], []
        self.browser_asked = False

    def state_changed(self, s):
        self.states.append((s.state, s.detail, s.waiting))

    def log(self, s, line):
        self.lines.append(line)

    def lost(self, s):
        self.drops.append(s.state)

    def pick_browser(self, s):
        self.browser_asked = True
        return ""


def session(listener):
    return ClusterSession(ClusterConfig(id="t", name="Test", host="fake"), None, listener)


def test_a_drop_tells_the_listener_once():
    rec = Listener()
    s = session(rec)
    s.state = State.CONNECTED
    s.mark_lost()
    s.mark_lost()  # the health check and a failed job list both noticed
    assert rec.drops == [State.ERROR] and s.detail == LOST


def test_waiting_shows_on_the_card():
    rec = Listener()
    s = session(rec)
    s.set_waiting(True)
    s.set_waiting(True)
    s.set_waiting(False)
    assert [w for _, _, w in rec.states] == [True, False]


def test_signing_in_again_by_itself_opens_no_vpn_web_page(monkeypatch):
    rec = Listener()
    s = session(rec)
    s.auto = True
    monkeypatch.setattr(vpn_sso, "start", lambda gateway, ua: object())
    with pytest.raises(VpnError) as e:
        s._web_vpn_login(Login("jdoe", "pw"))
    assert str(e.value) == LOST  # the card still says dropped, with Reconnect
    assert not rec.browser_asked
    assert any("press Reconnect" in line for line in rec.lines)


def test_a_reconnect_you_press_is_not_automatic(monkeypatch):
    rec = Listener()
    s = session(rec)
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)  # only the flag matters here
    s.connect(Login("jdoe", "pw"), None, auto=True)
    assert s.auto and any("by itself" in line for line in rec.lines)
    s.state = State.ERROR
    s.connect(Login("jdoe", "pw"), None)
    assert not s.auto


def test_the_session_module_names_the_drop():
    assert session_mod.LOST == "Connection lost"  # NotConnected.tsx and ClusterCard.tsx match this text


# -- the setting -------------------------------------------------------------------------------------------------

@pytest.fixture
def app_file(tmp_path, monkeypatch):
    path = tmp_path / "app.toml"
    monkeypatch.setattr(config, "APP_FILE", path)
    return path


def test_connecting_again_is_always_on(app_file):
    """Owner, 2026-12-02: "it doesn't need to be optional, it can be enable always". An old app.toml that had it
    off connects again too, and Settings no longer offers the switch."""
    app_file.write_text("auto_reconnect = false\n")
    assert reconnect.enabled()
    assert "auto_reconnect" not in preferences.get()


# -- the login from before the drop goes on (no Duo) ---------------------------------------------------------------
# Owner, 2026-12-01: "when she connects again it won't ask Duo". Through a short sleep the cluster keeps the login
# open; it answers again once the network is back, so it is waited for instead of signing in again.

class Live:
    """An ssh login: answers after `wakes` looks, or dies after `dies` looks."""

    def __init__(self, wakes=None, dies=None):
        self.wakes, self.dies, self.looks = wakes, dies, 0

    def alive(self):
        return self.dies is None or self.looks < self.dies


def ride(monkeypatch, live, auto=True, vpn=None):
    def works(ssh):
        ssh.looks += 1
        return ssh.wakes is not None and ssh.looks > ssh.wakes

    monkeypatch.setattr(session_mod, "link_works", works)
    monkeypatch.setattr(session_mod, "RIDE_POLL", 0.0)
    rec = Listener()
    s = session(rec)
    s.auto = auto
    if vpn is not None:
        s.cfg = ClusterConfig(id="t", name="Test", host="fake")
        s.cfg.vpn.enabled, s.vpn_used = True, True
        monkeypatch.setattr(ClusterSession, "vpn", property(lambda self: SimpleNamespace(is_active=lambda: vpn)))
        monkeypatch.setattr(session_mod, "reachable", lambda host, port, timeout=3: False)
    return s.__class__._login_still_open(s, live), rec


def test_after_a_drop_the_old_login_is_waited_for_and_used(monkeypatch):
    live = Live(wakes=3)
    ok, rec = ride(monkeypatch, live)
    assert ok and live.looks == 4
    assert any("no Duo if it does" in line for line in rec.lines)


def test_a_login_the_cluster_ended_means_signing_in_again_at_once(monkeypatch):
    live = Live(dies=2)
    ok, rec = ride(monkeypatch, live)
    assert not ok and live.looks == 2
    assert any("ended that login" in line for line in rec.lines)


def test_connect_you_press_does_not_wait(monkeypatch):
    live = Live(wakes=3)
    ok, _ = ride(monkeypatch, live, auto=False)
    assert not ok and live.looks == 1


def test_a_vpn_that_is_gone_is_not_waited_for(monkeypatch):
    live = Live(wakes=3)
    ok, _ = ride(monkeypatch, live, vpn=False)  # NetworkManager ended the VPN while the laptop slept
    assert not ok and live.looks == 1
    live = Live(wakes=3)
    ok, _ = ride(monkeypatch, live, vpn=True)  # still up: it comes back, and so does the login
    assert ok


def test_waits_no_longer_than_the_limit(monkeypatch):
    monkeypatch.setattr(session_mod, "RIDE_OUT", 0.05)
    monkeypatch.setattr(session_mod, "RIDE_POLL", 0.01)
    live = Live()
    ok, _ = ride(monkeypatch, live)
    assert not ok


def test_ssh_keeps_a_quiet_login_long_enough_for_the_network_to_come_back():
    from hpc_hub.core import ssh
    opts = dict(ssh.COMMON[i + 1].split("=") for i in range(0, len(ssh.COMMON), 2))
    assert int(opts["ServerAliveInterval"]) * int(opts["ServerAliveCountMax"]) >= 150
    src = open(ssh.__file__.replace("ssh.py", "ssh_async.py"), encoding="utf-8").read()
    assert "NEAR = (15, 12)" in src and "keepalive_interval=_pace[0]" in src  # Windows: the same 3 minutes


# -- on a computer the try never starts a new sign-in ------------------------------------------------------------
# 2026-12-06 report: "When laptop goes to sleep and I want to open it, suddenly hpc sends a Duo push to my phone!
# ... never send duo push out of the blue to the user."

def test_on_a_computer_the_try_by_itself_asks_nothing():
    s = Fake()
    # as the hub starts it: quiet= is reconnect.py's own default, not the test's
    assert reconnect.start(s, logins, no_blocker, on=lambda: True, back=lambda cfg: True, poll=0.01)
    assert s.connected.wait(30)
    finished(s)
    assert s.quiet is True  # only the login from before the drop: no password typed for you, no Duo push


def test_on_the_phone_in_front_of_you_it_may_sign_in(monkeypatch):
    monkeypatch.setattr(sys, "platform", "android")
    s = Fake()
    assert go(s)
    assert s.connected.wait(30)
    finished(s)
    assert s.quiet is False


def test_a_login_that_is_gone_waits_for_your_reconnect_and_starts_no_new_try(monkeypatch):
    """The whole way on a computer: the old login is gone, so no new one is made, the card says the connection was
    lost, and nothing tries again behind your back (the hub's held() is the phone's)."""
    from hpc_hub.api.hub import Hub
    made, rec = [], Listener()
    s = session(rec)
    monkeypatch.setattr(ClusterSession, "_login_still_open", lambda self, live: False)
    monkeypatch.setattr(session_mod, "new_master", lambda *a, **k: made.append(a) or SimpleNamespace(stop=lambda: None))
    s.auto, s.quiet = True, True
    s._connect(Login("jdoe", "pw"), None)
    assert (s.state, s.detail, s.held) == (State.ERROR, LOST, True)
    assert len(made) == 1  # the look at the old login; no second one to sign in with
    assert any("press Reconnect" in line for line in rec.lines)
    hub = SimpleNamespace(sessions={"t": s}, started=[])
    hub.lost = hub.started.append
    hub.come_back = lambda: Hub.come_back(hub)
    Hub.held(hub, s)
    assert hub.started == [] and s.held
