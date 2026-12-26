"""A test run leaves nothing behind (tests/conftest.py): its own folders go at the end, however it ends."""

import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tests.helpers import until

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows: pytest's usual folder is used")
ROOT = Path(__file__).resolve().parents[1]
WORKERS = pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["alone", "two workers"])
KEEP = "--basetemp="
QUIET = ("-q", "-p", "no:cacheprovider")


class Run:
    """A run of a small project with the same conftest.py, in a temp folder that is too deep for a Unix socket."""

    def __init__(self, folder: Path, body: str, *args: str, start: tuple[str, ...] = ("-m", "pytest")):
        (folder / "tests").mkdir()
        for f in ("__init__.py", "conftest.py", "parts.py", "helpers.py"):
            shutil.copy(ROOT / "tests" / f, folder / "tests" / f)
        self.said = folder / "said.json"
        (folder / "tests" / "test_it.py").write_text(f"""import json, os, pathlib, threading, time
def test_it(tmp_path, tmp_path_factory, request):
    (tmp_path / "file").write_text("x")
    base = tmp_path_factory.getbasetemp()
    base = base.parent if hasattr(request.config, "workerinput") else base
    said = pathlib.Path({str(self.said)!r})
    said.with_suffix(".new").write_text(json.dumps([str(base), os.environ["XDG_RUNTIME_DIR"], os.environ["HOME"]]))
    said.with_suffix(".new").rename(said)
    {body}
""")
        self.temp = folder / ("deep" * 15)
        self.temp.mkdir()
        env = {k: v for k, v in os.environ.items() if k != "PYTEST_DEBUG_TEMPROOT"}
        self.run = subprocess.Popen(
            [sys.executable, *start, *QUIET, *args, "tests"], cwd=folder, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
            env={**env, "PYTHONPATH": str(ROOT), "TMPDIR": str(self.temp)})

    def ended(self) -> tuple[int, str, Path]:
        """Its exit code, what it printed, and its folder."""
        try:
            out, _ = self.run.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            os.killpg(self.run.pid, signal.SIGKILL)  # and what it forked
            raise
        base, runtime, home = map(Path, json.loads(self.said.read_text()))
        assert home.is_relative_to(self.temp) and not runtime.is_relative_to(self.temp)
        self.runtime = runtime.parent  # in /tmp, as the other is too deep for a socket
        return self.run.returncode, out, base

    @staticmethod
    def says_still_there(out: str, folder: Path, why: str = "") -> bool:
        """By its own name: pytest gives the real path to it, conftest.py says the one through /tmp, a link on macOS."""
        return f"/{folder.name} is still there: {why}" in out

    def homes(self) -> list[Path]:
        """The stand-in homes that are left, of the main process and of every worker."""
        return [*self.temp.glob("hpchub-tests-*"), *([self.runtime] if self.runtime.exists() else [])]


@WORKERS
def test_it_goes_after_a_good_run(tmp_path, workers):
    r = Run(tmp_path, "pass", *workers)
    code, out, base = r.ended()
    assert code == 0 and base.name.startswith("hh") and not base.exists() and KEEP not in out, out
    assert r.homes() == []


@WORKERS
def test_it_goes_after_a_failure_which_says_how_to_keep_it(tmp_path, workers):
    r = Run(tmp_path, "assert 1 == 2", *workers)
    code, out, base = r.ended()
    assert code == 1 and base.name.startswith("hh") and not base.exists() and out.count(KEEP) == 1, out
    assert r.homes() == []


@WORKERS
def test_it_stays_where_it_was_asked_for(tmp_path, workers):
    kept = tmp_path / "kept"
    r = Run(tmp_path, "assert 1 == 2", *workers, f"{KEEP}{kept}")
    code, out, base = r.ended()
    assert code == 1 and base == kept and len(list(kept.rglob("test_it0/file"))) == 1 and KEEP not in out, out
    assert r.homes() == []  # these go in any case


@WORKERS
def test_it_goes_after_ctrl_c(tmp_path, workers):
    r = Run(tmp_path, "time.sleep(120)", *workers)
    try:
        assert until(r.said.exists, 60)
        os.killpg(r.run.pid, signal.SIGINT)  # as a terminal does: the workers get it too
        code, out, base = r.ended()
    finally:
        if r.run.poll() is None:
            os.killpg(r.run.pid, signal.SIGKILL)
    assert code == 2 and base.name.startswith("hh") and not base.exists(), out
    assert r.homes() == []


