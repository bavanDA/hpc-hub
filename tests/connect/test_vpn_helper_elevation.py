"""Setting the VPN helper up as admin (hpc_hub/connect/vpn_helper.py run_elevated): the system's own program runs
elevated, copies the helper into an admin-only folder, checks the copy's SHA-256 against the one built into the
backend, and runs only that copy (docs/design/vpn-helper.md)."""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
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
STAGE = r"C:\Program Files\HPC Hub VPN setup.0123456789abcdef"  # windows_stage: a new one for each run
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
    assert line.count("robocopy.exe") == 1, "what it installs is copied by the checked helper itself, not here"
    assert line.count(BUNDLE) == 2 and f'"--from" "{BUNDLE}"' in line, "robocopy and the checked copy read it"
    staged = f'"{stage}\\hpc-hub-vpn-helper.exe"'
    # the copy runs last, after certutil hashed it and findstr found the build's SHA-256
    run = line.index(f"({staged} ")
    assert line.index(f'"{SYS32}\\certutil.exe" -hashfile {staged} SHA256') < run
    assert line.index(f'"{SYS32}\\findstr.exe" /x /i /c:"{SHA}"') < run
    assert f"|| (rd /s /q \"{stage}\" & exit {vpn_helper.NOT_THE_HELPER})" in line


def test_windows_locks_the_stage_to_administrators_before_the_copy():
    """md makes the folder with Program Files' rights, which let Users read it: the copy would show what the elevated
    step read. icacls keeps Administrators and SYSTEM only, before anything is copied."""
    _, params = windows()
    lock = (f'(md "{STAGE}" 2>nul || exit {vpn_helper.NOT_STAGED}) & '
            f'("{SYS32}\\icacls.exe" "{STAGE}" /inheritance:r /grant:r "*S-1-5-32-544:(OI)(CI)F"'
            f' "*S-1-5-18:(OI)(CI)F" >nul || (rd /s /q "{STAGE}" 2>nul & exit {vpn_helper.NOT_STAGED})) & (')
    # first, and md fails if the folder is there: a run never uses, or removes, a folder it didn't make
    assert params.startswith('/d /v:off /s /c "' + lock)
    assert params.index(lock) < params.index("robocopy.exe") < params.index("-hashfile")


def test_windows_copies_the_helper_alone_and_checks_it_before_anything_else_is_read():
    """The app's folder can hold any file, and any number of them: the line copies the helper by its name, never a
    folder (/E, /S), and only a helper with the build's SHA-256 then copies the files it needs (stage.rs bring).
    A program also looks for its DLLs beside itself first, so nothing else goes next to the copy that runs."""
    for args in (ARGS, ["uninstall"], ["clean"]):
        _, params = vpn_helper.windows_elevation(USER_HELPER, args, SHA, SYS32, STAGE)
        copies = re.findall(r'robocopy\.exe" "[^"]*" ("[^"]*" \S+)', params)
        assert copies == [f'"{STAGE}" "hpc-hub-vpn-helper.exe"']
        assert not re.search(r" /(E|S|MIR)\b", params)


def test_windows_copies_only_a_helper_of_at_most_the_largest_size():
    """robocopy /MAX leaves a bigger file out (and says 0, not 1, so the line looks for the copy): NOT_STAGED. 8 and
    up is robocopy's own failure."""
    _, params = windows()
    copy = f'"{STAGE}\\hpc-hub-vpn-helper.exe"'
    staged = f'(rd /s /q "{STAGE}" 2>nul & exit {vpn_helper.NOT_STAGED})'
    assert f"/NP >nul & if errorlevel 8 {staged}) & (if not exist {copy} {staged}) & " in params
    assert vpn_helper.MAX_HELPER == 64 * 1024 * 1024


@pytest.mark.parametrize("unc", [r"\\server\share\vpn", r"\\?\C:\Users\a\vpn", r"\\.\pipe\vpn", "//server/share/vpn"])
def test_windows_refuses_a_network_or_device_path(unc):
    with pytest.raises(VpnError, match="another folder"):
        vpn_helper.windows_elevation(unc + "\\hpc-hub-vpn-helper.exe", ARGS, SHA, SYS32, STAGE)
    with pytest.raises(VpnError, match="another folder"):
        vpn_helper.windows_elevation(USER_HELPER, ["--from", unc], SHA, SYS32, STAGE)


