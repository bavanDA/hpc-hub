"""Pytest plugin for the mutation job's mutmut run (.github/workflows/mutation.yml); tests/conftest.py registers it
when HPC_HUB_MUTMUT_LEFT_OUT names a file.

mutmut first runs the selected tests once with no mutant active (MUTANT_UNDER_TEST=stats, with -x) to learn which
tests reach which function; one failing test there stops the whole run before any mutant is tested. A test can
fail only there: it runs in mutmut's copy of the tree (mutants/), in one process with mutmut's other pytest runs.
Here such a test is written to that file (its id, the phase, the first line of the error) and reported as skipped,
so the run goes on; every later run of that mutmut run deselects it, so it never counts a mutant as caught. The
summary (.github/ci/mutation.py left_out) lists them. Outside a mutation run (no file) nothing changes.
mutmut credits such a test with the functions it reached before failing, so its clean run (MUTANT_UNDER_TEST
empty) would pick it again: it is left out there too."""

import os
import re
from pathlib import Path

import pytest

FILE = "HPC_HUB_MUTMUT_LEFT_OUT"


def _file() -> Path | None:
    name = os.environ.get(FILE, "")
    return Path(name) if name else None


def _left_out(path: Path) -> set[str]:
    try:
        return {line.split("\t", 1)[0] for line in path.read_text(encoding="utf-8").splitlines() if line}
    except FileNotFoundError:  # quiet: none left out yet
        return set()


ERROR = re.compile(r"^[A-Za-z_][\w.]*(Error|Exception|Exit|Interrupt)\b")


def _first_line(report) -> str:
    """The error: pytest's first E line, or with --tb=native (mutmut's runs) the exception's line."""
    text = [line.strip() for line in str(report.longrepr or "").strip().splitlines()]
    error = next((line.removeprefix("E").strip() for line in text if line.startswith("E ")), "")
    error = error or next((line for line in reversed(text) if ERROR.match(line)), "")
    return (error or (text[-1] if text else ""))[:300].replace("\t", " ")


SKIPPED = "Skipped: fails only in mutmut's copy of the tree (listed in the mutation summary)"


def _baseline() -> Path | None:
    """The file to list tests in, during mutmut's baseline run only."""
    return _file() if os.environ.get("MUTANT_UNDER_TEST") == "stats" else None


def _write(path: Path, nodeid: str, when: str, report) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{nodeid}\t{when}\t{_first_line(report)}\n")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    path, report = _baseline(), outcome.get_result()
    if path is None or not report.failed:
        return
    _write(path, item.nodeid, report.when, report)
    report.outcome = "skipped"
    report.longrepr = (str(item.path), (item.location[1] or 0) + 1, SKIPPED)


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    """A test file that can't even be imported in the copy: listed the same way, its tests left out."""
    outcome = yield
    path, report = _baseline(), outcome.get_result()
    if path is None or not report.failed or not isinstance(collector, pytest.File):
        return
    _write(path, report.nodeid, "collect", report)
    report.outcome, report.result = "skipped", []
    report.longrepr = (str(collector.path), 0, SKIPPED)


def pytest_ignore_collect(collection_path, config):
    path = _file()
    if path is None or os.environ.get("MUTANT_UNDER_TEST") == "stats":
        return None
    try:
        name = collection_path.relative_to(config.rootpath).as_posix()
    except ValueError:  # quiet: outside the tree, never listed
        return None
    return True if name in _left_out(path) else None


def pytest_collection_modifyitems(config, items):
    path = _file()
    if path is None or os.environ.get("MUTANT_UNDER_TEST") == "stats":
        return
    gone = _left_out(path)
    keep = [i for i in items if i.nodeid not in gone]
    if len(keep) < len(items):
        config.hook.pytest_deselected(items=[i for i in items if i.nodeid in gone])
        items[:] = keep
