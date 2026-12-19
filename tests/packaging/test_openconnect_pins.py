"""The openconnect the Windows and macOS apps ship is built from pinned inputs (threat model T12): every MSYS2 package
(the compiler and each library a shipped DLL comes from) is a locked file checked by SHA-256, and Homebrew's formulae
are held to locked versions and bottle SHA-256s; a mismatch stops the build. packaging/openconnect_pins.py makes the
locks and checks Homebrew; packaging/fetch_openconnect_msys2_pins.sh installs the MSYS2 lock."""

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
SHA = re.compile(r"[0-9a-f]{64}")
posix_only = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash") or not shutil.which("sha256sum"),
                                reason="runs the script with bash and sha256sum")


def code(text: str) -> str:
    return "\n".join(line.split(" #")[0] for line in text.splitlines() if not line.lstrip().startswith("#"))


def test_windows_installs_no_mingw_package_from_the_repositorys_current_list():
    body = code(WINDOWS)
    for line in body.splitlines():
        if re.search(r"\bpacman\b.*\s-S", line):
            assert "$P-" not in line and "MINGW_PACKAGE_PREFIX" not in line, line
    assert 'LOCK=$ROOT/packaging/vpn/openconnect-windows.lock' in body
    assert 'bash "$ROOT/packaging/fetch_openconnect_msys2_pins.sh" "$LOCK"' in body
    # every DLL from MSYS2 that ships is from a locked package
    loop = body[body.index('for dll in "$OUT"/*.dll; do'):]
    assert 'grep -q "^$pkg " "$LOCK"' in loop.split("done")[0]


def test_macos_holds_homebrew_to_the_lock():
    body = code(MACOS)
    assert "::warning::Homebrew's openconnect is" not in body  # a different version only warned
    assert 'LOCK=$ROOT/packaging/vpn/openconnect-macos.lock' in body
    assert "PINS=$ROOT/packaging/openconnect_pins.py" in body and "brew info --json=v2" in body
    check = body.index('python3 -I "$PINS" check-brew "$LOCK" "$TAG" ||')
    assert check < body.index("dylibbundler -of")  # checked before anything is copied
    assert "HOMEBREW_NO_AUTO_UPDATE" not in body  # the runner image's old formula list would never match the lock
    # each library bundled comes from a locked formula at its locked version
    loop = body[body.index('for lib in "$OUT"/lib/*.dylib; do'):]
    assert '$1 == f {print $2}' in loop and 'die "$name comes from $formula' in loop


def test_the_build_cache_follows_the_pins():
    key = re.search(r"key: openconnect-\$\{\{ runner.os }}-\$\{\{ hashFiles\((.*)\) }}", BUILD)[1]
    assert "'packaging/fetch_openconnect_*.sh'" in key and "'packaging/vpn/*'" in key  # the locks and the installer
    assert "'packaging/openconnect_pins.py'" in key


def test_the_windows_lock_pins_files_with_their_sha256():
    rows = pins.read_lock(pins.WINDOWS_LOCK)
    names = {r[0] for r in rows}
    for root in pins.MSYS2_ROOTS:
        assert pins.MSYS2_PREFIX + root in names
    for name, version, file, sha in rows:
        assert SHA.fullmatch(sha) and pins.FILE.fullmatch(file) and file.startswith(f"{name}-{version}-"), name
    assert len(names) == len(rows)


def test_the_macos_lock_pins_the_openconnect_it_says():
    rows = {r[0]: r[1:] for r in pins.read_lock(pins.MACOS_LOCK)}
    assert set(pins.BREW_ROOTS) <= set(rows) and {"gnutls", "nettle", "gmp", "p11-kit"} <= set(rows)
    assert all(len(v) == 2 and SHA.fullmatch(v[1]) for v in rows.values())
    oc = re.search(r"^OC_VERSION=(\S+)", MACOS, re.M)[1]
    assert rows["openconnect"][0] == oc == re.search(r"^OC_VERSION=(\S+)", WINDOWS, re.M)[1]