def test_windows_stage_is_in_the_computers_program_files():
    """A new folder for each run: two setups at once (two clusters, or Reset) never share one."""
    first, second = vpn_helper.windows_stage(r"D:\Programs"), vpn_helper.windows_stage(r"D:\Programs")
    assert re.fullmatch(r"D:\\Programs\\HPC Hub VPN setup\.[0-9a-f]{16}", first), first
    assert first != second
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
    value = vpn_helper.windows_elevation(USER_HELPER, ["--pin", "x\\"], SHA, SYS32, STAGE)[1]
    assert '"x\\\\"' in value  # a trailing backslash would swallow the closing quote


def test_windows_installs_only_from_the_helpers_own_folder():
    """--from is the folder the helper ships in; any other is a mistake here."""
    with pytest.raises(ValueError):
        vpn_helper.windows_elevation(USER_HELPER, ["--from", r"C:\Users\Ann Lee\other"], SHA, SYS32, STAGE)
    same = vpn_helper.windows_elevation(USER_HELPER, ["--from", BUNDLE + "\\"], SHA, SYS32, STAGE)[1]
    assert f'"--from" "{BUNDLE}\\\\"' in same


def test_a_line_longer_than_cmd_takes_says_so():
    """cmd.exe takes 8191 characters: a longer line (many gateways or pins) would fail at the prompt with no word."""
    many = [a for i in range(300) for a in ("--gateway", f"vpn{i}.campus-{i}.example.edu")]
    with pytest.raises(VpnError, match=re.escape(t("backend.vpn.helperTooLong"))):
        vpn_helper.windows_elevation(USER_HELPER, ARGS + many, SHA, SYS32, STAGE)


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
                 "/bin/chmod 0700", "/bin/rm -rf", "/bin/kill -9"):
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
def test_macos_removes_its_copy_only_when_it_is_done(tmp_path):
    """The process that watches the copy is ended once that is done. Just forked, it still has the trap its parent had
    set, and would remove the folder in use: so the trap is set after it."""
    line = shlex.split(vpn_helper.macos_shell("/x/hpc-hub-vpn-helper", ["install"], SHA))[-1]
    assert line.count("trap ") == 1 and line.rindex(" & ") < line.index("/bin/kill $w") < line.index("trap ")
    assert line.index("trap ") < line.index("[ $c = 0 ] || exit"), "a copy that failed is removed too"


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
    helper, out = tmp_path / "hpc-hub-vpn-helper", tmp_path / "ran.txt"
    sha = hashlib.sha256(_fake_helper(helper, out)).hexdigest()
    for program, folder in ((helper, tmp_path / "missing"), (tmp_path / "nope", tmp_path)):
        line = vpn_helper.macos_shell(str(program), ["install"], sha, str(folder / "stage.XXXXXX"))
        res = subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, timeout=30)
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


@needs_sh
def test_macos_never_waits_on_a_helper_that_isnt_a_file(tmp_path):
    """A pipe in the helper's place would hold the root shell reading it: it isn't a file, so nothing is read; and a
    read that takes too long (one swapped in after that test) is stopped."""
    helper, out = tmp_path / "hpc-hub-vpn-helper", tmp_path / "ran.txt"
    os.mkfifo(helper)
    stage = str(tmp_path / "stage.XXXXXX")
    line = vpn_helper.macos_shell(str(helper), ["install"], SHA, stage, read_seconds=2)
    res = subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, timeout=30)
    assert res.returncode == vpn_helper.NOT_STAGED and not out.exists()
    assert not list(tmp_path.glob("stage.*"))
    slow = vpn_helper.macos_shell(str(helper), ["install"], SHA, stage, read_seconds=2).replace(
        f'[ -f {shlex.quote(str(helper))} ] && [ ! -L {shlex.quote(str(helper))} ] || exit {vpn_helper.NOT_STAGED}; ',
        "")
    assert slow != line
    started = time.monotonic()
    res = subprocess.run(["/bin/sh", "-c", slow], capture_output=True, text=True, timeout=120)
    assert res.returncode == vpn_helper.NOT_STAGED and time.monotonic() - started < 60
    assert not list(tmp_path.glob("stage.*"))


