"""Owner, 2026-12-01: "right now you made SSH and VPN persistent; I want the same on Android, but you should think
about battery saving as well". While the phone app is out of sight it does as little as it can (slow keepalives, no
health checks every 30 s, no Duo out of the blue), reacts to Android's network callback instead of polling, and
catches up when you come back. docs/design/android.md, "Staying connected"."""

import sys
import threading
import time
from types import SimpleNamespace

import pytest

from hpc_hub.api import away, health, reconnect
from hpc_hub.api.health import Health
from hpc_hub.connect import session as session_mod
from hpc_hub.connect.session import LOST, ClusterSession, State
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.credentials import Login


@pytest.fixture
def phone(monkeypatch):
    """away.py with what it tells recorded: the keepalive pace, the health check, the hub, the VPNs."""
    told = {"pace": [], "health": [], "back": 0, "vpn": 0, "kick": 0, "net": 0}
    monkeypatch.setattr(away, "_away", False)
    monkeypatch.setattr(away, "_network", None)
    monkeypatch.setattr(away, "_pace", lambda on: told["pace"].append(on))
    h = SimpleNamespace(set_away=lambda on: told["health"].append(on),
                        network_changed=lambda: told.__setitem__("net", told["net"] + 1))
    monkeypatch.setattr(health, "_current", h)
    hub = SimpleNamespace(come_back=lambda: told.__setitem__("back", told["back"] + 1))
    monkeypatch.setattr("hpc_hub.api.hub.hub", lambda: hub)
    monkeypatch.setattr(reconnect, "kick", lambda: told.__setitem__("kick", told["kick"] + 1))
    from hpc_hub.connect import vpn_android
    monkeypatch.setattr(vpn_android, "network_changed", lambda: told.__setitem__("vpn", told["vpn"] + 1) or 1)
    return told


def test_out_of_sight_slows_down_and_coming_back_catches_up(phone):
    assert away.set_away(True) and away.is_away()
    assert not away.set_away(True)  # told twice (visibility and focus): once is enough
    assert phone["pace"] == [True] and phone["health"] == [True] and phone["back"] == 0
    assert away.set_away(False) and not away.is_away()
    assert phone["pace"] == [True, False] and phone["health"] == [True, False]
    assert phone["back"] == 1  # a sign-in held for you goes on now


def test_only_a_move_to_another_network_wakes_the_connections(phone, monkeypatch):
    monkeypatch.setattr(sys, "platform", "android")
    assert not away.network("100")  # the first report, when the callback is registered: nothing moved
    assert not away.network("100")  # the same network again
    assert not away.network("")  # no network: nothing to reconnect to yet (openconnect keeps trying)
    assert phone["vpn"] == phone["kick"] == phone["net"] == 0
    assert away.network("101")  # back, on cellular: each tunnel reconnects, the waits look, the logins are checked
    assert phone["vpn"] == phone["kick"] == phone["net"] == 1
    assert away.network("102")  # Wi-Fi again
    assert phone["vpn"] == 2


