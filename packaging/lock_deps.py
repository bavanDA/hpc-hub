"""Pin the frozen backend's Python libraries. packaging/requirements-backend.txt is edited by hand and names ranges;
this turns it into one lock per system in packaging/locks/: exact versions with their hashes, every library they pull
in included, wheels only. The Build workflow installs the lock with pip install --require-hashes, so a build takes
these files and no others.

    python packaging/lock_deps.py              keep the pinned versions where the ranges still allow them
    python packaging/lock_deps.py --upgrade    take the newest versions the ranges allow

Needs uv (https://docs.astral.sh/uv/). Run it after every change to requirements-backend.txt:
tests/packaging/test_locks.py fails while a lock is behind it. A changed lock needs a new build, not a quick fix."""

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "packaging" / "requirements-backend.txt"
LOCKS = ROOT / "packaging" / "locks"
PYTHON = "3.12"  # the python-version of .github/workflows/build.yml
# the Build workflow's runners: ubuntu-22.04 (glibc 2.35), windows-latest (x64), macos-15 (Apple silicon)
PLATFORMS = {"linux": "x86_64-manylinux_2_35", "windows": "x86_64-pc-windows-msvc", "macos": "aarch64-apple-darwin"}
COMMAND = "python packaging/lock_deps.py"


def input_hash(path: Path = INPUT) -> str:
    """sha256 of the input with its line endings made \\n, so a Windows checkout gives the same."""
    text = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(text).hexdigest()


def header(system: str, digest: str) -> str:
    return (f"# The frozen backend's Python libraries on {system}, Python {PYTHON}. Made by {COMMAND}\n"
            f"# from packaging/requirements-backend.txt, sha256 {digest}. Don't edit: change that file and run it.\n")


def lock_path(system: str) -> Path:
    return LOCKS / f"backend-{system}.txt"


def main(argv: list[str]) -> None:
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv is needed: https://docs.astral.sh/uv/getting-started/installation/")
    LOCKS.mkdir(exist_ok=True)
    digest = input_hash()
    for system, platform in PLATFORMS.items():
        out = lock_path(system)
        # uv reads the old lock and keeps its versions unless --upgrade is passed through
        subprocess.run([uv, "pip", "compile", "--quiet", "--generate-hashes", "--only-binary", ":all:",
                        "--python-platform", platform, "--python-version", PYTHON, "--no-header",
                        str(INPUT.relative_to(ROOT)), "-o", str(out.relative_to(ROOT)), *argv],
                       cwd=ROOT, check=True)
        out.write_text(header(system, digest) + out.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        print(f"{out.relative_to(ROOT)}")


if __name__ == "__main__":
    main(sys.argv[1:])
