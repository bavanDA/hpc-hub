import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.trace.checker import check

EXAMPLES = Path(__file__).parent / "examples"


def run(*records):
    return check(json.dumps(row) for row in (*records, {"event": "end"}))


def test_examples():
    with (EXAMPLES / "control.jsonl").open() as stream:
        assert check(stream) == []
    with (EXAMPLES / "violations.jsonl").open() as stream:
        assert check(stream) == [
            "lines 1,2: distinct jobs for one intent",
            "line 3: automatic authentication push",
            "lines 4,5: removal based on unknown status",
        ]


def test_correlates_by_poll_and_job_even_if_interleaved():
    refresh = dict(event="refresh", poll="p", job="j", result="active")
    findings = run(refresh, dict(refresh, job="other", result="ended"), dict(refresh, poll="next", result="ended"),
                   dict(event="remove", poll="p", job="j"))
    assert findings == ["lines 1,4: removal based on active status"]


def test_missing_or_ambiguous_evidence():
    refresh = dict(event="refresh", poll="p", job="j", result="ended")
    with pytest.raises(ValueError):
        run(refresh, refresh)
    with pytest.raises(ValueError):
        run(refresh, dict(event="remove", poll="p", job="other"))


@pytest.mark.parametrize("record", [
    {}, [], dict(event="push", origin="typo"), dict(event="push", origin="user", extra="field"),
    dict(event="accepted", intent=" ", job="j"), dict(event="refresh", result="lost", job="j", poll="p"),
])
def test_bad_records_are_inconclusive(record):
    with pytest.raises(ValueError):
        run(record)


END, PUSH = '{"event":"end"}', '{"event":"push","origin":"auto"}'


@pytest.mark.parametrize("lines", [
    [], [END], [PUSH], [PUSH, END, PUSH], ["bad", END], ['{"event":"push","origin":"user","origin":"auto"}', END],
])
def test_incomplete_or_malformed_trace(lines):
    with pytest.raises(ValueError):
        check(lines)


@pytest.mark.parametrize("name, code", [("control.jsonl", 0), ("violations.jsonl", 1)])
def test_command_line_exit_codes(name, code):
    root = Path(__file__).resolve().parents[2]
    res = subprocess.run([sys.executable, "-m", "tests.trace.checker", str(EXAMPLES / name)], cwd=root,
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == code, res.stderr