def osascript(monkeypatch, *answers):
    """osascript as run_elevated starts it: each start gives the next (exit code, stderr), or never ends (None; its
    `ended` then says when it does). What was started: (argv, keywords)."""
    started, left = [], list(answers)

    class Fake:
        def __init__(self, argv, **kwargs):
            started.append((argv, kwargs))
            self.returncode, self.stderr_text = None, ""
            answer = left.pop(0)
            if answer is not None:
                self.end(*answer)
            Fake.last = self

        def end(self, code, err=""):
            self.returncode, self.stderr_text = code, err

        def poll(self):
            return self.returncode

        def communicate(self, input=None, timeout=None):
            if self.returncode is None:
                assert timeout == vpn_helper.ELEVATED_SECONDS
                raise subprocess.TimeoutExpired("osascript", timeout)
            return "", self.stderr_text

        def kill(self):
            raise AssertionError("its prompt may outlive it: nothing then says that it is still open")

    monkeypatch.setattr(vpn_helper.subprocess, "Popen", Fake)
    monkeypatch.setattr(vpn_helper.subprocess, "run", lambda *a, **k: Fake(a[0], **k) and pytest.fail(
        "subprocess.run kills osascript at the time limit"))
    monkeypatch.setattr(vpn_helper, "_waiting", None, raising=False)
    osascript.fake = Fake
    return started


