"""~/.hpc-hub holds job logs, a desktop's password and VS Code's device code: whichever of multirun's writers makes it
first makes it yours only (TM-C09). Each runs in a home without one."""

import importlib.machinery
import importlib.util
import os
import stat
import subprocess
import sys

import pytest

from hpc_hub.multirun import install, mailbox, run_files

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the local bash stands in for the cluster")
WHY = "TM-C09: multirun's writers made ~/.hpc-hub with a plain mkdir -p (the umask's 755): readable by others"


def _mode(home):
    return stat.S_IMODE(os.stat(home / ".hpc-hub").st_mode)


def _sh(home, command):
    res = subprocess.run(["bash", "-c", "umask 022; " + command], env={**os.environ, "HOME": str(home)},
                         capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr


@pytest.mark.xfail(strict=True, reason=WHY)
def test_an_answer_written_first_makes_the_folder_yours_only(tmp_path):
    _sh(tmp_path, mailbox.answer_command("r_1", {"ok": True}))
    assert _mode(tmp_path) == 0o700


@pytest.mark.xfail(strict=True, reason=WHY)
def test_a_runs_files_written_first_make_the_folder_yours_only(tmp_path):
    _sh(tmp_path, run_files.write_command(run_files.base("r3fa91c"), {"conf": "X=1\n"}))
    assert _mode(tmp_path) == 0o700


@pytest.mark.xfail(strict=True, reason=WHY + " (hpchub's os.makedirs gives only the mailbox 700, not its parent)")
def test_hpchubs_mailbox_makes_its_parent_yours_only(tmp_path, monkeypatch):
    loader = importlib.machinery.SourceFileLoader("hpchub_private", str(install.COMMAND))
    spec = importlib.util.spec_from_loader("hpchub_private", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    old = os.umask(0o022)
    try:
        mod.private(str(tmp_path / ".hpc-hub" / "mailbox"))
    finally:
        os.umask(old)
    assert _mode(tmp_path) == 0o700