def test_the_desktop_never_signals_a_vpn(phone, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    away.network("1")
    assert away.network("2") and phone["vpn"] == 0 and phone["kick"] == 1


def test_the_methods_reach_it(phone):
    from hpc_hub.api.methods import app
    app.away(away=True)
    assert away.is_away()
    app.away(away=False)
    app.network(network="7")
    assert away._network == "7"


# -- the health check --------------------------------------------------------------------------------------------

class Checked:
    def __init__(self, cid="wulver"):
        self.cfg, self.state, self.checks = SimpleNamespace(id=cid), State.CONNECTED, 0

    def healthy(self):
        self.checks += 1
        return True

    def mark_lost(self):
        pass

    def check_node(self):
        pass


def running(h):
    t = threading.Thread(target=h.run, daemon=True)
    t.start()
    return t


def until(fn, timeout=3.0):
    end = time.monotonic() + timeout
    while not fn() and time.monotonic() < end:
        time.sleep(0.01)
    return fn()


def test_out_of_sight_there_are_no_checks_every_30_s():
    s, awake = Checked(), []
    h = Health(lambda: [s], every=0.05, tick=0.01, after_wake=0.0, on_awake=awake.append)
    h.set_away(True)
    running(h)
    time.sleep(0.3)
    assert s.checks == 0
    h.set_away(False)  # you came back: a check at once, and the paused terminals attach again
    assert until(lambda: awake == ["wulver"])
    h.stop.set()


def test_coming_back_checks_at_once_not_after_the_laptops_wake_delay():
    s, awake = Checked(), []
    h = Health(lambda: [s], every=60, tick=0.01, after_wake=30, on_awake=awake.append)
    h.set_away(True)
    running(h)
    h.set_away(False)
    assert until(lambda: awake == ["wulver"], timeout=2)
    h.stop.set()


def test_a_network_change_checks_once_the_vpn_had_a_moment_even_out_of_sight():
    s, awake = Checked(), []
    h = Health(lambda: [s], every=60, tick=0.01, after_wake=0.0, on_awake=awake.append)
    h.settle = 1.0  # far longer than the sleep below: a busy CI machine wakes from sleep late
    h.set_away(True)
    running(h)
    h.network_changed()
    time.sleep(0.1)
    assert s.checks == 0  # not yet: openconnect is getting back in
    assert until(lambda: s.checks == 1)
    time.sleep(0.2)
    assert s.checks == 1 and awake == []  # once; terminals stay paused while out of sight
    h.stop.set()


def test_out_of_sight_the_phones_own_sleeps_are_no_reason_to_check(monkeypatch):
    s = Checked()
    h = Health(lambda: [s], every=60, tick=0.01, after_wake=0.0)
    h.set_away(True)
    wall = [time.time()]
    monkeypatch.setattr(health.time, "time", lambda: wall[0])
    running(h)
    wall[0] += 3600  # the wall clock jumped: the phone slept between its wake-ups
    time.sleep(0.2)
    assert s.checks == 0
    h.stop.set()


# -- connecting again by itself ----------------------------------------------------------------------------------

class Dropped:
    def __init__(self):
        self.cfg = SimpleNamespace(id="wulver", host="login.example.edu", port=22,
                                   vpn=SimpleNamespace(enabled=True, gateway="vpn.example.edu"))
        self.state, self.detail, self.vpn_only, self.waiting = State.ERROR, LOST, False, False
        self.connects, self.done = [], threading.Event()

    def set_waiting(self, on):
        self.waiting = on

    def connect(self, ssh, vpn, vpn_only=False, auto=False, quiet=False):
        self.connects.append((auto, quiet))
        self.state = State.SIGNING_IN
        self.done.set()


def test_out_of_sight_the_wait_looks_rarely_but_a_network_change_wakes_it(monkeypatch):
    monkeypatch.setattr(reconnect, "AWAY_POLL", 60.0)
    monkeypatch.setattr(away, "_away", True)
    s, looks = Dropped(), []

    def back(cfg):
        looks.append(1)
        return len(looks) >= 2

    reconnect.start(s, lambda cfg: (Login("jdoe", "pw"), None), lambda s: None, on=lambda: True, back=back,
                    poll=0.01, quiet=lambda: True)
    assert until(lambda: len(looks) == 1)
    time.sleep(0.2)
    assert len(looks) == 1  # out of sight: no look every 10 s
    reconnect.kick()  # Android: the phone is on a network again
    assert s.done.wait(3)
    assert s.connects == [(True, True)]  # a quiet try: nothing that asks for Duo


def test_in_sight_the_phones_try_may_sign_in(monkeypatch):
    """You have HPC Hub open on the phone: a new sign-in (and its Duo) is one you are there for. (On a computer the
    try never signs in: tests/api/test_reconnect.py.)"""
    monkeypatch.setattr(sys, "platform", "android")
    s = Dropped()
    reconnect.start(s, lambda cfg: (Login("jdoe", "pw"), None), lambda s: None, on=lambda: True,
                    back=lambda cfg: True, poll=0.01, quiet=lambda: False)
    assert s.done.wait(3)
    assert s.connects == [(True, False)]


class Listener:
    def __init__(self):
        self.lines, self.states, self.drops = [], [], []

    def state_changed(self, s):
        self.states.append((s.state, s.detail))

    def log(self, s, line):
        self.lines.append(line)

    def lost(self, s):
        self.drops.append(s)


class OldLogin:
    def __init__(self):
        self.stopped = False

    def alive(self):
        return True

    def stop(self):
        self.stopped = True


def quiet_try(monkeypatch, answers: bool):
    rec = Listener()
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), None, rec)
    old = s.ssh = OldLogin()
    monkeypatch.setattr(ClusterSession, "_login_still_open", lambda self, live: answers)
    monkeypatch.setattr(ClusterSession, "_after_login", lambda self: self._set(State.CONNECTED))
    new = []
    monkeypatch.setattr(session_mod, "new_master", lambda *a, **k: new.append(a) or OldLogin())
    s.auto, s.quiet = True, True
    s._connect(Login("jdoe", "pw"), None)
    return s, rec, old, new


