"""HPC Hub's own VPN, on Windows, macOS and Linux, as on the phone (vpn_android): openconnect runs as you and
hands the tunnel to hpc-hub-vpn-tunnel (app/vpn-helper/src/tunnel_proxy), which forwards a local port to the
cluster's SSH port with a TCP/IP stack of its own. Nothing is installed, nothing asks for an administrator, and the
computer's network is untouched, so only HPC Hub's own connections use the VPN. It stays signed in while the laptop
sleeps, where NetworkManager's VPN signs out.

Connecting a cluster always uses it when this HPC Hub has its programs (2026-12-02, owner: "why is it optional?
make it enable always"); without them (an old or partial install) the system's VPN does, as before. VPN only uses
it too unless Settings (Clusters) says the whole computer: then the system's VPN, NetworkManager's on Linux, the VPN
helper's on Windows and macOS, which the browser and other programs use as well (2026-12-15, owner; connect/session.py,
the vpn property).
On Linux the computer's openconnect runs it (upstream has --script-tun).

macOS's openconnect has --script-tun (the tunnel is a socket, VPNFD); stopping it with SIGTERM logs out and hangs
up on the forwarder. openconnect for Windows learned it from packaging/vpn/openconnect-windows-script-tun.patch:
the tunnel is a named pipe (VPNPIPE), and when the forwarder closes it, openconnect logs out and exits, so that is
how it is stopped there."""

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ..core import applog, ssh_bridge
from ..core.config import ClusterConfig
from ..core.paths import (
    FOLDER,
    SSO_BIN,
    WINDOW_ID,
    WINDOWS,
    WINDOWS_FOLDER,
    resources_dir,
    runtime_dir,
    safe_above,
)
from ..core.text import t
from . import key_page_proxy, vpn_android, vpn_helper
from .vpn import VpnError, shipped_ca

MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")

TUNNEL = "hpc-hub-vpn-tunnel.exe" if WINDOWS else "hpc-hub-vpn-tunnel"
OPENCONNECT = "openconnect.exe" if WINDOWS else "openconnect"
NO_LOCAL = t("backend.vpn.noLocal")
RECONNECT = vpn_android.RECONNECT  # seconds openconnect keeps trying to get back in after the network dropped
TAIL = 0.2  # seconds between looks at the VPN's messages while it comes up
TAIL_LATER = 2.0  # the same once it is up: it says little then, and the laptop's battery counts
CREATE_NEW_PROCESS_GROUP = 0x0000_0200
CREATE_NO_WINDOW = 0x0800_0000


def _wanted() -> tuple[Path, Path] | None:
    """Where the openconnect and the forwarder would be (HPC_HUB_VPN_DIR: tests), or None without the app's
    resources."""
    if os.environ.get("HPC_HUB_VPN_DIR"):
        here = Path(os.environ["HPC_HUB_VPN_DIR"])
        return here / OPENCONNECT, here / TUNNEL
    try:
        folder = vpn_helper.bundle()
    except VpnError:  # quiet: None is the answer (run from source, no app resources)
        return None
    oc, tunnel = folder / "openconnect" / OPENCONNECT, folder / TUNNEL
    if LINUX and not oc.is_file():  # Linux ships only the tunnel: the computer's openconnect does the rest
        oc = system_openconnect() or oc
    return oc, tunnel


def programs() -> tuple[Path, Path] | None:
    """The shipped openconnect and forwarder, or None when this copy has none."""
    found = _wanted()
    if found is None:
        return None
    return found if found[0].is_file() and found[1].is_file() else _last_copy(found)


def missing() -> str:
    """Why this computer can't use HPC Hub's own VPN, for the log ("" if it can)."""
    if not (WINDOWS or MAC or LINUX):
        return f"there is none for {sys.platform}"
    found = _wanted()
    if found is None:
        return "this copy of HPC Hub has no VPN programs"
    gone = [str(path) for path in found if not path.is_file()]
    return f"{' and '.join(gone)} not found" if gone else ""


