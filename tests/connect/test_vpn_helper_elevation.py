"""Setting the VPN helper up as admin (hpc_hub/connect/vpn_helper.py run_elevated): the system's own program runs
elevated, copies the helper into an admin-only folder, checks the copy's SHA-256 against the one built into the
backend, and runs only that copy (docs/design/vpn-helper.md)."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_hub.connect import vpn_helper
from hpc_hub.connect.vpn import VpnError
from hpc_hub.core import reset
from hpc_hub.core.text import t

ROOT = Path(__file__).resolve().parents[2]
SYS32 = r"C:\Windows\System32"
USER_HELPER = r"C:\Users\Ann Lee\AppData\Local\HPC Hub\vpn\hpc-hub-vpn-helper.exe"
BUNDLE = r"C:\Users\Ann Lee\AppData\Local\HPC Hub\vpn"
SHA = hashlib.sha256(b"the helper").hexdigest()
ARGS = ["install", "--user", "S-1-5-21-1-2-3-1001", "--from", BUNDLE, "--gateway", "vpn.njit.edu",
        "--pin", "vpn.njit.edu=pin-sha256:ab+/cd="]


def windows():
    return vpn_helper.windows_elevation(USER_HELPER, ARGS, SHA, SYS32)


def commands(line: str) -> list[str]:
    """What each command of a cmd.exe line starts: a built-in's name, or a program's (quoted) path."""
    out = []
    for piece in re.split(r'&&|\|\||&|\(|\)', re.sub(r'"[^"]*"', lambda m: m[0].replace("&", "").replace("(", "")
                                                      .replace(")", "").replace("|", ""), line)):
        words = piece.split()
        if words:
            out.append(re.match(r'"([^"]*)"|(\S+)', piece.strip()).group(1) or words[0])
    return out


# -- Windows -----------------------------------------------------------------------------------------------

def test_windows_elevates_its_own_cmd_by_absolute_path():
    program, params = windows()
    assert program == r"C:\Windows\System32\cmd.exe"
    assert params.startswith('/d /v:off /s /c "') and params.endswith('"')  # no AutoRun, no ! expansion


def test_windows_runs_only_system_programs_and_the_admin_only_copy():
    """Every program the elevated line starts is Windows' own (System32) or the copy in the admin-only folder; the
    helper in the app's folder is only ever read, by copy."""
    _, params = windows()
    line = params[len('/d /v:off /s /c "'):-1]
    stage = vpn_helper.STAGE_WINDOWS
    assert stage.startswith("C:\\Program Files\\")
    for command in commands(line):
        builtin = command in {"if", "md", "copy", "rd", "exit"}
        assert builtin or command.startswith((SYS32 + "\\", stage + "\\")), command
    assert line.count(f'"{USER_HELPER}"') == 1
    assert f'copy /y /b "{USER_HELPER}" "{stage}\\hpc-hub-vpn-helper.exe"' in line
    staged = f'"{stage}\\hpc-hub-vpn-helper.exe"'
    # the copy runs last, after certutil hashed it and findstr found the build's SHA-256
    run = line.index(f"({staged} ")
    assert line.index(f'"{SYS32}\\certutil.exe" -hashfile {staged} SHA256') < run
    assert line.index(f'"{SYS32}\\findstr.exe" /x /i /c:"{SHA}"') < run
    assert f"|| (rd /s /q \"{stage}\" & exit {vpn_helper.NOT_THE_HELPER})" in line


def test_windows_never_pipes_or_names_the_users_environment():
    """A pipe makes cmd start %COMSPEC%, and %...% is the environment of whoever allowed the prompt."""
    _, params = windows()
    assert "%" not in params
    assert re.sub(r"\|\|", "", params).count("|") == 0


def test_windows_quotes_each_argument_on_its_own():
    _, params = windows()
    run = params[params.index('"C:\\Program Files\\HPC Hub VPN setup\\hpc-hub-vpn-helper.exe" "install"'):]
    for a in ARGS:
        assert f'"{a}"' in run
    folder = vpn_helper.windows_elevation(USER_HELPER, ["--from", "C:\\odd\\"], SHA, SYS32)[1]
    assert '"C:\\odd\\\\"' in folder  # a trailing backslash would swallow the closing quote


