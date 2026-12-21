"""The record of what the frozen backend unpacks at each start: the sha256 of every data file and library, by where it
goes inside the unpacked folder (sys._MEIPASS). packaging/backend.spec writes it as the module hpc_hub_bundle_files,
which goes in the program's own archive (the PYZ, read from the program file and never unpacked), and
hpc_hub/core/bundled.py checks each file against it before it is read, loaded or run."""

import hashlib
from collections.abc import Callable, Iterable
from pathlib import Path

UNPACKED = ("DATA", "ZIPFILE", "BINARY", "EXTENSION")  # the TOC entries PyInstaller's onefile unpacks as files
MODULE = "hpc_hub_bundle_files"


def digests(toc: Iterable[tuple[str, str, str]], processed: Callable[[str, str, str], str]) -> dict[str, str]:
    """{where it goes, with /: sha256} for the TOC's files. processed(dest, src, typecode) is the file the build packs
    for a library (macOS: PyInstaller rewrites and signs each one), src for any other."""
    files = {}
    for dest, src, kind in toc:
        if kind not in UNPACKED:
            continue
        if kind in ("BINARY", "EXTENSION"):
            src = processed(dest, src, kind)
        files[dest.replace("\\", "/")] = hashlib.sha256(Path(src).read_bytes()).hexdigest()
    return files


def write(files: dict[str, str], folder: Path) -> Path:
    """The record as a module in folder: FILES = {...}."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{MODULE}.py"
    lines = [f"{name!r}: {digest!r}," for name, digest in sorted(files.items())]
    path.write_text('"""Made by packaging/bundle_files.py at build time."""\n\nFILES = {\n'
                    + "".join(f"    {line}\n" for line in lines) + "}\n", encoding="utf-8")
    return path


def processed_by_pyinstaller(dest: str, src: str, kind: str) -> str:
    """The library as the onefile EXE of backend.spec packs it (no strip, no UPX, no signing identity): PyInstaller's
    own processing, which changes it only on macOS, and keeps the result in its cache for the EXE to take."""
    from PyInstaller.building.utils import process_collected_binary

    return process_collected_binary(src, dest, use_strip=False, use_upx=False, upx_exclude=[], target_arch=None,
                                    codesign_identity=None, entitlements_file=None,
                                    strict_arch_validation=kind == "EXTENSION")
