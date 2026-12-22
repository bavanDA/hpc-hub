"""Each agents feature that writes under ~/.hpc-hub on the cluster leaves ~/.hpc-hub itself readable by its owner
only, whether it makes the folder or finds it made with the usual umask (0755). The commands run here in bash, with
a stand-in home."""

import os
import shlex
import shutil
import stat
import subprocess
import sys

import pytest

from hpc_hub.agents import catalog as agents
from hpc_hub.agents import notes, schedules, skills
from hpc_hub.core.config import AgentSettings, ComputeProfile

pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="runs bash")


@pytest.fixture(params=["made here", "made open before"])
def home(tmp_path, request):
    h = tmp_path / "home"
    h.mkdir()
    if request.param == "made open before":
        (h / ".hpc-hub").mkdir(mode=0o755)
        os.chmod(h / ".hpc-hub", 0o755)
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name in ("git", "sbatch", "scancel", "squeue", "agy"):
        (stubs / name).write_text("#!/bin/sh\nexit 0\n")
        (stubs / name).chmod(0o755)
    return h, stubs


def run(home, command, stdin=""):
    h, stubs = home
    env = {"HOME": str(h), "PATH": f"{stubs}:{os.environ['PATH']}", "LANG": "C"}
    return subprocess.run(["bash", "-c", command], input=stdin, capture_output=True, text=True, env=env, timeout=60)


def mode(home):
    return stat.S_IMODE(os.stat(home[0] / ".hpc-hub").st_mode)


def test_saving_a_schedule(home):
    s = schedules.Schedule("grants", "claude", "~/grants", "Read the notes.", "02:00", [1], 60)
    res = run(home, schedules.save_command(s),
              schedules.save_input(s, AgentSettings(command="claude"), ComputeProfile()))
    assert res.returncode == 0, res.stderr
    assert mode(home) == 0o700


def test_a_schedule_run(home):
    s = schedules.Schedule("grants", "claude", "~/no-such-folder", "Read the notes.", "02:00", [1], 60)
    script = schedules.script(s, agents.CLAUDE, AgentSettings(command="claude"), ComputeProfile())
    run(home, f"HPCHUB_ONCE=1 bash -c {shlex.quote(script)}")
    assert mode(home) == 0o700


def test_the_agents_notes(home):
    for command in (notes.launch_command("Use hpchub-size."), notes.write_command("Use hpchub-size.")):
        res = run(home, command)
        assert res.returncode == 0, res.stderr
        assert mode(home) == 0o700


def test_a_skill_repository(home):
    class Ssh:
        def run(self, command, **_):
            return run(home, command)

        log = staticmethod(lambda _: None)

    assert skills.browse(Ssh(), "https://example.edu/jdoe/skills.git") == []
    assert mode(home) == 0o700


def test_an_antigravity_tabs_log(home):
    line = agents.command(agents.AGY, AgentSettings(command="agy"), tag="5e6f7a8b")
    res = run(home, line)
    assert res.returncode == 0, res.stderr
    assert mode(home) == 0o700
