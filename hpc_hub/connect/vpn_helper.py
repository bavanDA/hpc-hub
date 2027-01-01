"""VPN on Windows and macOS: sign in as you, then ask the helper service (docs/design/vpn-helper.md) to run the
tunnel."""

import hashlib
import ipaddress
import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from ..clusters import vpn_domains, vpn_gateways
from ..core import applog
from ..core.config import ClusterConfig
from ..core.paths import TEST_APP, WINDOWS, resources_dir
from ..core.text import message, t
from .vpn import CERT_PIN, CERT_SERVER, Vpn, VpnError, is_server_pin, joined, nm_secrets, shipped_ca, split_errors

# the protocol this app speaks (2: a named tunnel per cluster; 3: DNS suffixes and certificate pins only from the
# helper's install; 4: up needs the server's whole certificate pin); an older helper is installed again
VERSION = "4"
PIPE = r"\\.\pipe\hpc-hub-vpn"
SOCKET = "/var/run/hpc-hub-vpn.sock"
UP_TIMEOUT = 90  # seconds from "up" to the tunnel being there
# the built-in clusters' gateways (never ones from your settings) are always allowed, so adding one later needs no
# new prompt
KNOWN_GATEWAYS = vpn_gateways()
KNOWN_DOMAINS = vpn_domains()  # the same for split DNS: the built-in clusters' DNS suffixes
_said: dict[str, str] = {}  # cluster id -> the helper's tunnel error the log last told (each said once)
# a DNS domain the helper takes (validate.rs is_domain): two labels or more, none empty, none starting or ending
# with "-". A single label ("edu") would send a whole top-level domain's names to the VPN's DNS servers.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
DOMAIN = re.compile(rf"{_LABEL}(?:\.{_LABEL})+")


def is_domain(d: str) -> bool:
    return len(d) <= 253 and bool(DOMAIN.fullmatch(d))


class HelperMissing(VpnError):
    """No helper, or one that speaks another version: it has to be installed (once)."""


def request(message: dict, timeout: float = 15, address: str | None = None) -> dict:
    """One request, one answer (a JSON line each way)."""
    line = (json.dumps(message) + "\n").encode()
    try:
        if WINDOWS and not address:
            data = _pipe(line, timeout)
        else:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(address or SOCKET)
                s.sendall(line)
                data = s.makefile("rb").readline()
    except (FileNotFoundError, ConnectionRefusedError) as e:
        raise HelperMissing(t("backend.vpn.helperMissing")) from e
    except OSError as e:
        raise VpnError(t("backend.vpn.helperUnreachable", error=str(e))) from e
    try:
        answer = json.loads(data)
    except ValueError as e:
        raise VpnError(t("backend.vpn.helperUnreadable")) from e
    if not isinstance(answer, dict):
        raise VpnError(t("backend.vpn.helperUnreadable"))
    return answer


def _pipe(line: bytes, timeout: float) -> bytes:
    """Windows: the helper's named pipe. Busy (it is answering someone else): try again for a moment."""
    deadline = time.monotonic() + min(timeout, 5)
    while True:
        try:
            with open(PIPE, "r+b", buffering=0) as pipe:
                pipe.write(line)
                return pipe.readline()
        except OSError as e:
            if getattr(e, "winerror", 0) != 231 or time.monotonic() > deadline:  # ERROR_PIPE_BUSY
                raise
            time.sleep(0.1)


def _checked(answer: dict) -> dict:
    if not answer.get("ok"):
        if answer.get("error"):
            raise VpnError(t("backend.vpn.helperSaid", error=str(answer["error"])))
        raise VpnError(t("backend.vpn.helperRefused"))
    return answer


def _named(name: str, words: str, error: str) -> str:
    """The first name with these words right after it, else "". Each name is read once, however long it is."""
    return next((m.group(0) for m in re.finditer(name, error) if error.startswith(words, m.end())), "")


def untrusted_server(error: str) -> str:
    """The server named by the helper's "not a gateway this helper was set up for" (validate.rs), else ""."""
    return _named(r"\b[a-z0-9.-]+", " is not a gateway this helper was set up for", error)


def untrusted_domain(error: str) -> str:
    """The domain named by the helper's "not a DNS domain this helper was set up for" (protocol.rs), else ""."""
    return _named(r"\b[A-Za-z0-9.-]+", " is not a DNS domain this helper was set up for", error)


def installed_version(address: str | None = None) -> str | None:
    try:
        return str(request({"op": "version"}, timeout=5, address=address).get("version") or "")
    except HelperMissing:  # quiet: None is the answer, not installed
        return None


# -- installing it (once) ---------------------------------------------------------------------------

def bundle() -> Path:
    """<resources>/vpn: the helper and openconnect that ship with the app."""
    root = resources_dir()
    if not root:
        raise VpnError(t("backend.vpn.noResources"))
    return root / "vpn"


def helper_program() -> Path:
    return bundle() / ("hpc-hub-vpn-helper.exe" if WINDOWS else "hpc-hub-vpn-helper")


