"""The openconnect the Windows and macOS apps ship is built from pinned inputs only (the locks in packaging/vpn/):
every MSYS2 package (the compiler, the build tools and each library a shipped DLL comes from) is a locked
file checked by SHA-256; every Homebrew bottle is fetched by its locked digest and unpacked, with no brew command
run; the CA list is a pinned Mozilla bundle. packaging/openconnect_pins.py makes the locks and checks they can still
be fetched; packaging/fetch_openconnect_msys2_pins.sh and fetch_openconnect_bottles.sh install them."""

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PACKAGING = ROOT / "packaging"
sys.path.insert(0, str(PACKAGING))

import openconnect_pins as pins  # noqa: E402

WINDOWS = (PACKAGING / "fetch_openconnect_windows.sh").read_text(encoding="utf-8")
MACOS = (PACKAGING / "fetch_openconnect_macos.sh").read_text(encoding="utf-8")
BUILD = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
CHECK = ROOT / ".github" / "workflows" / "openconnect.yml"
SHA = re.compile(r"[0-9a-f]{64}")
posix_only = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash") or not shutil.which("sha256sum"),
                                reason="runs the script with bash and sha256sum")


def code(text: str) -> str:
    return "\n".join(line.split(" #")[0] for line in text.splitlines() if not line.lstrip().startswith("#"))


# --- the scripts ------------------------------------------------------------------------------------------------

def test_windows_installs_every_package_from_the_lock():
    body = code(WINDOWS)
    assert not re.search(r"\bpacman\b[^\n]*\s-S", body), "a package from the repository's current list"
    assert "LOCK=$ROOT/packaging/vpn/openconnect-windows.lock" in body
    assert 'bash "$ROOT/packaging/fetch_openconnect_msys2_pins.sh" "$LOCK"' in body
    assert body.index("fetch_openconnect_msys2_pins.sh") < body.index("./configure")


def test_every_shipped_dll_is_from_a_locked_package_or_named_as_ours():
    body = code(WINDOWS)
    loop = body[body.index('for dll in "$OUT"/*.dll; do'):].split("\ndone")[0]
    assert 'OURS="libopenconnect-5.dll wintun.dll"' in body
    assert "|| die" in loop.split("pacman -Qqo")[1].split("\n")[0]  # a DLL no package owns stops the build
    assert 'grep -q "^$pkg " "$LOCK"' in loop


def test_macos_runs_no_homebrew_and_takes_the_locked_bottles():
    body = code(MACOS)
    assert not re.search(r"(^|[\s;(|&])brew\s", body), "brew runs: its update, install and post-install code"
    assert not re.search(r"(^|\s)(export )?HOMEBREW_\w+=", body)  # no Homebrew settings: none of it runs
    assert "LOCK=$ROOT/packaging/vpn/openconnect-macos.json" in body
    assert 'bash "$ROOT/packaging/fetch_openconnect_bottles.sh" "$LOCK" "$CELLAR"' in body
    assert body.index("fetch_openconnect_bottles.sh") < body.index("dylibbundler")
    # each bundled library comes from a locked bottle
    loop = body[body.index('for lib in "$OUT"/lib/*.dylib; do'):]
    assert 'die "$name is in no locked bottle"' in loop


def test_macos_ships_the_pinned_ca_bundle_and_checks_it():
    body = code(MACOS)
    assert "etc/ca-certificates" not in body and "keychain" not in body.lower()
    assert 'read -r CA_URL CA_SHA256 < <(python3 -I "$PINS" ca "$LOCK")' in body
    # the check is on the shipped file itself
    assert 'shasum -a 256 "$OUT/cert.pem"' in body and "$CA_SHA256" in body.split('shasum -a 256 "$OUT/cert.pem"')[1]
    ca = pins.read_macos(pins.MACOS_LOCK)["ca_bundle"]
    assert re.fullmatch(r"https://curl\.se/ca/cacert-\d{4}-\d{2}-\d{2}\.pem", ca["url"]) and SHA.fullmatch(ca["sha256"])


