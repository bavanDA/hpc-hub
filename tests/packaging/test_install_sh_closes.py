"""install.sh closes the HPC Hub it replaces, and no other copy: the programs that this AppImage started."""

import os
import shutil
import subprocess
import time

import pytest

from tests.packaging.test_release import SCRIPT

pytestmark = pytest.mark.skipif(not os.path.exists("/proc/self/environ"), reason="the AppImage runs on Linux only")


def test_only_what_this_appimage_started_is_closed(tmp_path):
    text = (SCRIPT.parent / "install.sh").read_text()
    start = text.index("  real=$(readlink -f")
    block = text[start:text.index("  sleep 1\nfi", start)]
    app, env = tmp_path / "HPC-Hub.AppImage", {k: v for k, v in os.environ.items() if k != "APPIMAGE"}
    app.touch()
    ours, copy, dev = (subprocess.Popen(["sleep", "120"], env={**env, **more}) for more in (
        {"APPIMAGE": str(app)}, {"APPIMAGE": f"{app}.old"}, {}))
    (tmp_path / "bin").mkdir()  # pgrep finds only what this test started
    (tmp_path / "bin" / "pgrep").write_text(f"#!/bin/sh\necho {ours.pid} {copy.pid} {dev.pid}\n")
    (tmp_path / "bin" / "pgrep").chmod(0o755)
    try:
        res = subprocess.run([shutil.which("sh"), "-euc", block], capture_output=True, text=True, timeout=20,
                             env={**env, "app": str(app), "PATH": f"{tmp_path / 'bin'}:{env['PATH']}"})
        assert (res.returncode, res.stderr) == (0, "") and ours.wait(30) != 0
        time.sleep(0.3)
        assert copy.poll() is None and dev.poll() is None
    finally:
        for p in (ours, copy, dev):
            p.kill()
            p.wait()