def test_a_folder_without_write_access_goes_too_and_a_link_is_not_followed(tmp_path):
    outside = tmp_path / "outside"
    (outside / "in").mkdir(parents=True)
    outside.chmod(0o500)
    body = f"(tmp_path / 'shut' / 'in').mkdir(parents=True); (tmp_path / 'link').symlink_to({str(outside)!r}); "
    code, out, base = Run(tmp_path, body + "(tmp_path / 'shut').chmod(0o500)").ended()
    assert code == 0 and not base.exists(), out
    assert (outside / "in").is_dir() and outside.stat().st_mode & 0o777 == 0o500


RESULTS = pytest.mark.parametrize("body, result", [("pass", 0), ("assert 1 == 2", 1)])


@RESULTS
def test_what_goes_wrong_with_it_does_not_change_the_result(tmp_path, body, result):
    """shutil.rmtree breaks in the run's own process, as with a folder that is too deep for it."""
    r = Run(tmp_path, "import shutil; shutil.rmtree = lambda *a, **k: 1 / 0; " + body)
    code, out, base = r.ended()
    left = [base, *r.homes()]
    for folder in left:
        shutil.rmtree(folder)
    assert code == result and len(left) == 3, out
    assert all(r.says_still_there(out, folder, "ZeroDivisionError") for folder in left), out


@WORKERS
@RESULTS
def test_one_that_still_writes_there_does_not_change_the_result(tmp_path, workers, body, result):
    """A thread that goes on after the tests, with the app's log open there and new files all the time."""
    writes = """
    from hpc_hub.core import applog
    applog.note("open")
    def write(n=0):
        while True:
            try:
                folder = pathlib.Path(os.environ["HOME"], str(n % 50))
                folder.mkdir(parents=True, exist_ok=True)
                (folder / str(n)).write_text("x")
            except OSError:
                pass
            n += 1
    threading.Thread(target=write, daemon=True).start()
    """
    code, out, base = Run(tmp_path, writes + body, *workers).ended()
    assert code == result and f"1 {'failed' if result else 'passed'}" in out and not base.exists(), out


@pytest.mark.parametrize("others", [
    "codes.append(pytest.main(args))",
    # as mutmut does for each mutant, but for the last line: it ends them with os._exit
    """for _ in range(2):
    if not (child := os.fork()):
        sys.exit(pytest.main(args))
    codes.append(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]))"""], ids=["one after another", "forked"])
def test_every_pytest_of_one_process_finds_its_home(tmp_path, others):
    """conftest.py is loaded only once then, so they all have the same one."""
    script = f"""import os, sys, pytest
args = sys.argv[1:]
codes = [pytest.main(args)]
{others}
codes.append(pytest.main(args))
print("codes", [int(c) for c in codes])
sys.exit(any(codes))"""
    r = Run(tmp_path, "pathlib.Path(os.environ['HOME'], 'file').write_text('x')", start=("-c", script))
    code, out, base = r.ended()
    assert code == 0 and "codes [0, 0, 0" in out and not base.exists() and r.homes() == [], out


def test_a_child_that_a_test_forks_takes_nothing_away(tmp_path):
    """It goes on from there as the run does, up to its end."""
    r = Run(tmp_path, """if child := os.fork():
        assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
    assert (tmp_path / "file").exists() and os.path.isdir(os.environ["HOME"])""")
    code, out, base = r.ended()
    assert code == 0 and out.count("1 passed") == 2 and not base.exists() and r.homes() == [], out


def test_a_link_in_its_place_is_not_followed(tmp_path):
    outside = tmp_path / "outside"
    (outside / "in").mkdir(parents=True)
    (outside / "in").chmod(0o500)
    r = Run(tmp_path, f"import shutil; shutil.rmtree(base); base.symlink_to({str(outside)!r})")
    code, out, base = r.ended()
    base.unlink()
    assert code == 0 and r.says_still_there(out, base) and (outside / "in").stat().st_mode & 0o777 == 0o500, out


def test_nothing_goes_while_something_is_mounted_in_it(tmp_path):
    mounts = tmp_path / "mounts"
    r = Run(tmp_path, f"""from tests import conftest
    conftest.MOUNTS = pathlib.Path({str(mounts)!r})
    conftest.MOUNTS.write_text(f"36 35 98:0 / {{tmp_path}} rw - ext4 /dev/sda1 rw\\n")""")
    code, out, base = r.ended()
    there = len(list(base.rglob("file")))
    shutil.rmtree(base)
    assert code == 0 and there == 1 and r.says_still_there(out, base) and r.homes() == [], out
