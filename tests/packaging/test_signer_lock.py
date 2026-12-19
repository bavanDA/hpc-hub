"""The Quick fix signer's lock (packaging/signer_lock.py): the Tauri CLI and its binaries, as app/package-lock.json
pins them, and nothing else."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("signer_lock", ROOT / "packaging" / "signer_lock.py")
signer_lock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(signer_lock)


def entry(name: str, **more) -> dict:
    return {"version": "2.1.0", "resolved": f"https://registry.npmjs.org/{name}/-/x-2.1.0.tgz",
            "integrity": "sha512-" + "a" * 86 + "==", "dev": True, **more}


def test_only_the_cli_and_its_binaries_with_their_hashes():
    app = {"packages": {"": {"devDependencies": {"@tauri-apps/cli": "^2.1.0"}},
                        "node_modules/@tauri-apps/cli": entry("@tauri-apps/cli"),
                        "node_modules/@tauri-apps/cli-linux-x64-gnu": entry("x", optional=True, os=["linux"]),
                        "node_modules/@tauri-apps/api": entry("@tauri-apps/api"),
                        "node_modules/react": entry("react")}}
    manifest, lock = signer_lock.signer_lock(app)
    assert manifest["dependencies"] == {"@tauri-apps/cli": "2.1.0"}  # exact, not the app's range
    assert sorted(lock["packages"]) == ["", "node_modules/@tauri-apps/cli",
                                       "node_modules/@tauri-apps/cli-linux-x64-gnu"]
    binary = lock["packages"]["node_modules/@tauri-apps/cli-linux-x64-gnu"]
    assert binary["integrity"].startswith("sha512-") and binary["os"] == ["linux"] and "dev" not in binary


def test_a_package_without_a_registry_hash_is_refused():
    for bad in ({"integrity": ""}, {"resolved": "https://example.com/cli.tgz"}):
        app = {"packages": {"node_modules/@tauri-apps/cli": {**entry("@tauri-apps/cli"), **bad}}}
        with pytest.raises(SystemExit):
            signer_lock.signer_lock(app)


def test_the_apps_own_lock_gives_the_signer_lock(tmp_path):
    signer_lock.main([str(ROOT / "app" / "package-lock.json"), str(tmp_path)])
    lock = json.loads((tmp_path / "package-lock.json").read_text(encoding="utf-8"))
    app = json.loads((ROOT / "app" / "package-lock.json").read_text(encoding="utf-8"))
    cli = "node_modules/@tauri-apps/cli"
    assert lock["packages"][cli]["integrity"] == app["packages"][cli]["integrity"]
    assert any(p.endswith("linux-x64-gnu") for p in lock["packages"])