def _last_copy(found: tuple[Path, Path]) -> tuple[Path, Path] | None:
    """The newest whole copy, for an installed app whose openconnect is gone: before 2026-12-11 _tidy deleted it on
    Windows, and a quick fix can't put a program back, so without this those computers had no VPN of HPC Hub's own
    until the next installer."""
    if LINUX or not _installed(found[1]):
        return None

    def whole(home: Path) -> bool:
        return ((home / TUNNEL).is_file() and (home / "openconnect" / OPENCONNECT).is_file()
                and intact(home))  # no app's programs to compare with: its own name (their hash) says it
    found_homes = []
    for root in _copy_roots():
        try:
            found_homes.extend(h for h in root.iterdir() if whole(h))
        except OSError:  # quiet: no copies there; missing() says which program isn't there
            continue
    if not found_homes:
        return None
    homes = sorted(found_homes, key=lambda h: (h / DONE).stat().st_mtime)
    return (homes[-1] / "openconnect" / OPENCONNECT, homes[-1] / TUNNEL)


KEEP_DAYS = 7  # another version's copy unused this long goes (a VPN still running from it was used since)
DONE = ".complete"  # written last in a copy, and touched each time it is used
_OURS = re.compile(r"[0-9a-f]{16}")  # a whole copy's folder
_HALF = re.compile(r"\.[0-9a-f]{16}\.\d+")  # one being made: .<copy>.<process>


def _copies() -> Path:
    """Where the copies go: %LOCALAPPDATA%\\local.hpchub.HpcHub\\vpn on Windows (outside %LOCALAPPDATA%\\HPC Hub,
    where the NSIS installer installs the app and its preinstall hook stops every running program),
    <data>/hpc-hub/vpn elsewhere."""
    if WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / WINDOW_ID / "vpn"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / FOLDER / "vpn"


def _copy_roots() -> list[Path]:
    """The folders HPC Hub's copies are in: _copies(), and on Windows the one before it moved out of the install
    folder (%LOCALAPPDATA%\\HPC Hub\\vpn)."""
    roots = [_copies()]
    if WINDOWS:
        legacy = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / WINDOWS_FOLDER / "vpn"
        if legacy != roots[0]:
            roots.append(legacy)
    return roots


def _is_copy(home: Path) -> bool:
    """Is this folder one of HPC Hub's copies? Said by where it is, never by what is inside it (its done mark
    can be taken away like any of its files)."""
    return home.parent in _copy_roots()


def _installed(tunnel: Path) -> bool:
    """Are these the programs in the installed app's folder (not a test's, or a developer's)?"""
    root = resources_dir()
    return root is not None and root in tunnel.parents


def _files(oc: Path, tunnel: Path) -> list[tuple[Path, str]]:
    """What runs the VPN, each with its place in a copy: the forwarder, and openconnect's folder when it ships (its
    libraries, its certificates) rather than being the computer's (Linux)."""
    root = tunnel.parent
    out = {tunnel.name: tunnel}
    if root == oc.parent or root in oc.parent.parents:
        for f in sorted(oc.parent.rglob("*")):
            if f.is_file():
                out.setdefault(f.relative_to(root).as_posix(), f)
    return [(f, name) for name, f in out.items()]


_made: dict[tuple, tuple[Path, tuple]] = {}  # the app's programs (paths, sizes, times) -> their copy, and its stamp
_copy_failed: set[str] = set()  # why copies failed, each said once (LocalVpn is made on every look at the VPN)
_pumps: dict[str, tuple[threading.Event, threading.Thread]] = {}  # cluster id -> active _pump stop signal & thread


