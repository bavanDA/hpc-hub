"""The fake cluster's workflow (.github/workflows/fake-cluster.yml, tests/cluster) runs pull request code, so it gets
no secret and no write permission, and publishes nothing. Read as text, like tests/test_workflow_secrets.py: CI's
test runs have no YAML library."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
FC = (WORKFLOWS / "fake-cluster.yml").read_text(encoding="utf-8")


def test_it_runs_on_pull_requests_that_touch_slurm_or_ssh_by_hand_and_nightly():
    on = FC[FC.index("\non:\n"):FC.index("\npermissions:")]
    assert "\n  pull_request:\n    paths:\n" in on and "\n  workflow_dispatch:\n" in on and "\n  schedule:\n" in on
    for path in ("hpc_hub/compute/**", "hpc_hub/connect/**", "hpc_hub/core/ssh.py", "tests/cluster/**",
                 ".github/workflows/fake-cluster.yml"):
        assert f'      - "{path}"\n' in on, path
    assert "pull_request_target" not in FC and "workflow_run" not in FC


def test_no_secret_no_write_and_nothing_published():
    assert "\npermissions:\n  contents: read\n" in FC
    assert ": write" not in FC and "id-token" not in FC and "secrets." not in FC
    assert "docker push" not in FC and "docker login" not in FC and "gh release" not in FC
    assert FC.count("persist-credentials: false") == FC.count("uses: actions/checkout@")


def test_actions_are_the_versions_the_other_workflows_use():
    others = {m for f in WORKFLOWS.glob("*.yml") if f.name != "fake-cluster.yml"
              for m in re.findall(r"uses: ([\w./-]+@[\w.-]+)", f.read_text(encoding="utf-8"))}
    # the cache's own restore and save steps are the same action as actions/cache, at its version
    mine = {re.sub(r"^actions/cache/(restore|save)@", "actions/cache@", m)
            for m in re.findall(r"uses: ([\w./-]+@[\w.-]+)", FC)}
    assert mine and mine <= others, mine - others


def test_the_cluster_tests_are_turned_on_and_the_image_is_cached_by_its_files():
    assert 'HPCHUB_FAKE_CLUSTER: "1"' in FC and "python -m pytest tests/cluster" in FC
    assert FC.count("key: fake-cluster-image-${{ hashFiles('tests/cluster/image/**') }}") == 2  # restore, save


def test_the_base_image_is_pinned_by_digest():
    dockerfile = (ROOT / "tests" / "cluster" / "image" / "Dockerfile").read_text(encoding="utf-8")
    froms = re.findall(r"^FROM (\S+)", dockerfile, re.M)
    assert froms and all(re.search(r":[\w.-]+@sha256:[0-9a-f]{64}$", f) for f in froms), froms
