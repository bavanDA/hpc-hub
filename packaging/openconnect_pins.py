"""Pins for the openconnect the Windows and macOS apps ship (packaging/fetch_openconnect_*.sh): every package its
files come from, and the tools that build it, at exact versions with their SHA-256. A new version of any of them comes
in only through a reviewed change to a lock, never because a repository moved on.

    python packaging/openconnect_pins.py lock windows   packaging/vpn/openconnect-windows.lock: MSYS2's UCRT64 packages
                                                        (the compiler and libraries) and its msys tools (make, patch,
                                                        ...) with all they need, as files with their SHA-256; what
                                                        setup-msys2's pinned base install already has, by version
    python packaging/openconnect_pins.py lock macos     packaging/vpn/openconnect-macos.json: Homebrew's bottles of
                                                        the formulae and all they need, for MACOS_TAG, by SHA-256, and
                                                        the Mozilla CA bundle curl.se extracts, by date and SHA-256
    python packaging/openconnect_pins.py verify         every locked file can still be fetched (from each mirror) and
                                                        has its SHA-256; exits 1 if one can't
    python packaging/openconnect_pins.py outdated       what the repositories have newer than the locks (exits 1)
    python3 packaging/openconnect_pins.py bottles LOCK  (fetch_openconnect_bottles.sh) formula version sha256 name-on-
                                                        ghcr.io, a line each, every field checked
    python3 packaging/openconnect_pins.py check-bottle FILE FORMULA VERSION     (fetch_openconnect_bottles.sh)
                                                        exits 1 unless the bottle holds only FORMULA/VERSION/, its
                                                        links pointing inside it
    python3 packaging/openconnect_pins.py package LOCK FORMULA     a bundled library's PACKAGE.txt
    python3 packaging/openconnect_pins.py ca LOCK       the CA bundle's URL and SHA-256

Nothing is taken from what a repository lists today: MSYS2 keeps old packages, and Homebrew's bottles are
content-addressed blobs on ghcr.io, fetched by their SHA-256 without running Homebrew. A lock only goes stale in
that the repositories have newer versions: the openconnect workflow (.github/workflows/openconnect.yml) says so
every week.
"""

from __future__ import annotations

import hashlib
import io
import json
import posixpath
import re
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOWS_LOCK = ROOT / "packaging" / "vpn" / "openconnect-windows.lock"
MACOS_LOCK = ROOT / "packaging" / "vpn" / "openconnect-macos.json"
# MSYS2's main repository first, then a mirror: a file from either must have the locked SHA-256
# (fetch_openconnect_msys2_pins.sh has the same list)
MSYS2_MIRRORS = ("https://repo.msys2.org", "https://mirrors.dotsrc.org/msys2")
MINGW_PATH, MSYS_PATH = "mingw/ucrt64", "msys/x86_64"
MSYS2_PREFIX = "mingw-w64-ucrt-x86_64-"
# what fetch_openconnect_windows.sh builds with, and the libraries openconnect links
MSYS2_ROOTS = ("gcc", "binutils", "pkgconf", "gnutls", "libxml2", "zlib", "lz4")
# the msys tools it runs: files, or held at the base install's version (curl; sed, tar, ... come with the installer)
MSYS2_TOOLS = ("make", "diffutils", "patch", "unzip", "curl")
# a virtual package several provide: the one MSYS2's gcc itself needs
MSYS2_PREFER = {MSYS2_PREFIX + "cc-libs": MSYS2_PREFIX + "gcc-libs"}
# the MSYS2 installer build.yml's msys2/setup-msys2 (v2.35.0, pinned by commit) unpacks, update: false: its
# packages are there before anything here runs
MSYS2_BASE = "2026-12-16"
MSYS2_BASE_LIST = (f"https://github.com/msys2/msys2-installer/releases/download/{MSYS2_BASE}/"
                   f"msys2-base-x86_64-{MSYS2_BASE.replace('-', '')}.packages.txt")
