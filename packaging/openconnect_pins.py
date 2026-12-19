"""Pins for the openconnect the Windows and macOS apps ship (packaging/fetch_openconnect_*.sh): every package its
files come from (and, on Windows, the compiler that builds it), at exact versions with their SHA-256. A new version
of any of them comes in only through a reviewed change to a lock, never because a repository moved on.

    python packaging/openconnect_pins.py lock windows   packaging/vpn/openconnect-windows.lock, from MSYS2's UCRT64
                                                        repository: the packages and everything they need (zstd)
    python packaging/openconnect_pins.py lock macos     packaging/vpn/openconnect-macos.lock, from Homebrew's API:
                                                        the formulae and everything they need, for MACOS_TAG
    python3 packaging/openconnect_pins.py check-brew LOCK TAG < brew-info.json
                                                        (fetch_openconnect_macos.sh) exits 1 unless every locked
                                                        formula is installed at its locked version, poured from the
                                                        bottle with its locked SHA-256, and needs only locked ones

Windows installs the locked files themselves (fetch_openconnect_msys2_pins.sh): MSYS2 keeps old packages, so the
lock stays good. Homebrew installs only its current bottles, so macOS checks instead: Homebrew checks each bottle
against the SHA-256 in its signed API, and the check here holds that SHA-256 to the locked one. When a formula moves
on, the macOS build fails until the lock is made again and reviewed.
"""

import io
import json
import re
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOWS_LOCK = ROOT / "packaging" / "vpn" / "openconnect-windows.lock"
MACOS_LOCK = ROOT / "packaging" / "vpn" / "openconnect-macos.lock"
MSYS2_REPO = "https://repo.msys2.org/mingw/ucrt64"
MSYS2_PREFIX = "mingw-w64-ucrt-x86_64-"
# what fetch_openconnect_windows.sh builds with, and the libraries openconnect links
MSYS2_ROOTS = ("gcc", "binutils", "pkgconf", "gnutls", "libxml2", "zlib", "lz4")
# a virtual package several provide: the one MSYS2's gcc itself needs
MSYS2_PREFER = {"cc-libs": "gcc-libs"}
BREW_API = "https://formulae.brew.sh/api/formula"
# openconnect and its libraries ship; dylibbundler rewrites them; ca-certificates' cert.pem ships
BREW_ROOTS = ("openconnect", "dylibbundler", "ca-certificates")
MACOS_TAG = "arm64_sequoia"  # build.yml's macos-15 runner (Apple silicon)
SHA = re.compile(r"[0-9a-f]{64}")
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+~-]*\.pkg\.tar\.(zst|xz)")  # ~ stands for an epoch's :


def read_lock(path: Path) -> list[list[str]]:
    """The lock's lines, split on spaces; # starts a comment."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            rows.append(line.split())
    return rows


# --- Windows: MSYS2 ---------------------------------------------------------------------------------------------

def parse_db(data: bytes) -> dict[str, dict]:
    """A pacman repository database (the tar of <name>-<version>/desc files) -> {name: {version, filename, sha256,
    depends, provides}}, names without MSYS2_PREFIX's arch part removed."""
    out = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar:
            if not member.name.endswith("/desc"):
                continue
            fields, key = {}, ""
            for line in tar.extractfile(member).read().decode("utf-8").splitlines():
                if line.startswith("%") and line.endswith("%"):
                    key = line.strip("%")
                    fields[key] = []
                elif line and key:
                    fields[key].append(line)
            name = fields["NAME"][0]
            out[name] = {"version": fields["VERSION"][0], "filename": fields["FILENAME"][0],
                         "sha256": fields["SHA256SUM"][0], "depends": fields.get("DEPENDS", []),
                         "provides": fields.get("PROVIDES", [])}
    return out


def bare(dep: str) -> str:
    """A dependency without its version: foo>=1.2 -> foo."""
    return re.split(r"[<>=]", dep, maxsplit=1)[0]


def closure(db: dict[str, dict], roots: list[str], prefer: dict[str, str]) -> list[str]:
    """Every package the roots need, a virtual one resolved to a package that provides it (prefer's choice when
    none of the others do)."""
    providers: dict[str, list[str]] = {}
    for name, p in db.items():
        for v in p["provides"]:
            providers.setdefault(bare(v), []).append(name)
    picked, todo, virtual = set(), list(roots), set()
    while todo:
        name = todo.pop()
        if name in picked:
            continue
        if name not in db:
            if name not in providers:
                raise SystemExit(f"nothing in the repository is or provides {name}")
            virtual.add(name)
            continue
        picked.add(name)
        todo += [bare(d) for d in db[name]["depends"]]
    while virtual:
        v = virtual.pop()
        if any(n in picked for n in providers[v]):
            continue
        choice = prefer.get(v.removeprefix(MSYS2_PREFIX))
        if not choice or MSYS2_PREFIX + choice not in providers[v]:
            raise SystemExit(f"{v} is provided by {providers[v]}: say which in MSYS2_PREFER")
        found = closure(db, [MSYS2_PREFIX + choice], prefer)
        picked |= set(found)
    return sorted(picked)