def test_macos_starts_osascript_with_a_fixed_environment(tmp_path, monkeypatch):
    """do shell script runs the line in a root shell that reads its environment before env -i runs: osascript gets
    a fixed one, never the app's."""
    program = tmp_path / "hpc-hub-vpn-helper"
    program.write_bytes(b"the helper")
    monkeypatch.setattr(vpn_helper, "helper_program", lambda: program)
    monkeypatch.setattr(vpn_helper, "HELPER_SHA256", SHA)
    monkeypatch.setattr(vpn_helper, "WINDOWS", False)
    for name, value in (("SHELLOPTS", "xtrace"), ("PS4", "$(touch /tmp/x)"), ("BASH_ENV", "/tmp/x"),
                        ("ENV", "/tmp/x"), ("DYLD_INSERT_LIBRARIES", "/tmp/x.dylib")):
        monkeypatch.setenv(name, value)
    seen = osascript(monkeypatch, (0, ""))
    assert vpn_helper.run_elevated(["uninstall"]) == (0, "")
    [(argv, kwargs)] = seen
    assert argv[0] == "/usr/bin/osascript"
    assert kwargs["env"] == {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_helper_that_isnt_a_file_is_refused_before_any_prompt(shipped):
    program, elevated = shipped
    program.unlink()
    os.mkfifo(program)
    with pytest.raises(VpnError, match=re.escape(t("backend.vpn.helperNotOurs"))):
        vpn_helper.install(["vpn.example.edu"])
    assert not elevated


def test_only_one_elevated_step_runs_at_a_time(shipped, monkeypatch):
    """Two clusters connecting at once, or Reset beside them: one prompt, then the other."""
    import threading
    running, most = [0], [0]

    def admin(program, params):
        running[0] += 1
        most[0] = max(most[0], running[0])
        time.sleep(0.3)
        running[0] -= 1
        return 0, ""

    monkeypatch.setattr(vpn_helper, "_run_as_admin_windows", admin)
    threads = [threading.Thread(target=vpn_helper.run_elevated, args=(["uninstall"],)) for _ in range(3)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert most[0] == 1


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


@pytest.mark.skipif(not _elevated_windows(), reason="Windows, as an administrator (as CI runs)")
def test_windows_never_uses_or_removes_a_stage_that_is_there(tmp_path):
    sys32 = vpn_helper._system32()
    helper = tmp_path / "app" / "hpc-hub-vpn-helper.exe"
    helper.parent.mkdir()
    shutil.copyfile(Path(sys32) / "where.exe", helper)
    stage = tmp_path / "HPC Hub VPN setup"
    stage.mkdir()  # there already: another run's, or anyone's
    program, params = vpn_helper.windows_elevation(str(helper), ["/q", "cmd.exe"], vpn_helper.file_sha256(helper),
                                                   sys32, str(stage))
    res = subprocess.run(f'"{program}" {params}', capture_output=True, text=True, timeout=120)
    assert res.returncode == vpn_helper.NOT_STAGED and stage.is_dir()


@pytest.mark.skipif(sys.platform != "win32" or not os.environ.get("GITHUB_ACTIONS"), reason="GitHub's Windows runner")
def test_ci_runs_the_windows_tests_as_an_administrator():
    """Else every test below would be skipped there with nobody noticing."""
    assert _elevated_windows()


# Runs run_elevated in a process of its own, which the test ends if it takes too long: a permission prompt on a computer
# with nobody at it would wait for ever.
RUN_ELEVATED = """
import json, sys
from pathlib import Path
from hpc_hub.connect import vpn_helper
job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
vpn_helper.helper_program = lambda: Path(job["helper"])
vpn_helper.HELPER_SHA256 = job["sha256"]
print(json.dumps(vpn_helper.run_elevated(job["args"])))
"""


def _says_its_arguments(helper: Path, out: Path) -> None:
    """A program for the helper's place that only writes down what it was started as and its arguments, exactly: pip's
    launcher for Windows with a small Python script inside, one .exe that runs from any folder."""
    import io
    import zipfile

    import pip
    launcher = Path(pip.__file__).parent / "_vendor" / "distlib" / "t64.exe"
    script = ("import json, sys\n"
              f"open({str(out)!r}, 'w', encoding='utf-8').write(json.dumps(sys.argv))\n")
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as z:
        z.writestr("__main__.py", script)
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_bytes(launcher.read_bytes() + f'#!"{sys.executable}" -I\r\n'.encode() + packed.getvalue())


def _longest(args: list[str], length: int) -> list[str]:
    """`args` with gateways added until the whole command is as long as run_elevated ever sends."""
    more = []
    while length > 0:
        host = f"vpn{len(more):04}." + "x" * 40 + ".example.edu"
        more += ["--gateway", host]
        length -= len(f' "--gateway" "{host}"')
    return [*args, *more[:-2]]


@pytest.mark.skipif(not _elevated_windows(), reason="Windows, as an administrator (as CI runs): no prompt then")
@pytest.mark.parametrize("fill", [False, True], ids=["a long name and folder", "as long as HPC Hub ever sends"])
def test_windows_passes_the_whole_setup_line_through_the_permission_prompts_call(tmp_path, fill):
    """run_elevated as a setup calls it: the real line, ShellExecuteEx "runas", cmd.exe, the locked folder in Program
    Files, the SHA-256 check and the copy that runs, which writes its arguments down. Any part of the line lost, and
    they differ or it never runs. This process is an administrator already, so Windows asks nothing; if it did, the
    process that waits for it is ended after two minutes."""
    folder = tmp_path / "Maximiliana Featherstonehaugh-Cholmondeley (CS & Math)" / "AppData" / "Local" / "HPC Hub"
    room = 240 - len(str(folder / "vpn" / "hpc-hub-vpn-helper.exe"))  # Windows' usual limit is 260
    folder = folder / ("x" * (room - 1)) / "vpn" if room > 1 else folder / "vpn"
    helper, out = folder / "hpc-hub-vpn-helper.exe", tmp_path / "ran.json"
    _says_its_arguments(helper, out)
    pin = "pin-sha256:" + "A" * 43 + "="
    sid = "S-1-5-21-" + "-".join(["4294967295"] * 4)
    domain = "a-long-department-name.example.edu"
    args = vpn_helper.install_args([f"vpn.{domain}"], sid, folder, [domain], [(f"vpn.{domain}", pin)])
    sha, sys32 = vpn_helper.file_sha256(helper), vpn_helper._system32()

    def length(args):
        program, params = vpn_helper.windows_elevation(str(helper), args, sha, sys32,
                                                       vpn_helper.windows_stage(vpn_helper._program_files()))
        return len(program) + len(params)

    if fill:
        args = _longest(args, vpn_helper.MAX_LINE - length(args))
        assert length(args) > vpn_helper.MAX_LINE - 100
    assert length(args) > 2080, "longer than the limit old reports give ShellExecute"
    left = set(Path(vpn_helper._program_files()).glob("HPC Hub VPN setup*"))
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"helper": str(helper), "sha256": sha, "args": args}), encoding="utf-8")
    res = subprocess.run([sys.executable, "-c", RUN_ELEVATED, str(job)], capture_output=True, text=True, timeout=120,
                         cwd=ROOT)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == [0, ""]
    ran, *got = json.loads(out.read_text(encoding="utf-8"))
    assert got == args
    assert Path(ran).parent.parent == Path(vpn_helper._program_files()) and Path(ran) != helper
    assert set(Path(vpn_helper._program_files()).glob("HPC Hub VPN setup*")) == left, "its folder is removed"


