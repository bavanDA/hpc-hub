"""The tests in parts that run at the same time (test.yml's python-part and the same for Windows, macOS and Fedora):
python -m pytest --part 2/3 runs the second of three. Files stay whole, and each goes to one part by the time it takes,
so a new file needs no line here. With --part-record <file> a part writes down what there is and what it ran; python
tests/parts.py <folder> 3 then fails unless the three together ran every test exactly once."""

import json
import sys
from collections import Counter
from pathlib import Path

# seconds a file takes, for those that take LONG; EACH for every test of the others. From what the parts wrote down on
# GitHub (2026-12-25): python tests/parts.py --times <folder> prints them
LONG = 30
MACOS = {
    "tests/multirun/test_watch_rules.py": 819,
    "tests/api/test_chat_apart.py": 558,
    "tests/latex/test_latex_results.py": 500,
    "tests/files/test_whole_or_not.py": 428,
    "tests/connect/test_connection_scenarios.py": 284,
    "tests/multirun/test_watch.py": 280,
    "tests/agents/test_chat_follows.py": 210,
    "tests/core/test_noted.py": 132,
    "tests/backup/test_flow.py": 131,
    "tests/api/test_backup.py": 88,
    "tests/multirun/test_claim.py": 73,
    "tests/agents/test_headless_settings.py": 68,
    "tests/core/test_ssh_keys.py": 65,
    "tests/files/test_left_out_names.py": 64,
    "tests/agents/test_trash.py": 62,
    "tests/multirun/test_tidy.py": 53,
    "tests/connect/test_session.py": 51,
    "tests/core/test_ssh_async.py": 46,
    "tests/agents/test_shipped.py": 41,
    "tests/agents/test_headless_home.py": 39,
    "tests/multirun/test_ops.py": 38,
    "tests/latex/test_git_names.py": 34,
}
LINUX = {
    "tests/api/test_chat_apart.py": 335,
    "tests/connect/test_connection_scenarios.py": 268,
    "tests/core/test_ssh_sessions.py": 250,
    "tests/latex/test_latex_results.py": 187,
    "tests/files/test_whole_or_not.py": 138,
    "tests/agents/test_chat_follows.py": 136,
    "tests/multirun/test_watch_rules.py": 123,
    "tests/core/test_noted.py": 103,
    "tests/code/test_ask_stop.py": 102,
    "tests/backup/test_flow.py": 84,
    "tests/api/test_backup.py": 48,
    "tests/core/test_ssh_keys.py": 47,
    "tests/multirun/test_watch.py": 42,
    "tests/connect/test_session.py": 40,
    "tests/code/test_save_whole.py": 39,
    "tests/files/test_left_out_names.py": 38,
    "tests/core/test_ssh_async.py": 31,
    "tests/globus/test_personal.py": 30,
}
WINDOWS = {
    "tests/connect/test_connection_scenarios.py": 388,
    "tests/multirun/test_tidy.py": 228,
    "tests/multirun/test_su_cap.py": 76,
    "tests/core/test_ssh_async.py": 44,
    "tests/api/test_report_edges.py": 33,
    "tests/projects/test_store.py": 31,
}
SECONDS, EACH = {"darwin": (MACOS, 0.10), "win32": (WINDOWS, 0.04)}.get(sys.platform, (LINUX, 0.07))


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


def times(records: list[dict]) -> str:
    """A table for this file, and EACH, from what the parts of one system wrote down."""
    took = Counter()
    for r in records:
        took.update(r["seconds"])
    long = {f: round(s) for f, s in took.most_common() if s >= LONG}
    others = [t for r in records for t in r["ran"] if file_of(t) not in long]
    each = sum(s for f, s in took.items() if f not in long) / max(len(others), 1)
    return "".join(f'    "{f}": {s},\n' for f, s in long.items()) + f"EACH {each:.2f}"


def main(folder: str, parts: str) -> int:
    if folder == "--times":
        print(times([json.loads(f.read_text(encoding="utf-8")) for f in Path(parts).rglob("part-*.json")]))
        return 0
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
