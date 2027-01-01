"""A test build of a branch ("HPC Hub Test") runs beside the installed app: they share no folder."""

import os
import subprocess
import sys

import pytest

from hpc_hub.connect import vpn, vpn_helper
from hpc_hub.connect.vpn import VpnError
from hpc_hub.core import reset
from hpc_hub.core.config import ClusterConfig

SAY = """
from hpc_hub.core import config, paths, quickfix, reset, ssh_keeper, vault_file
from hpc_hub.connect import vpn_helper, vpn_local
print(config.CONFIG_DIR, paths.runtime_dir(), paths.log_dir(), paths.web_dir(), vault_file.default_path(),
      ssh_keeper._copies(), vpn_local._copies(), paths.WINDOW_ID, vpn_helper.tunnel_name("yale"),
      config.ClusterConfig(id="yale", name="Yale").vpn_connection_name, sep="\\n")
print("fixes" if quickfix.folder() else "no fixes")
"""


def said(tmp_path, test):
    home = {k: str(tmp_path) for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA")}
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "HPC_HUB"))}
    env |= home | {"XDG_RUNTIME_DIR": str(tmp_path / "run"), "HPC_HUB_QUICKFIX_DIR": str(tmp_path),
                   "HPC_HUB_TEST_APP": test}
    got = subprocess.run([sys.executable, "-c", SAY], env=env, capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    return got.stdout.splitlines()


@pytest.mark.parametrize("off", ["", "0"])
def test_a_test_build_shares_no_folder_with_the_app(tmp_path, off):
    app, test = said(tmp_path, off), said(tmp_path, "1")
    assert len(app) == len(test) == 11
    assert not set(app) & set(test)
    assert all("test" in x.lower() for x in test[:10])
    assert (app[10], test[10]) == ("fixes", "no fixes")


def test_uninstalling_a_test_build_leaves_the_apps_own_files(tmp_path, monkeypatch):
    app = tmp_path / "HPC-Hub-Test.AppImage"
    app.write_text("x")
    monkeypatch.setenv("APPIMAGE", str(app))
    monkeypatch.setattr(reset, "TEST_APP", True)
    assert reset._linux_app() == [app]
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: True)
    reset.remove_vpn_helper(print)  # it would ask for permission: nothing may
    assert reset.remove_vpn_setups(print) == (0, "")
    assert reset.forget_logins(["yale"]) == 0


def test_a_test_build_never_replaces_the_apps_vpn_helper(monkeypatch):
    monkeypatch.setattr(vpn_helper, "TEST_APP", True)
    monkeypatch.setattr(vpn_helper, "installed_version", lambda a=None: "1")
    mine = helper_vpn()
    with pytest.raises(VpnError, match="test build"):
        mine.ensure_profile()
    monkeypatch.setattr(vpn_helper, "run_elevated", lambda args: pytest.fail("it asked for permission"))
    monkeypatch.setattr(vpn_helper, "installed_version", lambda a=None: vpn_helper.VERSION)
    with pytest.raises(VpnError, match="test build"):  # the same version, for one more server
        vpn_helper.install(["vpn.example.edu"])


def helper_vpn():
    mine = object.__new__(vpn_helper.HelperVpn)
    mine.cfg = ClusterConfig(id="yale", name="Yale")
    mine.cfg.vpn.gateway, mine.cfg.vpn.split_tunnel, mine.address = "vpn.example.edu", False, ""
    return mine


def test_a_test_build_starts_no_second_whole_computer_vpn(monkeypatch):
    asked = []
    monkeypatch.setattr(vpn_helper, "TEST_APP", True)
    monkeypatch.setattr(vpn_helper, "installed_version", lambda a=None: vpn_helper.VERSION)
    monkeypatch.setattr(vpn_helper, "request", lambda m, **k: asked.append(m["name"]) or {"ok": True, "state": "up"})
    with pytest.raises(VpnError, match="Disconnect it there"):
        helper_vpn().ensure_profile()
    assert asked == ["yale"]
    monkeypatch.setattr(vpn, "TEST_APP", True)
    nm = vpn.Vpn(helper_vpn().cfg, print)
    said = subprocess.CompletedProcess([], 0, "lo\nHPC Hub - Yale\n", "")
    monkeypatch.setattr(nm, "_nmcli", lambda *a, **k: said)
    with pytest.raises(VpnError, match="Disconnect it there"):
        nm.ensure_profile()