def _user_id() -> str:
    """Who may ask the helper: your Windows SID, or your macOS uid."""
    if not WINDOWS:
        return str(os.getuid())
    try:
        res = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=15,
                             creationflags=0x0800_0000)  # CREATE_NO_WINDOW
    except (OSError, subprocess.SubprocessError) as e:  # not there, or it hung
        applog.note(f"vpn: whoami couldn't say who you are: {type(e).__name__}: {e}")
        raise VpnError(t("backend.vpn.noWindowsId")) from e
    sid = res.stdout.strip().rsplit(",", 1)[-1].strip().strip('"')
    if not sid.startswith("S-1-"):
        applog.note(f"vpn: whoami gave no user id (exit code {res.returncode}): {res.stderr.strip()[:200]}")
        raise VpnError(t("backend.vpn.noWindowsId"))
    return sid


def install_args(gateways: list[str], user: str, source: Path, domains: Iterable[str] = (),
                 pins: Iterable[tuple[str, str]] = ()) -> list[str]:
    """The helper takes only what these record: the gateways, the DNS suffixes split DNS may name (the
    built-in clusters' and `domains`), and certificate pins you accepted for a gateway (`pins`: (host, pin))."""
    args = ["install", "--user", user, "--from", str(source)]
    for g in dict.fromkeys(h.lower() for h in [*KNOWN_GATEWAYS, *gateways] if h):
        args += ["--gateway", g]
    for d in dict.fromkeys(d.lower() for d in [*KNOWN_DOMAINS, *domains] if is_domain(d)):
        args += ["--domain", d]
    for host, pin in dict.fromkeys((h.lower(), p) for h, p in pins):
        args += ["--pin", f"{host}={pin}"]
    return args


# -- running it as admin ----------------------------------------------------------------------------
# The helper ships in the app's folder, which on a per-user install its user (and any program running as them) can
# change. So the elevated step never runs it from there: the system's own program (Windows' cmd.exe, macOS's
# osascript and /bin/sh, by absolute path) copies it into a folder only administrators can change, checks the copy's
# SHA-256 against the one built into this backend (built_in_sha256), and runs only that copy. The prompt then names
# Microsoft's or Apple's program, never one from the app's folder.


def built_in_sha256() -> str:
    """The helper's SHA-256 the release build froze into this backend (packaging/backend_pins.py), read only from the
    module packaging/backend.py imported before any quick fix went on the path (core/fixload.py): never imported here,
    where a module of that name in a quick fix would be found first. "" when run from source, or if it isn't a
    SHA-256."""
    pins = sys.modules.get("backend_pins")
    value = getattr(pins, "VPN_HELPER_SHA256", "")
    return value if isinstance(value, str) and SHA256_HEX.fullmatch(value) else ""


SHA256_HEX = re.compile(r"[0-9a-f]{64}")
HELPER_SHA256 = built_in_sha256()
# in Program Files, beside the helper's own HPC Hub VPN (main.rs paths::DIR); each run adds 16 hex digits of its own
STAGE_NAME = "HPC Hub VPN setup"
# mktemp makes it fresh (0700, root's) under /Library/Application Support, which only root can change
STAGE_MACOS = "/Library/Application Support/HPC Hub VPN setup.XXXXXX"
NOT_THE_HELPER = 90  # the elevated step's exit code: the copy isn't the helper this HPC Hub was built with
NOT_STAGED = 91  # ... it couldn't make the admin-only copy
TIMED_OUT = -1  # the elevated step (macOS: or its password prompt) was still there after ELEVATED_SECONDS
STILL_RUNS = -3  # Windows: a step before this one is still there, so this one wasn't started, and nobody was asked
ELEVATED_SECONDS = 300
MAX_LINE = 8000  # cmd.exe takes 8191 characters
READ_SECONDS = 60  # macOS: how long reading the helper may take (a few MB from this computer's disk)
# macOS: all osascript gets of an environment. Its root shell reads what it is given (bash takes SHELLOPTS and PS4
# from there) before the line's own env -i runs.
_OSASCRIPT_ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
_elevating = threading.Lock()  # one elevated step, and one prompt, at a time
_waiting: subprocess.Popen | None = None  # macOS: an osascript still there after ELEVATED_SECONDS (_run_osascript)
_waiting_windows: int | None = None  # Windows: the process of a step still there then (_run_as_admin_windows)
# what one run's folder is called, exactly: windows_stage's 16 hex digits, mktemp's 6 letters and digits
_STAGE_RUN = {True: re.compile(re.escape(STAGE_NAME) + r"\.[0-9a-f]{16}"),
              False: re.compile(re.escape(STAGE_NAME) + r"\.[A-Za-z0-9]{6}")}
STAGE_BUSY = 120  # seconds: a folder changed this recently may be a setup that runs now (stage.rs BUSY)
# the largest helper the elevated step copies (the helper is a few MB): one bigger is never copied (Windows) or is cut
# short, so its SHA-256 differs (macOS)
MAX_HELPER = 64 * 1024 * 1024
# cmd.exe expands %...% even inside quotes, and a quote would end one; the rest are plain text inside quotes
_NOT_FOR_CMD = re.compile(r'["%\x00-\x1f]')
# Administrators and SYSTEM, by their well-known SIDs (a name would be in the computer's language)
_ADMINS_ONLY = '/inheritance:r /grant:r "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F"'


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _cmd_quoted(text: str, path: bool = True) -> str:
    """`text` in double quotes for cmd.exe, as a path for its own commands or one argument of a program it starts
    (backslashes before the closing quote doubled, as programs read them). VpnError for what can't be quoted, and
    for a path on a network share or a device (one starting with two backslashes): only a folder on this computer."""
    if path and text.startswith(("\\\\", "//")):
        raise VpnError(t("backend.vpn.helperPathOdd", path=text))
    if _NOT_FOR_CMD.search(text):
        raise VpnError(t("backend.vpn.helperPathOdd" if path else "backend.vpn.helperValueOdd",
                         path=text, value=text))
    return '"' + re.sub(r"(?<!\\)(\\+)$", r"\1\1", text) + '"'


