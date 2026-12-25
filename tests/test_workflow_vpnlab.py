"""The VPN lab's workflow (.github/workflows/vpn-lab.yml) runs pull request code against made-up servers, so it gets
no secret and no write permission, publishes nothing, and only the step that adds the lab's names runs as root.
Read as text, like tests/test_workflow_secrets.py: CI's test runs have no YAML library."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
LAB = (WORKFLOWS / "vpn-lab.yml").read_text(encoding="utf-8")


def test_it_runs_on_pull_requests_that_touch_the_vpn_by_hand_and_nightly():
    on = LAB[LAB.index("\non:\n"):LAB.index("\npermissions:")]
    assert "\n  pull_request:\n    paths:\n" in on and "\n  workflow_dispatch:\n" in on and "\n  schedule:\n" in on
    for path in ("hpc_hub/connect/**", "tests/vpnlab/**", "mobile/vpn/**", ".github/workflows/vpn-lab.yml"):
        assert f'      - "{path}"\n' in on
    assert "pull_request_target" not in LAB and "workflow_run" not in LAB


def test_no_secret_no_write_and_nothing_published():
    assert "\npermissions:\n  contents: read\n" in LAB
    assert ": write" not in LAB and "id-token" not in LAB and "secrets." not in LAB
    assert "gh release" not in LAB and "attest" not in LAB and "docker push" not in LAB
    assert LAB.count("persist-credentials: false") == LAB.count("uses: actions/checkout@")


def test_root_only_adds_the_labs_names():
    sudo = [line.strip() for line in LAB.splitlines() if "sudo " in line and not line.strip().startswith("#")]
    assert sudo == ["run: python3 -m tests.vpnlab.lab hosts | sudo tee -a /etc/hosts"]


def test_actions_are_the_versions_the_other_workflows_use():
    others = {m for f in WORKFLOWS.glob("*.yml") if f.name != "vpn-lab.yml"
              for m in re.findall(r"uses: ([\w./-]+@[\w.-]+)", f.read_text(encoding="utf-8"))}
    mine = set(re.findall(r"uses: ([\w./-]+@[\w.-]+)", LAB))
    assert mine and mine <= others, mine - others


def test_the_lab_is_asked_for_so_missing_pieces_fail_instead_of_skipping():
    assert 'HPC_HUB_VPNLAB: "1"' in LAB and "python -m pytest tests/vpnlab" in LAB


def test_the_labs_image_starts_from_one_exact_version():
    dockerfile = (ROOT / "tests" / "vpnlab" / "image" / "Dockerfile").read_text(encoding="utf-8")
    froms = re.findall(r"^FROM (.+)$", dockerfile, re.M)
    assert froms and all(re.search(r":[\w.-]+@sha256:[0-9a-f]{64}$", f) for f in froms), froms
