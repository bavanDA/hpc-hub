"""The update key signs what every HPC Hub installs: no step that runs npm packages' code may see it, and only jobs
of the release environment (main only) get it."""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUILD = (ROOT / ".github" / "workflows" / "build.yml").read_text()


def steps(text: str) -> list[str]:
    return text.split("\n      - ")


def installers_job() -> str:
    return BUILD[BUILD.index("\n  installers:\n"):BUILD.index("\n  release:\n")]


def test_no_secret_is_set_for_the_whole_job():
    job = installers_job()
    head = job[:job.index("steps:")]
    assert "secrets." not in head.replace("secrets.TAURI_SIGNING_PRIVATE_KEY != ''", "").replace(
        "secrets.MACOS_SIGN_P12 != ''", "")


def test_the_key_is_only_in_the_tauri_build_step():
    with_key = [s for s in steps(installers_job()) if "secrets.TAURI_SIGNING_PRIVATE_KEY }}" in s]
    assert len(with_key) == 1 and with_key[0].startswith("run: npm run tauri:release")
    mac = [s for s in steps(installers_job()) if "secrets.MACOS_SIGN_P12 }}" in s]
    assert len(mac) == 1 and "Sign the Mac app" in mac[0]


def test_npm_runs_no_install_scripts_and_the_window_is_built_before_any_secret():
    job = installers_job()
    assert "npm ci --ignore-scripts" in job and "\n      - run: npm ci\n" not in job
    built = job.index("- run: npm run build")
    assert built < job.index("secrets.MACOS_SIGN_P12 }}") and built < job.index("secrets.TAURI_SIGNING_PRIVATE_KEY }}")
    assert "beforeBuildCommand: ''" in job  # tauri doesn't build the window again with the key there


def test_only_fsevents_needs_an_install_script():
    """--ignore-scripts is safe while no package the build uses needs one (fsevents is an optional macOS watcher)."""
    import json
    lock = json.loads((ROOT / "app" / "package-lock.json").read_text())
    scripts = [k for k, v in lock["packages"].items() if v.get("hasInstallScript")]
    assert scripts in ([], ["node_modules/fsevents"]), scripts


# --- the release environment ----------------------------------------------------------------------------------------
# The signing secrets live in the release environment, which only main can use (docs/releasing.md): a job may name one
# only if it enters that environment, and a release, a beta and a quick fix always do.

SIGNING = re.compile(r"secrets\.(TAURI_SIGNING_PRIVATE_KEY|MACOS_SIGN_P12)")  # and their _PASSWORD secrets
ALWAYS = "    environment: release\n"
RELEASES_AND_MAIN = ("    environment: ${{ (inputs.publish || inputs.beta || github.ref == 'refs/heads/main') "
                     "&& 'release' || inputs.dev && 'dev' || '' }}\n")


def jobs(workflow: Path) -> dict[str, str]:
    """Each job's text, by name: from its name line to the next line indented exactly two spaces."""
    text = workflow.read_text(encoding="utf-8")
    body = text[text.index("\njobs:\n") + len("\njobs:\n"):]
    starts = [m for m in re.finditer(r"^  ([A-Za-z0-9_-]+):\n", body, re.M)]
    return {m.group(1): body[m.start():starts[i + 1].start() if i + 1 < len(starts) else len(body)]
            for i, m in enumerate(starts)}


def test_signing_secrets_are_only_in_jobs_of_the_release_environment():
    found = {}
    for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        text = workflow.read_text(encoding="utf-8")
        before_jobs = text[:text.index("\njobs:\n")]
        assert not SIGNING.search(before_jobs), workflow.name  # never workflow-wide
        for name, job in jobs(workflow).items():
            if SIGNING.search(job):
                head = job[:job.index("    steps:\n")] if "    steps:\n" in job else job
                found[f"{workflow.name}:{name}"] = head
    assert set(found) == {"build.yml:installers", "quick-fix.yml:sign"}, sorted(found)
    assert RELEASES_AND_MAIN in found["build.yml:installers"]
    assert ALWAYS in found["quick-fix.yml:sign"]