def windows_stage(program_files: str) -> str:
    """The admin-only folder one elevated step copies the helper into: in Program Files, as Windows names it, with a
    name of its own, so two runs (from two HPC Hubs even) never share one."""
    folder = PureWindowsPath(program_files)
    if program_files.startswith(("\\\\", "//")) or not folder.drive.endswith(":") or not folder.is_absolute():
        raise VpnError(t("backend.vpn.helperFailed", why=f"Program Files is not a folder on this computer: {folder}"))
    return str(folder / f"{STAGE_NAME}.{secrets.token_hex(8)}")


def windows_elevation(helper: str, args: list[str], sha256: str, system32: str, stage: str) -> tuple[str, str]:
    """(program, parameters) for ShellExecuteEx "runas": Windows' cmd.exe (verified publisher Microsoft Windows at
    the prompt), which as administrator makes `stage` (windows_stage) and locks it to Administrators and SYSTEM
    (icacls), copies `helper` into it (robocopy, only if it is at most MAX_HELPER bytes), checks the copy's SHA-256
    with certutil, runs only that copy with `args`, and removes `stage`. A `stage` that is there already is neither
    used nor removed. Its exit code: the helper's (0 or 1), NOT_THE_HELPER or NOT_STAGED. /d: no AutoRun commands;
    /v:off: ! is plain text; no pipe (a pipe starts %COMSPEC%, which the user's environment names).
    --from in `args` is the helper's own folder. Nothing else in it is read here: the checked copy itself brings the
    files it installs into `stage`, by name and within limits (app/vpn-helper/src/stage.rs bring)."""
    if not SHA256_HEX.fullmatch(sha256):
        raise ValueError(f"not a SHA-256: {sha256!r}")
    folder = PureWindowsPath(system32)
    if not folder.drive or not folder.is_absolute():
        raise ValueError(f"not an absolute folder: {system32!r}")
    q = _cmd_quoted
    source = PureWindowsPath(helper)
    app, name = q(str(source.parent)), q(source.name, path=False)
    s, copy = q(stage), q(f"{stage}\\{source.name}")
    sums = q(f"{stage}\\sha256.txt")
    quoted = []
    for before, a in zip(["", *args[:-1]], args, strict=True):
        if before == "--from":
            q(a)  # refuses what cmd.exe or a network share would change
            if PureWindowsPath(a) != source.parent:
                raise ValueError(f"--from is not the helper's own folder: {a!r}")
        quoted.append(q(a, path=before == "--from"))
    tool = {name: q(str(folder / f"{name}.exe")) for name in ("icacls", "robocopy", "certutil", "findstr")}
    spaced = " ".join(sha256[i:i + 2] for i in range(0, 64, 2))  # certutil before Windows 10 spaced its bytes
    staged = f"rd /s /q {s} 2>nul & exit {NOT_STAGED}"
    # robocopy copies a file only if it is at most /MAX bytes, and says nothing of one it left out; 8 and up: it failed
    options = f"/MAX:{MAX_HELPER} /COPY:D /R:0 /W:0 /NJH /NJS /NFL /NDL /NP >nul & if errorlevel 8 ({staged})"
    line = (f"(md {s} 2>nul || exit {NOT_STAGED}) & "  # md fails if it is there
            # locked before anything is in it: md gives it Program Files' rights, which let every user read it
            f"({tool['icacls']} {s} {_ADMINS_ONLY} >nul || ({staged})) & "
            f"({tool['robocopy']} {app} {s} {name} {options}) & "
            f"(if not exist {copy} ({staged})) & "
            f"({tool['certutil']} -hashfile {copy} SHA256 >{sums} || ({staged})) & "
            f'({tool["findstr"]} /x /i /c:"{sha256}" /c:"{spaced}" {sums} >nul'
            f" || (rd /s /q {s} & exit {NOT_THE_HELPER})) & "
            f"({' '.join([copy, *quoted])} && (rd /s /q {s} & exit 0) || (rd /s /q {s} & exit 1))")
    program, params = str(folder / "cmd.exe"), f'/d /v:off /s /c "{line}"'
    if len(program) + len(params) > MAX_LINE:
        raise VpnError(t("backend.vpn.helperTooLong"))
    return program, params


def macos_elevation(helper: str, args: list[str], sha256: str, stage: str = STAGE_MACOS) -> list[str]:
    """The osascript command that runs macos_shell(...) as root: macOS asks your password for osascript."""
    line = macos_shell(helper, args, sha256, stage)
    return ["/usr/bin/osascript", "-e", f'do shell script "{_applescript(line)}" with administrator privileges']