@pytest.mark.skipif(not _elevated_windows(), reason="Windows, as an administrator (as CI runs): no prompt then")
def test_windows_stops_waiting_for_a_step_that_doesnt_end():
    sys32 = vpn_helper._system32()
    started = time.monotonic()
    code, said = vpn_helper._run_as_admin_windows(sys32 + "\\ping.exe", "-n 9 127.0.0.1", seconds=1)
    assert code == vpn_helper.TIMED_OUT and "1 second" in said
    # it still runs, so its end wasn't waited for; and until it ends, another one isn't started beside it
    assert vpn_helper._run_as_admin_windows(sys32 + "\\cmd.exe", "/d /c exit 7")[0] == vpn_helper.STILL_RUNS
    while (ended := vpn_helper._run_as_admin_windows(sys32 + "\\cmd.exe", "/d /c exit 7")) != (7, ""):
        assert ended[0] == vpn_helper.STILL_RUNS and time.monotonic() - started < 60
        time.sleep(0.5)


# -- folders left by a setup that was stopped --------------------------------------------------------------------

def _left(folder: Path, name: str, old: bool = True) -> Path:
    path = folder / name
    path.mkdir()
    if old:
        os.utime(path, (time.time() - 3600,) * 2)
    return path


@pytest.mark.parametrize("windows", [True, False])
def test_folders_a_stopped_setup_left_are_found(tmp_path, monkeypatch, windows):
    """By the exact name a run gives its folder; never a link, a file, or the folder of a setup that runs now."""
    monkeypatch.setattr(vpn_helper, "WINDOWS", windows)
    monkeypatch.setattr(vpn_helper, "_program_files", lambda: str(tmp_path))
    monkeypatch.setattr(vpn_helper, "STAGE_MACOS", str(tmp_path / "HPC Hub VPN setup.XXXXXX"))
    run, other = ("0123456789abcdef", "aB3xY9") if windows else ("aB3xY9", "0123456789abcdef")
    mine = _left(tmp_path, f"HPC Hub VPN setup.{run}")
    for name in ("HPC Hub VPN", "HPC Hub VPN setup", f"HPC Hub VPN setup.{other}", f"My HPC Hub VPN setup.{run}",
                 f"HPC Hub VPN setup.{run}.old"):
        _left(tmp_path, name)
    _left(tmp_path, f"HPC Hub VPN setup.{run[::-1]}", old=False)
    (tmp_path / f"HPC Hub VPN setup.{run[1:]}0").write_text("a file")
    if sys.platform != "win32":
        link = tmp_path / f"HPC Hub VPN setup.{run[2:]}00"
        link.symlink_to(mine)
        os.utime(link, (time.time() - 3600,) * 2, follow_symlinks=False)  # old too, so its age isn't what hides it
    assert vpn_helper.setups_left() == [mine]
    monkeypatch.setattr(vpn_helper, "_program_files", lambda: str(tmp_path / "missing"))
    monkeypatch.setattr(vpn_helper, "STAGE_MACOS", str(tmp_path / "missing" / "x.XXXXXX"))
    assert vpn_helper.setups_left() == []


