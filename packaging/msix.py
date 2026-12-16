"""The folder of HPC Hub's Microsoft Store package (MSIX), from a Store build of the window (docs/microsoft-store.md):
what the Windows installer would put in the app's folder, plus AppxManifest.xml and the Store's logos. The Build
workflow then packs it with makeappx.exe.

    python packaging/msix.py <target/release folder> <out folder>
        [--name N] [--publisher P] [--publisher-display-name D]

Prints the package's version (X.Y.Z.0). Name, publisher and publisher display name are the three values Partner
Center shows under Product identity; the defaults make a package for testing only."""

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
TAURI = ROOT / "app" / "src-tauri"
TEMPLATE = Path(__file__).resolve().parent / "msix" / "AppxManifest.xml"
EXE = "hpc-hub.exe"  # the window's program in the package
BUILT = ("hpc-hub.exe", "HPC Hub.exe")  # as cargo names it (Cargo.toml), or as Tauri renames it (productName)
BACKEND = "hpc-hub-backend.exe"  # bundle.externalBin, next to the window's program
LOGOS = ("Square44x44Logo.png", "Square150x150Logo.png", "StoreLogo.png")
DESCRIPTION = "Work on your HPC clusters"
DEFAULTS = {"name": "HpcHub", "publisher": "CN=HPC Hub Test", "publisher_display_name": "HPC Hub Project"}


def version(conf: Path = TAURI / "tauri.conf.json") -> str:
    """tauri.conf.json's version as the four numbers a package takes; the fourth is 0 (the Store keeps it)."""
    v = json.loads(conf.read_text())["version"]
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", v)
    if not m:
        raise ValueError(f"a Store package needs a plain X.Y.Z version, not {v!r}")
    return ".".join([*m.groups(), "0"])


def check_identity(name: str, publisher: str, publisher_display_name: str) -> None:
    """What Partner Center and makeappx accept: a name of 3 to 50 letters, digits, dots and hyphens; a publisher
    that is a distinguished name (CN=...)."""
    if not re.fullmatch(r"[A-Za-z0-9.-]{3,50}", name):
        raise ValueError(f"package name {name!r}: 3 to 50 letters, digits, dots or hyphens")
    if not publisher.startswith("CN=") or len(publisher) > 8192:
        raise ValueError(f"publisher {publisher!r}: a distinguished name such as CN=...")
    if not publisher_display_name.strip():
        raise ValueError("publisher display name is empty")


def manifest(name: str, publisher: str, publisher_display_name: str, ver: str) -> str:
    """AppxManifest.xml with the identity filled in; every value XML-escaped (a publisher has quotes and commas)."""
    check_identity(name, publisher, publisher_display_name)
    attr = {'"': "&quot;"}
    return TEMPLATE.read_text().format(
        name=escape(name, attr), publisher=escape(publisher, attr), version=ver,
        publisher_display_name=escape(publisher_display_name), executable=EXE, description=escape(DESCRIPTION, attr))


def gather(release: Path, out: Path) -> list[str]:
    """Copy what the installer would install into out: the window's program, the backend, the top-level DLLs and the
    resources (vpn/). Returns the copied paths, relative to out. Stops when the window or the backend is missing."""
    window = next((release / n for n in BUILT if (release / n).is_file()), None)
    for path, found in ((release / EXE, window), (release / BACKEND, (release / BACKEND).is_file())):
        if not found:
            raise FileNotFoundError(f"{path} is missing: build the window first (the Store build)")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copy2(window, out / EXE)
    for f in [release / BACKEND, *sorted(release.glob("*.dll"))]:
        shutil.copy2(f, out / f.name)
    vpn = release / "vpn"
    if vpn.is_dir():  # tauri.windows.conf.json's resources; the VPN needs them, the rest of the app doesn't
        shutil.copytree(vpn, out / "vpn")
    assets = out / "Assets"
    assets.mkdir()
    for logo in LOGOS:
        shutil.copy2(TAURI / "icons" / logo, assets / logo)
    return sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("release", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--name", default=DEFAULTS["name"])
    ap.add_argument("--publisher", default=DEFAULTS["publisher"])
    ap.add_argument("--publisher-display-name", default=DEFAULTS["publisher_display_name"])
    a = ap.parse_args(argv)
    ver = version()
    text = manifest(a.name or DEFAULTS["name"], a.publisher or DEFAULTS["publisher"],
                    a.publisher_display_name or DEFAULTS["publisher_display_name"], ver)
    gather(a.release, a.out)
    (a.out / "AppxManifest.xml").write_text(text, encoding="utf-8")
    print(ver)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