BREW_API = "https://formulae.brew.sh/api/formula"
GHCR = "https://ghcr.io/v2/homebrew/core"
# openconnect and its libraries ship; dylibbundler rewrites them
BREW_ROOTS = ("openconnect", "dylibbundler")
MACOS_TAG = "arm64_sequoia"  # build.yml's macos-15 runner (Apple silicon)
CA_LATEST = "https://curl.se/ca/cacert.pem"
CA_URL = re.compile(r"https://curl\.se/ca/cacert-\d{4}-\d{2}-\d{2}\.pem")
SHA = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[a-z0-9][a-z0-9@+._-]*")
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+~-]*")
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
    depends, provides}}."""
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


def closure(db: dict[str, dict], roots: list[str] | tuple[str, ...], prefer: dict[str, str],
            base: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    """Every package the roots need, as (from the repository, already in the base install). A virtual one resolves
    to the package that provides it: one already taken or in base, the only one, or prefer's choice. What base has
    stays as it is, so what it needs is not followed."""
    base = base or {}
    providers: dict[str, list[str]] = {}
    for name, p in db.items():
        for v in p["provides"]:
            providers.setdefault(bare(v), []).append(name)
    picked, kept, todo, virtual = set(), set(), list(roots), set()
    while todo:
        name = todo.pop()
        if name in picked or name in kept:
            continue
        if name in base:
            kept.add(name)
        elif name in db:
            picked.add(name)
            todo += [bare(d) for d in db[name]["depends"]]
        elif name in providers:
            virtual.add(name)
        else:
            raise SystemExit(f"nothing in the repository is or provides {name}")
    while virtual:
        v = virtual.pop()
        have = [n for n in providers[v] if n in picked or n in kept]
        if have:
            continue
        there = [n for n in providers[v] if n in base]
        if there:
            kept.add(there[0])
            continue
        choice = providers[v][0] if len(providers[v]) == 1 else prefer.get(v)
        if choice not in providers[v]:
            raise SystemExit(f"{v} is provided by {providers[v]}: say which in MSYS2_PREFER")
        files, more = closure(db, [choice], prefer, base)
        picked |= set(files)
        kept |= set(more)
    return sorted(picked), sorted(kept)


def windows_lock(mingw: dict[str, dict], msys: dict[str, dict], base: dict[str, str],
                 mingw_roots=tuple(MSYS2_PREFIX + r for r in MSYS2_ROOTS), msys_roots=MSYS2_TOOLS) -> str:
    rows, held = [], set()
    for db, roots in ((mingw, mingw_roots), (msys, msys_roots)):
        files, kept = closure(db, roots, MSYS2_PREFER, base)
        rows += [f"{n} {db[n]['version']} {db[n]['filename']} {db[n]['sha256']}" for n in files]
        held |= set(kept)
    rows += [f"{n} {base[n]} base" for n in sorted(held)]
    return ("# What fetch_openconnect_windows.sh builds with. Each MSYS2 package it installs: name, version, file,\n"
            f"# SHA-256 (the file is in {MINGW_PATH}/ or {MSYS_PATH}/ of each mirror). Each they need that the base\n"
            f"# install of MSYS2 {MSYS2_BASE} has: name, version, base. Made by python packaging/openconnect_pins.py\n"
            f"# lock windows from {', '.join(MSYS2_ROOTS)}; {', '.join(MSYS2_TOOLS)}; and all they need.\n"
            "# Don't edit: run it.\n" + "\n".join(rows) + "\n")


def fetch(url: str, headers: dict | None = None) -> bytes:
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=headers or {})
            with urllib.request.urlopen(req, timeout=300) as r:  # noqa: S310 (fixed https addresses)
                return r.read()
        except OSError:
            if attempt == 2:
                raise
            time.sleep(5)
    raise AssertionError


def msys2_db(path: str, name: str) -> dict[str, dict]:
    raw = fetch(f"{MSYS2_MIRRORS[0]}/{path}/{name}.db")
    return parse_db(subprocess.run(["zstd", "-dc"], input=raw, capture_output=True, check=True).stdout)


def msys2_base() -> dict[str, str]:
    return dict(line.split()[:2] for line in fetch(MSYS2_BASE_LIST).decode().splitlines() if line.strip())


def lock_windows() -> None:
    lock = windows_lock(msys2_db(MINGW_PATH, "ucrt64"), msys2_db(MSYS_PATH, "msys"), msys2_base())
    WINDOWS_LOCK.write_text(lock, encoding="utf-8", newline="\n")


def msys2_url(mirror: str, file: str) -> str:
    return f"{mirror}/{MINGW_PATH if file.startswith(MSYS2_PREFIX) else MSYS_PATH}/{file}"


# --- macOS: Homebrew's bottles, and the CA bundle ---------------------------------------------------------------

def pkg_version(f: dict) -> str:
    """Homebrew's version of a formula with its revision, as its keg folder is named: 3.8.9_1."""
    v = f["versions"]["stable"]
    return f"{v}_{f['revision']}" if f.get("revision") else v