@pytest.mark.parametrize("odd", ["C:\\Users\\a%PATH%b\\vpn", 'C:\\Users\\a"b\\vpn', "C:\\Users\\a\nb", "x\x00"])
def test_windows_refuses_a_path_cmd_would_change(odd):
    with pytest.raises(VpnError, match="another folder"):
        vpn_helper.windows_elevation(odd + "\\hpc-hub-vpn-helper.exe", ARGS, SHA, SYS32)
    with pytest.raises(VpnError):
        vpn_helper.windows_elevation(USER_HELPER, ["--from", odd], SHA, SYS32)


@pytest.mark.parametrize(("sha", "system32"), [
    ("", SYS32), (SHA.upper(), SYS32), (SHA[:-1], SYS32), (SHA + "0", SYS32),
    (SHA, "System32"), (SHA, r"\Windows\System32"), (SHA, ""),
])
def test_windows_needs_a_sha256_and_an_absolute_system_folder(sha, system32):
    with pytest.raises(ValueError):
        vpn_helper.windows_elevation(USER_HELPER, ARGS, sha, system32)


def test_windows_finds_the_hash_in_either_certutil_layout():
    _, params = windows()
    spaced = " ".join(SHA[i:i + 2] for i in range(0, 64, 2))
    assert f'/c:"{SHA}" /c:"{spaced}"' in params


def test_windows_command_fits_cmds_line_limit():
    gateways = [a for g in sorted(vpn_helper.KNOWN_GATEWAYS) for a in ("--gateway", g)]
    domains = [a for d in sorted(vpn_helper.KNOWN_DOMAINS) for a in ("--domain", d)]
    program, params = vpn_helper.windows_elevation(USER_HELPER, ARGS + gateways + domains, SHA, SYS32)
    assert len(program) + len(params) < 8000


# -- macOS ---------------------------------------------------------------------------------------------------

def test_macos_runs_apples_programs_by_absolute_path_with_an_empty_environment():
    argv = vpn_helper.macos_elevation("/Applications/HPC Hub.app/Contents/Resources/vpn/hpc-hub-vpn-helper",
                                      ["install", "--user", "501"], SHA)
    assert argv[:2] == ["/usr/bin/osascript", "-e"]
    assert argv[2].startswith('do shell script "/usr/bin/env -i /bin/sh -c ')
    assert argv[2].endswith('" with administrator privileges')
    line = vpn_helper.macos_shell("/x/hpc-hub-vpn-helper", ["install"], SHA)
    for tool in ("/usr/bin/mktemp -d", "/bin/cat", "/usr/bin/shasum -a 256", "/bin/chmod 0700", "/bin/rm -rf"):
        assert tool in line
    assert "/Library/Application Support/HPC Hub VPN setup.XXXXXX" in line


def _fake_helper(path: Path, out: Path) -> bytes:
    body = f'#!/bin/sh\nprintf "%s\\n" "$0" "$@" > {out}\n'.encode()
    path.write_bytes(body)
    path.chmod(0o755)
    return body


needs_sh = pytest.mark.skipif(not (sys.platform != "win32" and Path("/usr/bin/shasum").exists()
                                   and Path("/usr/bin/mktemp").exists()), reason="needs /bin/sh and shasum")


@needs_sh
def test_macos_runs_the_checked_copy_not_the_apps_file(tmp_path):
    helper, out = tmp_path / "app" / "hpc-hub-vpn-helper", tmp_path / "ran.txt"
    helper.parent.mkdir()
    sha = hashlib.sha256(_fake_helper(helper, out)).hexdigest()
    stage = str(tmp_path / "stage.XXXXXX")
    line = vpn_helper.macos_shell(str(helper), ["install", "--user", "501", "--from", "/a b/vpn"], sha, stage)
    res = subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    ran, *args = out.read_text().splitlines()
    assert Path(ran).parent.name.startswith("stage.") and Path(ran) != helper
    assert args == ["install", "--user", "501", "--from", "/a b/vpn"]
    assert not list(tmp_path.glob("stage.*")), "the admin-only copy is removed afterwards"


@needs_sh
def test_macos_refuses_a_helper_other_than_the_builds(tmp_path):
    helper, out = tmp_path / "hpc-hub-vpn-helper", tmp_path / "ran.txt"
    _fake_helper(helper, out)
    stage = str(tmp_path / "stage.XXXXXX")
    res = subprocess.run(["/bin/sh", "-c", vpn_helper.macos_shell(str(helper), ["install"], SHA, stage)],
                         capture_output=True, text=True, timeout=30)
    assert res.returncode == vpn_helper.NOT_THE_HELPER
    assert vpn_helper.NOT_THE_HELPER_SAID in res.stderr
    assert not out.exists(), "nothing ran"
    assert not list(tmp_path.glob("stage.*"))