def test_a_quiet_try_goes_on_with_the_login_from_before(monkeypatch):
    s, _, old, new = quiet_try(monkeypatch, answers=True)
    assert s.state == State.CONNECTED and s.ssh is old and not s.held and not new


def test_a_quiet_try_that_needs_a_new_sign_in_waits_for_you(monkeypatch):
    monkeypatch.setattr(sys, "platform", "android")
    s, rec, old, new = quiet_try(monkeypatch, answers=False)
    assert not new  # no new login, so no Duo push to a phone in a pocket
    assert s.held and old.stopped and s.ssh is None
    assert (s.state, s.detail) == (State.ERROR, LOST)  # the card says dropped, with Reconnect
    assert any("waits until you open HPC Hub" in line for line in rec.lines)


def test_coming_back_signs_in_once_where_a_quiet_try_waited(monkeypatch):
    from hpc_hub.api.hub import Hub
    rec = Listener()
    held = ClusterSession(ClusterConfig(id="a", name="A", host="a.example.edu"), None, rec)
    held.state, held.detail, held.held = State.ERROR, LOST, True
    other = ClusterSession(ClusterConfig(id="b", name="B", host="b.example.edu"), None, rec)
    other.state, other.detail = State.ERROR, LOST  # dropped while you looked: its own try is under way
    hub = SimpleNamespace(sessions={"a": held, "b": other}, started=[])
    hub.lost = hub.started.append
    Hub.come_back(hub)
    Hub.come_back(hub)
    assert hub.started == [held] and not held.held


def test_connect_starts_quiet_only_when_automatic(monkeypatch):
    rec = Listener()
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake"), None, rec)
    monkeypatch.setattr(threading.Thread, "start", lambda self: None)
    s.held = True
    s.connect(Login("jdoe", "pw"), None, quiet=True)  # you pressed Connect: it may ask
    assert not s.quiet and not s.held
    s.state = State.ERROR
    s.connect(Login("jdoe", "pw"), None, auto=True, quiet=True)
    assert s.quiet


# -- the SSH login's keepalives ----------------------------------------------------------------------------------

def test_out_of_sight_the_logins_keepalives_slow_down():
    ssh_async = pytest.importorskip("hpc_hub.core.ssh_async")  # asyncssh: Windows and the phone
    told = []

    class Conn:
        def set_keepalive(self, interval, count_max):
            told.append((interval, count_max))

    m = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="T", host="h"), "jdoe", {}, print)
    m._conn = Conn()
    try:
        ssh_async.set_pace(True)
        assert until(lambda: told == [ssh_async.AWAY])
        assert ssh_async._pace == ssh_async.AWAY
        ssh_async.set_pace(False)
        assert until(lambda: told == [ssh_async.AWAY, ssh_async.NEAR])
    finally:
        ssh_async.set_pace(False)
        m._conn = None
    interval, count = ssh_async.AWAY
    # every few minutes, and given up on no sooner than in sight
    assert interval >= 120 and interval * count >= ssh_async.NEAR[0] * ssh_async.NEAR[1]


