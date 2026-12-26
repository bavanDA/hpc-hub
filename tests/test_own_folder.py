"""A test run leaves nothing behind (tests/conftest.py): its own folder goes at the end, however it ends."""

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
        (folder / "tests" / "test_it.py").write_text(f"""import json, pathlib, time
def test_it(tmp_path, tmp_path_factory, request):
    (tmp_path / "file").write_text("x")
    base = tmp_path_factory.getbasetemp()
    base = base.parent if hasattr(request.config, "workerinput") else base
    said = pathlib.Path({str(self.said)!r})
    said.with_suffix(".new").write_text(json.dumps(str(base)))
    said.with_suffix(".new").rename(said)
    {body}
""")
        temp = folder / ("deep" * 15)
        temp.mkdir()
        env = {k: v for k, v in os.environ.items() if k != "PYTEST_DEBUG_TEMPROOT"}
        self.run = subprocess.Popen(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args, "tests"], cwd=folder, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
            env={**env, "PYTHONPATH": str(ROOT), "TMPDIR": str(temp)})

    def ended(self) -> tuple[int, str, Path]:
        """Its exit code, what it printed, and its folder."""
        out, _ = self.run.communicate(timeout=120)
        return self.run.returncode, out, Path(json.loads(self.said.read_text()))


@WORKERS
def test_it_goes_after_a_good_run(tmp_path, workers):
    code, out, base = Run(tmp_path, "pass", *workers).ended()
    assert code == 0 and base.name.startswith("hh") and not base.exists() and KEEP not in out, out


@WORKERS
def test_it_goes_after_a_failure_which_says_how_to_keep_it(tmp_path, workers):
    code, out, base = Run(tmp_path, "assert 1 == 2", *workers).ended()
    assert code == 1 and base.name.startswith("hh") and not base.exists() and out.count(KEEP) == 1, out


@WORKERS
def test_it_stays_where_it_was_asked_for(tmp_path, workers):
    kept = tmp_path / "kept"
    code, out, base = Run(tmp_path, "assert 1 == 2", *workers, f"{KEEP}{kept}").ended()
    assert code == 1 and base == kept and len(list(kept.rglob("test_it0/file"))) == 1 and KEEP not in out, out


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


def test_a_folder_without_write_access_goes_too_and_a_link_is_not_followed(tmp_path):
    outside = tmp_path / "outside"
    (outside / "in").mkdir(parents=True)
    outside.chmod(0o500)
    body = f"(tmp_path / 'shut' / 'in').mkdir(parents=True); (tmp_path / 'link').symlink_to({str(outside)!r}); "
    code, out, base = Run(tmp_path, body + "(tmp_path / 'shut').chmod(0o500)").ended()
    assert code == 0 and not base.exists(), out
    assert (outside / "in").is_dir() and outside.stat().st_mode & 0o777 == 0o500


@pytest.mark.parametrize("body, result", [("pass", 0), ("assert 1 == 2", 1)])
def test_what_goes_wrong_with_it_does_not_change_the_result(tmp_path, body, result):
    """shutil.rmtree breaks in the run's own process, as with a folder that is too deep for it."""
    breaks = "import shutil; shutil.rmtree = lambda *a, **k: 1 / 0; "
    code, out, base = Run(tmp_path, breaks + body).ended()
    shutil.rmtree(base)
    assert code == result and f"{base} is still there: ZeroDivisionError" in out, out
