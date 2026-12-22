"""Freeze the backend with PyInstaller and put it where Tauri looks for its sidecar:
app/src-tauri/binaries/hpc-hub-backend-<target triple>[.exe].

    pip install -r packaging/requirements-backend.txt
    python packaging/build_backend.py

A release build installs packaging/locks/backend-<system>.txt instead (exact versions, packaging/lock_deps.py).
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "build" / "pyinstaller"
TAURI = ROOT / "app" / "src-tauri"
BINARIES = TAURI / "binaries"


def target() -> str:
    """Tauri names sidecars by the Rust target, so ask rustc for it."""
    out = subprocess.run(["rustc", "-vV"], capture_output=True, text=True, check=True).stdout
    return next(line.split(":", 1)[1].strip() for line in out.splitlines() if line.startswith("host:"))


def put(built: Path, dest: Path) -> None:
    """Copy built over dest in one step: a program that runs keeps its old file, and can't be written into."""
    part = dest.with_name(f".{dest.name}.new")
    try:
        shutil.copy2(built, part)
        os.replace(part, dest)
    except OSError:
        part.unlink(missing_ok=True)
        raise


def sync_built_apps(built: Path, name: str) -> list[Path]:
    """Put the new backend beside every app cargo built here: a plain `tauri build` without
    packaging/tauri.release.json doesn't copy it again, and the app would start the old one. One that can't be
    replaced (Windows, while it runs) is named, and the rest go on."""
    folder = TAURI / os.environ.get("CARGO_TARGET_DIR", "target")
    done = []
    for side in sorted(p for pattern in ("*/", "*/*/") for p in folder.glob(pattern + name)
                       if p.parent.name in ("release", "debug")):
        try:
            put(built, side)
            done.append(side)
        except OSError as e:
            print(f"{side} still has the old backend: {e}. Close the app and run this again.", file=sys.stderr)
    return done


def main() -> None:
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                    "--distpath", str(WORK / "dist"), "--workpath", str(WORK / "build"),
                    str(ROOT / "packaging" / "backend.spec")], check=True)
    exe = ".exe" if sys.platform == "win32" else ""
    BINARIES.mkdir(parents=True, exist_ok=True)
    built = WORK / "dist" / f"hpc-hub-backend{exe}"
    dest = BINARIES / f"hpc-hub-backend-{target()}{exe}"
    put(built, dest)
    sync_built_apps(built, built.name)
    print(dest)


if __name__ == "__main__":
    main()
