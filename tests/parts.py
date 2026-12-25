"""The tests in parts that run at the same time (test.yml's python-part and the same for Windows, macOS and Fedora):
python -m pytest --part 2/3 runs the second of three. Files stay whole, and each goes to one part by the time it takes,
so a new file needs no line here. With --part-record <file> a part writes down what there is and what it ran; python
tests/parts.py <folder> 3 then fails unless the three together ran every test exactly once."""

import json
import sys
from collections import Counter
from pathlib import Path

# seconds a file takes, for those that take long; EACH for every test of the others. On GitHub's macOS (2026-12-23,
# partly worked out from what a whole part took)
MACOS = {
    "tests/api/test_chat_apart.py": 750, "tests/multirun/test_watch_rules.py": 534,
    "tests/files/test_whole_or_not.py": 252, "tests/connect/test_connection_scenarios.py": 218,
    "tests/multirun/test_watch.py": 190, "tests/core/test_noted.py": 180, "tests/agents/test_chat_follows.py": 120,
    "tests/latex/test_latex_results.py": 67, "tests/files/test_left_out_names.py": 60, "tests/agents/test_trash.py": 52,
    "tests/core/test_ssh_keys.py": 50, "tests/api/test_report.py": 45, "tests/core/test_community.py": 45,
    "tests/latex/test_papers_save.py": 42, "tests/core/test_ssh_async.py": 39, "tests/api/test_report_edges.py": 38,
    "tests/packaging/test_build_backend.py": 35, "tests/agents/test_headless_settings.py": 34,
    "tests/connect/test_psl.py": 31, "tests/connect/test_session.py": 30, "tests/connect/test_session_asyncssh.py": 28,
    "tests/multirun/test_claim.py": 28, "tests/latex/test_latex_edges.py": 26, "tests/multirun/test_handlers.py": 26,
    "tests/multirun/test_su_cap_app.py": 26, "tests/connect/test_failures_leave_a_trace.py": 24,
    "tests/multirun/test_visits.py": 22,
}
# and on Linux, where other files are the slow ones (2026-12-23, on four cores)
LINUX = {
    "tests/latex/test_latex_results.py": 471, "tests/api/test_chat_apart.py": 450,
    "tests/connect/test_connection_scenarios.py": 266, "tests/files/test_whole_or_not.py": 256,
    "tests/code/test_ask_stop.py": 210, "tests/multirun/test_watch_rules.py": 210, "tests/core/test_noted.py": 180,
    "tests/core/test_ssh_sessions.py": 180, "tests/agents/test_chat_follows.py": 146, "tests/backup/test_flow.py": 107,
    "tests/multirun/test_watch.py": 77, "tests/api/test_backup.py": 71, "tests/code/test_save_whole.py": 50,
    "tests/core/test_ssh_keys.py": 49, "tests/files/test_left_out_names.py": 44, "tests/connect/test_session.py": 43,
    "tests/files/test_upload_stall.py": 39, "tests/agents/test_shipped.py": 35, "tests/core/test_ssh_async.py": 35,
    "tests/globus/test_personal.py": 31, "tests/latex/test_history.py": 26, "tests/multirun/test_claim.py": 25,
    "tests/api/test_chat_bound.py": 22, "tests/latex/test_latex_build_rc.py": 22,
    "tests/agents/test_chat_scrolled_up.py": 21, "tests/core/test_ssh_keeper.py": 20,
}
SECONDS, EACH = (MACOS, 0.16) if sys.platform == "darwin" else (LINUX, 0.12)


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