def macos_shell(helper: str, args: list[str], sha256: str, stage: str = STAGE_MACOS,
                max_bytes: int = MAX_HELPER, read_seconds: int = READ_SECONDS) -> str:
    """The shell command that, as root, copies at most `max_bytes` of `helper` into a fresh root-only folder (mktemp
    under `stage`), checks the copy's SHA-256, runs only that copy with `args`, and removes the folder. Its exit code:
    the helper's, NOT_THE_HELPER or NOT_STAGED. Everything by absolute path, with an empty environment (env -i; the
    shell that starts it gets _OSASCRIPT_ENV), so nothing of the user's changes what runs as root. A `helper` that
    isn't a file (a pipe would never end) is not read, and reading stops after `read_seconds`."""
    if not SHA256_HEX.fullmatch(sha256):
        raise ValueError(f"not a SHA-256: {sha256!r}")
    q = shlex.quote
    copy, h = f'"$s"/{q(PurePosixPath(helper).name)}', q(helper)
    script = "; ".join([
        f"[ -f {h} ] && [ ! -L {h} ] || exit {NOT_STAGED}",
        f"s=$(/usr/bin/mktemp -d {q(stage)}) || exit {NOT_STAGED}",
        f"/usr/bin/head -c {int(max_bytes)} {h} > {copy} & p=$!",
        # its output goes nowhere: osascript waits for whatever still holds its own
        f"( /bin/sleep {int(read_seconds)}; /bin/kill -9 $p ) >/dev/null 2>&1 & w=$!",
        "wait $p 2>/dev/null; c=$?",
        "/bin/kill $w 2>/dev/null",
        # only now: a shell just forked still has its parent's trap, and the one ended above would run it
        "trap '/bin/rm -rf \"$s\"' EXIT",
        f"[ $c = 0 ] || exit {NOT_STAGED}",
        f"h=$(/usr/bin/shasum -a 256 {copy}) || exit {NOT_STAGED}",
        f'if [ "${{h%% *}}" != {sha256} ]; then echo {q(NOT_THE_HELPER_SAID)} >&2; exit {NOT_THE_HELPER}; fi',
        f"/bin/chmod 0700 {copy} || exit {NOT_STAGED}",
        " ".join([copy, *map(q, args)]),
    ])
    return f"/usr/bin/env -i /bin/sh -c {q(script)}"


NOT_THE_HELPER_SAID = "the VPN helper is not the one this HPC Hub was built with"


def _system32() -> str:
    """Windows' own System32 folder, from Windows itself (not %SystemRoot%, which your environment can change)."""
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
    if not 0 < n < len(buf):
        raise VpnError(t("backend.vpn.helperFailed", why="Windows didn't say where its System32 folder is"))
    return buf.value


def _program_files() -> str:
    """Windows' own Program Files folder (FOLDERID_ProgramFiles), from Windows itself, not a name typed in here."""
    import ctypes
    from ctypes import wintypes

    class Guid(ctypes.Structure):
        _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]

    # FOLDERID_ProgramFiles {905e63b6-c1bf-494e-b29c-65b732d3d21a}
    folder_id = Guid(0x905E63B6, 0xC1BF, 0x494E, (ctypes.c_ubyte * 8)(0xB2, 0x9C, 0x65, 0xB7, 0x32, 0xD3, 0xD2, 0x1A))
    path = ctypes.c_wchar_p()
    shell = ctypes.WinDLL("shell32")
    shell.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(Guid), wintypes.DWORD, wintypes.HANDLE,
                                           ctypes.POINTER(ctypes.c_wchar_p)]
    shell.SHGetKnownFolderPath.restype = ctypes.c_long
    try:
        if shell.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(path)) != 0 or not path.value:
            raise VpnError(t("backend.vpn.helperFailed", why="Windows didn't say where its Program Files folder is"))
        return path.value
    finally:
        ctypes.windll.ole32.CoTaskMemFree(path)


def setups_left() -> list[Path]:
    """The admin-only folders of setups that were stopped (a shutdown) before they removed theirs: by a run's exact
    name, where only an administrator can make one. Never a link, nor the folder of a setup that may run now. The helper
    removes them, at the next setup and at `uninstall` and `clean` (stage.rs clean, which looks again)."""
    try:
        parent = Path(_program_files()) if WINDOWS else Path(STAGE_MACOS).parent
        with os.scandir(parent) as entries:
            return sorted(Path(e.path) for e in entries
                          if _STAGE_RUN[WINDOWS].fullmatch(e.name) and e.is_dir(follow_symlinks=False)
                          and not e.is_junction()
                          and abs(time.time() - e.stat(follow_symlinks=False).st_mtime) > STAGE_BUSY)
    except (OSError, VpnError) as e:  # nothing to ask permission for then
        applog.note(f"vpn: couldn't look for folders a stopped VPN setup left: {type(e).__name__}: {e}")
        return []


def prompt_note() -> str:
    """What the system's permission prompt shows, said before it shows: a prompt naming anything else isn't ours."""
    return t("backend.vpn.promptWindows") if WINDOWS else t("backend.vpn.promptMac")