def test_coming_back_while_the_quiet_try_still_waited_signs_in_then(monkeypatch):
    from hpc_hub.api.hub import Hub
    monkeypatch.setattr(away, "on_phone", lambda: True)
    s = SimpleNamespace(held=True, state=State.ERROR, detail=LOST)
    hub = SimpleNamespace(sessions={"a": s}, started=[])
    hub.lost = hub.started.append
    hub.come_back = lambda: Hub.come_back(hub)
    monkeypatch.setattr(sys, "platform", "android")
    monkeypatch.setattr(away, "_away", True)
    Hub.held(hub, s)
    assert hub.started == [] and s.held  # still out of sight: it waits for you
    monkeypatch.setattr(away, "_away", False)
    Hub.held(hub, s)
    assert hub.started == [s] and not s.held


# -- the computer: a try by itself never asks (2026-12-07, a Windows tester after hibernating) -------------------

def test_on_the_computer_a_try_by_itself_is_always_quiet(monkeypatch):
    monkeypatch.setattr(away, "on_phone", lambda: False)
    monkeypatch.setattr(away, "_away", False)  # the window in front of you: still no Duo by itself
    assert reconnect._quiet()
    s = Dropped()
    reconnect.start(s, lambda cfg: (Login("jdoe", "pw"), None), lambda s: None, on=lambda: True,
                    back=lambda cfg: True, poll=0.01)
    assert s.done.wait(3)
    assert s.connects == [(True, True)]


def test_on_the_phone_only_out_of_sight_is_quiet(monkeypatch):
    monkeypatch.setattr(away, "on_phone", lambda: True)
    monkeypatch.setattr(away, "_away", False)
    assert not reconnect._quiet()  # in sight: you are there to approve Duo
    monkeypatch.setattr(away, "_away", True)
    assert reconnect._quiet()


def test_on_the_computer_a_wait_still_looks_at_the_network_often(monkeypatch):
    """Quiet is not away: the computer notices the network is back within seconds, not 5 minutes."""
    monkeypatch.setattr(away, "on_phone", lambda: False)
    monkeypatch.setattr(away, "_away", False)
    monkeypatch.setattr(reconnect, "AWAY_POLL", 60.0)
    s, looks = Dropped(), []

    def back(cfg):
        looks.append(1)
        return len(looks) >= 3

    reconnect.start(s, lambda cfg: (Login("jdoe", "pw"), None), lambda s: None, on=lambda: True, back=back,
                    poll=0.01)
    assert s.done.wait(3) and len(looks) == 3


def test_on_the_computer_a_held_cluster_waits_for_reconnect_not_a_loop(monkeypatch):
    """hub.held signing in again on the computer would send the push nobody asked for, then hold, for ever."""
    from hpc_hub.api.hub import Hub
    monkeypatch.setattr(away, "on_phone", lambda: False)
    monkeypatch.setattr(away, "_away", False)
    s = SimpleNamespace(held=True, state=State.ERROR, detail=LOST)
    hub = SimpleNamespace(sessions={"a": s}, started=[])
    hub.lost = hub.started.append
    hub.come_back = lambda: Hub.come_back(hub)
    Hub.held(hub, s)
    assert hub.started == [] and s.held


def test_the_held_log_line_says_what_reconnect_will_ask(monkeypatch):
    s, rec, _, _ = quiet_try(monkeypatch, answers=False)
    assert any("sends a Duo push" in line and "press Reconnect" in line for line in rec.lines)
    rec2 = Listener()
    code = ClusterSession(ClusterConfig(id="c", name="C", host="login.example.edu", second_factor="code"), None, rec2)
    code._hold()
    assert any("asks for your code" in line for line in rec2.lines)


