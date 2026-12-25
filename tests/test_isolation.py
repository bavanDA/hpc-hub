"""No test reaches the person's real settings, caches or data (tests/conftest.py points them at a folder of the test
run's own before hpc_hub loads). 2026-12-02: a test saved over the owner's ~/.config/hpc-hub/clusters.toml."""

import os
import socket
import subprocess
import sys
import tempfile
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


PROC = pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="only /proc tells which are in use")


def aged(folder, hours):
    """As if nothing in it had changed for that long."""
    for f in (*folder.glob("*"), *folder.glob("t/*"), folder):
        os.utime(f, (time.time() - hours * 3600,) * 2, follow_symlinks=False)


def a_run(folder, hours=20.0, marker=True):
    (folder / "t" / "popen-gw0" / "test_x0").mkdir(parents=True)
    if marker:
        (folder / conftest.MARKER).write_bytes(conftest.MARK)
    aged(folder, hours)
    return folder


@pytest.fixture
def left(tmp_path):
    """Folders of earlier runs, the first the oldest: the last three are the newest."""
    return [a_run(tmp_path / f"hh{i}2345abc", 20 - i) for i in range(7)]


@PROC
def test_only_the_newest_folders_of_failed_runs_are_kept(left, tmp_path):
    kept = tmp_path / "kept"
    kept.mkdir()
    (left[0] / "t" / "link").symlink_to(kept)
    (left[1] / "t" / "popen-gw0").chmod(0o500)  # a test left it so
    aged(left[0], 20)
    kept.chmod(0o500)
    conftest._clear_old(tmp_path)
    assert [f.exists() for f in left] == [False] * 4 + [True] * 3
    assert kept.stat().st_mode & 0o777 == 0o500


@PROC
@pytest.mark.parametrize("what", [
    "no marker", "marker is a link", "marker is a folder", "other marker", "folder is a link", "other name",
    "folder of another user", "marker of another user"])
def test_a_folder_that_was_not_made_here_stays_for_ever(left, tmp_path, monkeypatch, what):
    old = tmp_path / ("hh-chrome-x1y2" if what == "other name" else "hhabcdefgh")
    real = tmp_path / "elsewhere" if what == "folder is a link" else old
    a_run(real, marker=what not in ("no marker", "marker is a link", "marker is a folder", "other marker"))
    marker = real / conftest.MARKER
    if what == "marker is a link":
        (tmp_path / "mark").write_bytes(conftest.MARK)
        marker.symlink_to(tmp_path / "mark")
    elif what == "marker is a folder":
        marker.mkdir()
    elif what == "other marker":
        marker.write_bytes(conftest.MARK.upper())
    elif what == "folder is a link":
        old.symlink_to(real)
    elif what.endswith("another user"):
        its, theirs = Path.lstat, marker if what.startswith("marker") else old

        def lstat(path):
            found = its(path)
            return os.stat_result((*found[:4], found.st_uid + 1, *found[5:])) if path == theirs else found
        monkeypatch.setattr(Path, "lstat", lstat)
    aged(old, 30)
    aged(real, 30)
    conftest._clear_old(tmp_path)
    assert [f.exists() for f in left] == [False] * 4 + [True] * 3  # nor does it take the place of one of these
    assert old.exists() and (real / "t" / "popen-gw0" / "test_x0").is_dir()


@PROC
def test_a_folder_of_a_run_that_goes_on_is_kept(left, tmp_path):
    opened = os.open(left[0], os.O_RDONLY)
    runs = [subprocess.Popen(["sleep", "120"], cwd=left[1] / "t" / "popen-gw0"),
            subprocess.Popen(["sleep", "120"], env={**os.environ, "HOME": f"{left[2]}/t/popen-gw0/x"})]
    os.utime(left[3] / "t" / "popen-gw0")  # a test wrote there just now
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


@PROC
def test_a_new_folder_is_marked_and_in_use(tmp_path, monkeypatch):
    deep = tmp_path / ("d" * 90)  # too deep for a socket, so it goes to /tmp: here to a folder of this test
    made, where = tempfile.mkdtemp, []
    monkeypatch.setenv("PYTEST_DEBUG_TEMPROOT", str(deep))
    monkeypatch.setattr(conftest, "_clear_old", where.append)
    monkeypatch.setattr(conftest.tempfile, "mkdtemp", lambda prefix, dir: made(prefix=prefix, dir=tmp_path))
    monkeypatch.setattr(conftest, "_BASE", [])
    monkeypatch.setattr(conftest, "_HELD", [])
    given = Path(conftest._short_base())
    try:
        assert where == [Path("/tmp")] and given.parent == conftest._BASE[0] and conftest._is_ours(given.parent)
        assert given.parent.name in conftest._in_use(tmp_path)
    finally:
        os.close(conftest._HELD[0])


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
