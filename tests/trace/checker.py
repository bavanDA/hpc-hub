"""Checks a test's trace: one JSON object per line, in causal order, made of synthetic ids only. Three rules: one
single-job intent never gets two jobs, no Duo push the person didn't ask for, and a job is let go only on a poll
that said it ended. A trace with a missing or odd row is inconclusive (ValueError), never a pass.

    python -m tests.trace.checker trace.jsonl    # 0: no contradiction, 1: some, 2: inconclusive
"""

import argparse
import json
import sys
from pathlib import Path

FIELDS = {
    "accepted": {"intent", "job"},  # the fake scheduler took a job for that intent
    "push": {"origin"},  # the fake Duo counted a push: "user" (asked for) or "auto" (recovery on its own)
    "refresh": {"poll", "job", "result"},  # what one poll told the app about one job: active, ended or unknown
    "remove": {"poll", "job"},  # the app let the job go as ended because of that poll
    "end": set(),  # the last row: the capture is complete
}


def unique_keys(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("duplicate field")
    return record


def parse(line: str) -> dict:
    record = json.loads(line, object_pairs_hook=unique_keys)
    if not isinstance(record, dict) or not all(isinstance(v, str) and v.strip() for v in record.values()):
        raise ValueError("expected an object with nonempty string values")
    kind = record.get("event")
    if kind not in FIELDS or set(record) != FIELDS[kind] | {"event"}:
        raise ValueError("unknown event or unexpected fields")
    if kind == "push" and record["origin"] not in {"auto", "user"}:
        raise ValueError("invalid push origin")
    if kind == "refresh" and record["result"] not in {"unknown", "active", "ended"}:
        raise ValueError("invalid refresh result")
    return record


def check(lines) -> list[str]:
    """The contradictions, each with its line numbers; ValueError when the trace can't be judged."""
    jobs, polls, findings = {}, {}, []
    ended, count = False, 0
    for number, line in enumerate(lines, 1):
        if ended:
            raise ValueError(f"line {number}: unexpected data after end")
        try:
            row = parse(line)
        except ValueError as error:
            raise ValueError(f"line {number}: {error}") from error
        kind = row["event"]
        if kind == "end":
            ended = True
            continue
        count += 1
        if kind == "accepted":
            prior, first = jobs.setdefault(row["intent"], (row["job"], number))
            if prior != row["job"]:
                findings.append(f"lines {first},{number}: distinct jobs for one intent")
        elif kind == "push" and row["origin"] == "auto":
            findings.append(f"line {number}: automatic authentication push")
        elif kind == "refresh":
            key = row["poll"], row["job"]
            if key in polls:
                raise ValueError(f"line {number}: repeated poll result for this job")
            polls[key] = row["result"], number
        elif kind == "remove":
            key = row["poll"], row["job"]
            if key not in polls:
                raise ValueError(f"line {number}: removal lacks matching poll evidence")
            result, first = polls[key]
            if result != "ended":
                findings.append(f"lines {first},{number}: removal based on {result} status")
    if not ended or not count:
        raise ValueError("need at least one observation followed by an end event")
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("trace", type=Path, help="one JSON object per line")
    args = parser.parse_args()
    try:
        with args.trace.open(encoding="utf-8") as stream:
            findings = check(stream)
    except (OSError, ValueError) as error:
        print(f"Inconclusive: {error}", file=sys.stderr)
        return 2
    print("\n".join(findings) or "No rule violations in the supplied events.")
    return int(bool(findings))


if __name__ == "__main__":
    sys.exit(main())