def test_heartbeat_pokes_live_ssh_connections_only():
    ssh_async = pytest.importorskip("hpc_hub.core.ssh_async")
    from hpc_hub.api.methods import app

    poked = []

    class Conn:
        def _make_keepalive_request(self):
            return "keepalive"

        def create_task(self, coro):
            poked.append(coro)

    live = ssh_async.AsyncSshMaster(ClusterConfig(id="live", name="L", host="h"), "jdoe", {}, print)
    lost = ssh_async.AsyncSshMaster(ClusterConfig(id="lost", name="D", host="h"), "jdoe", {}, print)
    live._conn = Conn()
    lost._conn = Conn()
    lost._lost = True
    try:
        assert app.heartbeat() >= 1
        assert until(lambda: poked == ["keepalive"])
    finally:
        live._conn = None
        lost._conn = None


def test_disconnect_all_disconnects_every_active_session(monkeypatch):
    from hpc_hub.api.methods import app

    disconnected = []

    class FakeSession:
        def __init__(self, cid, state):
            self.cid, self.state = cid, state

        def disconnect(self):
            disconnected.append(self.cid)

    hub = SimpleNamespace(sessions={
        "up": FakeSession("up", State.CONNECTED),
        "err": FakeSession("err", State.ERROR),
        "off": FakeSession("off", State.DISCONNECTED),
    })
    monkeypatch.setattr("hpc_hub.api.hub.hub", lambda: hub)
    assert app.disconnect_all() == 2
    assert set(disconnected) == {"up", "err"}


@pytest.mark.parametrize("platform, nudge", [("android", ["wulver"]), ("linux", []), ("win32", [])])
def test_healthy_nudges_local_vpn_tunnel_on_first_failure(monkeypatch, platform, nudge):
    """The phone's tunnel gets a nudge; a computer's VPN is left as it is: there the extra VPN check sent a reconnect
    after another Wi-Fi or a wake down the wrong way, and Duo was asked again (2026-12-16)."""
    import subprocess

    from hpc_hub.connect import vpn_android
    from hpc_hub.core import tunnels

    rec = Listener()
    cfg = ClusterConfig(id="wulver", name="Wulver", host="wulver.example.edu", port=22)
    cfg.vpn.enabled = True
    s = ClusterSession(cfg, None, rec)
    s.vpn_used = True
    monkeypatch.setattr(ClusterSession, "vpn", property(lambda _self: SimpleNamespace(is_active=lambda: True)))
    calls, nudged = [0], []

    class FlakySsh:
        def alive(self):
            return True

        def on_login(self, cmd, timeout=15):
            calls[0] += 1
            if calls[0] == 1:
                raise subprocess.TimeoutExpired(cmd, timeout)
            return subprocess.CompletedProcess(cmd, 0, "", "")

    s.ssh = FlakySsh()
    tunnels.use(cfg.host, cfg.port, 54321)
    monkeypatch.setattr(vpn_android, "reconnect", lambda cid: nudged.append(cid) or True)
    monkeypatch.setattr(session_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(session_mod.sys, "platform", platform)
    try:
        assert s.healthy() is True
    finally:
        tunnels.drop(cfg.host, cfg.port)
    assert nudged == nudge
    assert any("nudged the VPN tunnel" in line for line in rec.lines) == bool(nudge)


def test_coming_back_right_after_network_change_waits_briefly_to_settle():
    s, awake = Checked(), []
    h = Health(lambda: [s], every=60, tick=0.01, after_wake=0.0, on_awake=awake.append)
    h.settle = 0.25
    h.set_away(True)
    running(h)
    h.network_changed()
    h.set_away(False)
    time.sleep(0.08)
    assert s.checks == 0  # waiting briefly for openconnect's SIGUSR2 reconnect
    assert until(lambda: awake == ["wulver"], timeout=2)
    h.stop.set()
