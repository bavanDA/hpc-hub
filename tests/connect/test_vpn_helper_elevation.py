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
STAGE = r"C:\Program Files\HPC Hub VPN setup"
ARGS = ["install", "--user", "S-1-5-21-1-2-3-1001", "--from", BUNDLE, "--gateway", "vpn.njit.edu",
        "--pin", "vpn.njit.edu=pin-sha256:ab+/cd="]


def windows():
    return vpn_helper.windows_elevation(USER_HELPER, ARGS, SHA, SYS32, STAGE)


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
    stage = STAGE
    for command in commands(line):
        builtin = command in {"if", "md", "copy", "rd", "exit"}
        assert builtin or command.startswith((SYS32 + "\\", stage + "\\")), command
    assert USER_HELPER not in line, "only its folder, for robocopy to read from"
    robocopy = f'"{SYS32}\\robocopy.exe" "{BUNDLE}" "{stage}" "hpc-hub-vpn-helper.exe" /MAX:{vpn_helper.MAX_HELPER} '
    assert robocopy in line
    staged = f'"{stage}\\hpc-hub-vpn-helper.exe"'
    # the copy runs last, after certutil hashed it and findstr found the build's SHA-256
    run = line.index(f"({staged} ")
    assert line.index(f'"{SYS32}\\certutil.exe" -hashfile {staged} SHA256') < run
    assert line.index(f'"{SYS32}\\findstr.exe" /x /i /c:"{SHA}"') < run
    assert f"|| (rd /s /q \"{stage}\" & exit {vpn_helper.NOT_THE_HELPER})" in line


def test_windows_locks_the_stage_to_administrators_before_the_copy():
    """md makes the folder with Program Files' rights, which let Users read it: the copy would show what the elevated
    step read. icacls keeps Administrators and SYSTEM only, in the same && chain, before anything is copied."""
    _, params = windows()
    lock = (f'(md "{STAGE}" && "{SYS32}\\icacls.exe" "{STAGE}" /inheritance:r /grant:r "*S-1-5-32-544:(OI)(CI)F"'
            f' "*S-1-5-18:(OI)(CI)F" >nul || (rd /s /q "{STAGE}" 2>nul & exit {vpn_helper.NOT_STAGED})) & (')
    assert lock in params
    assert params.index(lock) < params.index("robocopy.exe") < params.index("-hashfile")


def test_windows_copies_only_a_helper_of_at_most_the_largest_size():
    """robocopy /MAX leaves a bigger file out (and says 0, not 1, so the line looks for the copy): NOT_STAGED."""
    _, params = windows()
    copy = f'"{STAGE}\\hpc-hub-vpn-helper.exe"'
    assert f"/NP >nul & if not exist {copy} (rd /s /q \"{STAGE}\" 2>nul & exit {vpn_helper.NOT_STAGED})) & " in params
    assert vpn_helper.MAX_HELPER == 64 * 1024 * 1024


@pytest.mark.parametrize("unc", [r"\\server\share\vpn", r"\\?\C:\Users\a\vpn", r"\\.\pipe\vpn", "//server/share/vpn"])
def test_windows_refuses_a_network_or_device_path(unc):
    with pytest.raises(VpnError, match="another folder"):
        vpn_helper.windows_elevation(unc + "\\hpc-hub-vpn-helper.exe", ARGS, SHA, SYS32, STAGE)
    with pytest.raises(VpnError, match="another folder"):
        vpn_helper.windows_elevation(USER_HELPER, ["--from", unc], SHA, SYS32, STAGE)


def test_windows_stage_is_in_the_computers_program_files():
    assert vpn_helper.windows_stage(r"D:\Programs") == r"D:\Programs\HPC Hub VPN setup"
    for odd in ("Programs", r"\\server\share", ""):
        with pytest.raises(VpnError):
            vpn_helper.windows_stage(odd)


