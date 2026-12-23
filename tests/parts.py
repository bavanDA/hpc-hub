"""The tests in parts that run at the same time (test.yml's python-part, python-macos-part and python-fedora-part):
python -m pytest --part 2/3 runs the second of three. Files stay whole, and each goes to one part by the time it takes,
so a new file needs no line here. With --part-record <file> a part writes down what there is and what it ran; python
tests/parts.py <folder> 3 then fails unless the three together ran every test exactly once."""

import json
import sys
from collections import Counter
from pathlib import Path

# seconds a file takes on GitHub's macOS (2026-12-22), for those that take long; EACH for every test of the others
SECONDS = {
    "tests/multirun/test_watch_rules.py": 534, "tests/files/test_whole_or_not.py": 252,
    "tests/connect/test_connection_scenarios.py": 218, "tests/multirun/test_watch.py": 190,
    "tests/latex/test_latex_results.py": 67, "tests/agents/test_trash.py": 52, "tests/core/test_ssh_keys.py": 50,
    "tests/latex/test_papers_save.py": 42, "tests/core/test_ssh_async.py": 39, "tests/api/test_report_edges.py": 38,
    "tests/packaging/test_build_backend.py": 35, "tests/agents/test_headless_settings.py": 34,
    "tests/connect/test_psl.py": 31, "tests/connect/test_session.py": 30, "tests/connect/test_session_asyncssh.py": 28,
    "tests/multirun/test_claim.py": 28, "tests/files/test_left_out_names.py": 26, "tests/latex/test_latex_edges.py": 26,
    "tests/multirun/test_handlers.py": 26, "tests/multirun/test_su_cap_app.py": 26,
    "tests/connect/test_failures_leave_a_trace.py": 24, "tests/core/test_noted.py": 24,
    "tests/multirun/test_visits.py": 22,
}
EACH = 0.16


def file_of(test: str) -> str:
    return test.split("::")[0]


def split(tests: list[str], parts: int) -> dict[str, int]:
    """{file: its part, from 1}: the longest first, each to the part with the least to do so far."""
    seconds = {f: SECONDS.get(f, n * EACH) for f, n in Counter(map(file_of, tests)).items()}
    load = [0.0] * parts
    out = {}
    for f in sorted(seconds, key=lambda f: (-seconds[f], f)):
        least = load.index(min(load))
        load[least] += seconds[f]
        out[f] = least + 1
    return out


def which(text: str) -> tuple[int, int]:
    """"2/3" -> (2, 3)."""
    part, _, parts = text.partition("/")
    if not (part.isdecimal() and parts.isdecimal() and 1 <= int(part) <= int(parts)):
        raise ValueError(f"--part {text}: write it as 2/3, the second of three")
    return int(part), int(parts)


def missed(records: list[dict], parts: int) -> list[str]:
    """What is wrong with what the parts wrote down; [] when each test there is ran in exactly one of them."""
    if sorted(r["part"] for r in records) != list(range(1, parts + 1)):
        return [f"parts {sorted(r['part'] for r in records)} of {parts} wrote down what they ran"]
    there = Counter(records[0]["all"])
    if not there:
        return ["no tests"]
    wrong = [f"part {r['part']} found other tests than part {records[0]['part']}: {t}"
             for r in records[1:] for t in sorted((Counter(r["all"]) - there) + (there - Counter(r["all"])))]
    ran = Counter(t for r in records for t in r["ran"])
    return wrong + [f"ran {ran[t]} times, not {there[t]}: {t}" for t in sorted(there | ran) if ran[t] != there[t]]


def main(folder: str, parts: str) -> int:
    records = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(Path(folder).rglob("part-*.json"))]
    wrong = missed(records, int(parts))
    for line in wrong[:50]:
        print(line)
    if wrong:
        print(f"{len(wrong)} wrong")
        return 1
    print(f"{len(records[0]['all'])} tests, each run once: " + ", ".join(
        f"{len(r['ran'])} in part {r['part']}" for r in records))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
