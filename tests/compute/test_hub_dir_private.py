"""~/.hpc-hub on the cluster holds job logs (a VS Code job's device code among them), a desktop's password, pasted
images and terminals' state. Whichever feature makes it first makes it private (700): the threat model's C09 found
sbatch.submit making it with a plain mkdir -p (755 with the usual umask), closed only later by the Terminals page."""

import importlib
import os
import stat
import subprocess
import sys

import pytest

from hpc_hub.api.methods import terminals
from hpc_hub.backup import scan
from hpc_hub.code.asks.model import Ask
from hpc_hub.compute import job_size, sbatch
from hpc_hub.core.config import ComputeProfile
from hpc_hub.latex.assist import run as assist
from hpc_hub.terminals import marks

asks_script = importlib.import_module("hpc_hub.code.asks.script")  # the package exports a function of that name
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the cluster's bash and its file modes")
OPEN = pytest.mark.xfail(strict=True, reason="TM-C09: this writer makes ~/.hpc-hub with a plain mkdir -p, so with the "
                         "usual umask 022 other users can read the job logs and files in it until something closes it")


class Shell:
    """ssh.run and on_login, run by bash in a home of the test's own, umask 022 as on most clusters."""

    def __init__(self, home, bin_dir):
        self.home, self.bin = home, bin_dir

    def run(self, command, timeout=60, fast=None):
        return subprocess.run(["bash", "-c", f"umask 022; {command}"], capture_output=True, text=True,
                              input="", env={**os.environ, "HOME": str(self.home),
                                             "PATH": f"{self.bin}:{os.environ['PATH']}"})
    on_login = read = run


@pytest.fixture
def shell(tmp_path):
    home, bin_dir = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    bin_dir.mkdir()
    (bin_dir / "sbatch").write_text("#!/bin/sh\ncat > /dev/null\necho 4242\n")
    (bin_dir / "sbatch").chmod(0o755)
    return Shell(home, bin_dir)


def private(shell) -> bool:
    return stat.S_IMODE(os.stat(shell.home / ".hpc-hub").st_mode) == 0o700


WRITERS = {
    "sbatch.submit": lambda sh: sbatch.submit(sh, ComputeProfile(), "hpc-hub-vscode", "true"),
    "marks.save": lambda sh: marks.save(sh, "hpchub-term-1", []),
    "pasted image": lambda sh: sh.run(f"set -- png; {terminals.PASTE_SH}"),
    "pasted file": lambda sh: sh.run(f"set -- '' notes.txt; {terminals.PASTE_FILE_SH}"),
    "hpchub-size": lambda sh: sh.run(job_size.install_line()),
    "paper agent": lambda sh: sh.run(assist.prepare_script("ab12cd34", "true")),
    "ask an agent": lambda sh: sh.run(asks_script.start_command(
        Ask("20261219-101010-ab12", "claude", "Claude", "explain", "~/x.py"), "true", "true")),
    "backup scan": lambda sh: sh.run(scan.start_command("20261219-101010-ab12", {}, "true", on_node=True)),
}


@OPEN
@pytest.mark.parametrize("writer", WRITERS)
def test_the_first_writer_makes_the_folder_private(shell, writer):
    WRITERS[writer](shell)
    assert private(shell)


@OPEN
def test_a_folder_made_open_before_is_closed_by_the_next_job(shell):
    (shell.home / ".hpc-hub").mkdir(mode=0o755)
    sbatch.submit(shell, ComputeProfile(), "hpc-hub-vscode", "true")
    assert private(shell)
