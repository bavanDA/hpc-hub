"""Which VPN Connect VPN only starts (2026-12-15, owner). HPC Hub only, the default: HPC Hub's own VPN
(connect/vpn_local.py), no administrator, for every cluster it can run for. Whole computer (Settings, Clusters): the
system's VPN as before, the helper on Windows and macOS, NetworkManager on Linux. A system VPN already up is picked
up whatever the setting says, so an update never drops or hides it. Connect is not affected. The card reads which kind
is up from the session (api/hub.py session_json, vpn_kind)."""

import threading
from types import SimpleNamespace

import pytest

from hpc_hub.api.hub import session_json
from hpc_hub.api.methods import preferences
from hpc_hub.clusters import yale
from hpc_hub.connect import session as session_mod
from hpc_hub.connect import vpn_helper, vpn_local
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.connect.vpn import Vpn
from hpc_hub.core import config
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
    """Each kind of VPN signs in and comes up without a network: up says which one it was (ups), is_active is
    whether it is up."""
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


def whole_computer() -> None:
    preferences.set_(vpn_only_for="computer")


def vpn_only(cfg=None, ssh: Login | None = None) -> tuple[ClusterSession, Listener]:
    rec = Listener()
    s = ClusterSession(cfg or cluster("vpn.example.edu"), ASKPASS, rec)
    s.connect(ssh or Login("jdoe", "pw"), Login("jdoe", "pw"), vpn_only=True)
    assert rec.done.wait(10), rec.lines
    return s, rec


@pytest.mark.parametrize("name", ["windows", "mac", "linux"])
def test_vpn_only_is_hpc_hubs_own_vpn_by_default(vpns, monkeypatch, name):
    system(monkeypatch, name)
    assert preferences.get()["vpn_only_for"] == "hpc_hub"
    s, rec = vpn_only()
    assert (s.state, s.vpn_used, vpns.ups) == (State.CONNECTED, True, ["LocalVpn"]), rec.lines
    assert s.vpn_kind == "hpc_hub" and session_json(s)["vpn_kind"] == "hpc_hub"
    assert s._marked_only()  # picked up as VPN only after a restart
    s._disconnect()
    assert not s._marked_only() and session_json(s)["vpn_kind"] == ""
    assert not config.APP_FILE.exists()  # nothing saved by connecting


@pytest.mark.parametrize("name", ["windows", "mac", "linux"])
def test_the_whole_computer_setting_gives_the_systems_vpn(vpns, monkeypatch, name):
    system(monkeypatch, name)
    whole_computer()
    s, rec = vpn_only()
    assert (s.state, vpns.ups) == (State.CONNECTED, [SYSTEM_VPN[name]]), rec.lines
    assert s.vpn_kind == "computer" and session_json(s)["vpn_kind"] == "computer"
    assert type(s.vpn).__name__ == SYSTEM_VPN[name] and not s._marked_only()


@pytest.mark.parametrize("name", ["windows", "linux"])
def test_connect_is_not_affected_by_the_setting(vpns, monkeypatch, name):
    system(monkeypatch, name)
    whole_computer()
    s = ClusterSession(cluster("vpn.example.edu"), ASKPASS, Listener())
    monkeypatch.setattr(s, "_connect", lambda *a: None)
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    s._thread.join(5)
    assert not s.vpn_whole and vpn_local.is_local(s.vpn)


@pytest.mark.parametrize("name", ["windows", "mac", "linux"])
def test_a_system_vpn_up_from_before_is_picked_up_under_the_default(vpns, monkeypatch, name):
    """An update from a version whose VPN only was the system's: the card shows it, as the whole computer's."""
    system(monkeypatch, name)
    vpns.running.add(SYSTEM_VPN[name])
    s = ClusterSession(cluster("vpn.example.edu"), ASKPASS, Listener())
    s.adopt("")
    assert (s.state, s.vpn_only, s.vpn_used, s.vpn_kind) == (State.CONNECTED, True, True, "computer")
    assert type(s.vpn).__name__ == SYSTEM_VPN[name]  # Disconnect ends that one
    assert session_json(s)["vpn_kind"] == "computer"
    s._disconnect()
    assert vpns.running == set()