def test_reset_and_uninstall_remove_folders_a_stopped_setup_left(monkeypatch):
    """No helper is installed then: the checked helper's `clean` removes only those folders. Nothing left: no prompt."""
    ran, notes, left = [], [], [Path("/x/HPC Hub VPN setup.aB3xY9")]
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: True)
    monkeypatch.setattr(vpn_helper, "installed_version", lambda address=None: None)
    monkeypatch.setattr(vpn_helper, "setups_left", lambda: left)
    monkeypatch.setattr(vpn_helper, "run_elevated", lambda args: ran.append(args) or (0, ""))
    reset.remove_vpn_helper(notes.append)
    reset.remove_vpn_setups(notes.append)
    assert ran == [["clean"]] * 2 and notes == ["Files left by a stopped VPN setup removed"] * 2
    monkeypatch.setattr(vpn_helper, "run_elevated", lambda args: (vpn_helper.CANCELLED, ""))
    reset.remove_vpn_setups(notes.append)
    assert notes[-1] == "Files left by a stopped VPN setup were left in place (permission was not given)"
    left.clear()
    monkeypatch.setattr(vpn_helper, "run_elevated", lambda args: pytest.fail("a prompt for nothing"))
    reset.remove_vpn_helper(notes.append)
    reset.remove_vpn_setups(notes.append)
    left.append(Path("/x"))
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: False)  # Linux
    reset.remove_vpn_setups(notes.append)
    assert len(notes) == 3


def test_reset_says_it_asks_for_permission_before_it_does(monkeypatch):
    from types import SimpleNamespace

    from hpc_hub.api import hub
    from hpc_hub.api.methods import reset as methods
    monkeypatch.setattr(hub, "hub", lambda: SimpleNamespace(clusters=[]))
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: True)
    monkeypatch.setattr(vpn_helper, "setups_left", lambda: [])
    assert methods.info()["note"] == ""
    monkeypatch.setattr(vpn_helper, "setups_left", lambda: [Path("/x/HPC Hub VPN setup.aB3xY9")])
    monkeypatch.setattr(vpn_helper, "WINDOWS", True)
    assert "Windows Command Processor" in methods.info()["note"]
    monkeypatch.setattr(vpn_helper, "WINDOWS", False)
    assert "osascript" in methods.info()["note"]
    calls = []
    monkeypatch.setattr(reset, "remove_vpn_setups", lambda log: calls.append("setups"))
    methods.reset_app(asked=True)
    assert calls == ["setups"]
    methods.reset_app()  # the question came without the note: no prompt out of nowhere
    assert calls == ["setups"]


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
    stage = re.search(r'md "(D:\\Programs\\HPC Hub VPN setup\.[0-9a-f]{16})" 2>nul \|\| ', params)
    assert stage, params  # the computer's own Program Files
    assert f'robocopy.exe" "{folder}" "{stage[1]}" "{program.name}" ' in params
    assert f'/c:"{SHA}"' in params and f'"--from" "{program.parent}"' in params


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
    osascript(monkeypatch, (1, f"0:120: execution error: {vpn_helper.NOT_THE_HELPER_SAID} (90)"))
    with pytest.raises(VpnError, match=re.escape(t("backend.vpn.helperNotOurs"))):
        vpn_helper.install(["vpn.example.edu"])


def test_a_failed_setup_never_reads_as_a_refusal(shipped, monkeypatch):
    """You said No, the setup couldn't make its copy, or it didn't finish in time: each says its own."""
    def says():
        with pytest.raises(VpnError) as e:
            vpn_helper.install(["vpn.example.edu"])
        return str(e.value)

    staged, declined = t("backend.vpn.helperNotStaged"), t("backend.vpn.helperDeclined")
    late = t("backend.vpn.helperTimedOut")
    assert len({staged, declined, late}) == 3 and not any("declined" in s for s in (staged, late))
    monkeypatch.setattr(vpn_helper, "_run_as_admin_windows", lambda p, a: (vpn_helper.NOT_STAGED, ""))
    assert says() == staged
    monkeypatch.setattr(vpn_helper, "_run_as_admin_windows", lambda p, a: (vpn_helper.CANCELLED, ""))
    assert says() == declined
    monkeypatch.setattr(vpn_helper, "WINDOWS", False)
    for err, text in ((f"0:9: execution error: The command exited with a non-zero status. ({vpn_helper.NOT_STAGED})",
                       staged), ("0:9: execution error: User canceled. (-128)", declined)):
        osascript(monkeypatch, (1, err))
        assert says() == text
    osascript(monkeypatch, None)
    assert says() == late