def test_windows_never_pipes_or_names_the_users_environment():
    """A pipe makes cmd start %COMSPEC%, and %...% is the environment of whoever allowed the prompt."""
    _, params = windows()
    assert "%" not in params
    assert re.sub(r"\|\|", "", params).count("|") == 0


def test_windows_quotes_each_argument_on_its_own():
    _, params = windows()
    run = params[params.index(f'"{STAGE}\\hpc-hub-vpn-helper.exe" "install"'):]
    for a in ARGS:
        assert f'"{a}"' in run
    folder = vpn_helper.windows_elevation(USER_HELPER, ["--from", "C:\\odd\\"], SHA, SYS32, STAGE)[1]
    assert '"C:\\odd\\\\"' in folder  # a trailing backslash would swallow the closing quote


@pytest.mark.parametrize("odd", ["C:\\Users\\a%PATH%b\\vpn", 'C:\\Users\\a"b\\vpn', "C:\\Users\\a\nb", "x\x00"])
def test_windows_refuses_a_path_cmd_would_change(odd):
    with pytest.raises(VpnError, match="another folder"):
        vpn_helper.windows_elevation(odd + "\\hpc-hub-vpn-helper.exe", ARGS, SHA, SYS32, STAGE)
    with pytest.raises(VpnError):
        vpn_helper.windows_elevation(USER_HELPER, ["--from", odd], SHA, SYS32, STAGE)


def test_a_gateway_or_pin_cmd_would_change_is_named_as_such():
    with pytest.raises(VpnError) as e:
        vpn_helper.windows_elevation(USER_HELPER, ["--gateway", "vpn%x%.example.edu"], SHA, SYS32, STAGE)
    assert "vpn%x%.example.edu" in str(e.value) and "another folder" not in str(e.value)


@pytest.mark.parametrize(("sha", "system32"), [
    ("", SYS32), (SHA.upper(), SYS32), (SHA[:-1], SYS32), (SHA + "0", SYS32),
    (SHA, "System32"), (SHA, r"\Windows\System32"), (SHA, ""),
])
def test_windows_needs_a_sha256_and_an_absolute_system_folder(sha, system32):
    with pytest.raises(ValueError):
        vpn_helper.windows_elevation(USER_HELPER, ARGS, sha, system32, STAGE)


def test_windows_finds_the_hash_in_either_certutil_layout():
    _, params = windows()
    spaced = " ".join(SHA[i:i + 2] for i in range(0, 64, 2))
    assert f'/c:"{SHA}" /c:"{spaced}"' in params


def test_windows_command_fits_cmds_line_limit():
    gateways = [a for g in sorted(vpn_helper.KNOWN_GATEWAYS) for a in ("--gateway", g)]
    domains = [a for d in sorted(vpn_helper.KNOWN_DOMAINS) for a in ("--domain", d)]
    program, params = vpn_helper.windows_elevation(USER_HELPER, ARGS + gateways + domains, SHA, SYS32, STAGE)
    assert len(program) + len(params) < 8000


# -- macOS ---------------------------------------------------------------------------------------------------

def test_macos_runs_apples_programs_by_absolute_path_with_an_empty_environment():
    argv = vpn_helper.macos_elevation("/Applications/HPC Hub.app/Contents/Resources/vpn/hpc-hub-vpn-helper",
                                      ["install", "--user", "501"], SHA)
    assert argv[:2] == ["/usr/bin/osascript", "-e"]
    assert argv[2].startswith('do shell script "/usr/bin/env -i /bin/sh -c ')
    assert argv[2].endswith('" with administrator privileges')
    line = vpn_helper.macos_shell("/x/hpc-hub-vpn-helper", ["install"], SHA)
    for tool in ("/usr/bin/mktemp -d", f"/usr/bin/head -c {vpn_helper.MAX_HELPER}", "/usr/bin/shasum -a 256",
                 "/bin/chmod 0700", "/bin/rm -rf"):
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