def formula(name, version, sha, deps=(), revision=0, installed=None, poured=True, tag="arm64_sequoia"):
    keg = f"{version}_{revision}" if revision else version
    return {"name": name, "versions": {"stable": version}, "revision": revision, "dependencies": list(deps),
            "bottle": {"stable": {"files": {tag: {"sha256": sha}}}},
            "installed": [{"version": installed or keg, "poured_from_bottle": poured}]}


def test_check_brew_passes_only_the_locked_formulae():
    a, b = "a" * 64, "b" * 64
    lock = [["openconnect", "9.21", a], ["gnutls", "3.8.9_1", b]]
    good = {"formulae": [formula("openconnect", "9.21", a, ["gnutls"]), formula("gnutls", "3.8.9", b, revision=1)]}
    assert pins.check_brew(lock, good, "arm64_sequoia") == []
    cases = {
        "installed is 9.22": [formula("openconnect", "9.21", a, ["gnutls"], installed="9.22")],
        "Homebrew's is 9.22 now": [formula("openconnect", "9.22", a, ["gnutls"], installed="9.21")],
        "its arm64_sequoia bottle is": [formula("openconnect", "9.21", "c" * 64, ["gnutls"])],
        "not poured from the locked bottle": [formula("openconnect", "9.21", a, ["gnutls"], poured=False)],
        "needs stoken, which the lock does not pin": [formula("openconnect", "9.21", a, ["gnutls", "stoken"])],
        "Homebrew says nothing about it": [],
    }
    for said, oc in cases.items():
        info = {"formulae": oc + [formula("gnutls", "3.8.9", b, revision=1)]}
        wrong = pins.check_brew(lock, info, "arm64_sequoia")
        assert any(said in w for w in wrong), (said, wrong)
    assert pins.check_brew(lock, good, "arm64_sonoma")  # another Mac's bottles are not the locked ones
    assert pins.check_brew([["openconnect", "9.21"]], good, "arm64_sequoia")  # a broken lock passes nothing