@pytest.mark.parametrize(("code", "key"), [(90, "helperNotOurs"), (91, "helperNotStaged"), (-128, "helperDeclined")])
def test_macos_keeps_the_exit_code_of_a_long_message(shipped, monkeypatch, code, key):
    """osascript puts the exit code at the end of its message, which is as long as the paths in it: the message is cut
    for the log, the code never."""
    monkeypatch.setattr(vpn_helper, "WINDOWS", False)
    long = f"0:9: execution error: head: {'/a long folder' * 60}/hpc-hub-vpn-helper: No such file ({code})\n"
    osascript(monkeypatch, (1, long), (1, long))
    with pytest.raises(VpnError, match=re.escape(t(f"backend.vpn.{key}"))):
        vpn_helper.install(["vpn.example.edu"])
    got, said = vpn_helper.run_elevated(["uninstall"])
    assert got == code and len(said) <= 300 and said.startswith("0:9: execution error") and said.endswith(f"({code})")
    assert vpn_helper.declined(got, said) == (code == -128)


def test_a_path_with_a_number_in_it_is_not_an_exit_code(shipped, monkeypatch):
    monkeypatch.setattr(vpn_helper, "WINDOWS", False)
    osascript(monkeypatch, (1, "0:9: execution error: hpc-hub-vpn-helper: Can't read /Users/a (90) (-128)/x (1)"))
    with pytest.raises(VpnError) as e:
        vpn_helper.install(["vpn.example.edu"])
    assert "Can't read /Users/a (90)" in str(e.value)


def test_macos_never_shows_a_second_prompt_while_one_is_open(shipped, monkeypatch):
    """osascript is not killed at the time limit (its password prompt could outlive it): until it ends, by your answer
    or Cancel, another setup, or Reset, says so and starts none."""
    monkeypatch.setattr(vpn_helper, "WINDOWS", False)
    started = osascript(monkeypatch, None, (0, ""))
    late = re.escape(t("backend.vpn.helperTimedOut"))
    for _ in range(3):
        with pytest.raises(VpnError, match=late):
            vpn_helper.install(["vpn.example.edu"])
    assert vpn_helper.run_elevated(["uninstall"])[0] == vpn_helper.TIMED_OUT
    assert len(started) == 1
    osascript.fake.last.end(1, "User canceled. (-128)")  # Cancel in the first prompt
    assert vpn_helper.run_elevated(["uninstall"]) == (0, "")
    assert len(started) == 2


def test_windows_waits_only_so_long_and_starts_no_second_step_beside_the_first(monkeypatch):
    """The prompt has been answered when the wait starts. A step still there at the limit holds the lock no longer, but
    until it ends another setup, or Reset, says so at once: both would replace the same service and folder."""
    import ctypes
    from types import SimpleNamespace as Fake
    waits, closed, started, running = [], [], [], {77}

    def start(info):
        info._obj.hProcess = 77 + len(started)
        started.append(info)
        return 1

    def wait(handle, ms):
        waits.append((handle, ms))
        return 0x102 if handle in running else 0

    kernel = Fake(WaitForSingleObject=wait, CloseHandle=closed.append, GetExitCodeProcess=lambda h, code: 1)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: Fake(ShellExecuteExW=start), raising=False)
    monkeypatch.setattr(ctypes, "windll", Fake(kernel32=kernel), raising=False)
    monkeypatch.setattr(vpn_helper, "_waiting_windows", None, raising=False)
    code, said = vpn_helper._run_as_admin_windows("cmd.exe", "/c")
    assert waits == [(77, vpn_helper.ELEVATED_SECONDS * 1000)]
    assert code == vpn_helper.TIMED_OUT and "300 seconds" in said
    code, said = vpn_helper._run_as_admin_windows("cmd.exe", "/c")
    assert code == vpn_helper.STILL_RUNS and "still runs" in said
    assert len(started) == 1 and waits[-1] == (77, 0), "no second prompt, and no second wait"
    running.clear()
    assert vpn_helper._run_as_admin_windows("cmd.exe", "/c") == (0, "")
    assert len(started) == 2 and closed == [77, 78]


