"""The People server workflow (.github/workflows/people-server.yml, tests/people) runs pull request code, so it gets no
secret and no write permission, and publishes nothing; and its tests only ever reach a server on this computer. Read
as text, like tests/test_workflow_fake_cluster.py."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
PS = (WORKFLOWS / "people-server.yml").read_text(encoding="utf-8")
PEOPLE = ROOT / "tests" / "people"


def test_it_runs_on_pull_requests_that_touch_people():
    on = PS[PS.index("\non:\n"):PS.index("\npermissions:")]
    for path in ("hpc_hub/core/people*.py", "hpc_hub/api/methods/people.py", "tests/people/**",
                 ".github/workflows/people-server.yml"):
        assert f'      - "{path}"\n' in on, path
    assert "pull_request_target" not in PS and "workflow_run" not in PS


def test_no_secret_no_write_and_nothing_published():
    assert "\npermissions:\n  contents: read\n" in PS
    assert ": write" not in PS and "id-token" not in PS and "secrets." not in PS
    assert "docker push" not in PS and "docker login" not in PS
    assert PS.count("persist-credentials: false") == PS.count("uses: actions/checkout@")


def test_actions_are_the_versions_the_other_workflows_use():
    others = {m for f in WORKFLOWS.glob("*.yml") if f.name != "people-server.yml"
              for m in re.findall(r"uses: ([\w./-]+@[\w.-]+)", f.read_text(encoding="utf-8"))}
    mine = set(re.findall(r"uses: ([\w./-]+@[\w.-]+)", PS))
    assert mine and mine <= others, mine - others


def test_every_system_is_tested_and_its_image_is_pinned_by_digest():
    dockerfile = (PEOPLE / "image" / "Dockerfile").read_text(encoding="utf-8")
    froms = re.findall(r"^FROM (\S+) AS (\w+)$", dockerfile, re.M)
    assert all(re.search(r":[\w.-]+@sha256:[0-9a-f]{64}$", image) for image, _ in froms), froms
    systems = re.search(r"system: \[([\w, ]+)\]", PS)[1].split(", ")
    assert [name for _, name in froms] == systems == ["debian", "ubuntu", "fedora"]


def test_the_server_is_only_on_this_computer():
    server = (PEOPLE / "server.py").read_text(encoding="utf-8")
    fixtures = (PEOPLE / "conftest.py").read_text(encoding="utf-8")
    window = (ROOT / "app" / "e2e" / "people.mjs").read_text(encoding="utf-8")
    assert 'LOCAL = "127.0.0.1"' in server and "assert self.host == LOCAL" in server
    assert 'f"{srv.LOCAL}::22"' in fixtures and "assert address == srv.LOCAL" in fixtures
    assert "assert server.host == srv.LOCAL" in fixtures
    assert "const HOST = '127.0.0.1'" in window
    assert 0 < window.index("assert.equal(address, HOST") < window.index("await ownHome(s)")
