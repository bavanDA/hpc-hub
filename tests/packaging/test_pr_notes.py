"""Pull requests say what they change in New:/Fix: lines, like the update notes (owner, 2026-12-15: "check pull
requests, they are very bad, empty info, maybe the info should be like exactly what I said, new:, fix:")."""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "pr-notes.sh"


def check(title: str, body: str | None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("TITLE", "BODY")}
    env["TITLE"] = title
    if body is not None:
        env["BODY"] = body
    return subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=20)


def test_a_title_and_a_line_pass():
    line = "Fix: Globus sign-in opened for the wrong cluster"
    r = check(line, line + "\n")
    assert r.returncode == 0 and "PR notes OK" in r.stdout
    # GitHub's web editor ends lines with \r\n
    assert check("New: Columns on Jobs", "Some words first\r\nNew: Columns on Jobs\r\n").returncode == 0


def test_the_empty_pull_requests_we_had_fail():
    # PR 7, 8, 11, 12, 13 before 2026-12-15: a branch name for a title and no description at all
    for title in ("More fixes", "More features", "Feat/chat pdf UI files"):
        r = check(title, "")
        assert r.returncode == 1
        assert "The title should start with New: or Fix:" in r.stdout
        assert "at least one filled-in New: or Fix: line" in r.stdout
    assert check("More fixes", None).returncode == 1  # GitHub sends no body at all for an empty description


def test_the_template_as_it_comes_fails_until_filled_in():
    template = (ROOT / ".github" / "pull_request_template.md").read_text(encoding="utf-8")
    assert "New: \n" in template and "Fix: \n" in template
    r = check("Fix: something", template)
    assert r.returncode == 1 and "filled-in" in r.stdout
    assert check("Fix: something", template.replace("Fix: \n", "Fix: the file tree picked one row\n")).returncode == 0


def test_look_alikes_do_not_count():
    for body in ("fix: lower case", "Fixed: the menu", "  Fix: indented", "New:", "Fix:  ", "Notes: New: hidden"):
        assert check("Fix: ok title", body).returncode == 1, body
    assert check("fix(chat): the old commit style", "Fix: a real line").returncode == 1


def test_the_title_and_body_are_data_not_code(tmp_path):
    mark = tmp_path / "ran"
    r = check(f"$(touch {mark})", f"`touch {mark}`\nFix: $(touch {mark})")
    assert r.returncode == 1 and not mark.exists()


def test_the_workflow_runs_the_script_on_every_edit():
    wf = (ROOT / ".github" / "workflows" / "pr-notes.yml").read_text(encoding="utf-8")
    assert "types: [opened, edited, reopened, synchronize]" in wf
    assert "TITLE: ${{ github.event.pull_request.title }}" in wf and "BODY: ${{ github.event.pull_request.body }}" in wf
    assert "run: bash .github/pr-notes.sh" in wf
    # only Dependabot's pull requests skip it, by the author's login
    ifs = [ln.strip() for ln in wf.splitlines() if ln.strip().startswith("if:")]
    assert ifs == ["if: github.event.pull_request.user.login != 'dependabot[bot]'"]
    # the title and body reach the script only through env, never pasted into the run line
    run_lines = [ln for ln in wf.splitlines() if ln.strip().startswith("run:")]
    assert run_lines and all("${{" not in ln for ln in run_lines)
