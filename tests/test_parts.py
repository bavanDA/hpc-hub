"""CI's tests run in parts at the same time (tests/parts.py): together they hold every test exactly
once, and the check at the end says so when they don't."""

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from tests import parts

ROOT = Path(__file__).resolve().parents[1]
TESTS = [f"tests/{f}.py::test_{i}" for f, n in (("a", 3), ("b", 40), ("c", 1), ("d", 7), ("e", 1)) for i in range(n)]


def job(name: str) -> str:
    test = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    return re.search(rf"\n  {name}:\n(.*?)(?=\n  [\w-]+:\n|\Z)", test, re.S)[1]


@pytest.mark.parametrize("name", ["python", "python-windows", "python-macos", "python-fedora"])
def test_the_workflow_runs_every_part_once_and_checks_them(name):
    text = job(f"{name}-part").replace("$env:", "$")  # PowerShell's, on Windows
    numbers = [int(n) for n in re.search(r"\n +part: \[([\d, ]+)\]\n", text)[1].split(",")]
    assert numbers == list(range(1, len(numbers) + 1)) and "exclude:" not in text and "fail-fast: false" in text
    assert re.search(r"--part \"\$PART/(\d+)\"", text)[1] == str(len(numbers))
    # what a part wrote down is what it uploads, under the name the check downloads
    wrote = re.search(r'--part-record "(\S+)/part-\$PART\.json"', text)[1]
    sent = re.search(r"\n +path: (.+)/part-\$\{\{ matrix\.part \}\}\.json\n", text)[1]
    assert (wrote, sent) in {("$RUNNER_TEMP", "${{ runner.temp }}"), ("/tmp", "/tmp")}
    assert f"\n          name: {name}-part-${{{{ matrix.part }}}}\n" in text and "if-no-files-found: error" in text
    check = job(name)
    needs = re.match(r"    needs: \[?([\w, -]+)\]?\n", check)[1].split(", ")
    ends = "" if name == "python" else " && !inputs.quick"  # a pull request into dev runs on Linux alone
    assert f"{name}-part" in needs and f"if: ${{{{ always(){ends} }}}}" in check
    assert ("    if: ${{ !inputs.quick }}\n" in text) == (name != "python")
    assert f"pattern: {name}-part-*\n" in check
    assert f'tests/parts.py "$RUNNER_TEMP/parts" {len(numbers)}\n' in check
    # every job it needs has to have passed
    results = dict(re.findall(r"\n +([A-Z]+): \$\{\{ needs\.([\w-]+)\.result \}\}", check))
    assert sorted(results.values()) == sorted(needs)
    said = " && ".join(f'[ "${var}" = success ]' for var in results)
    assert f"      - run: '{said}'\n" in check


def test_the_linters_run_once_and_python_waits_for_them():
    """ruff, shellcheck, actionlint and zizmor, in a job of their own that the required check needs."""
    lint = job("python-lint")
    for run in ("ruff check hpc_hub tests packaging", "git ls-files -z '*.sh' | xargs -0 shellcheck", "actionlint"):
        assert f" run: {run}\n" in lint
    assert "zizmor --offline .; fi\n" in lint and "continue-on-error" not in lint
    assert "needs: [python-part, python-lint]\n" in job("python")


@pytest.mark.parametrize("n", [1, 2, 3, 9])
def test_every_file_is_in_one_part_whatever_the_order(n):
    got = parts.split(TESTS, n)
    assert set(got) == set(map(parts.file_of, TESTS)) and set(got.values()) <= set(range(1, n + 1))
    assert parts.split(TESTS[::-1], n) == got


def test_the_files_that_take_long_are_there():
    assert [f for f in {**parts.MACOS, **parts.WINDOWS, **parts.LINUX} if not (ROOT / f).is_file()] == []


def record(part, ran, there=TESTS):
    return {"part": part, "all": there, "ran": ran}


@pytest.mark.parametrize("records, said", [
    ([record(1, TESTS[:9]), record(2, TESTS[9:])], ""),
    ([record(1, TESTS[:9]), record(2, TESTS[10:])], "ran 0 times, not 1: " + TESTS[9]),
    ([record(1, TESTS[:9]), record(2, TESTS[8:])], "ran 2 times, not 1: " + TESTS[8]),
    ([record(1, TESTS)], "parts [1] of 2"),
    ([record(1, TESTS), record(1, [])], "parts [1, 1] of 2"),
    ([record(1, TESTS[:9]), record(2, TESTS[9:], TESTS + ["x"])], "part 2 found other tests than part 1: x"),
    ([record(1, [], []), record(2, [], [])], "no tests")])
def test_a_test_that_no_part_ran_or_two_did_is_said(tmp_path, records, said):
    for i, r in enumerate(records):
        (tmp_path / str(i)).mkdir()
        (tmp_path / str(i) / f"part-{i}.json").write_text(json.dumps(r))
    res = subprocess.run([sys.executable, str(ROOT / "tests" / "parts.py"), str(tmp_path), "2"], capture_output=True,
                         text=True)
    assert (res.returncode == 0) == (not said) and said in res.stdout, res.stdout + res.stderr


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["alone", "two workers"])
def test_pytest_runs_the_parts(tmp_path, workers):
    """On a few files with quick tests: each part runs its own, and what they wrote down passes the check. With
    pytest-xdist too, where the workers find the tests and the run that started them writes them down."""
    files = ["tests/test_file_names.py", "tests/test_desktop_copy.py", "tests/test_report_window.py",
             "tests/test_no_console_windows.py"]
    ran = Counter()
    for part in (1, 2, 3):
        out = tmp_path / f"part-{part}.json"
        res = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *workers,
                              "--part", f"{part}/3",
                              "--part-record", str(out),
                              # its own, short enough for a Mac's sockets
                              "--basetemp", str(tmp_path / "in"), *files], cwd=ROOT, capture_output=True, text=True)
        assert res.returncode == 0, res.stdout + res.stderr
        ran.update(json.loads(out.read_text())["ran"])
    assert parts.main(str(tmp_path), "3") == 0
    assert set(map(parts.file_of, ran)) == set(files) and set(ran.values()) == {1}


@pytest.mark.parametrize("text", ["", "2", "0/3", "4/3", "a/3", "1/", "-1/3"])
def test_a_part_that_makes_no_sense_is_refused(text):
    with pytest.raises(ValueError, match="2/3"):
        parts.which(text)


def test_what_the_parts_wrote_down_makes_the_table(tmp_path):
    for n, seconds in enumerate(({"tests/a.py": 31.2, "tests/b.py": 6}, {"tests/c.py": 80, "tests/d.py": 3})):
        ran = [f"{f}::test_{i}" for f in seconds for i in range(9)]
        (tmp_path / f"part-{n}.json").write_text(json.dumps({"part": n, "all": ran, "ran": ran, "seconds": seconds}))
    res = subprocess.run([sys.executable, str(ROOT / "tests" / "parts.py"), "--times", str(tmp_path)],
                         capture_output=True, text=True, check=True)
    assert res.stdout == '    "tests/c.py": 80,\n    "tests/a.py": 31,\nEACH 0.50\n'
