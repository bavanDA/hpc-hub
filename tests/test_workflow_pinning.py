"""Every action a workflow uses is pinned to a commit, with its version in a comment (OpenSSF Scorecard's Pinned
dependencies check): a moved or hijacked tag can't change what runs. Dependabot (.github/dependabot.yml) moves the
commit and the comment together. Read as text, like tests/test_workflow_secrets.py: CI's test runs have no YAML
library."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
USES = re.compile(r"^\s*(?:- )?uses: (\S+)(.*)$", re.M)
PINNED = re.compile(r"(?P<action>[\w.-]+/[\w.-]+)(?:/[\w./-]+)?@(?P<sha>[0-9a-f]{40})")
VERSION = re.compile(r" # (v\d+(\.\d+){0,2}|stable)")


def uses() -> list[tuple[str, str, str]]:
    return [(wf.name, m.group(1), m.group(2)) for wf in WORKFLOWS
            for m in USES.finditer(wf.read_text(encoding="utf-8"))]


def test_every_action_is_pinned_to_a_commit_with_its_version_named():
    found = uses()
    assert len(found) > 40
    for wf, ref, rest in found:
        if ref.startswith(("./", "$/")):  # this repository's own workflow, at the same commit
            continue
        assert PINNED.fullmatch(ref), f"{wf}: {ref} is not pinned to a commit"
        assert VERSION.fullmatch(rest), f"{wf}: {ref} needs its version as a comment, e.g. # v1.2.3"


def test_an_action_has_one_commit_in_every_workflow():
    seen: dict[str, tuple[str, str, str]] = {}
    for wf, ref, rest in uses():
        m = PINNED.fullmatch(ref)
        if not m:
            continue
        pin = (m.group("sha"), rest, wf)
        first = seen.setdefault(m.group("action"), pin)
        assert first[:2] == pin[:2], f"{m.group('action')}: {first[2]} and {wf} pin different commits"


def test_the_rust_toolchain_is_named_since_a_commit_pin_has_no_branch_name():
    for wf in WORKFLOWS:
        steps = wf.read_text(encoding="utf-8").split("\n      - ")
        for step in steps:
            if "uses: dtolnay/rust-toolchain@" in step:
                assert "\n          toolchain: stable" in step, wf.name
