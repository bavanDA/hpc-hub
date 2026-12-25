"""The real-app checks (.github/workflows/e2e-desktop.yml, app/e2e/) run pull request code, so they get no secret and
no write permission, and publish nothing. Read as text, like tests/test_workflow_secrets.py: CI's test runs have no
YAML library."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
E2E = (WORKFLOWS / "e2e-desktop.yml").read_text(encoding="utf-8")


def test_it_runs_on_pull_requests_that_touch_the_app_and_by_hand():
    on = E2E[E2E.index("\non:\n"):E2E.index("\npermissions:")]
    assert "\n  pull_request:\n    paths:\n" in on and "\n  workflow_dispatch:\n" in on
    for path in ("app/**", "hpc_hub/**", "tests/cluster/**", "tests/people/**", ".github/workflows/e2e-desktop.yml"):
        assert f'      - "{path}"\n' in on
    assert "pull_request_target" not in E2E and "workflow_run" not in E2E and "schedule:" not in E2E


def test_no_secret_no_write_and_nothing_published():
    assert "\npermissions:\n  contents: read\n" in E2E
    assert ": write" not in E2E and "id-token" not in E2E
    assert "secrets." not in E2E
    assert "gh release create" not in E2E and "gh release upload" not in E2E and "attest" not in E2E
    assert E2E.count("persist-credentials: false") == E2E.count("uses: actions/checkout@")


def test_npm_runs_no_install_scripts():
    assert "npm ci --ignore-scripts" in E2E and not re.search(r"npm ci(?! --ignore-scripts)", E2E)


def test_actions_are_the_versions_the_other_workflows_use():
    others = {m for f in WORKFLOWS.glob("*.yml") if f.name != "e2e-desktop.yml"
              for m in re.findall(r"uses: ([\w./-]+@[\w.-]+)", f.read_text(encoding="utf-8"))}
    mine = set(re.findall(r"uses: ([\w./-]+@[\w.-]+)", E2E))
    assert mine and mine <= others, mine - others


def test_the_texts_the_checks_look_for_exist():
    """A renamed text key must fail here, not as a screen the real-app check waits a minute for."""
    checks = "".join((ROOT / "app" / "e2e" / f).read_text(encoding="utf-8")
                     for f in ("smoke.mjs", "pages.mjs", "cluster.mjs", "people.mjs"))
    keys = re.findall(r"text\('([\w.]+)'\)", checks)
    keys += re.findall(r"\w+: '([a-z]\w*(?:\.\w+)+)'", checks)  # pages.mjs's lists
    keys += [f"clusters.people.{key}" for key in re.findall(r"\bP\('(\w+)'\)", checks)]  # people.mjs's own short form
    en = json.loads((ROOT / "hpc_hub" / "locales" / "en.json").read_text(encoding="utf-8"))
    assert len(keys) >= 15
    for key in keys:
        node = en
        for part in key.split("."):
            node = node[part]
        assert isinstance(node, str) and node, key


def test_the_cluster_check_never_reaches_a_real_cluster():
    """The app knows Wulver's real address: the check must have put the fake one there before it presses Connect."""
    check = (ROOT / "app" / "e2e" / "cluster.mjs").read_text(encoding="utf-8")
    fake = "assert.deepEqual({ host, port, vpn: vpn.enabled }, { host: '127.0.0.1', port: PORT, vpn: false })"
    assert 0 < check.index(fake) < check.index("press(text('clusters.card.connect')")


def test_the_words_the_cluster_check_types_out_are_still_the_apps():
    """These have no text key: the check has them as they are written in the app."""
    check = (ROOT / "app" / "e2e" / "cluster.mjs").read_text(encoding="utf-8")
    for word, source in (("UCID", "hpc_hub/clusters/wulver.py"),
                         ("Get node", "app/src/components/clusters/ComputeDialog.tsx")):
        assert f"'{word}'" in check and word in (ROOT / source).read_text(encoding="utf-8")


def test_a_check_that_changes_settings_runs_only_in_a_home_of_its_own():
    for name, change in (("cluster.mjs", "'cluster_settings.save'"), ("pages.mjs", "s.click("),
                         ("people.mjs", "app.welcome.without")):
        check = (ROOT / "app" / "e2e" / name).read_text(encoding="utf-8")
        assert 0 < check.index("await ownHome(s)") < check.index(change)