@needs_sh
def test_macos_says_when_it_cant_make_the_copy(tmp_path):
    out = tmp_path / "ran.txt"
    stage = str(tmp_path / "missing" / "stage.XXXXXX")
    res = subprocess.run(["/bin/sh", "-c", vpn_helper.macos_shell(str(tmp_path / "nope"), ["install"], SHA, stage)],
                         capture_output=True, text=True, timeout=30)
    assert res.returncode == vpn_helper.NOT_STAGED and not out.exists()


# -- before any prompt ----------------------------------------------------------------------------------------

@pytest.fixture
def shipped(tmp_path, monkeypatch):
    program = tmp_path / "hpc-hub-vpn-helper.exe"
    program.write_bytes(b"the helper")
    monkeypatch.setattr(vpn_helper, "helper_program", lambda: program)
    monkeypatch.setattr(vpn_helper, "bundle", lambda: tmp_path)
    monkeypatch.setattr(vpn_helper, "_user_id", lambda: "S-1-5-21-1")
    monkeypatch.setattr(vpn_helper, "_system32", lambda: SYS32)
    monkeypatch.setattr(vpn_helper, "HELPER_SHA256", SHA)
    monkeypatch.setattr(vpn_helper, "WINDOWS", True)
    elevated = []
    monkeypatch.setattr(vpn_helper, "_run_as_admin_windows", lambda p, a: elevated.append((p, a)) or (1, ""))
    return program, elevated


def test_windows_install_elevates_cmd_with_the_builds_sha256(shipped):
    program, elevated = shipped
    with pytest.raises(VpnError):
        vpn_helper.install(["vpn.example.edu"])
    [(exe, params)] = elevated
    assert exe == SYS32 + "\\cmd.exe"
    assert f'copy /y /b "{program}"' in params and f'/c:"{SHA}"' in params


def test_a_build_without_the_helpers_sha256_sets_nothing_up(shipped, monkeypatch):
    _, elevated = shipped
    monkeypatch.setattr(vpn_helper, "HELPER_SHA256", "")
    with pytest.raises(VpnError, match=re.escape(t("backend.vpn.helperNoSha"))):
        vpn_helper.install(["vpn.example.edu"])
    assert not elevated


def test_a_changed_helper_is_refused_before_any_prompt(shipped):
    program, elevated = shipped
    program.write_bytes(b"something else")
    with pytest.raises(VpnError, match=re.escape(t("backend.vpn.helperNotOurs"))):
        vpn_helper.install(["vpn.example.edu"])
    assert not elevated


def test_a_copy_the_elevated_step_refuses_says_so(shipped, monkeypatch):
    monkeypatch.setattr(vpn_helper, "_run_as_admin_windows", lambda p, a: (vpn_helper.NOT_THE_HELPER, ""))
    with pytest.raises(VpnError, match=re.escape(t("backend.vpn.helperNotOurs"))):
        vpn_helper.install(["vpn.example.edu"])
    monkeypatch.setattr(vpn_helper, "WINDOWS", False)
    monkeypatch.setattr(vpn_helper.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 1, "", f"0:120: execution error: {vpn_helper.NOT_THE_HELPER_SAID} (90)"))
    with pytest.raises(VpnError, match=re.escape(t("backend.vpn.helperNotOurs"))):
        vpn_helper.install(["vpn.example.edu"])


def test_the_built_in_sha256_is_empty_in_the_source_and_written_by_the_build():
    from hpc_hub.connect import vpn_helper_sha256
    assert vpn_helper_sha256.SHA256 == ""  # packaging/pin_vpn_helper.py fills it in the release build only
    build = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    pin = build.index("python packaging/pin_vpn_helper.py \"app/src-tauri/vpn/hpc-hub-vpn-helper$exe\"")
    assert build.index("cargo build --release --manifest-path app/vpn-helper/Cargo.toml\n") < pin
    assert pin < build.index("python packaging/build_backend.py"), "the backend is frozen with the SHA-256 in it"
    assert pin < build.index("- name: Frozen backend from an earlier build"), "and its cache key covers it"
    assert "pin_vpn_helper.py --check \"$app/Contents/Resources/vpn/hpc-hub-vpn-helper\"" in build