def test_check_brew_cli_exits_1_on_a_mismatch(tmp_path):
    lock = tmp_path / "macos.lock"
    lock.write_text("# comment\nopenconnect 9.21 " + "a" * 64 + "\n")
    info = json.dumps({"formulae": [formula("openconnect", "9.21", "a" * 64)]})
    script = str(PACKAGING / "openconnect_pins.py")
    run = subprocess.run([sys.executable, "-I", script, "check-brew", str(lock), "arm64_sequoia"], input=info,
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    info = json.dumps({"formulae": [formula("openconnect", "9.22", "a" * 64, installed="9.22")]})
    run = subprocess.run([sys.executable, "-I", script, "check-brew", str(lock), "arm64_sequoia"], input=info,
                         capture_output=True, text=True)
    assert run.returncode == 1 and "openconnect_pins.py lock macos" in run.stderr
    names = subprocess.run([sys.executable, "-I", script, "names", str(lock)], capture_output=True, text=True)
    assert names.stdout == "openconnect\n"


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
    assert pins.closure(parsed, [f"{x}gnutls"], pins.MSYS2_PREFER) == [f"{x}gcc-libs", f"{x}gnutls", f"{x}nettle"]
    with pytest.raises(SystemExit, match="say which"):
        pins.closure(parsed, [f"{x}gnutls"], {})
    with pytest.raises(SystemExit, match="nothing in the repository"):
        pins.closure(parsed, [f"{x}missing"], {})
    lock = pins.windows_lock({k: v for k, v in parsed.items()} | {
        x + r: {"version": "1-1", "filename": f"{x}{r}-1-1-any.pkg.tar.zst", "sha256": "e" * 64, "depends": [],
                "provides": []} for r in pins.MSYS2_ROOTS})
    assert f"{x}gnutls 1-1 {x}gnutls-1-1-any.pkg.tar.zst {'e' * 64}" in lock.splitlines()


def fake_msys2(tmp_path: Path, packages: dict[str, bytes], installed: dict[str, str]) -> tuple[Path, dict]:
    """A repository folder, and curl and pacman that use it (pacman -U logs its files; -Q answers from installed)."""
    repo, bin_ = tmp_path / "repo", tmp_path / "bin"
    repo.mkdir()
    bin_.mkdir()
    for file, data in packages.items():
        (repo / file).write_bytes(data)
    # curl -fsSL --retry 3 -o FILE URL: the file of that name in the repository folder
    (bin_ / "curl").write_text(f'#!/bin/sh\nprev=""\nfor a; do [ "$prev" = -o ] && o=$a; prev=$a; url=$a; done\n'
                               f'cp "{repo}/${{url##*/}}" "$o"\n')
    states = "\n".join(f'  {n}) echo "{n} {v}" ;;' for n, v in installed.items())
    (bin_ / "pacman").write_text(f'#!/bin/sh\nif [ "$1" = -U ]; then echo "$@" >> "{tmp_path}/installed"; exit 0; fi\n'
                                 f'case $2 in\n{states}\n  *) exit 1 ;;\nesac\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}
    return repo, env


@posix_only
def test_the_msys2_installer_installs_only_files_with_the_locked_sha256(tmp_path):
    x = pins.MSYS2_PREFIX
    files = {f"{x}zlib-1.4-3-any.pkg.tar.zst": b"zlib", f"{x}gnutls-3.8.14-1-any.pkg.tar.zst": b"gnutls"}
    lines = [f"{n.rsplit('-', 3)[0]} {'-'.join(n.rsplit('-', 3)[1:3])} {n} {hashlib.sha256(d).hexdigest()}"
             for n, d in files.items()]
    lock = tmp_path / "windows.lock"
    script = str(PACKAGING / "fetch_openconnect_msys2_pins.sh")

    def run(lock_text, installed, packages=files, end="\n"):
        lock.write_bytes(("# made by a test" + end + end.join(lock_text) + end).encode())
        (tmp_path / "installed").unlink(missing_ok=True)
        for d in ("repo", "bin", "dl"):
            shutil.rmtree(tmp_path / d, ignore_errors=True)
        _, env = fake_msys2(tmp_path, packages, installed)
        res = subprocess.run(["bash", script, str(lock), str(tmp_path / "dl")], capture_output=True, text=True, env=env)
        done = (tmp_path / "installed").read_text() if (tmp_path / "installed").exists() else ""
        return res, done

    ok = {f"{x}zlib": "1.4-3", f"{x}gnutls": "3.8.14-1"}
    res, done = run(lines, ok)
    assert res.returncode == 0, res.stderr
    assert done.startswith("-U --needed") and all(f in done for f in files)
    res, done = run(lines, ok, end="\r\n")  # a Windows checkout's line ends, should .gitattributes not apply
    assert res.returncode == 0 and all(f in done for f in files), res.stderr
    res, done = run(lines, ok, {**files, f"{x}gnutls-3.8.14-1-any.pkg.tar.zst": b"gnutls, changed"})
    assert res.returncode != 0 and "locked SHA-256" in res.stderr and not done  # nothing installed
    res, _ = run(lines, {**ok, f"{x}gnutls": "3.8.15-1"})
    assert res.returncode != 0 and "not the locked 3.8.14-1" in res.stderr
    res, done = run([lines[0], f"{x}gnutls 3.8.14-1 ../../gnutls.pkg.tar.zst {'0' * 64}"], ok)
    assert res.returncode != 0 and "is not the file of" in res.stderr and not done
    res, done = run([lines[0] + " extra"], ok)
    assert res.returncode != 0 and not done
    res, done = run([], ok)
    assert res.returncode != 0 and "pins nothing" in res.stderr