def test_an_earlier_setup_that_still_runs_is_said_as_that(shipped, monkeypatch):
    """The answer comes at once and no prompt is open: not "didn't finish within 5 minutes". Restarting only HPC Hub
    would make it forget the earlier one, so the text names the computer."""
    monkeypatch.setattr(vpn_helper, "_run_as_admin_windows", lambda p, a: (vpn_helper.STILL_RUNS, "still runs"))
    with pytest.raises(VpnError) as e:
        vpn_helper.install(["vpn.example.edu"])
    said = str(e.value)
    assert "still running" in said and "a few minutes" in said and "restart the computer" in said
    assert "password prompt" not in said and "5 minutes" not in said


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
    with pytest.raises(reset.ResetError):  # No: the uninstall stops there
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
    with pytest.raises(reset.ResetError):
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
    assert run("--module", str(module), "--check", str(tmp_path / "missing")) == 2, "an error is not a refusal"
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
    # each refusal must be the script's own (exit 1), not a crash or a missing file
    assert ('rc=0; python packaging/pin_vpn_helper.py --module "$pins" --check "$changed" || rc=$?; [ "$rc" = 1 ]'
            in flat)
    assert 'rc=0; python packaging/pin_vpn_helper.py --check "$helper" || rc=$?; [ "$rc" = 1 ]' in flat
    assert "\n          ! " not in job, "bash -e ignores a failure under !"
    # bash -e stops at a failed cp only when it is a command of its own, not the first of an && list
    assert '\n          cp "$helper" "$changed"\n          printf x >> "$changed"\n' in job
    assert "python packaging/pe_imports.py --system-only" in flat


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
    check = build[build.index("- name: The VPN helper imports only Windows' own DLLs\n"):]
    check = " ".join(check[:check.index("- name:", 10)].split())
    assert "if: runner.os == 'Windows'" in check
    assert ("python packaging/pe_imports.py --system-only app/src-tauri/vpn/hpc-hub-vpn-helper.exe"
            " app/src-tauri/vpn/hpc-hub-vpn-tunnel.exe") in check
    assert build.index("- name: VPN helper\n") < build.index("- name: The VPN helper imports only Windows' own")


def _pe_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("pe_imports", ROOT / "packaging" / "pe_imports.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_import_check_allows_only_windows_own_dlls():
    """An allow list: Windows' API sets and the DLLs Windows keeps in System32; anything else (Visual C++'s runtime,
    a library a dependency brings) would be looked for beside the program and on the PATH."""
    pe = _pe_module()
    assert pe.not_system(["KERNEL32.dll", "VCRUNTIME140.dll", "msvcp140.dll", "api-ms-win-crt-heap-l1-1-0.dll",
                          "wintun.dll", "ext-ms-win-ntuser-window-l1-1-0.dll", "libssl-3-x64.dll"]) == [
        "VCRUNTIME140.dll", "msvcp140.dll", "wintun.dll", "libssl-3-x64.dll"]
    # what the helper and the tunnel import (rust windows-latest)
    assert pe.not_system(["kernel32.dll", "api-ms-win-core-synch-l1-2-0.dll", "advapi32.dll", "ntdll.dll",
                          "shell32.dll", "combase.dll", "KERNEL32.dll", "WS2_32.dll", "bcryptprimitives.dll"]) == []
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
    assert "KERNEL32.dll" in names and pe.not_system(names) == ["VCRUNTIME140.dll"]
    res = subprocess.run([sys.executable, str(ROOT / "packaging" / "pe_imports.py"), "--system-only",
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