@needs_sh
def test_macos_copies_at_most_the_helpers_largest_size(tmp_path):
    """A copy stops at max_bytes (head -c): one bigger is cut short, so its SHA-256 differs and nothing runs."""
    helper, out = tmp_path / "hpc-hub-vpn-helper", tmp_path / "ran.txt"
    sha = hashlib.sha256(_fake_helper(helper, out)).hexdigest()
    stage = str(tmp_path / "stage.XXXXXX")
    line = vpn_helper.macos_shell(str(helper), ["install"], sha, stage, max_bytes=helper.stat().st_size - 1)
    res = subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, timeout=30)
    assert res.returncode == vpn_helper.NOT_THE_HELPER and not out.exists()


def _elevated_windows() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


@pytest.mark.skipif(not _elevated_windows(), reason="Windows, as an administrator (as CI runs): the stage is locked "
                    "to Administrators, so an account that isn't one can't copy into it")
def test_windows_runs_the_line_it_builds(tmp_path):
    """The line itself, run by cmd.exe without a prompt, with the stage in a temporary folder and a copy of Windows'
    where.exe as the helper (it reads its arguments as any program does, and says 0 when it finds a program, 1 when
    not): the copy runs and the stage is gone; one changed byte and nothing runs (90); too big, nothing is copied."""
    sys32 = vpn_helper._system32()
    where = Path(sys32) / "where.exe"
    helper = tmp_path / "app" / "hpc-hub-vpn-helper.exe"
    helper.parent.mkdir()
    shutil.copyfile(where, helper)
    sha = hashlib.sha256(where.read_bytes()).hexdigest()
    stage = tmp_path / "HPC Hub VPN setup"

    def run(args):
        program, params = vpn_helper.windows_elevation(str(helper), args, sha, sys32, str(stage))
        res = subprocess.run(f'"{program}" {params}', capture_output=True, text=True, timeout=120)
        assert not stage.exists(), "the stage is removed whatever happened"
        return res.returncode

    assert run(["/q", "cmd.exe"]) == 0
    assert run(["/q", "no-such-program-for-this-test.exe"]) == 1  # the helper's own failure
    body = bytearray(helper.read_bytes())
    body[-1] ^= 1
    helper.write_bytes(bytes(body))
    assert run(["/q", "cmd.exe"]) == vpn_helper.NOT_THE_HELPER
    with open(helper, "r+b") as f:
        f.truncate(vpn_helper.MAX_HELPER + 1)
    assert run(["/q", "cmd.exe"]) == vpn_helper.NOT_STAGED


# -- before any prompt ----------------------------------------------------------------------------------------