@pytest.mark.parametrize("name", ["windows", "linux"])
def test_vpn_only_uses_a_system_vpn_already_up_and_never_starts_a_second(vpns, monkeypatch, name):
    system(monkeypatch, name)
    vpns.running.add(SYSTEM_VPN[name])
    s, rec = vpn_only()
    assert (s.state, vpns.ups, s.vpn_kind) == (State.CONNECTED, [], "computer"), rec.lines
    assert "The system's VPN for this cluster is already up, so VPN only uses it" in rec.lines


@pytest.mark.parametrize("name", ["windows", "linux"])
def test_hpc_hubs_own_vpn_only_is_picked_up_after_a_restart(vpns, monkeypatch, name):
    system(monkeypatch, name)
    first, _ = vpn_only()
    again = ClusterSession(first.cfg, ASKPASS, Listener())
    again.adopt("")
    assert (again.state, again.vpn_only, again.vpn_kind) == (State.CONNECTED, True, "hpc_hub")
    assert vpn_local.is_local(again.vpn)


@pytest.mark.parametrize("setting", ["hpc_hub", "computer"])
def test_yales_key_setup_brings_the_vpn_up_with_either_setting(vpns, monkeypatch, setting):
    """Setup (KeyPanel) starts VPN only before any username is saved, so the key page can be reached."""
    system(monkeypatch, "windows")
    preferences.set_(vpn_only_for=setting)
    s, rec = vpn_only(yale.cluster(), ssh=Login("", ""))
    assert s.state == State.CONNECTED, rec.lines
    assert vpns.ups == (["LocalVpn"] if setting == "hpc_hub" else ["HelperVpn"])
    assert s.vpn_kind == setting


def test_connecting_again_by_itself_keeps_the_kind_that_dropped(vpns, monkeypatch):
    system(monkeypatch, "linux")
    s = ClusterSession(cluster("vpn.example.edu"), ASKPASS, Listener())
    monkeypatch.setattr(s, "_connect", lambda *a: None)
    s.vpn_whole = True  # it was the whole computer's; the setting is HPC Hub only now
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"), vpn_only=True, auto=True)
    s._thread.join(5)
    assert s.vpn_whole
    s.state = State.DISCONNECTED
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"), vpn_only=True)  # pressed by you: the setting's
    s._thread.join(5)
    assert not s.vpn_whole


def test_the_setting_is_saved_and_checked_and_other_settings_stay(windows):  # noqa: F811
    config.APP_FILE.write_text('[app]\nselect_to_copy = false\nappearance = "dark"\n', encoding="utf-8")
    assert preferences.get()["vpn_only_for"] == "hpc_hub"
    assert preferences.set_(vpn_only_for="computer")["vpn_only_for"] == "computer"
    app = config.load_app(config.APP_FILE)
    assert (app.vpn_only_for, app.select_to_copy, app.appearance) == ("computer", False, "dark")
    assert session_mod.vpn_only_whole()
    with pytest.raises(ValueError, match="VPN only is for one of hpc_hub, computer"):
        preferences.set_(vpn_only_for="everything")
    config.APP_FILE.write_text('[app]\nvpn_only_for = "everything"\n', encoding="utf-8")  # edited by hand
    assert config.load_app(config.APP_FILE).vpn_only_for == "hpc_hub" and not session_mod.vpn_only_whole()
    config.APP_FILE.write_text("[app\n", encoding="utf-8")  # can't be read: HPC Hub only
    assert not session_mod.vpn_only_whole()


def test_the_helpers_vpn_only_words_only_where_connect_works_without_it(vpns, monkeypatch):
    """They say "Connect works without it", untrue where HPC Hub's own VPN can't run (an old or partial install):
    then Connect needs the helper too, and VPN only falls back to it with the plain words."""
    system(monkeypatch, "windows")
    s = ClusterSession(cluster("vpn.example.edu"), ASKPASS, Listener())
    s.vpn_only = s.vpn_whole = True
    assert type(s.vpn) is vpn_helper.HelperVpn and s.vpn.vpn_only
    monkeypatch.setattr(vpn_local, "used", lambda cfg: False)
    s.vpn_whole = False
    assert type(s.vpn) is vpn_helper.HelperVpn and not s.vpn.vpn_only