def test_hpc_hub_dev_has_its_own_key_and_address():
    """A build of dev can't update the HPC Hub that users have: another key signs it, and it goes to another release."""
    import json
    conf = json.loads((ROOT / "app" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    key = re.search(r"\n          DEV_KEY: (\S+)\n", BUILD)[1]
    assert len(key) > 80 and key != conf["plugins"]["updater"]["pubkey"]
    assert "DEV_UPDATES: https://github.com/bavanDA/hpc-hub/releases/download/dev-build/latest.json\n" in BUILD
    first = next(s for s in steps(installers_job()) if s.startswith("name: HPC Hub Dev is built from dev"))
    assert ("inputs.publish || inputs.beta || github.ref != 'refs/heads/dev' || env.HAS_UPDATE_KEY != 'true'" in first
            and "exit 1" in first)
    dev = jobs(ROOT / ".github" / "workflows" / "build.yml")["dev-release"]
    assert "    if: inputs.dev\n    needs: installers\n" in dev and "secrets." not in dev
    assert set(re.findall(r"gh release \w+ (\S+)", dev)) == {"dev-build"}
    assert dev.index("upload dev-build out/*") < dev.index("upload dev-build latest.json")


def rewritten(tmp_path: Path, dev: str) -> tuple[dict, str]:
    """The app's settings and the later steps' environment after the step that makes it an app of its own."""
    import json
    import os
    import shutil
    import subprocess
    import textwrap
    step = next(s for s in steps(installers_job()) if s.startswith("name: A test build's own name"))
    values = {k: v for k, v in re.findall(r"^          (DEV_\w+): (\S+)$", step, re.M)}
    place = tmp_path / dev
    (place / "app" / "src-tauri").mkdir(parents=True)
    for name in ("tauri.conf.json", "tauri.macos.conf.json"):
        shutil.copy(ROOT / "app" / "src-tauri" / name, place / "app" / "src-tauri" / name)
    script = textwrap.dedent(step.split("        run: |\n")[1])
    env = os.environ | values | {"DEV": dev, "GITHUB_ENV": "env.txt", "RUNNER_OS": "macOS"}
    subprocess.run(["bash", "-e", "-c", script], cwd=place, env=env, check=True, timeout=60)
    return (json.loads((place / "app" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")),
            (place / "env.txt").read_text(encoding="utf-8"))


@pytest.mark.skipif(sys.platform == "win32", reason="the step runs in bash; Linux checks it")
def test_other_builds_than_mains_trust_only_the_dev_key(tmp_path):
    import json
    theirs = json.loads((ROOT / "app" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    for dev in ("true", "false"):
        conf, env = rewritten(tmp_path, dev)
        updater = conf["plugins"]["updater"]
        assert updater["pubkey"] != theirs["plugins"]["updater"]["pubkey"]
        assert updater["endpoints"] == ["https://github.com/bavanDA/hpc-hub/releases/download/dev-build/latest.json"]
        assert conf["identifier"] != theirs["identifier"] and conf["productName"] == "HPC Hub Dev"
        assert "VITE_TEST_APP=1\n" in env and ("VITE_DEV_UPDATES=1\n" in env) == (dev == "true")


def test_a_merge_into_dev_builds_all_three_systems_for_hpc_hub_dev():
    text = (ROOT / ".github" / "workflows" / "dev-app.yml").read_text(encoding="utf-8")
    assert "    branches: [dev]\n" in text and "pull_request" not in text.split("\njobs:")[0]
    assert "build.yml --ref dev -f dev=true -f linux=true -f windows=true -f macos=true" in text
    assert "${{" not in text.split("        run: |\n")[1]  # the commit's message comes in as a variable


def test_publishing_jobs_need_the_jobs_that_entered_the_environment():
    """A release or beta publishes only after the installers ran in the release environment; a quick fix publishes
    from its signing job, which is always in it."""
    release = jobs(ROOT / ".github" / "workflows" / "build.yml")["release"]
    assert "needs: [installers, tests]" in release and "    if: inputs.publish || inputs.beta\n" in release
    sign = jobs(ROOT / ".github" / "workflows" / "quick-fix.yml")["sign"]
    assert "gh release upload beta" in sign