def lasting(oc: Path, tunnel: Path, log: Callable[[str], None] | None = None) -> tuple[Path, Path]:
    """openconnect and the forwarder as a copy of their own, outside the installed app, on every system, so the VPN
    outlives the window and an update, and the next window picks it up with no new sign-in (2026-12-06, owner:
    "on windows and mac os be same as linux"). Run from the app's folder, the VPN went with it: Linux's AppImage
    mount goes when the window closes (the forwarder died, SIGBUS), Windows can't replace a running program so each
    update had to stop the VPN (app/src-tauri/windows/hooks.nsh), and macOS replaces the app under it.
    One copy per version, named by its contents; another version's goes once unused for KEEP_DAYS. When it can't be
    copied (a full disk), the programs where they are."""
    files = _files(oc, tunnel)
    try:
        above = _copies().parent.parent  # ~/.local/share, %LOCALAPPDATA%: not HPC Hub's to change (the keeper's too)
        if not WINDOWS and above.exists() and (why := safe_above(above)):
            raise OSError(why)
        key = tuple((str(f), f.stat().st_size, f.stat().st_mtime_ns) for f, _ in files)
        home, seen = _made.get(key, (None, ()))
        # the copy as it was last checked (its files' sizes and times): anything else is hashed again, and
        # each start hashes it anyway (LocalVpn._checked)
        if home is None or _stamp(home) != seen or not intact(home):
            home = _copy(files, _digest(files))
            _made[key] = (home, _stamp(home))
        (home / DONE).touch()
        _tidy(home)
    except OSError as e:
        if str(e) not in _copy_failed:
            _copy_failed.add(str(e))
            (log or applog.note)(f"vpn: HPC Hub's VPN programs couldn't be copied ({e}), so they run from the app's "
                                 "folder: the VPN ends when the window closes or HPC Hub updates")
        return oc, tunnel
    root = tunnel.parent
    moved_oc = home / oc.relative_to(root) if any(f == oc for f, _ in files) else oc
    return moved_oc, home / tunnel.name


def _digest(files: list[tuple[Path, str]]) -> str:
    """The copy's tag: the sha256 of its files' names and bytes, in the order of their names."""
    digest = hashlib.sha256()
    for f, name in sorted(files, key=lambda pair: pair[1]):
        digest.update(name.encode() + b"\0" + f.read_bytes() + b"\0")
    return digest.hexdigest()[:16]


def _only_yours(st: os.stat_result) -> bool:
    """Owned by you and not writable by others. Windows: always (%LOCALAPPDATA% is private to you)."""
    if WINDOWS or not hasattr(os, "getuid"):  # (a test playing Linux on Windows: no user ids there)
        return True
    return st.st_uid == os.getuid() and not st.st_mode & 0o022


def _stamp(home: Path) -> tuple:
    """The copy's files as stat sees them: a cheap look whether it changed since it was hashed."""
    try:
        return tuple(sorted((p.relative_to(home).as_posix(), st.st_size, st.st_mtime_ns, st.st_ino)
                            for p in home.rglob("*") if p.name != DONE and stat.S_ISREG((st := p.lstat()).st_mode)))
    except OSError:  # quiet: gone or unreadable: it is hashed (and made again) instead
        return ()


def intact(home: Path) -> bool:
    """A whole copy that is still what it was made from: its files hash to the name it is filed under, none
    is a link, and none (nor its folders) can be changed by others. The keeper's copy is checked the same way
    (ssh_keeper._copy_ok)."""
    try:
        if not _OURS.fullmatch(home.name) or not (home / DONE).is_file():
            return False
        if not all(_only_yours(d.lstat()) for d in (home.parent, home)):
            return False
        files = []
        for p in home.rglob("*"):
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode) or not _only_yours(st):
                return False
            if stat.S_ISREG(st.st_mode) and p != home / DONE:
                files.append((p, p.relative_to(home).as_posix()))
        return _digest(files) == home.name
    except OSError:  # quiet: unreadable or gone, so not trusted: the caller makes it again or says why
        return False


def _copy(files: list[tuple[Path, str]], tag: str) -> Path:
    home = _copies() / tag
    if intact(home):
        return home
    _copies().mkdir(mode=0o700, parents=True, exist_ok=True)
    if not WINDOWS and hasattr(os, "getuid") and _copies().lstat().st_uid == os.getuid():
        os.chmod(_copies(), 0o700)  # only you may rename what is in it
    part = _copies() / f".{tag}.{os.getpid()}"
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(mode=0o700)
    for f, name in files:
        for d in reversed((part / name).relative_to(part).parents[:-1]):  # each folder only yours, not umask's
            (part / d).mkdir(mode=0o700, exist_ok=True)
        shutil.copy2(f, part / name)
        if not WINDOWS:  # the app's own mode may let its group write: the copy is only yours to change
            os.chmod(part / name, (part / name).stat().st_mode & 0o755)
    (part / DONE).touch(mode=0o600)
    shutil.rmtree(home, ignore_errors=True)  # half a copy, from a start that stopped midway, or one that changed
    try:
        os.replace(part, home)
    except OSError:  # another HPC Hub made it meanwhile
        shutil.rmtree(part, ignore_errors=True)
    if not intact(home):
        raise OSError(f"the copy in {home} isn't the app's programs")
    return home


