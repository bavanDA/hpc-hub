import sys
import types

import pytest

from hpc_hub.core import credentials

pytestmark = pytest.mark.keyring_backends  # these stand in for the vault modules themselves


def _fake_keyring(monkeypatch):
    """keyring's backend modules, standing in for the real ones (not installed here)."""
    store = {}

    class Vault:
        def set_password(self, s, a, p):
            store[(s, a)] = p

        def get_password(self, s, a):
            return store.get((s, a))

    mods = {"keyring": types.ModuleType("keyring"), "keyring.backends": types.ModuleType("keyring.backends"),
            "keyring.backends.macOS": types.ModuleType("keyring.backends.macOS"),
            "keyring.backends.Windows": types.ModuleType("keyring.backends.Windows")}
    mods["keyring.backends.macOS"].Keyring = Vault
    mods["keyring.backends.Windows"].WinVaultKeyring = Vault
    for name, m in mods.items():
        monkeypatch.setitem(sys.modules, name, m)
    monkeypatch.setattr(credentials, "Secret", None)
    return store


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_mac_and_windows_use_their_own_vault(monkeypatch, platform):
    store = _fake_keyring(monkeypatch)
    monkeypatch.setattr(credentials.sys, "platform", platform)
    credentials.save("wulver", credentials.SSH, credentials.Login("jdoe", "pw"))
    assert credentials.load("wulver", credentials.SSH) == credentials.Login("jdoe", "pw")
    assert list(store) == [("HPC Hub", "wulver/ssh")]


def test_no_vault_means_no_saving(monkeypatch):
    _fake_keyring(monkeypatch)
    monkeypatch.setattr(credentials.sys, "platform", "freebsd14")
    with pytest.raises(RuntimeError, match="No safe place"):
        credentials.save("wulver", credentials.SSH, credentials.Login("jdoe", "pw"))


def test_android_keeps_logins_in_the_encrypted_file(monkeypatch, tmp_path):
    monkeypatch.setattr(credentials, "Secret", None)
    monkeypatch.setattr(credentials.sys, "platform", "android")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("HPC_HUB_VAULT_KEY", "ab" * 32)
    credentials.save("wulver", credentials.SSH, credentials.Login("jdoe", "pw"))
    assert credentials.load("wulver", credentials.SSH) == credentials.Login("jdoe", "pw")
    assert b"jdoe" not in (tmp_path / "hpc-hub" / "vault.bin").read_bytes()
    credentials.clear("wulver", credentials.SSH)
    credentials.clear("wulver", credentials.SSH)  # nothing saved: fine
    assert credentials.load("wulver", credentials.SSH) is None


def test_cluster_username_drops_the_campus_email_domain():
    from hpc_hub.core.credentials import cluster_username
    assert cluster_username("wulver.njit.edu", "ab123@njit.edu") == "ab123"
    assert cluster_username("wulver.njit.edu", " AB123@NJIT.edu ") == "ab123"  # an email's case doesn't matter
    assert cluster_username("bouchet.ycrc.yale.edu", "jd23@yale.edu") == "jd23"
    assert cluster_username("wulver.njit.edu", "ab123") == "ab123"
    assert cluster_username("wulver.njit.edu", "AB123") == "AB123"  # no email: left as typed
    assert cluster_username("login.expanse.sdsc.edu", "jd@gmail.com") == "jd@gmail.com"  # another domain: kept
    assert cluster_username("wulver.njit.edu", "ab123@notnjit.edu") == "ab123@notnjit.edu"
    # a name.surname email is no ID (Yale's email is first.last@yale.edu, its NetID ab123): kept whole, so the card
    # can say the name is an email, never cut to "jane.doe", which only got Permission denied (2026-12-16)
    assert cluster_username("bouchet.ycrc.yale.edu", "Jane.Doe@yale.edu") == "Jane.Doe@yale.edu"



class SecretServiceNotAvailableException(Exception):
    """secretstorage's, by name: the module itself is on Linux only."""


def _no_secret_service(monkeypatch, tmp_path):
    monkeypatch.setattr(credentials.config, "CONFIG_DIR", tmp_path)  # usernames.json, kept where there is no keyring

    def dbus_init():
        raise SecretServiceNotAvailableException("Could not connect to D-Bus: org.freedesktop.secrets was not provided")
    stand_in = types.ModuleType("secretstorage")
    stand_in.dbus_init = dbus_init
    monkeypatch.setitem(sys.modules, "secretstorage", stand_in)
    monkeypatch.setattr(credentials, "Secret", None)
    monkeypatch.setattr(credentials.sys, "platform", "linux")
    monkeypatch.setattr(credentials, "_said_no_service", False, raising=False)
    credentials._forget({})


def test_no_secret_service_is_no_saved_login_and_said_once(monkeypatch, tmp_path, capsys):
    _no_secret_service(monkeypatch, tmp_path)
    assert credentials.load("c1", credentials.SSH) is None
    assert credentials.load("c2", credentials.VPN) is None
    err = capsys.readouterr().err
    assert err.count("keyring: none on this computer") == 1 and "Traceback" not in err, err


def test_saving_with_no_secret_service_still_says_why(monkeypatch, tmp_path):
    """All but a cluster's login, which is kept until HPC Hub quits (test_no_keyring.py)."""
    from hpc_hub.globus.api import KEY
    _no_secret_service(monkeypatch, tmp_path)
    with pytest.raises(Exception, match="org.freedesktop.secrets"):
        credentials.save(*KEY, credentials.Login("jdoe", "pw"))
    assert credentials.load(*KEY) is None  # and loading doesn't raise after that either


def test_the_hubs_start_logs_no_traceback_without_a_secret_service(monkeypatch, tmp_path, capsys):
    from hpc_hub.api import hub as hub_mod
    _no_secret_service(monkeypatch, tmp_path)
    picked = []
    fake = types.SimpleNamespace(cfg=types.SimpleNamespace(id="c1", is_server=False, host="login.example.edu"),
                                 adopt=picked.append)
    h = types.SimpleNamespace(sessions={"c1": fake})
    monkeypatch.setattr(hub_mod.ssh, "close_old_masters", lambda note: None)
    monkeypatch.setattr("hpc_hub.core.ssh_keeper.enabled", lambda: False)
    hub_mod.Hub._adopt_all(h)
    assert picked == [""]
    assert "Traceback" not in capsys.readouterr().err


def test_clearing_with_no_secret_service_is_done_already(monkeypatch, tmp_path, capsys):
    _no_secret_service(monkeypatch, tmp_path)
    credentials.clear("c1", credentials.SSH)
    assert "Traceback" not in capsys.readouterr().err