def bottle_sha(f: dict, tag: str) -> str:
    files = ((f.get("bottle") or {}).get("stable") or {}).get("files") or {}
    return (files.get(tag) or files.get("all") or {}).get("sha256", "")


def ghcr_name(formula: str) -> str:
    """The formula's repository on ghcr.io, as Homebrew names it."""
    return formula.replace("@", "/").replace("+", "x")


def brew_closure(get) -> dict[str, dict]:
    found, todo = {}, list(BREW_ROOTS)
    while todo:
        name = todo.pop()
        if name not in found:
            found[name] = get(name)
            todo += found[name].get("dependencies") or []
    return found


def macos_lock(formulae: dict[str, dict], tag: str, ca: dict) -> dict:
    locked = {}
    for name in sorted(formulae):
        f = formulae[name]
        sha = bottle_sha(f, tag)
        if not SHA.fullmatch(sha):
            raise SystemExit(f"{name} has no {tag} bottle")
        locked[name] = {"version": pkg_version(f), "sha256": sha, "license": f.get("license") or "",
                        "homepage": f.get("homepage") or "", "dependencies": sorted(f.get("dependencies") or [])}
    return {"_": f"The Homebrew bottles fetch_openconnect_macos.sh unpacks ({tag}, by SHA-256 from {GHCR}), and "
                 "the CA bundle it ships. Made by python packaging/openconnect_pins.py lock macos from "
                 f"{', '.join(BREW_ROOTS)} and all they need. Don't edit: run it.",
            "tag": tag, "ca_bundle": ca, "formulae": locked}


def ca_bundle() -> dict:
    """curl.se's extract of Mozilla's CA list as of now, by the dated name it keeps it under, and its SHA-256."""
    latest = fetch(CA_LATEST)
    m = re.search(rb"as of: \w{3} (\w{3}) +(\d+) [\d:]+ (\d{4}) GMT", latest)
    if not m:
        raise SystemExit(f"{CA_LATEST} says no date")
    day = time.strptime(b" ".join(m.groups()).decode(), "%b %d %Y")
    url = f"https://curl.se/ca/cacert-{time.strftime('%Y-%m-%d', day)}.pem"
    sha = hashlib.sha256(fetch(url)).hexdigest()
    if sha != hashlib.sha256(latest).hexdigest():
        raise SystemExit(f"{url} is not {CA_LATEST}: try again")
    return {"url": url, "sha256": sha}