def _tidy(keep: Path) -> None:
    """Other versions' copies unused for KEEP_DAYS, and half copies a day old. One in use stays: on Windows its
    running programs can't be deleted, and anywhere a VPN started from it touched it when it started.
    Only folders named as a copy: on Windows the app installs into %LOCALAPPDATA%\\HPC Hub, so its own
    vpn\\openconnect is in this folder too. It went a day after each install, and Connect then asked for the VPN
    helper (2026-12-11 report)."""
    now = time.time()
    for old in keep.parent.iterdir():
        if old == keep or not old.is_dir() or not (_OURS.fullmatch(old.name) or _HALF.fullmatch(old.name)):
            continue
        mark = old / DONE
        try:
            age = now - (mark.stat().st_mtime if mark.is_file() else old.stat().st_mtime)
        except OSError:  # quiet: tidying is best effort; it is looked at again next time
            continue
        if age > (KEEP_DAYS * 86400 if mark.is_file() else 86400):
            shutil.rmtree(old, ignore_errors=True)


def system_openconnect() -> Path | None:
    """Linux: the openconnect the computer has (NetworkManager's VPN needs it too); sbin may not be on PATH."""
    found = shutil.which("openconnect")
    for path in ([found] if found else []) + ["/usr/sbin/openconnect", "/usr/bin/openconnect"]:
        if Path(path).is_file():
            return Path(path)
    return None


def used(cfg: ClusterConfig) -> bool:
    """Can cfg use HPC Hub's own VPN? Always, where its programs are: Connect does, and VPN only unless Settings says
    the whole computer. A choice saved in app.toml by an older HPC Hub (vpn_mode, own_vpn) is no longer read."""
    return cfg.vpn.enabled and not missing()


# -- processes, on Windows by their program's name --------------------------------------------------------

def image(pid: int) -> str:
    """The file name of the program running as pid ("" if none, or it ended)."""
    if MAC:  # no /proc: ps names the program with its path
        try:
            out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True,
                                 timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError) as e:  # taken as not running: the VPN looks down
            applog.note(f"vpn: ps couldn't say what pid {pid} runs: {type(e).__name__}: {e}")
            return ""
        return Path(out).name if out and "<defunct>" not in out else ""
    if not WINDOWS:
        try:
            return Path(os.readlink(f"/proc/{pid}/exe")).name
        except OSError:  # quiet: no such process (or not ours to read): "" is the answer
            return ""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return ""
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return Path(buf.value).name
    finally:
        kernel.CloseHandle(handle)


def started(pid: int) -> str:
    """When pid started, as the system tells it ("" if it can't): the same program name on the same pid is the same
    process only if this is the same too (vpn_android's _noted)."""
    if MAC:
        try:
            return subprocess.run(["ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True,
                                  timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError) as e:  # unknown: the program's name alone tells (_noted)
            applog.note(f"vpn: ps couldn't say when pid {pid} started: {type(e).__name__}: {e}")
            return ""
    if not WINDOWS:
        try:  # field 22, clock ticks after boot; the program's name (field 2) may hold spaces and brackets
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        except (OSError, IndexError):  # quiet: ended meanwhile; unknown, so the program's name alone tells
            return ""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        times = [wintypes.FILETIME() for _ in range(4)]  # creation, exit, kernel, user
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(x) for x in times)):
            return ""
        return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
    finally:
        kernel.CloseHandle(handle)


def end(pid: int) -> None:
    """Stop pid now (TerminateProcess on Windows)."""
    try:
        vpn_android.kill_one(pid, signal.SIGTERM)
    except ProcessLookupError:  # quiet: it ended already, or isn't one process
        pass
    except OSError as e:  # Windows says so for one that ended too (invalid handle), but also when it can't
        applog.note(f"vpn: pid {pid} couldn't be ended: {type(e).__name__}: {e}")


def _ours(pid: int, name: str) -> bool:
    return image(pid).lower() == name.lower()


