"""VPN only is strictly for the whole-computer system VPN (so the browser and other apps can use it),
Connect and SSH-key setup use HPC Hub's own no-admin VPN (LocalVpn), and a leftover LocalVpn is never
shown on a cluster card as 'VPN only'."""

import threading
from types import SimpleNamespace

import pytest

from hpc_hub.clusters import yale
from hpc_hub.connect import session as session_mod
from hpc_hub.connect import vpn_helper, vpn_local
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.connect.vpn import Vpn
from hpc_hub.core.credentials import Login
from tests.connect.test_vpn_local import cluster, system, windows  # noqa: F401 - windows is a fixture

SYSTEM_VPN = {"windows": "HelperVpn", "mac": "HelperVpn", "linux": "Vpn"}


class Listener:
    def __init__(self):
        self.lines: list[str] = []
        self.done = threading.Event()

    def state_changed(self, s):
        if s.state in (State.CONNECTED, State.ERROR, State.DISCONNECTED):
            self.done.set()

    def log(self, s, line):
        self.lines.append(line)

    def confirm(self, s, title, text):
        return True


ASKPASS = SimpleNamespace(register=lambda answer: "token", unregister=lambda token: None, env=lambda token: {})


@pytest.fixture
def vpns(windows, tmp_path, monkeypatch):  # noqa: F811 - the fixture imported above
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setattr(session_mod, "reachable", lambda *a, **k: True)
    ups: list[str] = []
    running: set[str] = set()
    for cls in (Vpn, vpn_helper.HelperVpn, vpn_local.LocalVpn):
        monkeypatch.setattr(cls, "is_active", lambda self: type(self).__name__ in running)
        monkeypatch.setattr(cls, "ensure_profile", lambda self: None)
        monkeypatch.setattr(cls, "resume", lambda self, cancelled=None: False, raising=False)
        monkeypatch.setattr(cls, "authenticate", lambda self, *a, **k: {"COOKIE": "not-a-real-cookie"})

        def up(self, auth, cancelled=None):
            ups.append(type(self).__name__)
            running.add(type(self).__name__)
        monkeypatch.setattr(cls, "up", up)
        monkeypatch.setattr(cls, "down", lambda self, logout=True: running.discard(type(self).__name__))
    return SimpleNamespace(ups=ups, running=running)


@pytest.mark.parametrize("name", ["windows", "mac", "linux"])
def test_vpn_only_always_uses_whole_computer_system_vpn(vpns, monkeypatch, name):
    system(monkeypatch, name)
    rec = Listener()
    s = ClusterSession(cluster("vpn.example.edu"), ASKPASS, rec)
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"), vpn_only=True)
    assert rec.done.wait(10), rec.lines
    assert (s.state, s.vpn_only, vpns.ups) == (State.CONNECTED, True, [SYSTEM_VPN[name]]), rec.lines
    assert type(s.vpn).__name__ == SYSTEM_VPN[name]


@pytest.mark.parametrize("name", ["windows", "mac", "linux"])
def test_yale_key_setup_uses_local_vpn_and_never_leaves_card_in_vpn_only(vpns, monkeypatch, name):
    """Connecting Yale VPN inside SSH-key setup uses LocalVpn (zero admin) and leaves the cluster card clean."""
    system(monkeypatch, name)
    rec = Listener()
    s = ClusterSession(yale.cluster(), ASKPASS, rec)
    s.connect(Login("", ""), Login("", ""), setup=True)
    assert rec.done.wait(10), rec.lines
    assert vpns.ups == ["LocalVpn"]
    assert "LocalVpn" in vpns.running
    assert (s.state, s.vpn_only, s.vpn_setup) == (State.DISCONNECTED, False, False)


@pytest.mark.parametrize("name", ["windows", "mac", "linux"])
def test_adopt_picks_up_system_vpn_only_never_local_vpn(vpns, monkeypatch, name):
    """A running whole-computer VPN is adopted as VPN only; a leftover LocalVpn (even on Yale) is NOT."""
    system(monkeypatch, name)
    # Leftover LocalVpn on Yale stays Disconnected (ready for Connect to reuse without Duo)
    vpns.running.add("LocalVpn")
    s_yale = ClusterSession(yale.cluster(), ASKPASS, Listener())
    s_yale.adopt("")
    assert (s_yale.state, s_yale.vpn_only) == (State.DISCONNECTED, False)
    vpns.running.clear()

    # Running whole-computer system VPN IS picked up as VPN only
    vpns.running.add(SYSTEM_VPN[name])
    s = ClusterSession(cluster("vpn.example.edu"), ASKPASS, Listener())
    s.adopt("")
    assert (s.state, s.vpn_only, s.vpn_used) == (State.CONNECTED, True, True)
    assert type(s.vpn).__name__ == SYSTEM_VPN[name]
    s._disconnect()
    assert vpns.running == set()


def test_the_helpers_vpn_only_words_only_where_connect_works_without_it(vpns, monkeypatch):
    system(monkeypatch, "windows")
    s = ClusterSession(cluster("vpn.example.edu"), ASKPASS, Listener())
    s.vpn_only = True
    assert type(s.vpn) is vpn_helper.HelperVpn and s.vpn.vpn_only
    monkeypatch.setattr(vpn_local, "used", lambda cfg: False)
    assert type(s.vpn) is vpn_helper.HelperVpn and not s.vpn.vpn_only