def test_the_permission_question_says_what_the_prompt_shows(monkeypatch):
    from hpc_hub.core import config
    monkeypatch.setattr(vpn_helper, "installed_version", lambda address=None: None)
    monkeypatch.setattr(vpn_helper, "standard_user", lambda: False)
    asked = []
    v = vpn_helper.HelperVpn(config.default_clusters()[0], lambda line: None,
                             lambda title, text: asked.append(text) or False)
    for windows, words in ((True, ["Windows Command Processor", "Microsoft Windows", "Unknown publisher"]),
                           (False, ["osascript"])):
        monkeypatch.setattr(vpn_helper, "WINDOWS", windows)
        with pytest.raises(VpnError):
            v.ensure_profile()
        assert all(w in asked[-1] for w in words), asked[-1]


# -- removing it ----------------------------------------------------------------------------------------------

def test_removing_the_helper_runs_the_checked_copy_too(monkeypatch):
    ran, notes = [], []
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: True)
    monkeypatch.setattr(vpn_helper, "installed_version", lambda address=None: "3")
    monkeypatch.setattr(vpn_helper, "run_elevated", lambda args: ran.append(args) or (0, ""))
    reset.remove_vpn_helper(notes.append)
    assert ran == [["uninstall"]] and notes == ["VPN helper removed"]
    monkeypatch.setattr(vpn_helper, "run_elevated", lambda args: (vpn_helper.CANCELLED, ""))
    reset.remove_vpn_helper(notes.append)
    assert notes[-1] == "The VPN helper was left in place (permission was not given)"

    def refused(args):
        raise VpnError(t("backend.vpn.helperNotOurs"))

    monkeypatch.setattr(vpn_helper, "run_elevated", refused)
    reset.remove_vpn_helper(notes.append)
    assert any(t("backend.vpn.helperNotOurs") in n for n in notes)


# -- the build's SHA-256 -------------------------------------------------------------------------------------------

def _pin_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("pin_vpn_helper", ROOT / "packaging" / "pin_vpn_helper.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_build_writes_the_helpers_sha256_and_checks_the_shipped_copy(tmp_path):
    pin = _pin_module()
    module = tmp_path / "vpn_helper_sha256.py"
    shutil.copy(ROOT / "hpc_hub" / "connect" / "vpn_helper_sha256.py", module)
    helper = tmp_path / "hpc-hub-vpn-helper"
    helper.write_bytes(b"the helper")
    assert not pin.check(helper, module), "an empty SHA-256 matches nothing"
    assert pin.pin(helper, module) == SHA
    text = module.read_text(encoding="utf-8")
    assert f'SHA256 = "{SHA}"' in text and '"""The SHA-256' in text
    assert pin.check(helper, module)
    helper.write_bytes(b"changed")
    assert not pin.check(helper, module)
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    res = subprocess.run([sys.executable, str(ROOT / "packaging" / "pin_vpn_helper.py"), "--check", str(helper)],
                         capture_output=True, text=True, env=env, timeout=60)
    assert res.returncode == 1  # the repository's own module is empty


# -- the Windows installer ---------------------------------------------------------------------------------------

def test_the_windows_setup_installs_without_an_administrator():
    """The setup installs for you alone, with no permission prompt, so an account without administrator rights
    installs and updates it. Tauri's "both" mode would ask every administrator for permission at each install and
    update (RequestExecutionLevel highest), even for an install just for them. Installing for everyone (Program
    Files) is the .msi, which every release ships, and the updater keeps updating it with the .msi."""
    tauri = ROOT / "app" / "src-tauri"
    nsis = json.loads((tauri / "tauri.conf.json").read_text(encoding="utf-8"))["bundle"]["windows"]["nsis"]
    assert nsis.get("installMode", "currentUser") == "currentUser"
    sys.path.insert(0, str(ROOT / "packaging"))
    try:
        import release
    finally:
        sys.path.remove(str(ROOT / "packaging"))
    assert (".msi", "windows_x64.msi", ["windows-x86_64-msi"]) in release.KINDS
    wiki = (ROOT / "wiki" / "docs" / "install.md").read_text(encoding="utf-8")
    assert "windows_x64.msi" in wiki and "for everyone" in wiki.lower()