def test_the_build_cache_and_the_check_workflow_follow_the_pins():
    key = re.search(r"key: openconnect-\$\{\{ runner.os }}-\$\{\{ hashFiles\((.*)\) }}", BUILD)[1]
    for path in ("packaging/fetch_openconnect_*.sh", "packaging/vpn/*", "packaging/openconnect_pins.py"):
        assert f"'{path}'" in key
    wf = CHECK.read_text(encoding="utf-8")
    assert "\n  pull_request:\n" in wf and "\n  schedule:\n" in wf and "pull_request_target" not in wf
    for path in ("packaging/fetch_openconnect_*.sh", "packaging/vpn/**", "packaging/openconnect_pins.py",
                 ".github/workflows/openconnect.yml"):
        assert f'"{path}"' in wf
    assert "\npermissions:\n  contents: read\n" in wf and "secrets." not in code(wf)
    assert "python packaging/openconnect_pins.py verify" in wf  # every locked file still fetches, by its hash
    assert "bash packaging/fetch_openconnect_macos.sh" in wf and "bash packaging/fetch_openconnect_windows.sh" in wf
    assert "runs-on: macos-15" in wf and "runs-on: windows-latest" in wf


# --- the locks --------------------------------------------------------------------------------------------------

def test_the_windows_lock_pins_files_with_their_sha256_and_names_what_the_base_install_has():
    rows = pins.read_lock(pins.WINDOWS_LOCK)
    files = {r[0]: r for r in rows if len(r) == 4}
    base = {r[0]: r for r in rows if len(r) == 3}
    assert len(files) + len(base) == len(rows) == len({r[0] for r in rows})
    for root in pins.MSYS2_ROOTS:
        assert pins.MSYS2_PREFIX + root in files
    for tool in ("make", "diffutils", "patch", "unzip"):
        assert tool in files, tool  # not in setup-msys2's base install: pinned files too
    assert "curl" in base and "bash" in base  # setup-msys2's pinned installer has them: their versions are held
    for name, version, file, sha in files.values():
        assert SHA.fullmatch(sha) and pins.FILE.fullmatch(file) and file.startswith(f"{name}-{version}-"), name
    assert all(r[2] == "base" for r in base.values())


def test_the_macos_lock_pins_every_bottle_and_what_it_needs():
    lock = pins.read_macos(pins.MACOS_LOCK)
    assert lock["tag"] == pins.MACOS_TAG
    formulae = lock["formulae"]
    assert set(pins.BREW_ROOTS) <= set(formulae) and {"gnutls", "nettle", "gmp", "p11-kit"} <= set(formulae)
    for name, f in formulae.items():
        assert SHA.fullmatch(f["sha256"]) and f["version"] and f["license"] is not None, name
        assert set(f["dependencies"]) <= set(formulae), name
    oc = re.search(r"^OC_VERSION=(\S+)", MACOS, re.M)[1]
    assert formulae["openconnect"]["version"] == oc == re.search(r"^OC_VERSION=(\S+)", WINDOWS, re.M)[1]


def test_the_cli_lists_bottles_packages_and_the_ca(tmp_path):
    script = str(PACKAGING / "openconnect_pins.py")

    def cli(*args):
        return subprocess.run([sys.executable, "-I", script, *args], capture_output=True, text=True)
    lock = pins.read_macos(pins.MACOS_LOCK)
    rows = [line.split() for line in cli("bottles", str(pins.MACOS_LOCK)).stdout.splitlines()]
    assert {r[0]: (r[1], r[2]) for r in rows} == {n: (f["version"], f["sha256"]) for n, f in lock["formulae"].items()}
    assert all(r[3] == r[0].replace("@", "/").replace("+", "x") for r in rows)  # ghcr's name for the formula
    pkg = cli("package", str(pins.MACOS_LOCK), "gnutls").stdout
    assert pkg.startswith(f"gnutls {lock['formulae']['gnutls']['version']}\nLicense: ")
    assert cli("package", str(pins.MACOS_LOCK), "absent").returncode != 0
    assert cli("ca", str(pins.MACOS_LOCK)).stdout.split() == [lock["ca_bundle"]["url"], lock["ca_bundle"]["sha256"]]
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"tag": "x", "formulae": {"a": {"version": "1", "sha256": "../x"}}}))
    assert cli("bottles", str(broken)).returncode != 0  # a bad digest never reaches a URL


# --- the lock makers --------------------------------------------------------------------------------------------

