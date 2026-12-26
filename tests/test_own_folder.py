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


class Run:
    """A run of a small project with the same conftest.py, in a temp folder that is too deep for a Unix socket."""

    def __init__(self, folder: Path, body: str, *args: str):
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
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args, "tests"], cwd=folder, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
            env={**env, "PYTHONPATH": str(ROOT), "TMPDIR": str(self.temp)})

    def ended(self) -> tuple[int, str, Path]:
        """Its exit code, what it printed, and its folder."""
        out, _ = self.run.communicate(timeout=120)
        base, runtime, home = map(Path, json.loads(self.said.read_text()))
        assert home.is_relative_to(self.temp) and not runtime.is_relative_to(self.temp)
        self.runtime = runtime.parent  # in /tmp, as the other is too deep for a socket
        return self.run.returncode, out, base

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
    assert all(f"{folder} is still there: ZeroDivisionError" in out for folder in left), out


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
