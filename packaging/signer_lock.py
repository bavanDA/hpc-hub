"""The Quick fix workflow's signer: only the Tauri CLI, at the version and with the integrity hashes that
app/package-lock.json has. This writes a package.json and package-lock.json naming just it (and its per-system
binaries) into a folder, so `npm ci --ignore-scripts` there installs exactly those files or fails.

    python3 packaging/signer_lock.py app/package-lock.json "$RUNNER_TEMP/signer"
"""

import json
import sys
from pathlib import Path

CLI = "node_modules/@tauri-apps/cli"


def signer_lock(app_lock: dict) -> tuple[dict, dict]:
    packages = app_lock["packages"]
    version = packages[CLI]["version"]
    picked = {}
    for path, entry in packages.items():
        if path == CLI or path.startswith(CLI + "-"):
            if not entry.get("integrity") or not entry.get("resolved", "").startswith("https://registry.npmjs.org/"):
                raise SystemExit(f"{path} has no integrity hash from the npm registry in the lock")
            picked[path] = {k: v for k, v in entry.items() if k != "dev"}
    manifest = {"name": "hpc-hub-signer", "private": True, "dependencies": {"@tauri-apps/cli": version}}
    root = {"name": "hpc-hub-signer", "dependencies": {"@tauri-apps/cli": version}}
    lock = {"name": "hpc-hub-signer", "lockfileVersion": 3, "requires": True, "packages": {"": root, **picked}}
    return manifest, lock


def main(argv: list[str]) -> None:
    src, out = Path(argv[0]), Path(argv[1])
    manifest, lock = signer_lock(json.loads(src.read_text(encoding="utf-8")))
    out.mkdir(parents=True, exist_ok=True)
    (out / "package.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (out / "package-lock.json").write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    print(f"@tauri-apps/cli {manifest['dependencies']['@tauri-apps/cli']}")


if __name__ == "__main__":
    main(sys.argv[1:])
