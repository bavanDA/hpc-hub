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
    assert "if: (inputs.publish || inputs.dev) && !(inputs.linux && inputs.windows && inputs.macos)" in BUILD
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
    for name in ("icons", "icons-dev"):
        shutil.copytree(ROOT / "app" / "src-tauri" / name, place / "app" / "src-tauri" / name)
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
        assert "APPLE_SIGNING_IDENTITY=-\n" in env  # a Mac calls a download without any signature damaged
        logo = Path("app", "src-tauri", "icons", "icon.png")
        assert (tmp_path / dev / logo).read_bytes() == (ROOT / "app/src-tauri/icons-dev/icon.png").read_bytes()
        assert "VITE_TEST_APP=1\n" in env and ("VITE_DEV_UPDATES=1\n" in env) == (dev == "true")


GH = """#!/usr/bin/env bash
case "$2" in
  view) [ -e "$THERE" ] && cat "$THERE" ;;
  delete-asset) echo "$4" >> "$GONE"; [ -z "$REFUSE" ] ;;
  *) echo "$2 ${*:4}" >> "$DONE" ;;
esac
"""


def published(tmp_path: Path, there: list[str] | None, version: str, refuse: str = "") -> tuple[int, str, list[str]]:
    """The Publish step of HPC Hub Dev with a stand-in gh: its exit code, what it uploaded and what it deleted."""
    import os
    import subprocess
    import textwrap
    (tmp_path / "out").mkdir(parents=True)
    (tmp_path / "gh").write_text(GH)
    (tmp_path / "gh").chmod(0o755)
    for name in ("out/latest.json", "bundle", "notes.txt", "done", "gone"):
        (tmp_path / name).write_text("")
    if there is not None:
        (tmp_path / "there").write_text("".join(f"{x}\n" for x in there))
    step = next(s for s in steps(jobs(ROOT / ".github" / "workflows" / "build.yml")["dev-release"])
                if s.startswith("name: Publish"))
    env = os.environ | {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "V": version, "BUNDLE": "bundle",
                        "THERE": "there", "DONE": "done", "GONE": "gone", "REFUSE": refuse}
    got = subprocess.run(["bash", "-e", "-c", textwrap.dedent(step.split("        run: |\n")[1])], cwd=tmp_path,
                         env=env, timeout=60)
    return got.returncode, (tmp_path / "done").read_text(), (tmp_path / "gone").read_text().splitlines()


@pytest.mark.skipif(sys.platform == "win32", reason="the step runs in bash; Linux checks it")
def test_the_files_of_the_last_three_builds_of_hpc_hub_dev_stay(tmp_path):
    def files(*numbers):
        return ["latest.json", "HPC-Hub-Dev_linux_x86_64.AppImage"] + [
            f"HPC-Hub-Dev_0.2.11-dev.{n}_linux_x86_64.AppImage{end}" for n in numbers for end in ("", ".minisig")]
    assert published(tmp_path / "first", [], "0.2.11-dev.9")[::2] == (0, [])
    assert published(tmp_path / "three", files(9, 10, 11), "0.2.11-dev.11")[::2] == (0, [])
    for refuse in ("", "1"):  # a file that can't be deleted stays, and the build is published all the same
        code, done, gone = published(tmp_path / f"four{refuse}", files(100, 9, 10, 11), "0.2.11-dev.100", refuse)
        assert code == 0 and gone == files(9)[2:]
        assert done.splitlines()[1] == "upload latest.json --clobber"  # last of the uploads
    code, done, gone = published(tmp_path / "old", files(10, 11), "0.2.11-dev.9")  # an old run, started again
    assert code == 1 and not done and not gone
    code, done, gone = published(tmp_path / "silent", None, "0.2.11-dev.12")  # GitHub gives no answer
    assert code == 1 and not done and not gone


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


def test_hpc_hub_dev_has_a_logo_of_its_own_in_every_size():
    """Its build puts these in the place of the app's: a size that is missing would show the app's own logo."""
    icons = {x: {p.name: p.read_bytes() for p in (ROOT / "app" / "src-tauri" / x).iterdir()}
             for x in ("icons", "icons-dev")}
    assert icons["icons"].keys() == icons["icons-dev"].keys()
    for name, data in icons["icons"].items():
        dev = icons["icons-dev"][name]
        assert dev != data and dev[:4] == data[:4]
        if name.endswith(".png"):
            assert dev[16:24] == data[16:24], f"{name}: another size"