def run_elevated(args: list[str]) -> tuple[int, str]:
    """Run the shipped helper with `args` as admin: Windows shows its UAC prompt, macOS asks your password. Blocking.
    The elevated step runs only a copy with the helper's SHA-256 built into this backend (windows_elevation,
    macos_elevation); the copy here is checked first too, so a changed one fails before any prompt. One at a time: a
    second one's prompt comes after the first was answered (_run_osascript). (exit code, what it said)."""
    program = helper_program()
    if not program.exists():
        raise VpnError(t("backend.vpn.helperNotShipped", program=str(program)))
    if not HELPER_SHA256:  # a build from source: its helper has no list of files to install either
        raise VpnError(t("backend.vpn.helperNoSha"))
    try:
        same = program.is_file() and file_sha256(program) == HELPER_SHA256  # reading a pipe would never end
    except OSError as e:
        raise VpnError(t("backend.vpn.helperFailed", why=str(e))) from e
    if not same:
        applog.note(f"vpn: {program} is not the VPN helper this HPC Hub was built with")
        raise VpnError(t("backend.vpn.helperNotOurs"))
    try:
        with _elevating:
            if WINDOWS:
                return _run_as_admin_windows(*windows_elevation(str(program), args, HELPER_SHA256, _system32(),
                                                                windows_stage(_program_files())))
            return _run_osascript(macos_elevation(str(program), args, HELPER_SHA256))
    except (OSError, subprocess.SubprocessError) as e:  # no osascript
        return -2, f"{type(e).__name__}: {e}"


def _run_osascript(argv: list[str]) -> tuple[int, str]:
    """Run osascript and wait for it, up to ELEVATED_SECONDS (nobody typed the password, or the setup hung). It isn't
    killed then: its password prompt could stay open without it, and the root step it started runs on. Until it ends,
    a later call starts none, so there is never a second prompt beside an open one."""
    global _waiting
    if _waiting is not None and _waiting.poll() is None:
        return TIMED_OUT, "TimeoutExpired: an earlier setup's password prompt is still open, or that setup still runs"
    _waiting = None
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            text=True, errors="replace", env=dict(_OSASCRIPT_ENV))
    try:
        said = proc.communicate(timeout=ELEVATED_SECONDS)[1]
    except subprocess.TimeoutExpired:
        _waiting = proc
        return TIMED_OUT, f"TimeoutExpired: not finished after {ELEVATED_SECONDS} seconds"
    return osascript_result(proc.returncode, said)


def osascript_result(code: int, said: str) -> tuple[int, str]:
    """(exit code, message) of an osascript that ended. It exits with 1 whatever failed, and puts the script's own exit
    code, or its own error (USER_CANCELED), in brackets at the very end of its message: read before a long message
    (one with long paths) is cut to 300 characters, which keeps its start and its end."""
    said = said.strip()
    m = re.search(r"\((-?\d+)\)$", said)
    if code and m:
        code = int(m[1]) or code
    return code, said if len(said) <= 300 else f"{said[:200]} ... {said[-95:]}"


def install(gateways: list[str], domains: Iterable[str] = (), pins: Iterable[tuple[str, str]] = ()) -> None:
    """Install (or upgrade) the helper as admin (run_elevated). Blocking."""
    if TEST_APP and installed_version() is not None:  # the installed app uses that one, set up for its servers
        raise VpnError(t("backend.vpn.helperOfTheApp"))
    code, said = run_elevated(install_args(gateways, _user_id(), bundle(), domains, pins))
    if code != 0:
        applog.note(f"vpn: installing the VPN helper failed (exit code {code})" + (f": {said}" if said else ""))
        # report 20261215-c3f7fe: "permission was not given, or it failed" said neither; say which it was
        if declined(code, said):
            raise VpnError(t("backend.vpn.helperDeclined"))
        if code == NOT_THE_HELPER:
            raise VpnError(t("backend.vpn.helperNotOurs"))
        if code == NOT_STAGED:
            raise VpnError(t("backend.vpn.helperNotStaged"))
        if code == TIMED_OUT:
            raise VpnError(t("backend.vpn.helperTimedOut"))
        if code == STILL_RUNS:
            raise VpnError(t("backend.vpn.helperStillRuns"))
        raise VpnError(t("backend.vpn.helperFailed", why=said or t("backend.vpn.exitCode", code=code)))
    for _ in range(20):  # the service needs a moment to start
        if installed_version() == VERSION:
            return
        time.sleep(0.5)
    raise VpnError(t("backend.vpn.helperSilent"))


def standard_user() -> bool:
    """Windows: this account isn't an administrator, so its permission prompt asks for an administrator's name and
    password, which most students don't have. (An administrator with UAC only clicks Yes.)"""
    if not WINDOWS:
        return False
    import ctypes
    from ctypes import wintypes
    try:
        token = wintypes.HANDLE()
        if not ctypes.windll.advapi32.OpenProcessToken(ctypes.windll.kernel32.GetCurrentProcess(), 0x0008,  # QUERY
                                                       ctypes.byref(token)):
            return False
        kind, size = ctypes.c_int(), wintypes.DWORD()
        ok = ctypes.windll.advapi32.GetTokenInformation(token, 18, ctypes.byref(kind), ctypes.sizeof(kind),  # Type
                                                         ctypes.byref(size))
        ctypes.windll.kernel32.CloseHandle(token)
        # 1 default (no split token): a standard account, unless this already runs as admin; 3 limited: an admin
        return bool(ok) and kind.value == 1 and not ctypes.windll.shell32.IsUserAnAdmin()
    except (AttributeError, OSError) as e:  # taken as an account that can set up the helper: it asks then
        applog.note(f"vpn: couldn't tell whether this Windows account is a standard one: {type(e).__name__}: {e}")
        return False