@pytest.fixture
def shipped(tmp_path, monkeypatch):
    program = tmp_path / "hpc-hub-vpn-helper.exe"
    program.write_bytes(b"the helper")
    monkeypatch.setattr(vpn_helper, "helper_program", lambda: program)
    monkeypatch.setattr(vpn_helper, "bundle", lambda: tmp_path)
    monkeypatch.setattr(vpn_helper, "_user_id", lambda: "S-1-5-21-1")
    monkeypatch.setattr(vpn_helper, "_system32", lambda: SYS32)
    monkeypatch.setattr(vpn_helper, "_program_files", lambda: r"D:\Programs")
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
    from pathlib import PureWindowsPath
    folder = PureWindowsPath(program).parent
    assert f'robocopy.exe" "{folder}" "D:\\Programs\\HPC Hub VPN setup" "{program.name}"' in params
    assert f'/c:"{SHA}"' in params
    assert 'md "D:\\Programs\\HPC Hub VPN setup" && ' in params  # the computer's own Program Files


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
    pins = (ROOT / "packaging" / "backend_pins.py").read_text(encoding="utf-8")
    assert 'VPN_HELPER_SHA256 = ""' in pins  # packaging/pin_vpn_helper.py fills it in the release build only
    assert not list((ROOT / "hpc_hub").rglob("*pins*.py")), "never in the package a quick fix replaces"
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
    for windows, words in ((True, ["Windows Command Processor", "Microsoft Windows", "Unknown publisher",
                                   "Show more details", "HPC Hub VPN setup"]),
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
    assert notes[-1] == f"The VPN helper was left in place: {t('backend.vpn.helperNotOurs')}"
    monkeypatch.setattr(vpn_helper, "run_elevated", lambda args: (1, "launchctl bootout failed"))
    reset.remove_vpn_helper(notes.append)
    assert notes[-1] == "The VPN helper was left in place (exit code 1): launchctl bootout failed"
    monkeypatch.setattr(vpn_helper, "run_elevated", lambda args: (1, "0:1: execution error: User canceled. (-128)"))
    reset.remove_vpn_helper(notes.append)
    assert notes[-1] == "The VPN helper was left in place (permission was not given)"


# -- the build's SHA-256 -------------------------------------------------------------------------------------------

def _pin_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("pin_vpn_helper", ROOT / "packaging" / "pin_vpn_helper.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_build_writes_the_helpers_sha256_and_checks_the_shipped_copy(tmp_path):
    pin = _pin_module()
    module = tmp_path / "backend_pins.py"
    shutil.copy(ROOT / "packaging" / "backend_pins.py", module)
    helper = tmp_path / "hpc-hub-vpn-helper"
    helper.write_bytes(b"the helper")
    assert not pin.check(helper, module), "an empty SHA-256 matches nothing"
    assert pin.pin(helper, module) == SHA
    text = module.read_text(encoding="utf-8")
    assert f'VPN_HELPER_SHA256 = "{SHA}"' in text and '"""What the release build pins' in text
    assert pin.check(helper, module)
    helper.write_bytes(b"changed")
    assert not pin.check(helper, module)
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    res = subprocess.run([sys.executable, str(ROOT / "packaging" / "pin_vpn_helper.py"), "--check", str(helper)],
                         capture_output=True, text=True, env=env, timeout=60)
    assert res.returncode == 1  # the repository's own module is empty


def test_the_pin_script_can_write_into_a_copy(tmp_path):
    """--module: the PR tests pin a copy of backend_pins and check against it, as the release build does with the
    real one, without changing the repository's."""
    module = tmp_path / "backend_pins.py"
    shutil.copy(ROOT / "packaging" / "backend_pins.py", module)
    helper = tmp_path / "hpc-hub-vpn-helper"
    helper.write_bytes(b"the helper")
    script = [sys.executable, str(ROOT / "packaging" / "pin_vpn_helper.py")]

    def run(*args):
        return subprocess.run([*script, *args], capture_output=True, text=True, timeout=60).returncode

    assert run("--module", str(module), str(helper)) == 0
    assert f'VPN_HELPER_SHA256 = "{SHA}"' in module.read_text(encoding="utf-8")
    assert run("--module", str(module), "--check", str(helper)) == 0
    assert run("--check", str(helper)) == 1  # the repository's own stays empty
    assert 'VPN_HELPER_SHA256 = ""' in (ROOT / "packaging" / "backend_pins.py").read_text(encoding="utf-8")
    helper.write_bytes(b"the helper, changed")
    assert run("--module", str(module), "--check", str(helper)) == 1


def test_every_pr_pins_and_checks_the_helper_as_the_release_build_does():
    """The rust job (Windows and macOS) builds the helper as Build does, pins a copy of backend_pins with it and
    runs the same --check, and on Windows the import check; it uploads nothing."""
    tests = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    job = tests[tests.index("\n  rust:\n"):]
    job = job[:job.index("\n  mobile:\n")]
    flat = " ".join(job.split())
    assert "upload-artifact" not in job and "secrets." not in job
    assert "CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_RUSTFLAGS: -C target-feature=+crt-static" in job
    assert "cargo build --release --locked --manifest-path app/vpn-helper/Cargo.toml" in flat
    assert 'python packaging/pin_vpn_helper.py --module "$pins" "$helper"' in flat
    assert 'python packaging/pin_vpn_helper.py --module "$pins" --check "$helper"' in flat
    assert 'if python packaging/pin_vpn_helper.py --module "$pins" --check "$changed"; then exit 1; fi' in flat
    assert 'if python packaging/pin_vpn_helper.py --check "$helper"; then exit 1; fi' in flat
    assert "\n          ! " not in job, "bash -e ignores a failure under !"
    assert "python packaging/pe_imports.py --no-vc-runtime" in flat


def _quick_fix_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("quick_fix_for_pins", ROOT / "packaging" / "quick_fix.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SAYS_PIN = ('\nimport os as _os, sys as _sys\nfrom hpc_hub.connect import vpn_helper as _v\n'
            'with open(_os.environ["FIX_MARK"], "a") as _f:\n'
            '    _f.write(" ".join([_v.HELPER_SHA256, _v.__file__, _sys.modules["backend_pins"].__file__]) + "\\n")\n')


def test_a_quick_fix_can_neither_change_nor_blank_the_built_in_sha256(tmp_path):
    """packaging/backend.py imports the frozen backend_pins before a quick fix goes on the path
    (hpc_hub/core/fixload.py), and vpn_helper reads it from sys.modules: the fix's own hpc_hub, built from a source
    whose pin is empty, sees the build's SHA-256; a fix carrying a backend_pins of its own isn't used at all."""
    from tests.core.test_quickfix import keypair, signed
    from tests.core.test_quickfix_load import a_fix, backend, installed, package

    pin, quick_fix = _pin_module(), _quick_fix_module()
    frozen = tmp_path / "frozen"
    frozen.mkdir()
    shutil.copy(ROOT / "packaging" / "backend_pins.py", frozen / "backend_pins.py")
    helper = tmp_path / "helper"
    helper.write_bytes(b"the helper")
    pinned = pin.pin(helper, frozen / "backend_pins.py")
    sk, pub = keypair()

    data = a_fix(package({"core/ssh_bridge.py": SAYS_PIN}))
    fix = installed(tmp_path / "quick-fix", data, signed(sk, data))
    res, mark = backend(tmp_path, fix, pub, "--ssh-bridge", pins=frozen)
    seen, module, pins_file = mark.split()
    assert seen == pinned, res.stderr
    assert "hpc-hub-fix-" in module, "the fix's own vpn_helper ran, with the frozen pin"
    assert Path(pins_file).parent == frozen

    blank = a_fix({**package({"core/ssh_bridge.py": SAYS_PIN}), "py/backend_pins.py": b'VPN_HELPER_SHA256 = ""\n'},
                  number=5)
    fix = installed(tmp_path / "quick-fix", blank, signed(sk, blank), number=5)
    (tmp_path / "mark").unlink()
    res, mark = backend(tmp_path, fix, pub, "--ssh-bridge", pins=frozen, number=5)
    assert "quick fix 5 not used" in res.stderr and "py/backend_pins.py" in res.stderr
    assert mark == "", "the built-in version ran"

    (tmp_path / "dist").mkdir()
    quick_fix.pack(tmp_path / "fix.zip", tmp_path / "dist", ROOT / "hpc_hub", "0.0.0-beta.1", 1)
    import zipfile
    with zipfile.ZipFile(tmp_path / "fix.zip") as z:
        assert not [n for n in z.namelist() if "pins" in n.rsplit("/", 1)[-1]]
    assert quick_fix.needs_build(["packaging/backend_pins.py"]) == ["packaging/backend_pins.py"]


def test_packing_refuses_a_quick_fix_that_carries_the_pins(tmp_path):
    quick_fix = _quick_fix_module()
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "backend_pins.py").write_text('VPN_HELPER_SHA256 = ""\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="backend_pins"):
        quick_fix.pack(tmp_path / "fix.zip", tmp_path / "dist", ROOT / "hpc_hub", "0.0.0-beta.1", 1)


def test_without_the_frozen_pins_nothing_is_trusted(monkeypatch):
    """Run from source (no packaging/backend.py), or with a module of that name from anywhere but sys.modules."""
    monkeypatch.delitem(sys.modules, "backend_pins", raising=False)
    assert vpn_helper.built_in_sha256() == ""
    fake = type(sys)("backend_pins")
    fake.VPN_HELPER_SHA256 = SHA
    monkeypatch.setitem(sys.modules, "backend_pins", fake)
    assert vpn_helper.built_in_sha256() == SHA
    fake.VPN_HELPER_SHA256 = "not a sha"
    assert vpn_helper.built_in_sha256() == ""


def test_the_backend_imports_the_pins_before_any_quick_fix():
    backend = (ROOT / "packaging" / "backend.py").read_text(encoding="utf-8")
    assert backend.index("\nimport backend_pins") < backend.index("fixload.start()")
    spec = (ROOT / "packaging" / "backend.spec").read_text(encoding="utf-8")
    assert '"backend_pins"' in spec  # in the PYZ, not a data file under _MEIPASS (a %TEMP% folder)


# -- the helper's own build ---------------------------------------------------------------------------------------

def test_the_windows_helper_carries_its_c_runtime():
    """Built with +crt-static, so the elevated copy loads no VCRUNTIME140.dll from a folder on the user's PATH; the
    build checks its imports."""
    build = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    step = build[build.index("- name: VPN helper\n"):]
    step = step[:step.index("- name:", 10)]
    assert "CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_RUSTFLAGS: -C target-feature=+crt-static" in step
    check = build[build.index("- name: The VPN helper imports no Visual C++ runtime DLL\n"):]
    check = " ".join(check[:check.index("- name:", 10)].split())
    assert "if: runner.os == 'Windows'" in check
    assert ("python packaging/pe_imports.py --no-vc-runtime app/src-tauri/vpn/hpc-hub-vpn-helper.exe"
            " app/src-tauri/vpn/hpc-hub-vpn-tunnel.exe") in check
    assert build.index("- name: VPN helper\n") < build.index("- name: The VPN helper imports no Visual C++")


def _pe_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("pe_imports", ROOT / "packaging" / "pe_imports.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_import_check_names_the_c_runtime_dlls():
    pe = _pe_module()
    assert pe.vc_runtime(["KERNEL32.dll", "VCRUNTIME140.dll", "msvcp140.dll", "api-ms-win-crt-heap-l1-1-0.dll"]) == [
        "VCRUNTIME140.dll", "msvcp140.dll"]
    assert pe.vc_runtime(["KERNEL32.dll", "ntdll.dll", "bcryptprimitives.dll"]) == []
    with pytest.raises(ValueError):
        pe.imports(b"not a program")


def test_the_import_check_finds_the_c_runtime_in_a_program_that_imports_it():
    """setuptools ships small Windows programs built against VCRUNTIME140.dll: a real PE file on any system."""
    import importlib.util
    spec = importlib.util.find_spec("setuptools")
    found = sorted(Path(spec.origin).parent.glob("cli-64.exe")) if spec and spec.origin else []
    if not found:
        pytest.skip("no setuptools launcher to read")
    pe = _pe_module()
    names = pe.imports(found[0].read_bytes())
    assert "KERNEL32.dll" in names and pe.vc_runtime(names) == ["VCRUNTIME140.dll"]
    res = subprocess.run([sys.executable, str(ROOT / "packaging" / "pe_imports.py"), "--no-vc-runtime",
                          str(found[0])], capture_output=True, text=True, timeout=60)
    assert res.returncode == 1 and "VCRUNTIME140.dll" in res.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="reads a Windows program")
def test_the_import_check_reads_a_windows_program():
    pe = _pe_module()
    names = [n.lower() for n in pe.imports((Path(vpn_helper._system32()) / "cmd.exe").read_bytes())]
    assert "kernel32.dll" in names or any(n.startswith("api-ms-win-") for n in names)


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