def lock_macos() -> None:
    formulae = brew_closure(lambda name: json.loads(fetch(f"{BREW_API}/{name}.json")))
    lock = macos_lock(formulae, MACOS_TAG, ca_bundle())
    MACOS_LOCK.write_text(json.dumps(lock, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def read_macos(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def bottles(lock: dict) -> list[tuple[str, str, str, str]]:
    """(formula, version, sha256, name on ghcr.io) of each locked bottle; SystemExit on anything that is not plainly
    one, as each goes into a URL and a path."""
    out = []
    for name, f in sorted((lock.get("formulae") or {}).items()):
        version, sha = f.get("version", ""), f.get("sha256", "")
        if not (NAME.fullmatch(name) and VERSION.fullmatch(version) and SHA.fullmatch(sha)):
            raise SystemExit(f"error: not a formula, version and SHA-256: {name!r} {version!r} {sha!r}")
        out.append((name, version, sha, ghcr_name(name)))
    if not out:
        raise SystemExit("error: the lock pins no bottle")
    return out


def ca(lock: dict) -> tuple[str, str]:
    c = lock.get("ca_bundle") or {}
    if not (CA_URL.fullmatch(c.get("url", "")) and SHA.fullmatch(c.get("sha256", ""))):
        raise SystemExit(f"error: the CA bundle is not a dated curl.se one with its SHA-256: {c}")
    return c["url"], c["sha256"]


def _leading_ups(target: str) -> int:
    """How many of a link target's first parts are .. (or .)."""
    n = 0
    for part in target.split("/"):
        if part not in ("..", "."):
            break
        n += 1
    return n


def check_bottle(path: Path, name: str, version: str) -> list[str]:
    """What is wrong (nothing: []) with a bottle's .tar.gz before it is unpacked: everything in it is a file, folder
    or link under <name>/<version>/, every link (symbolic or hard) points inside it, and nothing is setuid or setgid."""
    keg = f"{name}/{version}"
    try:
        with tarfile.open(path, "r:gz") as tar:
            members = tar.getmembers()
    except (OSError, tarfile.TarError) as e:
        return [f"{name} {version}: the bottle is not a .tar.gz ({e})"]
    wrong = []
    if not any(m.name.startswith(keg + "/") for m in members):
        return [f"{name}'s bottle holds no {keg}"]
    # without case, as a Mac's disk sees names
    links = {posixpath.normpath(m.name).casefold() for m in members if m.issym()}

    def through_link(path: str, last: bool) -> bool:
        """Whether a folder on the way to path, or with last path itself, is a symbolic link."""
        steps = posixpath.normpath(path).casefold().split("/")
        return any("/".join(steps[:i]) in links for i in range(1, len(steps) + last))

    for m in members:
        where = posixpath.normpath(m.name)
        if m.name.startswith("/") or ".." in m.name.split("/") or not (where == keg or where.startswith(keg + "/")
                                                                       or (where == name and m.isdir())):
            wrong.append(f"{name}'s bottle has files outside {keg}: {m.name}")
        elif through_link(where, last=False):
            wrong.append(f"{name}'s bottle has {m.name} inside a symbolic link")
        elif m.islnk() and (".." in m.linkname.split("/") or through_link(m.linkname, last=True)):
            # the same link in another folder, from which its target is another place (a .. could hide one)
            wrong.append(f"{name}'s bottle has {m.name}, a hard link to a symbolic link")
        elif m.issym() and ".." in m.linkname.split("/")[_leading_ups(m.linkname):]:
            # .. after a name: what it means hangs on whether that name is a link, so the check below can't tell
            wrong.append(f"{name}'s bottle has {m.name} -> {m.linkname}, which points outside {keg}")
        elif not (m.isfile() or m.isdir() or m.issym() or m.islnk()):
            wrong.append(f"{name}'s bottle has {m.name}, which is not a file, folder or link")
        elif m.mode & 0o6000:
            wrong.append(f"{name}'s bottle has {m.name} setuid or setgid")
        elif m.issym() or m.islnk():
            # a symbolic link's target is from its folder, a hard link's from the top of the bottle
            to = m.linkname if m.islnk() else posixpath.join(posixpath.dirname(where), m.linkname)
            if m.linkname.startswith("/") or not posixpath.normpath(to).startswith(keg + "/"):
                wrong.append(f"{name}'s bottle has {m.name} -> {m.linkname}, which points outside {keg}")
    return wrong


def package(lock: dict, name: str) -> str:
    f = (lock.get("formulae") or {}).get(name)
    if not f:
        raise SystemExit(f"error: the lock has no {name}")
    return f"{name} {f['version']}\nLicense: {f['license']}\nHomepage: {f['homepage']}\n"


# --- the locks against the repositories -------------------------------------------------------------------------

def verify() -> list[str]:
    """What can't be fetched, or isn't what the locks say. A file one mirror lacks is a warning on stdout."""
    wrong = []
    rows = read_lock(WINDOWS_LOCK)
    base = msys2_base()
    for row in rows:
        if len(row) == 3:
            if base.get(row[0]) != row[1]:
                wrong.append(f"{row[0]}: MSYS2 {MSYS2_BASE}'s base install has {base.get(row[0])}, the lock {row[1]}")
            continue
        name, _, file, sha = row
        good = 0
        for mirror in MSYS2_MIRRORS:
            url = msys2_url(mirror, file)
            try:
                got = hashlib.sha256(fetch(url)).hexdigest()
            except OSError as e:
                print(f"::warning::{url}: {e}")
                continue
            if got == sha:
                good += 1
            else:
                wrong.append(f"{url} has SHA-256 {got}, the lock says {sha}")
        if not good:
            wrong.append(f"{name}: {file} is on no mirror")
    lock = read_macos(MACOS_LOCK)
    for name, version, sha, repo in bottles(lock):
        try:
            got = hashlib.sha256(fetch(f"{GHCR}/{repo}/blobs/sha256:{sha}", {"Authorization": "Bearer QQ=="}))
            if got.hexdigest() != sha:
                wrong.append(f"{name} {version}: ghcr.io's blob {sha} has SHA-256 {got.hexdigest()}")
        except OSError as e:
            wrong.append(f"{name} {version}: its bottle {sha} can't be fetched ({e})")
    url, sha = ca(lock)
    if hashlib.sha256(fetch(url)).hexdigest() != sha:
        wrong.append(f"{url} does not have the locked SHA-256 {sha}")
    print(f"{len(rows)} MSYS2 packages, {len(lock['formulae'])} bottles and the CA bundle checked")
    return wrong


def outdated() -> list[str]:
    """What the repositories have newer than the locks: security fixes the apps don't get until a re-lock."""
    behind = []
    dbs = [msys2_db(MINGW_PATH, "ucrt64"), msys2_db(MSYS_PATH, "msys")]
    for row in read_lock(WINDOWS_LOCK):
        if len(row) == 4:
            now = next((db[row[0]]["version"] for db in dbs if row[0] in db), "gone")
            if now != row[1]:
                behind.append(f"MSYS2 {row[0]}: {row[1]} locked, {now} now")
    lock = read_macos(MACOS_LOCK)
    for name, f in lock["formulae"].items():
        now = json.loads(fetch(f"{BREW_API}/{name}.json"))
        if pkg_version(now) != f["version"] or bottle_sha(now, lock["tag"]) != f["sha256"]:
            behind.append(f"Homebrew {name}: {f['version']} locked, {pkg_version(now)} now")
    if ca_bundle()["url"] != lock["ca_bundle"]["url"]:
        behind.append(f"CA bundle: {lock['ca_bundle']['url']} locked, a newer one is out")
    return behind


def main(argv: list[str]) -> int:
    if argv == ["lock", "windows"]:
        lock_windows()
    elif argv == ["lock", "macos"]:
        lock_macos()
    elif argv in (["verify"], ["outdated"]):
        found = verify() if argv == ["verify"] else outdated()
        for w in found:
            print(f"::error::{w}")
        if found:
            print("Make the locks again (python packaging/openconnect_pins.py lock windows / lock macos) and review"
                  " the change." if argv == ["outdated"] else "The locks can't be built from: see above.")
            return 1
    elif argv[:1] == ["bottles"] and len(argv) == 2:
        sys.stdout.write("".join(" ".join(b) + "\n" for b in bottles(read_macos(Path(argv[1])))))
    elif argv[:1] == ["check-bottle"] and len(argv) == 4:
        wrong = check_bottle(Path(argv[1]), argv[2], argv[3])
        for w in wrong:
            sys.stderr.write(f"error: {w}\n")
        return 1 if wrong else 0
    elif argv[:1] == ["package"] and len(argv) == 3:
        sys.stdout.write(package(read_macos(Path(argv[1])), argv[2]))
    elif argv[:1] == ["ca"] and len(argv) == 2:
        sys.stdout.write(" ".join(ca(read_macos(Path(argv[1])))) + "\n")
    else:
        sys.stderr.write(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
