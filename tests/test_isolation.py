"""No test reaches the person's real settings, caches or data (tests/conftest.py points them at a folder of the test
run's own before hpc_hub loads). 2026-12-02: a test saved over the owner's ~/.config/hpc-hub/clusters.toml."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hpc_hub.api.methods import projects
from hpc_hub.core import config, paths
from hpc_hub.files import remote_fs
from tests import conftest
from tests.helpers import LocalShell, on_linux_cluster, until

LOGIN = LocalShell()  # a sign-in that outlives a test


def your_home() -> Path:
    """The real home folder of whoever runs the tests, whatever HOME says."""
    if sys.platform == "win32":
        return Path.home()
    import pwd
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def test_settings_and_logs_are_in_the_test_runs_own_folder():
    real = [h / d for h in {Path.home(), your_home()}
            for d in (".config/hpc-hub", ".cache/hpc-hub", ".local")]
    for path in (config.CONFIG_FILE, config.APP_FILE, config.CONFIG_DIR, paths.log_dir()):
        assert not any(r == path or r in path.parents for r in real), path
    assert "hpchub-tests-" in str(config.CONFIG_FILE)  # set before hpc_hub loaded (conftest.py)


def test_the_runtime_folder_is_the_test_runs_own():
    """2026-12-06: a test deleted the real vpn-wulver.json there, and the running HPC Hub lost its VPN (it signed in
    to a second one, and the first stayed up). The VPN's note, SSH sockets and the app's lock live there."""
    assert "hpchub-tests-" in str(paths.runtime_dir())
    if hasattr(os, "getuid"):
        assert not str(paths.runtime_dir()).startswith(f"/run/user/{os.getuid()}/")
        assert not str(paths.runtime_dir()).startswith(f"/tmp/hpc-hub-{os.getuid()}/")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows: the backend listens on a port, not a Unix socket")
def test_a_socket_fits_in_a_tests_own_folder(tmp_path):
    """2026-12-22: with more than 10 workers (popen-gw10, a character more) the socket's path was one too long, and
    every backend a test started there ended at once (tests/conftest.py _short_base)."""
    folder = tmp_path / "run" / "hpc-hub"  # as deep as a test puts it, below a folder with the longest name
    folder.mkdir(parents=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.bind(str(folder / "askpass-app.sock"))


@pytest.fixture
def left(tmp_path):
    """Folders of earlier runs, the first the oldest: the last three are the newest."""
    def made(name, hours):
        folder = tmp_path / name
        (folder / "popen-gw0" / "test_x0").mkdir(parents=True)
        for f in (folder / "popen-gw0", folder):
            os.utime(f, (time.time() - hours * 3600,) * 2)
        return folder
    return [made(f"hh{i}2345abc", 20 - i) for i in range(7)]


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="only /proc tells which are in use")
def test_only_the_newest_folders_of_failed_runs_are_kept(left, tmp_path):
    others = [tmp_path / name for name in ("hh-chrome-x1y2z3", "hh12", "HH12345678", "other")]
    for f in others:
        f.mkdir()
        os.utime(f, (1, 1))
    (tmp_path / "hh_link_ab").symlink_to(tmp_path / "other")
    conftest._clear_old(tmp_path)
    assert [f.exists() for f in left] == [False] * 4 + [True] * 3
    assert all(f.exists() for f in others) and (tmp_path / "hh_link_ab").is_symlink()


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="only /proc tells which are in use")
def test_a_folder_of_a_run_that_goes_on_is_kept(left, tmp_path):
    opened = os.open(left[0], os.O_RDONLY)
    runs = [subprocess.Popen(["sleep", "120"], cwd=left[1] / "popen-gw0"),
            subprocess.Popen(["sleep", "120"], env={**os.environ, "HOME": f"{left[2]}/popen-gw0/x"})]
    os.utime(left[3] / "popen-gw0")  # a test wrote there just now
    try:
        assert until(lambda: {f.name for f in left[:3]} <= conftest._in_use(tmp_path))
        conftest._clear_old(tmp_path)
        assert all(f.exists() for f in left[:4])
    finally:
        os.close(opened)
        for p in runs:
            p.kill()
            p.wait()
    conftest._clear_old(tmp_path)
    assert [f.exists() for f in left] == [False] * 3 + [True] + [False] + [True] * 2


@on_linux_cluster
def test_a_stand_in_clusters_home_is_the_test_runs_own():
    """2026-12-22: tests saved their made-up projects in the real ~/.hpc-hub/projects.json, and later ones read them."""
    home = LocalShell().run('printf %s "$HOME"').stdout
    assert "hpchub-tests-" in home and Path(home) != your_home()


@pytest.mark.parametrize("turn", ["first", "second"])
def test_the_home_of_an_earlier_tests_cluster_is_not_kept(turn):
    assert LOGIN not in remote_fs._homes and projects._synced == {}
    remote_fs._homes[LOGIN], projects._synced["wulver"] = f"/home/{turn}", 1.0
    assert projects.remote_fs.home(LOGIN) == f"/home/{turn}"  # what the projects API asks