def windows_lock(db: dict[str, dict]) -> str:
    names = closure(db, [MSYS2_PREFIX + r for r in MSYS2_ROOTS], MSYS2_PREFER)
    rows = [f"{n} {db[n]['version']} {db[n]['filename']} {db[n]['sha256']}" for n in names]
    return ("# The MSYS2 UCRT64 packages fetch_openconnect_windows.sh installs: name, version, file in\n"
            f"# {MSYS2_REPO}/, SHA-256. Made by python packaging/openconnect_pins.py lock windows from\n"
            f"# {', '.join(MSYS2_ROOTS)} and all they need. Don't edit: run it.\n" + "\n".join(rows) + "\n")


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310 (fixed https addresses)
        return r.read()


def lock_windows() -> None:
    raw = fetch(f"{MSYS2_REPO}/ucrt64.db")
    tar = subprocess.run(["zstd", "-dc"], input=raw, capture_output=True, check=True).stdout
    WINDOWS_LOCK.write_text(windows_lock(parse_db(tar)), encoding="utf-8", newline="\n")


# --- macOS: Homebrew --------------------------------------------------------------------------------------------

def pkg_version(f: dict) -> str:
    """Homebrew's version of a formula with its revision, as its keg folder is named: 3.8.9_1."""
    v = f["versions"]["stable"]
    return f"{v}_{f['revision']}" if f.get("revision") else v


def bottle_sha(f: dict, tag: str) -> str:
    files = ((f.get("bottle") or {}).get("stable") or {}).get("files") or {}
    return (files.get(tag) or files.get("all") or {}).get("sha256", "")


def macos_lock(formulae: dict[str, dict], tag: str) -> str:
    rows = []
    for name in sorted(formulae):
        sha = bottle_sha(formulae[name], tag)
        if not SHA.fullmatch(sha):
            raise SystemExit(f"{name} has no {tag} bottle")
        rows.append(f"{name} {pkg_version(formulae[name])} {sha}")
    return ("# The Homebrew formulae fetch_openconnect_macos.sh installs: name, version, SHA-256 of its\n"
            f"# {tag} bottle. Made by python packaging/openconnect_pins.py lock macos from\n"
            f"# {', '.join(BREW_ROOTS)} and all they need. Don't edit: run it.\n" + "\n".join(rows) + "\n")


def brew_closure(get) -> dict[str, dict]:
    found, todo = {}, list(BREW_ROOTS)
    while todo:
        name = todo.pop()
        if name not in found:
            found[name] = get(name)
            todo += found[name].get("dependencies") or []
    return found


def lock_macos() -> None:
    formulae = brew_closure(lambda name: json.loads(fetch(f"{BREW_API}/{name}.json")))
    MACOS_LOCK.write_text(macos_lock(formulae, MACOS_TAG), encoding="utf-8", newline="\n")


def check_brew(lock: list[list[str]], info: dict, tag: str) -> list[str]:
    """What is wrong (nothing: []) with what `brew info --json=v2 <the locked formulae>` says, against the lock."""
    pins = {}
    for row in lock:
        if len(row) != 3 or not SHA.fullmatch(row[2]):
            return [f"a lock line is not 'formula version sha256': {' '.join(row)}"]
        pins[row[0]] = (row[1], row[2])
    got = {f["name"]: f for f in info.get("formulae") or []}
    wrong = []
    for name, (version, sha) in sorted(pins.items()):
        f = got.get(name)
        if not f:
            wrong.append(f"{name}: Homebrew says nothing about it")
            continue
        kegs = [k for k in f.get("installed") or [] if k.get("version") == version]
        if not kegs:
            have = ", ".join(k.get("version", "?") for k in f.get("installed") or []) or "nothing"
            wrong.append(f"{name}: installed is {have}, the lock says {version}")
        elif not all(k.get("poured_from_bottle") for k in kegs):
            wrong.append(f"{name} {version}: built here, not poured from the locked bottle")
        if pkg_version(f) != version:
            wrong.append(f"{name}: Homebrew's is {pkg_version(f)} now, the lock says {version}")
        elif bottle_sha(f, tag) != sha:
            said = bottle_sha(f, tag) or "missing"
            wrong.append(f"{name} {version}: its {tag} bottle is {said}, the lock says {sha}")
        wrong += [f"{name} needs {d}, which the lock does not pin" for d in f.get("dependencies") or []
                  if d not in pins]
    return wrong


def main(argv: list[str]) -> int:
    if argv == ["lock", "windows"]:
        lock_windows()
    elif argv == ["lock", "macos"]:
        lock_macos()
    elif argv[:1] == ["names"] and len(argv) == 2:
        sys.stdout.write("".join(f"{row[0]}\n" for row in read_lock(Path(argv[1]))))
    elif argv[:1] == ["check-brew"] and len(argv) == 3:
        wrong = check_brew(read_lock(Path(argv[1])), json.load(sys.stdin), argv[2])
        for w in wrong:
            sys.stderr.write(f"error: {w}\n")
        if wrong:
            sys.stderr.write(f"Not the locked openconnect: if the change is wanted, run python packaging/"
                             f"openconnect_pins.py lock macos and review {MACOS_LOCK.relative_to(ROOT)}.\n")
            return 1
    else:
        sys.stderr.write(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
