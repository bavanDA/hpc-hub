"""What a command used (.github/ci/usage.py): the numbers of its report, and that the command runs as it would alone."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).parents[1] / ".github" / "ci" / "usage.py"
spec = importlib.util.spec_from_file_location("ci_usage", TOOL)
usage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(usage)
GB = 1024**3


def test_the_report_says_time_cores_and_memory():
    text = usage.report("Tests", wall=100, cpu=250, cores=4, before=1 * GB, peak=3 * GB, total=16 * GB)
    assert "| Time | 1 min 40 s |" in text
    assert "| CPU time | 4 min 10 s |" in text
    assert "| 2.5 of 4 (62%) |" in text
    assert "| 2.0 GB (3.0 of 16.0 GB with the system) |" in text


def run(*args, **env):
    return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, timeout=60, **env)


@pytest.fixture(autouse=True)
def _not_the_summary_of_this_run(monkeypatch):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)


def test_a_summary_that_can_not_be_written_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "none" / "summary.md"))
    assert run("--", sys.executable, "-c", "raise SystemExit(3)").returncode == 3


def test_the_exit_code_and_the_output_of_the_command_are_passed_on():
    r = run("--", sys.executable, "-c", "print('hello'); raise SystemExit(3)")
    assert r.returncode == 3
    assert "hello" in r.stdout


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_the_report_goes_to_the_summary_too(tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert run("--name", "Part 1", "--", sys.executable, "-c", "").returncode == 0
    assert "### Part 1" in summary.read_text(encoding="utf-8")


@pytest.mark.parametrize("args", [["--"], ["--name"], ["--name", "Part 1"]])
def test_no_command_is_an_error(args):
    r = run(*args)
    assert r.returncode != 0 and "usage: usage.py" in r.stderr
