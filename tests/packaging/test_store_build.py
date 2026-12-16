"""The Microsoft Store build (docs/microsoft-store.md): the Store installs every update, so this build never updates
itself, takes no quick fix, carries WebView2 in its installer and never goes out as a release or a beta."""

import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TAURI = ROOT / "app" / "src-tauri"
BUILD = (ROOT / ".github" / "workflows" / "build.yml").read_text()


def steps() -> list[str]:
    job = BUILD[BUILD.index("\n  installers:\n"):BUILD.index("\n  release:\n")]
    return job.split("\n      - ")


def step(name: str) -> str:
    found = [s for s in steps() if name in s]
    assert len(found) == 1, name
    return found[0]


def test_the_store_config_is_what_the_store_takes():
    conf = json.loads((TAURI / "tauri.microsoftstore.conf.json").read_text())
    main = json.loads((TAURI / "tauri.conf.json").read_text())
    assert conf["bundle"]["windows"]["webviewInstallMode"] == {"type": "offlineInstaller"}  # no download at install
    assert conf["bundle"]["targets"] == ["nsis"]  # the -setup.exe, silent with /S
    assert conf["bundle"]["createUpdaterArtifacts"] is False
    assert conf["bundle"]["publisher"] and conf["bundle"]["publisher"] != main["productName"]


def test_the_store_feature_is_off_unless_asked():
    cargo = tomllib.loads((TAURI / "Cargo.toml").read_text())
    assert cargo["features"]["store"] == []
    assert "store" not in cargo["features"].get("default", [])


def test_the_store_installer_is_built_without_the_update_key_and_never_published():
    store = step("name: The Microsoft Store installer")
    assert "if: inputs.store" in store
    assert "--features store --config src-tauri/tauri.microsoftstore.conf.json" in store
    assert "secrets." not in store
    assert "if: ${{ !inputs.store }}" in step("run: npm run tauri:release -- ${{ inputs.beta")
    assert "!inputs.store" in step("name: Make update files too")
    guard = step("name: A Store build is Windows alone and never published")
    assert "inputs.store && (inputs.publish || inputs.beta || inputs.linux || inputs.macos || !inputs.windows)" in guard
    assert "exit 1" in guard
    assert "name: hpc-hub-${{ inputs.store && 'store-' || '' }}${{ runner.os }}" in BUILD


def test_a_silent_install_asks_nothing():
    """The Store runs the installer with /S: the install hooks show no window and ask no question."""
    hooks = (TAURI / "windows" / "hooks.nsh").read_text()
    install = hooks[:hooks.index("!macro NSIS_HOOK_PREUNINSTALL")]
    for asks in ("MessageBox", "nsDialogs", "ExecShellWait", "runas"):
        assert asks not in install, asks