# Other ways in that need no administrator, said when this computer's account can't set up the helper
NO_ADMIN = t("backend.vpn.noAdmin")


def _applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


CANCELLED = 1223  # Windows' ERROR_CANCELLED: No at the UAC prompt
USER_CANCELED = -128  # osascript's: Cancel at the password prompt


def declined(code: int, said: str) -> bool:
    """You said No at the permission prompt: Windows' UAC (CANCELLED), or macOS's password prompt (osascript's
    "User canceled. (-128)")."""
    return code in (CANCELLED, USER_CANCELED) or said.endswith(f"({USER_CANCELED})")


def admin_result(started: bool, last_error: int, exit_code: int) -> tuple[int, str]:
    """What _run_as_admin_windows says: the program's exit code, or why Windows didn't start it."""
    if started:
        return exit_code, ""
    if last_error == CANCELLED:
        return CANCELLED, ""
    return last_error or 1, f"Windows didn't start it (error {last_error})"


def _run_as_admin_windows(program: str, parameters: str, seconds: int = ELEVATED_SECONDS) -> tuple[int, str]:
    """ShellExecuteEx with "runas" (the UAC prompt) for `program` (Windows' own, windows_elevation), then wait for
    it: its exit code, or CANCELLED if you said No, or Windows' error if it didn't start (admin_result). The prompt
    has been answered when the wait starts; a step not done after `seconds` is left to itself (TIMED_OUT: only an
    administrator can end it). Until it ends, a later call says so at once and starts none: two at a time would replace
    the same service and folder."""
    global _waiting_windows
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]
    kernel = ctypes.windll.kernel32
    if _waiting_windows is not None:
        if kernel.WaitForSingleObject(_waiting_windows, 0) == 0x102:  # WAIT_TIMEOUT
            return STILL_RUNS, "an earlier setup still runs"
        kernel.CloseHandle(_waiting_windows)
        _waiting_windows = None
    info = Info(cbSize=ctypes.sizeof(Info), fMask=0x40, lpVerb="runas", lpFile=program,  # NOCLOSEPROCESS
                lpParameters=parameters, nShow=0)
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        return admin_result(False, ctypes.get_last_error(), 0)  # No at the prompt, or it didn't start
    if kernel.WaitForSingleObject(info.hProcess, seconds * 1000) == 0x102:
        _waiting_windows = info.hProcess
        return TIMED_OUT, f"TimeoutExpired: not finished after {seconds} second{'' if seconds == 1 else 's'}"
    code = wintypes.DWORD()
    kernel.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    kernel.CloseHandle(info.hProcess)
    return admin_result(True, 0, code.value)


# -- the tunnel -----------------------------------------------------------------------------------------

def tunnel_name(cluster_id: str, own: str = "test-" if TEST_APP else "") -> str:
    """The helper's name for a cluster's tunnel: 1 to 32 of a-z, 0-9 and -. own: a test build's tunnels
    have names of their own, so it never ends the installed app's."""
    name = re.sub(r"[^a-z0-9-]+", "-", own + cluster_id.lower()).strip("-")[:32].strip("-")
    return name or "vpn"


def side_by_side(cfg: ClusterConfig) -> bool:
    """Can this cluster's VPN run beside another one? Its traffic and its DNS must both stay to itself: split
    tunnel with routes, and (where the helper runs it) the domains its DNS servers answer for."""
    v = cfg.vpn
    return v.split_tunnel and bool(v.routes.split()) and (not needs_helper() or bool(v.domains.split()))


def split_domains(cfg: ClusterConfig) -> list[str]:
    """The DNS domains a split tunnel sends to the VPN's DNS servers (none for a full tunnel)."""
    return [d.lstrip("~") for d in cfg.vpn.domains.split()] if cfg.vpn.split_tunnel else []


def domain_errors(cfg: ClusterConfig) -> list[str]:
    """The split DNS domains the helper would refuse (validate.rs is_domain), said before it is asked or set up."""
    return [t("backend.vpn.notDomain", domain=d) for d in split_domains(cfg) if not is_domain(d)]


def certificate_to_trust(log: list, url: str, pin: str) -> str:
    """openconnect in the helper couldn't check `url`'s server certificate by itself (its trust store lacks the root,
    as at sign-in on Windows: vpn.Vpn._certificate) and said the pin to trust it with. That pin, when it is the
    sign-in's (`pin`, which the sign-in's checks vouched for); else ""."""
    lines = [str(line) for line in log or []]
    server = next((m.group(1) for line in reversed(lines) if (m := CERT_SERVER.search(line))), "")
    said = next((m.group(1) for line in reversed(lines) if (m := CERT_PIN.search(line))), "")
    host = urlsplit(url).hostname or ""
    return said if pin and said == pin and server.lower() == host.lower() else ""


