"""A test build of a branch ("HPC Hub Test") runs beside the installed app: they share no folder."""

import os
import subprocess
import sys

import pytest

SAY = """
from hpc_hub.core import config, paths, quickfix, reset, ssh_keeper, vault_file
from hpc_hub.connect import vpn_local
print(config.CONFIG_DIR, paths.runtime_dir(), paths.log_dir(), paths.web_dir(), vault_file.default_path(),
      ssh_keeper._copies(), vpn_local._copies(), paths.WINDOW_ID, sep="\\n")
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
    assert len(app) == len(test) == 9
    assert not set(app) & set(test)
    assert all("test" in x.lower() for x in test[:8])
    assert (app[8], test[8]) == ("fixes", "no fixes")