class LocalVpn(vpn_android.AndroidVpn):
    """openconnect and hpc-hub-vpn-tunnel, both as you. Sign-in as with the helper: the shipped openconnect, the
    app's own page for web sign-in."""

    def __init__(self, cfg: ClusterConfig, log: Callable[[str], None]):
        super().__init__(cfg, log)
        found = programs()
        if found and _installed(found[1]):  # run from a copy of their own, so the VPN outlives the app (lasting)
            found = lasting(*found, log=log)
        self.openconnect, self.ocproxy = (str(found[0]), str(found[1])) if found else (OPENCONNECT, TUNNEL)
        # Linux: the computer's openconnect (Fedora's 9.12) opens the default browser by itself for a web sign-in
        # (Yale's Microsoft page) when it is given none, so the page went to a tab of your own browser and HPC Hub
        # waited for nothing (2026-12-08 owner: "why I can't connect", stuck at Connecting VPN). It gets HPC Hub's
        # sign-in window, as the NetworkManager way (vpn.py) always did. Windows and macOS: the app's sign-in page.
        self.external_browser = str(SSO_BIN) if LINUX and SSO_BIN.is_file() else ""
        self.extra_args = self._extra_args()

    def _extra_args(self) -> list[str]:
        """What openconnect gets besides, for the one that runs now (_checked can change which that is)."""
        # macOS: the shipped openconnect knows no system certificates, so it gets the list beside it (as with the
        # helper)
        # after the laptop wakes, openconnect gets back in with the sign-in it has for this long (the default is 5
        # minutes), so the VPN, and the SSH login through it, go on without Duo
        return [*shipped_ca(self.openconnect), "--reconnect-timeout", str(RECONNECT)]

    def ensure_profile(self) -> None:
        if not self.cfg.vpn.gateway:
            raise VpnError(t("backend.vpn.addressEmpty"))
        if programs() is None:
            raise VpnError(NO_LOCAL)

    def _pid_file(self) -> Path:
        return runtime_dir() / f"vpn-{self.cfg.id}.tunnel.pid"

    def _tunnel_note(self) -> Path:
        """The tunnel's pid and when it started, noted once it is up: the pid file alone outlives a crash or a
        reboot, and could then name a pid another cluster's tunnel has now (_end_tunnel)."""
        return runtime_dir() / f"vpn-{self.cfg.id}.tunnel.json"

    def script(self, port: int, key_port: int = 0) -> str:
        """Windows: openconnect starts it as a program (no shell), so Windows quoting; elsewhere /bin/sh's."""
        argv = [self.ocproxy, *vpn_android.forward_args(self.cfg, port, key_port=key_port),
                "--pid-file", str(self._pid_file())]
        return subprocess.list2cmdline(argv) if WINDOWS else shlex.join(argv)

    def messages_file(self) -> Path:
        """openconnect's and the tunnel's messages (never the sign-in's cookie: that only goes in on stdin)."""
        return runtime_dir() / f"vpn-{self.cfg.id}.log"

    def _stop_pump(self) -> None:
        """Wake and join the previous _pump thread so it closes messages_file() before Windows truncates it."""
        with vpn_android._lock:
            pair = _pumps.pop(self.cfg.id, None)
        if not pair:
            return
        stop_ev, thread = pair
        stop_ev.set()
        if thread is not threading.current_thread():
            thread.join(timeout=0.5)

    def _spawn(self, argv: list[str]) -> subprocess.Popen:
        """Their messages go to a file, not a pipe to this HPC Hub: closing HPC Hub leaves the VPN up, and a pipe
        that nobody reads any more ended openconnect (SIGPIPE) at its next message, the "reconnecting" after the
        laptop woke, and the tunnel too (Rust's eprintln! panics then). 2026-12-02, owner: "the vpn still not
        persistent". This HPC Hub follows the file while it runs (_pump)."""
        self._stop_pump()
        path = self.messages_file()
        self._log_offset = 0
        fd: int | None = None
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        except PermissionError:
            # Windows sharing violation when a lingering reader/child still holds the log file: append instead of
            # failing to start the VPN, and start _pump at the current end of file.
            try:
                self._log_offset = path.stat().st_size
            except OSError:  # quiet: file vanished or unreadable; start from 0
                self._log_offset = 0
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                # Windows' O_APPEND lives in Python's C runtime, not in the handle openconnect inherits: without
                # this its messages went to the start of the file, over the old ones, and _pump read none of them
                os.lseek(fd, 0, os.SEEK_END)
            except OSError as e:
                self.log(f"vpn: its messages file is busy ({e}), so openconnect's output won't be logged")
                fd = None
        stderr: int = fd if fd is not None else subprocess.DEVNULL
        try:
            env = ssh_bridge.clean_env()
            if WINDOWS:
                return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=stderr,
                                        creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP, env=env)
            return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=stderr,
                                    start_new_session=True, env=env)
        finally:
            if fd is not None:
                os.close(fd)

    def _pump(self, proc: subprocess.Popen, last: list[str]) -> None:
        """The messages file to the log, line by line, until openconnect ends or this HPC Hub does."""
        stop_ev = threading.Event()
        me = threading.current_thread()
        with vpn_android._lock:
            _pumps[self.cfg.id] = (stop_ev, me)
        try:
            try:
                f = open(self.messages_file(), "rb")  # noqa: SIM115 - read for as long as the VPN runs
            except OSError as e:
                self.log(f"vpn: its messages can't be read ({e}), so the log won't show them")
                return
            started, rest, done = time.monotonic(), b"", False
            offset = getattr(self, "_log_offset", 0)
            with f:
                if offset > 0:
                    try:
                        f.seek(offset)
                    except OSError:  # quiet: best effort; read from start if seek fails
                        pass
                while True:
                    try:
                        chunk = f.read()
                    except OSError as e:  # the VPN goes on; only its messages stop reaching the log
                        self.log(f"vpn: its messages couldn't be read any more ({e}), so the log won't show them")
                        return
                    if chunk:
                        *lines, rest = (rest + chunk).split(b"\n")
                        self._say(lines, last)
                        continue
                    if done or stop_ev.is_set():
                        break
                    done = proc.poll() is not None
                    if not done:
                        wait = TAIL if time.monotonic() - started < vpn_android.UP_TIMEOUT else TAIL_LATER
                        if stop_ev.wait(wait):
                            break
            self._say([rest], last)
            if proc.poll() is not None:
                self.log(f"vpn: openconnect ended (exit code {proc.returncode})")
        finally:
            with vpn_android._lock:
                if _pumps.get(self.cfg.id) == (stop_ev, me):
                    _pumps.pop(self.cfg.id, None)

    def last_words(self) -> str:
        """The last line in the messages file: a VPN picked up from before has no _pump, so the log lacks it."""
        try:
            lines = self.messages_file().read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:  # quiet: none, so no last words to add
            return ""
        return next((line.strip() for line in reversed(lines) if line.strip()), "")[:300]

    def _say(self, lines: list[bytes], last: list[str]) -> None:
        for raw in lines:
            line = raw.decode(errors="replace").strip()
            if line:
                last[:] = [line]
                self.log(f"vpn: {line}")

    def _running(self, pid: int) -> bool:
        return _ours(pid, Path(self.openconnect).name)

    def _since(self, pid: int) -> str:
        return started(pid)

    def _checked(self) -> None:
        """Right before openconnect or the forwarder runs (the sign-in hands it the password, the tunnel the
        cookie): the copy they run from is hashed again, and made again from the app's own if it changed since.
        One that can't be made right stops the VPN."""
        home = Path(self.ocproxy).parent
        if not _is_copy(home) or intact(home):
            return  # not a copy (the app's own programs, or the computer's), or still what it was made from
        self.log(f"vpn: HPC Hub's copy of its VPN programs in {home} changed since it was made: making it again")
        found = programs()
        if found and _installed(found[1]):
            found = lasting(*found, log=self.log)
        if not found:
            raise VpnError(t("backend.vpn.programsChanged"))
        self.openconnect, self.ocproxy = (str(found[0]), str(found[1]))
        self.extra_args = self._extra_args()  # its list of certificate authorities too, never the changed copy's
        made = Path(self.ocproxy).parent
        if _is_copy(made) and not intact(made):
            raise VpnError(t("backend.vpn.programsChanged"))

    def authenticate(self, *args, **kwargs) -> dict[str, str]:
        self._checked()
        return super().authenticate(*args, **kwargs)

    def up(self, auth: dict[str, str], wait: float = 0,
           cancelled: Callable[[], bool] = lambda: False) -> None:
        self._checked()
        super().up(auth, wait=wait, cancelled=cancelled)
        self._note_tunnel()

    def is_active(self) -> bool:
        up = super().is_active()
        if not up:
            self._close_key_page()
        elif not self._tunnel_note().exists():  # a VPN from an HPC Hub before the note: its openconnect checked out
            self._note_tunnel()
        return up

    def down(self, logout: bool = True) -> None:
        """Stop openconnect and clean up an orphaned forwarder (even if openconnect already exited): one this HPC
        Hub started, or one whose start time was noted (_end_tunnel)."""
        self._close_key_page()
        self._stop_pump()
        with vpn_android._lock:
            mine = vpn_android._started.get(self.cfg.id) is not None
        super().down(logout=logout)
        self._end_tunnel(trusted=mine)

    def nudge(self) -> bool:
        return not WINDOWS and super().nudge()  # openconnect on Windows takes no signals

    def _close_key_page(self) -> None:
        """The key page's proxy (key_page_proxy) goes with the VPN that carried it."""
        if kp := vpn_android.key_page_target(self.cfg):
            key_page_proxy.close(*kp)

    def _stop(self, pid: int, proc: subprocess.Popen | None) -> None:
        """Windows: end the forwarder, so openconnect logs out and exits by itself; end openconnect after 5 s if
        it hasn't. Elsewhere SIGTERM does the same (openconnect logs out, and hangs up on the forwarder)."""
        if not WINDOWS:
            vpn_android.stop(pid, proc, running=self._running, since=self._since)
        else:
            self._end_tunnel(trusted=True)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and (proc.poll() is None if proc else self._running(pid)):
                time.sleep(0.1)
            if proc.poll() is None if proc else self._running(pid):
                end(pid)
        self._end_tunnel(trusted=True)

    def _drop(self, pid: int, proc: subprocess.Popen | None) -> None:
        """openconnect first (ended, so it doesn't log out), then the forwarder: ending that first logs out."""
        super()._drop(pid, proc)
        self._end_tunnel(trusted=True)

    def _tunnel_pid(self) -> int:
        try:
            return int(self._pid_file().read_text().strip())
        except (OSError, ValueError):  # quiet: no forwarder noted, so nothing to end
            return 0

    def _note_tunnel(self) -> None:
        """Note the running tunnel's pid and start time (_tunnel_note)."""
        tunnel = self._tunnel_pid()
        since = started(tunnel) if tunnel and _ours(tunnel, TUNNEL) else ""
        if not since:
            return
        try:
            self._tunnel_note().write_text(json.dumps({"pid": tunnel, "since": since}))
        except OSError as e:  # without it, a tunnel left behind by a crash is only ended while openconnect runs
            self.log(f"vpn: the tunnel's note couldn't be written: {type(e).__name__}: {e}")

    def _tunnel_is_ours(self, tunnel: int, trusted: bool) -> bool:
        """tunnel is this VPN's forwarder: its program's name, and the start time noted for that pid when there is
        one. Without a note only a trusted caller (openconnect of this VPN checked out, or this HPC Hub started it)
        ends it: after a crash or a reboot the pid file can name a pid Windows gave to another cluster's tunnel,
        and Connect here ended that one (review of PR #17)."""
        if not _ours(tunnel, TUNNEL):
            return False
        try:
            note = json.loads(self._tunnel_note().read_text())
        except (OSError, ValueError):  # quiet: no note (an HPC Hub before it, or not up yet): trusted decides
            note = None
        if isinstance(note, dict) and note.get("pid") == tunnel and note.get("since"):
            now = started(tunnel)
            return now == note["since"] if now else trusted
        return trusted

    def _end_tunnel(self, trusted: bool = False) -> None:
        tunnel = self._tunnel_pid()
        if tunnel:
            if self._tunnel_is_ours(tunnel, trusted):
                end(tunnel)
            elif _ours(tunnel, TUNNEL):
                self.log(f"vpn: pid {tunnel} is a VPN tunnel, but not this one's (another start time), so it runs on")
        for path in (self._pid_file(), self._tunnel_note()):
            try:
                path.unlink()
            except OSError:  # quiet: none; a note left names a pid that is checked (_tunnel_is_ours) before use
                pass


def is_local(vpn: object) -> bool:
    return isinstance(vpn, LocalVpn)