def up_request(cfg: ClusterConfig, auth: dict[str, str]) -> dict:
    """What the helper gets for "up": the gateway, the sign-in's cookie and certificate pin, the split routes."""
    v = cfg.vpn
    secrets = nm_secrets(auth, v.gateway)
    # the helper refuses an up without a whole pin. It gives openconnect the pin only when an administrator recorded it
    # (config.json); otherwise openconnect checks the certificate against the certificate authorities
    if not is_server_pin(secrets["gwcert"]):
        raise VpnError(t("backend.vpn.noServerPin"))
    url = secrets["gateway"] if "://" in secrets["gateway"] else f"https://{secrets['gateway']}"
    routes = [str(ipaddress.ip_network(n, strict=False)) for n in v.routes.split()] if v.split_tunnel else []
    domains = split_domains(cfg)
    return {"op": "up", "name": tunnel_name(cfg.id), "url": url, "cookie": secrets["cookie"],
            "servercert": secrets["gwcert"], "useragent": v.useragent, "protocol": v.protocol,
            "resolve": secrets["resolve"],
            "routes": routes, "domains": domains}


class HelperVpn(Vpn):
    """Vpn for Windows and macOS: same sign-in (with the openconnect that ships with the app), the tunnel through
    the helper. confirm(title, text) asks you before the one-time install; False: you said no. Used for VPN only
    (vpn_only: the computer's other programs), and to connect a cluster when this HPC Hub lacks its own VPN
    (vpn_local)."""

    def __init__(self, cfg: ClusterConfig, log: Callable[[str], None],
                 confirm: Callable[[str, str], bool] = lambda title, text: False, address: str | None = None,
                 vpn_only: bool = False):
        super().__init__(cfg, log)
        self.confirm = confirm
        self.vpn_only = vpn_only
        self.address = address  # tests: a socket of their own
        self.openconnect = str(openconnect_program())
        self.external_browser = ""  # SAML gateways use the in-app sign-in (vpn_sso), not an external browser
        # macOS: the shipped openconnect knows no system certificates, so it gets the list beside it
        self.extra_args = shipped_ca(self.openconnect)

    def ensure_profile(self) -> None:
        if not self.cfg.vpn.gateway:
            raise VpnError(t("backend.vpn.addressEmpty"))
        errors = split_errors(self.cfg) or domain_errors(self.cfg)
        if errors:
            raise VpnError(joined(errors))
        there = installed_version(self.address)
        if TEST_APP and there is not None:
            if there != VERSION:
                raise VpnError(t("backend.vpn.helperOfTheApp"))
            app = {"op": "status", "name": tunnel_name(self.cfg.id, own="")}
            if _checked(request(app, address=self.address)).get("state") == "up":
                raise VpnError(t("backend.vpn.upInTheApp"))
        if there == VERSION:
            return
        host = urlsplit(self.cfg.vpn.gateway if "//" in self.cfg.vpn.gateway else "//" + self.cfg.vpn.gateway)
        system = "Windows" if WINDOWS else "macOS"
        standard = standard_user()
        if standard:
            text = t("backend.vpn.askAdmin", ways=NO_ADMIN)
        elif self.vpn_only:
            text = t("backend.vpn.askVpnOnly", system=system)
        else:
            text = t("backend.vpn.askOnce", system=system)
        # what the system's prompt will show is said first, so a prompt naming something else can be told apart
        if not self.confirm(t("backend.vpn.confirmTitle"), f"{text} {prompt_note()}"):  # Not now: nothing changes
            if self.vpn_only:
                raise VpnError(t("backend.vpn.vpnOnlyNeedsHelperNoAdmin", ways=NO_ADMIN) if standard
                               else t("backend.vpn.vpnOnlyNeedsHelper"))
            if standard:
                raise VpnError(t("backend.vpn.needsHelperNoAdmin", ways=NO_ADMIN))
            raise VpnError(t("backend.vpn.needsHelper"))
        self.log("Installing the VPN helper")
        try:
            install([host.hostname or self.cfg.vpn.gateway], domains=split_domains(self.cfg))
        except VpnError as e:
            if self.vpn_only:
                raise VpnError(t("backend.vpn.vpnOnlyInstallFailedNoAdmin", error=message(e), ways=NO_ADMIN)
                               if standard else t("backend.vpn.vpnOnlyInstallFailed", error=message(e))) from e
            raise VpnError(t("backend.vpn.installFailedNoAdmin", error=message(e), ways=NO_ADMIN)) if standard else e
        self.log("VPN helper installed")

    def _set_up_again(self, text: str, refused: str, said: str, hosts: tuple[str, ...] = (),
                      pins: tuple[tuple[str, str], ...] = ()) -> None:
        """Install the helper again for this cluster (its gateway and DNS suffixes, and `hosts` and `pins`), which
        asks your permission once more: `text` says why. No: VpnError(refused)."""
        if not self.confirm(t("backend.vpn.confirmTitle"), f"{text} {prompt_note()}"):
            raise VpnError(refused)
        self.log(said)
        host_of = urlsplit(self.cfg.vpn.gateway if "//" in self.cfg.vpn.gateway else "//" + self.cfg.vpn.gateway)
        gateways = list(dict.fromkeys([host_of.hostname or self.cfg.vpn.gateway, *hosts]))
        install(gateways, domains=split_domains(self.cfg), pins=pins)

    def _trust_again(self, host: str) -> None:
        """The helper was set up before HPC Hub knew the server the gateway handed you to (Yale's vpn3-6): set it up
        again with the servers known now, which asks your permission once more."""
        self._set_up_again(t("backend.vpn.askAgain", name=self.cfg.short or self.cfg.name, host=host, system=_system()),
                           t("backend.vpn.helperNeedsHost", host=host), f"Setting the VPN helper up again for {host}",
                           hosts=(host,))

    def _trust_domain(self, domain: str) -> None:
        """The helper was set up (for another cluster) without this cluster's DNS suffix: set it up again with them."""
        self._set_up_again(t("backend.vpn.askAgainDomain", name=self.cfg.short or self.cfg.name, domain=domain,
                             system=_system()),
                           t("backend.vpn.helperNeedsDomain", domain=domain),
                           f"Setting the VPN helper up again for the DNS domain {domain}")

    def _trust_certificate(self, url: str, pin: str) -> None:
        """The helper's openconnect can't check the gateway's certificate by itself: set the helper up again with the
        sign-in's pin for it, which an administrator then accepts (the helper takes no pin from a request)."""
        host = (urlsplit(url).hostname or "").lower()
        self._set_up_again(t("backend.vpn.askAgainCert", name=self.cfg.short or self.cfg.name, host=host,
                             system=_system()),
                           t("backend.vpn.helperNeedsCert", host=host),
                           "Setting the VPN helper up again to trust the gateway's certificate",
                           hosts=(host,), pins=((host, pin),))

    def _status(self) -> dict:
        return _checked(request({"op": "status", "name": tunnel_name(self.cfg.id)}, address=self.address))

    def is_active(self) -> bool:
        try:
            status = self._status()
        except VpnError as e:  # taken as down: the log says it was the helper that didn't answer
            self.log(f"vpn: couldn't ask the VPN helper whether the tunnel is up: {e}")
            return False
        error = str(status.get("error") or "")
        if status.get("state") != "up" and error and _said.get(self.cfg.id) != error:
            _said[self.cfg.id] = error
            self.log(f"vpn: the VPN helper says the tunnel is {status.get('state') or 'not up'}: {error}")
        return status.get("state") == "up"

    def _start(self, req: dict) -> None:
        """Ask the helper for the tunnel. Refused for a server or DNS domain it wasn't set up for: set it up again
        (asking you) when HPC Hub knows the server, or the domain is this cluster's, and ask once more."""
        try:
            _checked(request(req, address=self.address))
        except VpnError as e:
            host, domain = untrusted_server(str(e)), untrusted_domain(str(e))
            if host and host in KNOWN_GATEWAYS:
                self._trust_again(host)
            elif domain and domain in req["domains"]:
                self._trust_domain(domain)
            else:
                raise
            _checked(request(req, address=self.address))

    def up(self, auth: dict[str, str], cancelled: Callable[[], bool] = lambda: False) -> None:
        if cancelled():
            raise VpnError(t("backend.vpn.cancelled"))
        req = up_request(self.cfg, auth)
        self._start(req)
        pin = self._wait_up(req, cancelled)
        if pin:  # its openconnect couldn't check the certificate: once more with the pin recorded (if you say yes)
            self._trust_certificate(req["url"], pin)
            self._start(req)
            self._wait_up(req, cancelled, trust=False)

    def _wait_up(self, req: dict, cancelled: Callable[[], bool], trust: bool = True) -> str:
        """Wait for the tunnel to be up: "" then. The pin to set the helper up with, when `trust` and the helper's
        openconnect couldn't check the sign-in's server certificate by itself (certificate_to_trust)."""
        deadline = time.monotonic() + UP_TIMEOUT
        while time.monotonic() < deadline:
            if cancelled():
                self.down()
                raise VpnError(t("backend.vpn.cancelled"))
            status = self._status()
            if status.get("state") == "up":
                return ""
            if status.get("state") == "down":
                for line in status.get("log") or []:
                    self.log(f"vpn: {line}")
                pin = certificate_to_trust(status.get("log") or [], req["url"], req["servercert"]) if trust else ""
                if pin:
                    return pin
                why = str(status.get("error") or "") or t("backend.vpn.openconnectStopped")
                raise VpnError(t("backend.vpn.tunnelDownWhy", why=why))
            time.sleep(0.5)
        self.down()
        raise VpnError(t("backend.vpn.tunnelLate"))

    def down(self) -> None:
        try:
            _checked(request({"op": "down", "name": tunnel_name(self.cfg.id)}, timeout=30, address=self.address))
        except HelperMissing:  # quiet: no helper, so no tunnel of its own to stop
            pass


def openconnect_program() -> Path:
    """The openconnect that ships with the app (for signing in), else the one on PATH."""
    try:
        name = "openconnect.exe" if WINDOWS else "openconnect"
        shipped = bundle() / "openconnect" / name
        if shipped.exists():
            return shipped
    except VpnError:  # quiet: no app resources (run from source): the one on PATH
        pass
    return Path("openconnect")


def needs_helper() -> bool:
    return WINDOWS or sys.platform == "darwin"


def _system() -> str:
    return "Windows" if WINDOWS else "macOS"
