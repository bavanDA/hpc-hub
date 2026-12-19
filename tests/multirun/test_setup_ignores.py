"""The lines the run's set-up (ops.source_script) adds to your .gitignore and to .git/info/exclude: each a line of
its own, and each matching only the file it names. The script runs with a fake gh that fails at once, so nothing
reaches GitHub."""

import os
import shutil
import subprocess

import pytest

from hpc_hub.multirun import ops
from tests.helpers import on_linux_cluster

pytestmark = [on_linux_cluster, pytest.mark.skipif(not shutil.which("git"), reason="needs git")]


def _setup(tmp_path, gitignore: str | None, big: list[str]):
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    gh = home / ".local" / "bin" / "gh"
    gh.write_text("#!/bin/sh\nexit 1\n")
    gh.chmod(0o755)
    proj = home / "proj"
    proj.mkdir(exist_ok=True)
    (proj / "main.py").write_text("print(1)\n")
    if gitignore is not None:
        (proj / ".gitignore").write_text(gitignore)
    for name in big:
        with open(proj / name, "wb") as f:
            f.truncate((ops.BIG_MB + 1) * 1024 * 1024)
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "LANG": "C"}
    script = ops.source_script({"id": "r1", "project": "proj"}, str(proj), {})
    out = subprocess.run(["bash", "-c", script], cwd=proj, env=env, capture_output=True, text=True, timeout=120)
    return proj, out


@pytest.mark.xfail(strict=True, reason="VA-a1: the rule was appended with echo >> onto a .gitignore without a final "
                   "newline, so '*.log' became '*.logresults/' and both rules were lost")
def test_the_results_rule_is_a_line_of_its_own(tmp_path):
    proj, out = _setup(tmp_path, "*.log", [])
    lines = (proj / ".gitignore").read_text().splitlines()
    assert "*.log" in lines and "results/" in lines, (lines, out.stdout)


def _tracked(proj) -> list[str]:
    return subprocess.run(["git", "ls-files", "-z"], cwd=proj, capture_output=True, text=True).stdout.split("\0")


@pytest.mark.xfail(strict=True, reason="VA-f1: '/data[1].h5' went into .git/info/exclude unescaped: [1] is a glob "
                   "that matches only data1.h5, so the big file was committed (and would be pushed)")
@pytest.mark.parametrize("name", ["data[1].h5", "back\\slash.h5"])
def test_a_big_file_with_glob_characters_in_its_name_stays_out_of_git(tmp_path, name):
    proj, out = _setup(tmp_path, None, [name])
    assert f"big={name}" in out.stdout, out.stdout
    assert "main.py" in _tracked(proj) and name not in _tracked(proj), (_tracked(proj), out.stdout)


@pytest.mark.xfail(strict=True, reason="VA-f1: '/run*.h5' in .git/info/exclude also kept out every small run<x>.h5")
def test_a_big_files_name_keeps_out_only_that_file(tmp_path):
    (tmp_path / "home" / "proj").mkdir(parents=True)
    (tmp_path / "home" / "proj" / "runA.h5").write_text("small\n")
    proj, out = _setup(tmp_path, None, ["run*.h5"])
    assert "run*.h5" not in _tracked(proj) and "runA.h5" in _tracked(proj), (_tracked(proj), out.stdout)
