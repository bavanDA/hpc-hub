"""The files of a GitHub release from what the Build workflow made, and latest.json, which the app's updater reads
(github.com/<repo>/releases/latest/download/latest.json, see app/src-tauri/tauri.conf.json).

    python packaging/release.py <folder with the build's files> <out folder> <version> [notes file] [--beta | --dev]

A beta (--beta) goes to the rolling "beta" pre-release, read only by apps with Beta updates on; it may cover some
systems only, so the others simply see no beta. A build of dev (--dev) goes to the rolling "dev-build" pre-release, read
only by HPC Hub Dev. Its installers go along a second time without a version in their names, for links to the newest.

Each installer gets a plain name (HPC-Hub_<version>_<system>_<arch>.<ext>). An installer with a .sig next to it
(the update signature, made with the TAURI_SIGNING_PRIVATE_KEY secret) is offered as an update for its platform; its
signature goes into latest.json as it is, and next to the file as <file>.minisig, so anyone can check a download:
    minisign -Vm <file> -P <the public key in docs/releasing.md>
(Tauri's .sig is a minisign signature file in base64; the .minisig is that file. A .sig that isn't one goes along
unchanged as <file>.sig.) SHA256SUMS.txt lists the installers. The one-line installers go along: install.ps1 for
Windows, install.sh for macOS and Linux."""

import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

REPO = "bavanDA/hpc-hub"
NEEDED = ("linux-x86_64", "windows-x86_64", "darwin-aarch64")  # the systems every release must update
# (end of the built file's name, the release's name for it after the version, updater platform keys)
KINDS = [
    (".AppImage", "linux_x86_64.AppImage", ["linux-x86_64"]),
    (".deb", "linux_amd64.deb", ["linux-x86_64-deb"]),
    (".rpm", "linux_x86_64.rpm", ["linux-x86_64-rpm"]),
    ("-setup.exe", "windows_x64-setup.exe", ["windows-x86_64", "windows-x86_64-nsis"]),
    (".msi", "windows_x64.msi", ["windows-x86_64-msi"]),
    (".dmg", "macos_apple-silicon.dmg", []),  # installs by hand; the update is the .app.tar.gz
    (".app.tar.gz", "macos_apple-silicon.app.tar.gz", ["darwin-aarch64"]),
]


def as_minisign(signature: str) -> str | None:
    """The minisign signature file inside Tauri's base64 .sig (what minisign -V reads), or None if it isn't one."""
    try:
        text = base64.b64decode(signature, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    lines = text.splitlines()
    if len(lines) != 4 or not lines[0].startswith("untrusted comment:") or not lines[2].startswith("trusted comment:"):
        return None
    return "\n".join(lines) + "\n"


def collect(src: Path, out: Path, version: str, notes: str, date: str, beta: bool = False,
            commit: str | None = None, dev: bool = False) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    tag = "dev-build" if dev else "beta" if beta else f"v{version}"
    base = f"https://github.com/{REPO}/releases/download/{tag}"
    platforms, sums = {}, []
    for f in sorted(p for p in Path(src).rglob("*") if p.is_file() and not p.name.endswith(".sig")):
        kind = next((k for k in KINDS if f.name.endswith(k[0])), None)
        if not kind:
            continue
        name = f"HPC-Hub{'-Dev' if dev else ''}_{version}_{kind[1]}"
        shutil.copyfile(f, out / name)
        digest = hashlib.sha256(f.read_bytes()).hexdigest()
        sums.append(f"{digest}  {name}")
        if dev and not name.endswith(".tar.gz"):  # the updater's files keep their version: an offer fits its signature
            shutil.copyfile(f, out / f"HPC-Hub-Dev_{kind[1]}")
            sums.append(f"{digest}  HPC-Hub-Dev_{kind[1]}")
        sig = f.with_name(f.name + ".sig")
        if sig.exists():
            signature = sig.read_text().strip()
            for key in kind[2]:
                platforms[key] = {"url": f"{base}/{name}", "signature": signature}
            # the same signature as a release file of its own (OpenSSF Scorecard's Signed releases check looks
            # for one), never one made up: only a file the build signed gets it
            minisig = as_minisign(signature)
            if minisig:
                (out / f"{name}.minisig").write_text(minisig, newline="\n")
            else:
                (out / f"{name}.sig").write_text(signature + "\n", newline="\n")
    if not platforms:
        raise SystemExit("There are no update signatures: is the TAURI_SIGNING_PRIVATE_KEY secret set?")
    missing = [p for p in NEEDED if p not in platforms]
    # a partial latest.json gives those users updater errors: every system, or no release
    if missing and not beta:
        raise SystemExit(f"No signed update for {', '.join(missing)}: build every system before publishing.")
    latest = {"version": version, "notes": notes, "pub_date": date, "platforms": platforms}
    (out / "latest.json").write_text(json.dumps(latest, indent=2) + "\n")
    # the one-line installers: irm .../install.ps1 | iex on Windows, curl -fsSL .../install.sh | sh on macOS and
    # Linux (they check the installers against SHA256SUMS.txt, so they aren't in that list themselves)
    # install-engine.sh is the server engine's, for Linux.
    # The beta's copies install the beta: irm .../releases/download/beta/install.ps1 | iex
    # HPC Hub Dev has none: they install HPC Hub
    for script, plain, beta_line in () if dev else (("install.ps1", "$beta = [bool]$env:HPCHUB_BETA", "$beta = $true"),
                                     ("install.sh", "beta=${HPCHUB_BETA:-}", "beta=1"),
                                     ("install-engine.sh", "beta=${HPCHUB_BETA:-}", "beta=1")):
        text = Path(__file__).with_name(script).read_text(encoding="utf-8")
        if plain not in text:
            raise SystemExit(f"{script} has no line {plain!r} to turn into the beta's")
        (out / script).write_text(text.replace(plain, beta_line) if beta else text, encoding="utf-8", newline="")
    (out / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n")
    if commit is not None:
        # the commit it was built from, in the release itself (attested with the rest): a tag can be moved, and the
        # beta tag stays behind when GitHub refuses to move it, so the Quick fix workflow compares with this
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise SystemExit(f"Not a commit: {commit!r}")
        (out / "source.json").write_text(json.dumps({"version": version, "commit": commit}) + "\n")
    return latest


if __name__ == "__main__":
    beta, dev = "--beta" in sys.argv, "--dev" in sys.argv
    args = [a for a in sys.argv[1:] if a not in ("--beta", "--dev")]
    src, out, version = Path(args[0]), Path(args[1]), args[2]
    notes = Path(args[3]).read_text().strip() if len(args) > 3 else ""
    collect(src, out, version, notes, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), beta=beta, dev=dev,
            commit=os.environ.get("GITHUB_SHA"))  # set in every workflow run