def db(packages: dict[str, dict]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, p in packages.items():
            text = (f"%FILENAME%\n{name}-{p['version']}-any.pkg.tar.zst\n\n%NAME%\n{name}\n\n%VERSION%\n"
                    f"{p['version']}\n\n%SHA256SUM%\n{'d' * 64}\n\n")
            for key in ("depends", "provides"):
                if p.get(key):
                    text += f"%{key.upper()}%\n" + "\n".join(p[key]) + "\n\n"
            data = text.encode()
            info = tarfile.TarInfo(f"{name}-{p['version']}/desc")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def test_the_windows_lock_takes_everything_the_packages_need():
    x = pins.MSYS2_PREFIX
    parsed = pins.parse_db(db({
        f"{x}gnutls": {"version": "3.8.14-1", "depends": [f"{x}nettle>=3.10", f"{x}cc-libs"]},
        f"{x}nettle": {"version": "4.0-1"},
        f"{x}gcc-libs": {"version": "16.2.0-7", "provides": [f"{x}cc-libs=16"]},
        f"{x}clang-libs": {"version": "21-1", "provides": [f"{x}cc-libs"]},
        f"{x}unused": {"version": "1-1"},
    }))
    assert parsed[f"{x}gnutls"]["depends"] == [f"{x}nettle>=3.10", f"{x}cc-libs"]
    assert pins.closure(parsed, [f"{x}gnutls"], pins.MSYS2_PREFER) == ([f"{x}gcc-libs", f"{x}gnutls", f"{x}nettle"],
                                                                        [])
    with pytest.raises(SystemExit, match="say which"):
        pins.closure(parsed, [f"{x}gnutls"], {})
    with pytest.raises(SystemExit, match="nothing in the repository"):
        pins.closure(parsed, [f"{x}missing"], {})


def test_the_msys_tools_stop_at_what_the_base_install_has():
    msys = pins.parse_db(db({
        "make": {"version": "4.4.1-3", "depends": ["libintl", "sh"]},
        "libintl": {"version": "0.26-1", "depends": ["libiconv"]},
        "libiconv": {"version": "1.19-1"},
        "bash": {"version": "5.3-3", "provides": ["sh"]},
        "unzip": {"version": "6.0-7", "depends": ["libbz2"]},
        "libbz2": {"version": "1.0.8-5"},
    }))
    base = {"bash": "5.3-2", "libintl": "0.22.5-1"}
    files, kept = pins.closure(msys, ["make", "unzip"], {}, base)
    assert files == ["libbz2", "make", "unzip"] and kept == ["bash", "libintl"]  # sh: bash, as the base has it
    lock = pins.windows_lock({}, msys, base, mingw_roots=(), msys_roots=("make", "unzip"))
    rows = [line.split() for line in lock.splitlines() if line and not line.startswith("#")]
    assert ["bash", "5.3-2", "base"] in rows and ["libintl", "0.22.5-1", "base"] in rows
    assert ["make", "4.4.1-3", "make-4.4.1-3-any.pkg.tar.zst", "d" * 64] in rows


def test_the_macos_lock_takes_bottles_and_what_they_need():
    def sha(name):
        return hashlib.sha256(name.encode()).hexdigest()

    def formula(name, deps=(), rev=0):
        return {"name": name, "versions": {"stable": "1.0"}, "revision": rev, "dependencies": list(deps),
                "license": "MIT", "homepage": f"https://{name}.example.org",
                "bottle": {"stable": {"files": {pins.MACOS_TAG: {"sha256": sha(name)}}}}}
    api = {"openconnect": formula("openconnect", ["gnutls"]), "gnutls": formula("gnutls", ["nettle"], rev=2),
           "nettle": formula("nettle"), "dylibbundler": formula("dylibbundler")}
    found = pins.brew_closure(api.__getitem__)
    lock = pins.macos_lock(found, pins.MACOS_TAG, {"url": "https://curl.se/ca/cacert-2026-12-03.pem",
                                                   "sha256": "c" * 64})
    assert lock["formulae"]["gnutls"] == {"version": "1.0_2", "sha256": sha("gnutls"), "license": "MIT",
                                          "homepage": "https://gnutls.example.org", "dependencies": ["nettle"]}
    assert set(lock["formulae"]) == set(api)
    api["nettle"]["bottle"]["stable"]["files"] = {}
    with pytest.raises(SystemExit, match="no arm64_sequoia bottle"):
        pins.macos_lock(pins.brew_closure(api.__getitem__), pins.MACOS_TAG, {})


# --- the installers, with stand-ins for curl and pacman ---------------------------------------------------------

def stub_bin(tmp_path: Path, repos: dict[str, Path], installed: dict[str, str]) -> dict:
    """curl that serves the file named at the end of the URL from the folder its host maps to (or fails), and
    pacman whose -U logs its files and -Q answers from installed."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    cases = "".join(f'  {host}*) dir="{d}" ;;\n' for host, d in repos.items())
    (bin_ / "curl").write_text(
        '#!/bin/sh\nprev=""\nfor a; do [ "$prev" = -o ] && o=$a; prev=$a; url=$a; done\n'
        f'echo "$url" >> "{tmp_path}/urls"\ncase $url in\n{cases}  *) exit 22 ;;\nesac\n'
        'f="$dir/${url##*/}"\n[ -f "$f" ] || exit 22\ncp "$f" "$o"\n')
    states = "\n".join(f'  {n}) echo "{n} {v}" ;;' for n, v in installed.items())
    (bin_ / "pacman").write_text(f'#!/bin/sh\nif [ "$1" = -U ]; then echo "$@" >> "{tmp_path}/installed"; exit 0; fi\n'
                                 f'case $2 in\n{states}\n  *) exit 1 ;;\nesac\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}


@posix_only
def test_the_msys2_installer_installs_only_files_with_the_locked_sha256(tmp_path):
    x = pins.MSYS2_PREFIX
    files = {f"{x}zlib-1.4-3-any.pkg.tar.zst": b"zlib", "make-4.4.1-3-any.pkg.tar.zst": b"make"}
    lines = [f"{n.rsplit('-', 3)[0]} {'-'.join(n.rsplit('-', 3)[1:3])} {n} {hashlib.sha256(d).hexdigest()}"
             for n, d in files.items()] + ["bash 5.3.20-3 base"]
    ok = {f"{x}zlib": "1.4-3", "make": "4.4.1-3", "bash": "5.3.20-3"}
    script, lock = str(PACKAGING / "fetch_openconnect_msys2_pins.sh"), tmp_path / "windows.lock"

    def run(rows, installed=ok, first=files, second=None, end="\n"):
        lock.write_bytes(("# made by a test" + end + end.join(rows) + end).encode())
        for f in ("installed", "urls"):
            (tmp_path / f).unlink(missing_ok=True)
        repos = {}
        for i, content in enumerate((first, second)):
            d = tmp_path / f"mirror{i}"
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir()
            for name, data in (content or {}).items():
                (d / name).write_bytes(data)
            repos[pins.MSYS2_MIRRORS[i]] = d
        shutil.rmtree(tmp_path / "dl", ignore_errors=True)
        env = stub_bin(tmp_path, repos, installed)
        res = subprocess.run(["bash", script, str(lock), str(tmp_path / "dl")], capture_output=True, text=True, env=env)
        done = (tmp_path / "installed").read_text() if (tmp_path / "installed").exists() else ""
        urls = (tmp_path / "urls").read_text() if (tmp_path / "urls").exists() else ""
        return res, done, urls

    res, done, urls = run(lines)
    assert res.returncode == 0, res.stderr
    assert done.startswith("-U --needed") and all(f in done for f in files) and "bash" not in done
    first = pins.MSYS2_MIRRORS[0]
    assert f"{first}/mingw/ucrt64/{x}zlib" in urls and f"{first}/msys/x86_64/make" in urls
    res, done, _ = run(lines, end="\r\n")  # a Windows checkout's line ends, should .gitattributes not apply
    assert res.returncode == 0 and all(f in done for f in files), res.stderr
    # the first mirror lacks a file, or has other bytes: the second one's, if they have the locked SHA-256
    res, done, _ = run(lines, first={}, second=files)
    assert res.returncode == 0 and all(f in done for f in files), res.stderr
    res, done, _ = run(lines, first={**files, "make-4.4.1-3-any.pkg.tar.zst": b"other"}, second=files)
    assert res.returncode == 0 and "locked SHA-256" in res.stderr
    res, done, _ = run(lines, first={**files, "make-4.4.1-3-any.pkg.tar.zst": b"other"})
    assert res.returncode != 0 and "from no mirror" in res.stderr and not done  # nothing installed
    res, _, _ = run(lines, {**ok, "make": "4.4.2-1"})
    assert res.returncode != 0 and "not the locked 4.4.1-3" in res.stderr
    res, done, _ = run(lines, {**ok, "bash": "5.3.21-1"})  # setup-msys2's base install is not the one locked
    assert res.returncode != 0 and "bash is 5.3.21-1, not the locked 5.3.20-3" in res.stderr
    res, done, _ = run([lines[0], f"{x}gnutls 3.8.14-1 ../../gnutls.pkg.tar.zst {'0' * 64}"])
    assert res.returncode != 0 and "is not the file of" in res.stderr and not done
    for bad in (lines[0] + " extra", "bash 5.3.20-3 other", "bash base"):
        res, done, _ = run([bad])
        assert res.returncode != 0 and not done, bad
    res, done, _ = run([])
    assert res.returncode != 0 and "pins nothing" in res.stderr


def bottle(name: str, version: str, members: dict[str, bytes | tuple[str, str]]) -> bytes:
    """A bottle's .tar.gz: each member a file's bytes, or ("symlink" | "hardlink" | "fifo" | "setuid", target)."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for path, data in members.items():
            info = tarfile.TarInfo(path)
            if isinstance(data, tuple):
                kind, target = data
                info.type = {"symlink": tarfile.SYMTYPE, "hardlink": tarfile.LNKTYPE, "fifo": tarfile.FIFOTYPE,
                             "setuid": tarfile.REGTYPE}[kind]
                if kind in ("symlink", "hardlink"):
                    info.linkname = target
                if kind == "setuid":
                    info.mode = 0o4755
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


@posix_only
def test_the_bottle_fetcher_unpacks_only_bottles_with_the_locked_digest(tmp_path):
    good = {"gmp": bottle("gmp", "6.3.0", {"gmp/6.3.0/lib/libgmp.10.dylib": b"gmp"}),
            "openconnect": bottle("openconnect", "9.21", {"openconnect/9.21/bin/openconnect": b"oc"})}
    script = str(PACKAGING / "fetch_openconnect_bottles.sh")

    def run(blobs, lock_formulae):
        lock = tmp_path / "macos.json"
        lock.write_text(json.dumps({"tag": pins.MACOS_TAG, "ca_bundle": {}, "formulae": lock_formulae}))
        d = tmp_path / "ghcr"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()
        for data in blobs.values():
            (d / f"sha256:{hashlib.sha256(data).hexdigest()}").write_bytes(data)
        env = stub_bin(tmp_path, {"https://ghcr.io/v2/homebrew/core/": d}, {})
        cellar = tmp_path / "Cellar"
        shutil.rmtree(cellar, ignore_errors=True)
        res = subprocess.run(["bash", script, str(lock), str(cellar)], capture_output=True, text=True, env=env)
        return res, cellar

    locked = {n: {"version": v, "sha256": hashlib.sha256(good[n]).hexdigest(), "license": "", "homepage": "",
                  "dependencies": []} for n, v in (("gmp", "6.3.0"), ("openconnect", "9.21"))}
    res, cellar = run(good, locked)
    assert res.returncode == 0, res.stderr
    assert (cellar / "gmp/6.3.0/lib/libgmp.10.dylib").read_bytes() == b"gmp"
    assert (cellar / "openconnect/9.21/bin/openconnect").exists()
    res, cellar = run({**good, "gmp": bottle("gmp", "6.3.0", {"gmp/6.3.0/lib/libgmp.10.dylib": b"other"})}, locked)
    assert res.returncode != 0 and not (cellar / "gmp").exists()  # the locked digest is not on the server
    wrong = bottle("gmp", "6.2.0", {"gmp/6.2.0/lib/libgmp.10.dylib": b"old"})
    res, cellar = run({**good, "gmp": wrong},
                      {**locked, "gmp": {**locked["gmp"], "sha256": hashlib.sha256(wrong).hexdigest()}})
    assert res.returncode != 0 and "holds no gmp/6.3.0" in res.stderr
    extra = bottle("gmp", "6.3.0", {"gmp/6.3.0/lib/libgmp.10.dylib": b"gmp", "openconnect/9.21/bin/openconnect": b"x"})
    res, _ = run({**good, "gmp": extra},
                 {**locked, "gmp": {**locked["gmp"], "sha256": hashlib.sha256(extra).hexdigest()}})
    assert res.returncode != 0 and "outside gmp/6.3.0" in res.stderr
    lib = "gmp/6.3.0/lib/libgmp.10.dylib"
    inside = {lib: b"gmp", "gmp/6.3.0/lib/libgmp.dylib": ("symlink", "libgmp.10.dylib"),
              "gmp/6.3.0/lib/again.dylib": ("hardlink", lib), "gmp/6.3.0/include/gmp.dylib": ("symlink", "../lib/./x")}
    for members, said in ((inside, ""),
                          ({lib: b"gmp", "gmp/6.3.0/lib/x": ("symlink", "/etc/passwd")}, "points outside gmp/6.3.0"),
                          ({lib: b"gmp", "gmp/6.3.0/lib/x": ("symlink", "../../../../x")}, "points outside gmp/6.3.0"),
                          ({lib: b"gmp", "gmp/6.3.0/x": ("symlink", "../6.2.0/lib")}, "points outside gmp/6.3.0"),
                          ({lib: b"gmp", "gmp/6.3.0/x": ("hardlink", "openconnect/9.21/bin/x")},
                           "points outside gmp/6.3.0"),
                          # a link to its own folder, then .. after it: the names alone look inside
                          ({lib: b"gmp", "gmp/6.3.0/here": ("symlink", "."),
                            "gmp/6.3.0/x": ("symlink", "here/here/../../y")}, "points outside gmp/6.3.0"),
                          ({lib: b"gmp", "gmp/6.3.0/up": ("symlink", "lib"), "gmp/6.3.0/up/x": b"x"},
                           "inside a symbolic link"),
                          # the same link at another depth: from there its target is outside
                          ({lib: b"gmp", "gmp/6.3.0/a/b/c/l": ("symlink", "../../../lib"),
                            "gmp/6.3.0/h": ("hardlink", "gmp/6.3.0/a/b/c/l")}, "a hard link to a symbolic link"),
                          ({lib: b"gmp", "gmp/6.3.0/h": ("hardlink", "gmp/6.3.0/a/./l"),
                            "gmp/6.3.0/a/l": ("symlink", "../lib")}, "a hard link to a symbolic link"),
                          # and reached through a folder that is a link, or by a name in other letters
                          ({lib: b"gmp", "gmp/6.3.0/a/b/c/l": ("symlink", "../../../lib"),
                            "gmp/6.3.0/d": ("symlink", "a/b"), "gmp/6.3.0/h": ("hardlink", "gmp/6.3.0/d/c/l")},
                           "a hard link to a symbolic link"),
                          ({lib: b"gmp", "gmp/6.3.0/h": ("hardlink", "gmp/6.3.0/A/L"),
                            "gmp/6.3.0/a/l": ("symlink", "../lib")}, "a hard link to a symbolic link"),
                          ({lib: b"gmp", "gmp/6.3.0/up": ("symlink", "lib"), "gmp/6.3.0/UP/x": b"x"},
                           "inside a symbolic link"),
                          ({lib: b"gmp", "gmp/6.3.0/x": ("fifo", "")}, "not a file, folder or link"),
                          ({lib: b"gmp", "gmp/6.3.0/bin/x": ("setuid", "")}, "setuid")):
        data = bottle("gmp", "6.3.0", members)
        res, cellar = run({**good, "gmp": data},
                          {**locked, "gmp": {**locked["gmp"], "sha256": hashlib.sha256(data).hexdigest()}})
        if said:
            assert res.returncode != 0 and said in res.stderr and not (cellar / "gmp").exists(), said
        else:
            assert res.returncode == 0, res.stderr
            assert (cellar / "gmp/6.3.0/lib/libgmp.dylib").resolve() == (cellar / lib).resolve()
