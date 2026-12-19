"""The Android project's gradle-wrapper.jar is checked against Gradle's releases on every commit
(.github/workflows/gradle-wrapper.yml). Read as text, like tests/test_workflow_secrets.py."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "gradle-wrapper.yml").read_text(encoding="utf-8")


def test_every_push_and_pull_request_checks_the_wrapper():
    on = WORKFLOW[WORKFLOW.index("\non:\n"):WORKFLOW.index("\npermissions:")]
    # Scorecard looks for a passing run on the newest commit, so no path filter may skip one
    assert "\n  push:\n" in on and "\n  pull_request:\n" in on and "paths" not in on and "branches" not in on
    assert "uses: gradle/actions/wrapper-validation@" in WORKFLOW
    assert "\npermissions:\n  contents: read\n" in WORKFLOW and "secrets." not in WORKFLOW
    assert (ROOT / "mobile/src-tauri/gen/android/gradle/wrapper/gradle-wrapper.jar").exists()
