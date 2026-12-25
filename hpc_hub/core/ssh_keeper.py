"""Persistent SSH connection keeper for the desktop (Windows, macOS, Linux): the closed login outlives the app.

Every desktop signs in with asyncssh (ssh_async.py), never with a socket other programs can ride (OpenSSH's
ControlMaster: Linux and macOS used it until 2026-12-19, and Windows' OpenSSH has none). Previously each asyncssh
connection lived inside the backend, which meant every update, quick fix, or app restart closed every SSH login and
forced a fresh sign-in and Duo push.

This module runs a single detached background keeper process (copied outside the app's folder on frozen builds, so
an update, the NSIS installer on Windows or an AppImage that unmounts on Linux, never takes it away) that owns the
AsyncSshMaster connections on its event loop.

Security & lifecycle:
- runtime_dir()/ssh-keeper.json stores only non-secret metadata (pid, port, version, tag, since) — never any token.
- The keeper's 256-bit control token is handed to the child once over a private stdin pipe (never env vars or argv) and
  persisted across backend restarts only in the OS keyring (Windows Credential Manager / Keychain / Secret Service).
- A separate 256-bit bridge token is used exclusively for ssh_bridge and is never accepted by the keeper control RPC;
  non-bridge child processes strip both token env vars via ssh_bridge.clean_env().
- An exclusive lock file (ssh-keeper.lock) guarantees at most one keeper ever runs; old/stale keepers are shut down
  cleanly before a replacement starts so keepers never pile up or cause extra Duo pushes.
- Each keeper advertises code_tag() (app version + frozen exe hash + quick fix number). When an update or quick fix
  arrives, an idle keeper is replaced immediately (0 s wait); one holding active logins is marked draining so logins
  stay up with no extra Duo push and the keeper exits the instant the last cluster disconnects.
"""

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import applog, credentials, loopback, quickfix, ssh_async, ssh_bridge, ssh_turns, tunnels
from .config import ClusterConfig
from .paths import WINDOW_ID, WINDOWS, runtime_dir, safe_above
from .ssh import NODE_SSH, SshError
from .text import disk_full, t

try:
    import fcntl
except ImportError:  # quiet: Windows, which locks with msvcrt
    import msvcrt
    fcntl = None

FLAG = "--ssh-keeper"
CHILD = "hpc_hub.core.ssh_keeper"  # the module a keeper runs from source (tests run one that keeps the keyring fake)
TOKEN_ENV = ssh_bridge.KEEPER_TOKEN_ENV
KEYRING_CLUSTER = "ssh-keeper"
KEYRING_KIND = "token"
VERSION = 2
IDLE_EXIT = 15.0  # seconds with zero live connections before the keeper exits cleanly (0 s when draining)
# Seconds more than its timeout and its wait for a place (ssh.longest_wait) that a command has to be answered: opening a
# quick shell may take 20, a session's end 10, and 10 to spare. Were it less, the app could give up on one that runs.
ANSWER_WAIT = 40.0
START_WAIT = 15.0  # seconds to wait for a freshly spawned keeper to write its state file
KEEP_DAYS = 7
DONE = ".complete"
_OURS = re.compile(r"[0-9a-f]{16}")
_HALF = re.compile(r"\.[0-9a-f]{16}\.\d+")

CREATE_NEW_PROCESS_GROUP = 0x0000_0200
CREATE_NO_WINDOW = 0x0800_0000
MAC = sys.platform == "darwin"

ALLOWED_CMDS = frozenset({
    "run", "on_login", "read", "run_on_node", "run_on_host", "once_on_host", "find_slurm", "close_shells",
})

_spawn_lock = threading.Lock()
_tokens_lock = threading.Lock()
# the keeper token this backend handed over, by state file: not by pid, since in the one-file Windows build the
# process started (a launcher) isn't the one that runs the keeper and writes its pid
_tokens: dict[Path, str] = {}
_exe_hashes: dict[tuple, str] = {}


def enabled() -> bool:
    """Use the detached SSH keeper on every desktop: Windows, macOS and Linux (never on Android, disabled with
    HPC_HUB_SSH_PERSIST=0 or when tests inject in-process asyncssh.OPTIONS). On macOS and Linux it keeps a login
    through app restarts and updates, as the OpenSSH ControlMaster it replaced did, without its open socket."""
    if sys.platform == "android" or os.environ.get("HPC_HUB_SSH_PERSIST") == "0":
        return False
    if os.environ.get("HPC_HUB_SSH_PERSIST") == "1":
        return True
    return not ssh_async.OPTIONS


def state_file() -> Path:
    return runtime_dir() / "ssh-keeper.json"


def _log_file() -> Path:
    return runtime_dir() / "ssh-keeper.log"


def _copies() -> Path:
    """Lasting copies of the frozen backend executable, outside the app's folder, so updates leave the running SSH
    keeper untouched: %LOCALAPPDATA%\\HPC Hub on Windows (NSIS replaces the files in use), ~/.local/share/hpc-hub on
    Linux (an AppImage's folder goes away when the app quits)."""
    if WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / WINDOW_ID / "ssh"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "hpc-hub" / "ssh"


def _sha_tag(path: Path) -> str:
    """The first 16 hex digits of path's sha256: a frozen executable's tag (_exe_tag)."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()[:16]


def _private_dirs(*dirs: Path) -> None:
    """Make dirs (parents first) only yours: 0700 on macOS and Linux. Windows' %LOCALAPPDATA% is private already."""
    for d in dirs:
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not WINDOWS and d.lstat().st_uid == os.getuid():
            os.chmod(d, 0o700)


def _only_yours(path: Path) -> bool:
    """path is yours and no one else may change it: not a link, owned by you, not group- or world-writable.
    Windows: always (its %LOCALAPPDATA% is private to you)."""
    if WINDOWS:
        return True
    st = path.lstat()
    return not stat.S_ISLNK(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o022


def _safe_above(folder: Path) -> bool:
    """No one else can rename or replace what is in folder or any folder above it (paths.safe_above)."""
    if WINDOWS:
        return True
    why = safe_above(folder)
    if why:
        applog.note(f"ssh-keeper: {why}: no keeper copy is kept under it, the app's own runs")
    return not why


def _copy_ok(home: Path, name: str, tag: str) -> bool:
    """A finished copy that is still the executable it was made from: its folders and file are only yours, and its
    sha256 matches the tag it is filed under. Anything else (changed, or swapped by another program) is made again
    before a keeper starts from it."""
    exe = home / name
    try:
        if not (home / DONE).is_file() or not stat.S_ISREG(exe.lstat().st_mode):
            return False
        # every folder of HPC Hub's down to the file (ssh/'s own parent too)
        if not all(_only_yours(p) for p in (home.parent.parent, home.parent, home, exe)):
            applog.note(f"ssh-keeper: the keeper's copy in {home} isn't only yours: making it again")
            return False
        if _sha_tag(exe) != tag:
            applog.note(f"ssh-keeper: the keeper's copy in {home} changed since it was made: making it again")
            return False
        return True
    except OSError as e:  # unreadable or gone: made again
        applog.note(f"ssh-keeper: the keeper's copy in {home} couldn't be checked ({e}): making it again")
        return False


def _exe_tag(exe: Path | None = None) -> str:
    """Short sha256 tag of the frozen executable ("" when running from source)."""
    src = Path(exe or sys.executable)
    if not getattr(sys, "frozen", False):
        return ""
    try:
        st = src.stat()
        key = (str(src), st.st_size, st.st_mtime_ns)
        if key not in _exe_hashes:
            _exe_hashes[key] = _sha_tag(src)
        return _exe_hashes[key]
    except OSError:  # quiet: fall back to app version + quick fix number
        return ""


def code_tag() -> str:
    """Identifies the exact app build and quick fix running here, so an outdated keeper is drained or replaced."""
    if override := os.environ.get("HPC_HUB_SSH_KEEPER_TAG"):
        return override
    parts = [quickfix.app_version()]
    if exe := _exe_tag():
        parts.append(exe)
    if qf := os.environ.get("HPC_HUB_QUICKFIX_NUMBER", ""):
        parts.append(f"qf{qf}")
    return "+".join(parts)


def lasting_exe(exe: Path | None = None) -> Path:
    """Frozen executable copied outside the app's folder; returns exe unchanged when not frozen, on macOS, or on copy
    error. macOS: an update puts a new app in the old one's place and the running keeper keeps the file it started
    from, and the Keychain knows the keeper's token by the program that saved it, so the keeper is the app's own."""
    src = Path(exe or sys.executable)
    if not getattr(sys, "frozen", False) or MAC:
        return src
    try:
        tag = _exe_tag(src)
        if not tag:
            return src
        home = _copies() / tag
        above = _copies().parent.parent  # ~/.local/share, %LOCALAPPDATA%: not HPC Hub's to change
        if above.exists() and not _safe_above(above):
            raise OSError(f"{above} or a folder above it can be changed by others")
        # checked every time a keeper starts from it, not only when it was made: a copy changed since would run as
        # the keeper, which holds your logins
        if not _copy_ok(home, src.name, tag):
            _private_dirs(_copies().parent, _copies())
            part = _copies() / f".{tag}.{os.getpid()}"
            shutil.rmtree(part, ignore_errors=True)
            part.mkdir(mode=0o700)
            shutil.copy2(src, part / src.name)
            os.chmod(part / src.name, 0o700)  # not the app's own mode: only you may change what the keeper runs
            (part / DONE).touch()
            shutil.rmtree(home, ignore_errors=True)
            try:
                os.replace(part, home)
            except OSError:  # quiet: another HPC Hub made the copy meanwhile; checked below either way
                shutil.rmtree(part, ignore_errors=True)
            if not _copy_ok(home, src.name, tag):
                raise OSError(f"the copy in {home} isn't the app's executable")
        (home / DONE).touch()
        _tidy(home)
        return home / src.name
    except OSError as e:
        applog.note(f"ssh: keeper executable couldn't be copied ({e}); running from the app's folder")
        return src


def _tidy(keep: Path) -> None:
    now = time.time()
    for old in keep.parent.iterdir():
        if old == keep or not old.is_dir() or not (_OURS.fullmatch(old.name) or _HALF.fullmatch(old.name)):
            continue
        mark = old / DONE
        try:
            age = now - (mark.stat().st_mtime if mark.is_file() else old.stat().st_mtime)
        except OSError:  # quiet: best-effort cleanup
            continue
        if age > (KEEP_DAYS * 86400 if mark.is_file() else 86400):
            shutil.rmtree(old, ignore_errors=True)


class _FileLock:
    """Exclusive cross-process lock file (fcntl on POSIX, msvcrt on Windows). Released automatically on process exit."""

    def __init__(self, path: Path):
        self.path = path
        self._fh = None

    def acquire(self, wait: float = 0.0) -> bool:
        if self._fh is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + wait
        while True:
            fh = open(self.path, "a+")  # not "w": never truncate while another process holds the lock
            try:
                if fcntl:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                self._fh = fh
                return True
            except OSError:  # quiet: another process holds the lock
                fh.close()
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.05)

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if fcntl:
                fcntl.flock(fh, fcntl.LOCK_UN)
            else:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:  # quiet: closing the file below releases the lock too
            pass
        fh.close()


def _lock_path(path: Path) -> Path:
    return path.with_suffix(".lock")


def _spawn_lock_path(path: Path) -> Path:
    return path.with_suffix(".spawn.lock")


def _keeper_lock_free(path: Path) -> bool:
    lock = _FileLock(_lock_path(path))
    if not lock.acquire(wait=0.0):
        return False
    lock.release()
    return True


def _started(pid: int) -> str:
    """Process start timestamp so a reused PID is never mistaken for our keeper."""
    from ..connect import vpn_local
    return vpn_local.started(pid)


def _image(pid: int) -> str:
    from ..connect import vpn_local
    return vpn_local.image(pid)


def _is_our_keeper_pid(pid: int, since: str) -> bool:
    """True only when pid is verified to be our keeper process (never an unrelated reused PID)."""
    if not pid or pid == os.getpid():
        return False
    if not since:
        return False
    now = _started(pid)
    if not now or now != since:
        return False
    img = _image(pid).lower()
    if not img:
        return False
    stem = Path(sys.executable).stem.lower()
    return ("hpc-hub" in img) or ("python" in img) or (bool(stem) and stem in img)


def _norm_path(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:  # quiet: parent may not exist yet
        return path


def _owner_id(path: Path, pid: int, since: str) -> str:
    scope = hashlib.sha256(str(_norm_path(path)).encode("utf-8")).hexdigest()[:12]
    return f"{pid}:{since}:{scope}"


def _remember_token(path: Path, pid: int, token: str) -> None:
    with _tokens_lock:
        _tokens[_norm_path(path)] = token


def _forget_token(path: Path, pid: int) -> None:
    with _tokens_lock:
        _tokens.pop(_norm_path(path), None)


def _save_keyring_token(path: Path, pid: int, since: str, token: str) -> bool:
    owner = _owner_id(path, pid, since)
    try:
        credentials.save(KEYRING_CLUSTER, KEYRING_KIND, credentials.Login(owner, token))
        return True
    except Exception as e:  # noqa: BLE001 - headless/locked keyring: in-memory token still works for this process
        applog.note(f"ssh-keeper: couldn't store keeper token in keyring ({type(e).__name__}: {e})")
        return False


def _cached_token(path: Path) -> str:
    with _tokens_lock:
        return _tokens.get(_norm_path(path), "")


def _load_token(path: Path, pid: int, since: str) -> str:
    if cached := _cached_token(path):
        return cached
    return _keyring_token(path, pid, since)


def _keyring_token(path: Path, pid: int, since: str) -> str:
    owner = _owner_id(path, pid, since)
    try:
        credentials._forget({"cluster": KEYRING_CLUSTER, "kind": KEYRING_KIND})
        saved = credentials.load(KEYRING_CLUSTER, KEYRING_KIND)
    except Exception as e:  # noqa: BLE001 - keyring unavailable or locked
        applog.note(f"ssh-keeper: couldn't read keeper token from keyring ({type(e).__name__}: {e})")
        return ""
    if saved and saved.username == owner and saved.password:
        _remember_token(path, pid, saved.password)
        return saved.password
    return ""


def _clear_keyring_token(path: Path, pid: int, since: str) -> None:
    _forget_token(path, pid)
    owner = _owner_id(path, pid, since)
    try:
        credentials._forget({"cluster": KEYRING_CLUSTER, "kind": KEYRING_KIND})
        saved = credentials.load(KEYRING_CLUSTER, KEYRING_KIND)
        if saved and saved.username == owner:
            credentials.clear(KEYRING_CLUSTER, KEYRING_KIND)
    except Exception:  # noqa: BLE001
        # quiet: best-effort cleanup on keeper exit
        pass


def _read_raw_state(path: Path | None = None) -> dict | None:
    path = path or state_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:  # quiet: no keeper running yet
        return None
    except (OSError, ValueError) as e:
        applog.note(f"ssh: keeper state ({path.name}) couldn't be read: {type(e).__name__}: {e}")
        return None
    if isinstance(data, dict) and isinstance(data.get("pid"), int) and isinstance(data.get("port"), int):
        return data
    return None


def _read_state(path: Path | None = None) -> dict | None:
    data = _read_raw_state(path)
    if data and data.get("version") == VERSION:
        return data
    return None


def _write_state(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Never persist any secret token on disk (only non-secret process/port metadata).
    clean = {k: v for k, v in data.items() if k not in ("token", "bridge_token")}
    tmp = path.with_suffix(f".tmp.{os.getpid()}")
    raw = json.dumps(clean).encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, raw)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _rpc(state: dict, req: dict, timeout: float = 15.0) -> dict:
    payload = (json.dumps({"token": state["token"], **req}, separators=(",", ":")) + "\n").encode("utf-8")
    with socket.create_connection(("127.0.0.1", state["port"]), timeout=min(timeout, 10.0)) as sock:
        sock.settimeout(timeout)
        sock.sendall(payload)
        line = sock.makefile("rb").readline()
    if not line:
        raise OSError("SSH keeper closed the connection")
    return json.loads(line.decode("utf-8"))


def _ping(state: dict) -> dict | None:
    """Ping the keeper with one retry on TimeoutError so a momentary post-wake pause never orphans a live keeper."""
    for timeout in (3.0, 5.0):
        try:
            return _rpc(state, {"op": "ping"}, timeout=timeout)
        except TimeoutError:  # quiet: retry once before concluding the keeper is unresponsive
            continue
        except (OSError, ValueError):  # quiet: connection refused or keeper closed
            return None
    return None


def _live_state(path: Path | None = None) -> dict | None:
    path = path or state_file()
    state = _read_state(path)
    if not state:
        return None
    since = str(state.get("since") or "")
    if since:
        now = _started(state["pid"])
        if now and now != since:
            return None
    ans, probe, tried = None, {}, set()
    # the token handed over by this backend first, then the keyring's (a restarted backend): a cached one of a
    # keeper replaced since is refused, and must not make the running keeper look dead (it would be ended)
    for find in (lambda: _cached_token(path), lambda: _keyring_token(path, state["pid"], since)):
        token = find()
        if not token or token in tried:
            continue
        tried.add(token)
        probe = {**state, "token": token}
        ans = _ping(probe)
        if ans and ans.get("ok") and ans.get("version") == VERSION and ans.get("pid") == state["pid"]:
            _remember_token(path, state["pid"], token)
            break
        ans = None
    if not ans:
        return None
    token = probe["token"]
    bridge_token = str(ans.get("bridge_token") or "")
    if bridge_token == token:
        bridge_token = ""
    return {
        **probe,
        "bridge_token": bridge_token,
        "tag": str(ans.get("tag") or state.get("tag") or ""),
        "live": int(ans.get("live") or 0),
        "draining": bool(ans.get("draining")),
    }


def _request_drain(state: dict) -> None:
    try:
        _rpc(state, {"op": "drain"}, timeout=5.0)
        state["draining"] = True
    except (OSError, ValueError):  # quiet: keeper exited meanwhile
        pass


def _wait_for_exit(path: Path, pid: int, since: str, wait: float) -> bool:
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        lock_free = _keeper_lock_free(path)
        proc_gone = not (since and _started(pid) == since)
        if lock_free and (proc_gone or pid == os.getpid()):
            return True
        time.sleep(0.05)
    return _keeper_lock_free(path)


def _stop_existing_keeper(path: Path, state: dict, wait: float = 5.0) -> None:
    """Ask a reachable keeper to shut down and wait for it to release its lock before spawning a replacement."""
    pid = int(state.get("pid") or 0)
    since = str(state.get("since") or "")
    try:
        _rpc(state, {"op": "shutdown"}, timeout=5.0)
    except (OSError, ValueError):  # quiet: keeper already shutting down
        pass
    if _wait_for_exit(path, pid, since, wait):
        return
    if _is_our_keeper_pid(pid, since):
        from ..connect import vpn_local
        applog.note(f"ssh-keeper: pid {pid} did not exit in time; ending it so a new keeper can start")
        vpn_local.end(pid)
        _wait_for_exit(path, pid, since, 2.0)


def _stop_stale_keeper(path: Path, wait: float = 3.0) -> None:
    """Clean up an incompatible or unresponsive keeper (e.g. older protocol version) so keepers never pile up."""
    raw = _read_raw_state(path)
    if not raw:
        return
    pid = int(raw.get("pid") or 0)
    since = str(raw.get("since") or "")
    if _is_our_keeper_pid(pid, since):
        from ..connect import vpn_local
        applog.note(f"ssh-keeper: ending unresponsive or incompatible keeper pid {pid}")
        vpn_local.end(pid)
        _wait_for_exit(path, pid, since, wait)


def sync_keeper(path: Path | None = None) -> None:
    """Bring any running keeper in line with this build / quick fix: replace immediately if idle, drain if busy."""
    path = path or state_file()
    live = _live_state(path)
    if not live or live.get("tag") == code_tag():
        return
    if live.get("live", 0) > 0:
        if not live.get("draining"):
            applog.note(f"ssh-keeper: marking outdated keeper ({live.get('tag')}) draining; "
                        f"{live.get('live')} active login(s) kept")
            _request_drain(live)
    else:
        applog.note(f"ssh-keeper: stopping idle outdated keeper ({live.get('tag')}) for {code_tag()}")
        _stop_existing_keeper(path, live)


def ensure_keeper(path: Path | None = None, wait: float = START_WAIT) -> dict:
    """Return the running keeper's state, draining or replacing an outdated keeper and spawning one if needed."""
    path = path or state_file()
    want_tag = code_tag()
    if live := _live_state(path):
        if live.get("tag") == want_tag:
            return live
        if live.get("live", 0) > 0:
            if not live.get("draining"):
                _request_drain(live)
            return live
    with _spawn_lock:
        spawn_lock = _FileLock(_spawn_lock_path(path))
        spawn_lock.acquire(wait=wait)
        try:
            if live := _live_state(path):
                if live.get("tag") == want_tag:
                    return live
                if live.get("live", 0) > 0:
                    if not live.get("draining"):
                        _request_drain(live)
                    return live
                applog.note(f"ssh-keeper: replacing idle outdated keeper ({live.get('tag')}) with {want_tag}")
                _stop_existing_keeper(path, live)
            else:
                _stop_stale_keeper(path)
            try:
                path.unlink()
            except OSError:  # quiet: none yet, or replaced meanwhile
                pass
            token = secrets.token_hex(32)
            bridge_token = secrets.token_hex(32)
            env = ssh_bridge.clean_env()
            if getattr(sys, "frozen", False):
                argv = [str(lasting_exe()), FLAG, str(path)]
            else:
                argv = [sys.executable, "-m", CHILD, str(path)]
            fd = os.open(_log_file(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                if WINDOWS:
                    # Never combine DETACHED_PROCESS with CREATE_NO_WINDOW: Win32 ignores CREATE_NO_WINDOW when both
                    # are set, which pops open a visible Windows Terminal window for hpc-hub-backend.exe.
                    proc = subprocess.Popen(
                        argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=fd,
                        close_fds=True, creationflags=CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
                    )
                else:
                    proc = subprocess.Popen(
                        argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=fd,
                        close_fds=True, start_new_session=True,
                    )
            finally:
                os.close(fd)
            _remember_token(path, proc.pid, token)
            bootstrap = (json.dumps({"token": token, "bridge_token": bridge_token},
                                    separators=(",", ":")) + "\n").encode("utf-8")
            try:
                assert proc.stdin is not None
                proc.stdin.write(bootstrap)
                proc.stdin.flush()
            except OSError:  # quiet: child exited early (e.g. lost lock race); loop below checks state
                pass
            finally:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except OSError:  # quiet: pipe already closed
                    pass
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                if live := _live_state(path):
                    return live
                if proc.poll() is not None:
                    if live := _live_state(path):
                        return live
                    break
                time.sleep(0.1)
        finally:
            spawn_lock.release()
    if _no_room(path.parent):  # it ends at once when it can't write its state
        raise SshError(t("backend.core.diskFull"))
    raise SshError(t("backend.ssh.keeperSlow"))


def _no_room(folder: Path) -> bool:
    """Whether a small file can't be written in folder because the disk is full."""
    try:
        with tempfile.TemporaryFile(dir=folder) as f:
            f.write(bytes(8192))
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        return disk_full(e)
    return False


# -- client side (inside hpc-hub-backend) ------------------------------------------------------------------


class _KeeperChannel:
    """A PTY channel backed by a TCP stream to the detached SSH keeper."""

    def __init__(self, sock: socket.socket, reader, on_data: Callable[[bytes], None], on_exit: Callable[[int], None]):
        self._sock = sock
        self._reader = reader
        self._lock = threading.Lock()
        self._closed = False
        threading.Thread(target=self._pump, args=(on_data, on_exit), daemon=True, name="keeper-pty").start()

    def _pump(self, on_data: Callable[[bytes], None], on_exit: Callable[[int], None]) -> None:
        code = 255
        try:
            reader = self._reader
            while len(head := reader.read(ssh_bridge.HEAD.size)) == ssh_bridge.HEAD.size:
                kind, size = ssh_bridge.HEAD.unpack(head)
                data = reader.read(size) if size else b""
                if len(data) < size:
                    break
                if kind == b"o":
                    on_data(data)
                elif kind == b"x":
                    code = int(data or b"255")
                    break
        except (OSError, ValueError):  # quiet: channel or keeper closed; on_exit(255) notifies the terminal
            pass
        finally:
            self._close_sock()
            on_exit(code)

    def _send(self, frame: bytes) -> None:
        with self._lock:
            if self._closed:
                return
            try:
                self._sock.sendall(frame)
            except OSError:  # quiet: channel already closed
                pass

    def _close_sock(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:  # quiet: already closed
                pass
            try:
                self._sock.close()
            except OSError:  # quiet: already closed
                pass

    def write(self, data: str) -> None:
        self._send(ssh_bridge.frame(b"i", data.encode("utf-8")))

    def resize(self, cols: int, rows: int) -> None:
        self._send(ssh_bridge.frame(b"r", f"{max(1, int(cols))} {max(1, int(rows))}".encode("ascii")))

    def close(self, wait: float = 0.0) -> None:
        self._send(ssh_bridge.frame(b"c"))
        if wait > 0:
            time.sleep(min(wait, 0.05))
        self._close_sock()


class PersistentSshMaster(ssh_async.AsyncSshMaster):
    """AsyncSshMaster whose live SSH connection lives in the detached keeper process, so it outlives updates,
    quick fixes, and app restarts on every desktop."""

    def __init__(self, cfg: ClusterConfig, username: str, env: dict, log: Callable[[str], None],
                 ask: Callable[[str], str | None] | None = None, keeper_state: Path | None = None):
        self._work_node_val = ""
        self._keeper_path = keeper_state
        self._state: dict | None = None
        self._paced: dict | None = None  # the keeper state this master last sent its keepalive pace to
        super().__init__(cfg, username, env, log, ask)

    @property
    def work_node(self) -> str:
        return self._work_node_val

    @work_node.setter
    def work_node(self, value: str) -> None:
        self._work_node_val = value
        state = self._state
        if state:
            try:
                _rpc(state, {"op": "work_node", "cluster": self.cfg.id, "node": value}, timeout=5.0)
            except (OSError, ValueError):  # quiet: keeper unavailable; next alive() notices
                pass

    def _get_state(self) -> dict | None:
        if self._state:
            return self._state
        self._state = _live_state(self._keeper_path)
        return self._state

    def alive(self) -> bool:
        state = self._get_state()
        if not state:
            return False
        try:
            ans = _rpc(state, {"op": "alive", "cluster": self.cfg.id, "host": self.cfg.host,
                               "port": self.cfg.port, "username": self.username}, timeout=5.0)
        except (OSError, ValueError):  # quiet: keeper gone; counted as not alive
            self._state = None
            self._port = 0
            return False
        if not ans.get("alive"):
            return False
        self._port = int(ans.get("bridge_port") or 0)
        if "slurm_path" in ans:
            self.slurm_path = str(ans["slurm_path"] or "")
        if "has_slurm" in ans:
            self.has_slurm = ans["has_slurm"]
        self._use_bridge(state, ans)
        if self._paced is not state:  # picked up after a restart: the keeper may still pace as when asleep
            self._paced = state
            self.pace((0, 0) if ssh_async._sleeping else ssh_async._pace)
        if state.get("tag") and state.get("tag") != code_tag() and not state.get("draining"):
            _request_drain(state)
        return True

    def start(self, timeout: float = 180, cancelled: Callable[[], bool] = lambda: False) -> None:
        if self.alive():
            return
        state = ensure_keeper(self._keeper_path)
        self._state = state
        ka = (0, 0) if ssh_async._sleeping else ssh_async._pace
        req = {
            "token": state["token"],
            "op": "connect",
            "cluster": self.cfg.id,
            "host": self.cfg.host,
            "port": self.cfg.port,
            "username": self.username,
            "ssh_key": self.cfg.ssh_key,
            "is_server": bool(getattr(self.cfg, "is_server", False)),
            "tunnel_port": tunnels.local_port(self.cfg.host, self.cfg.port),
            "timeout": timeout,
            "keepalive": list(ka),
        }
        try:
            sock = socket.create_connection(("127.0.0.1", state["port"]), timeout=10.0)
        except OSError as e:
            self._state = None
            raise SshError(t("backend.ssh.keeperUnreachable", error=str(e))) from e
        with sock:
            sock.settimeout(0.25)
            sock.sendall((json.dumps(req, separators=(",", ":")) + "\n").encode("utf-8"))
            buf = b""
            deadline = time.monotonic() + timeout + 15.0
            while True:
                if cancelled():
                    try:
                        sock.sendall(b'{"cancel":true}\n')
                    except OSError:  # quiet: closing anyway
                        pass
                    raise SshError(t("backend.ssh.cancelled"))
                if time.monotonic() > deadline:
                    raise SshError(t("backend.ssh.loginTimedOut"))
                if b"\n" not in buf:
                    try:
                        chunk = sock.recv(65536)
                    except TimeoutError:  # quiet: poll cancelled() every 0.25 s
                        continue
                    except OSError as e:
                        raise SshError(t("backend.ssh.keeperStopped", error=str(e))) from e
                    if not chunk:
                        raise SshError(t("backend.ssh.loginFailed"))
                    buf += chunk
                    continue
                raw, buf = buf.split(b"\n", 1)
                msg = json.loads(raw.decode("utf-8"))
                if "log" in msg:
                    line = str(msg["log"])
                    self.log(line)
                    if line.startswith("ssh: "):
                        self._errors.append(line[5:])
                elif "ask" in msg:
                    ans = self.ask(str(msg["ask"])) if self.ask else None
                    sock.sendall((json.dumps({"answer": ans}, separators=(",", ":")) + "\n").encode("utf-8"))
                elif msg.get("ok"):
                    self._port = int(msg.get("bridge_port") or 0)
                    self._use_bridge(state, msg)
                    self._paced = state  # sent with the connect request
                    return
                elif "error" in msg:
                    for line in msg.get("errors") or []:
                        self._errors.append(str(line))
                    raise SshError(str(msg["error"]))

    def _use_bridge(self, state: dict, ans: dict) -> None:
        """The keeper's bridge for this cluster: its token goes with its port, to the bridge processes only."""
        bt = str(ans.get("bridge_token") or state.get("bridge_token") or "")
        if bt and bt != state.get("token"):
            ssh_bridge.register(self._port, bt, bool(ans.get("bridge_one_time")))

    def stop(self) -> None:
        state = self._get_state()
        ssh_bridge.forget(self._port)
        self._port = 0
        self._state = None
        if not state:
            return
        try:
            _rpc(state, {"op": "stop", "cluster": self.cfg.id}, timeout=20.0)
        except (OSError, ValueError) as e:
            self.log(f"ssh: asking the SSH keeper to end the connection failed: {type(e).__name__}: {e}")

    def pace(self, keepalive: tuple[int, int]) -> None:
        state = self._get_state()
        if not state:
            return
        try:
            _rpc(state, {"op": "pace", "cluster": self.cfg.id,
                         "interval": keepalive[0], "count_max": keepalive[1]}, timeout=5.0)
        except (OSError, ValueError):  # quiet: keeper gone or busy
            pass

    def _remote_cmd(self, fn: str, command: str, timeout: float, args: list, kwargs: dict):
        state = self._get_state()
        if not state:
            return subprocess.CompletedProcess(command, 255, "", t("backend.ssh.notConnected"))
        try:
            ans = _rpc(state, {"op": "cmd", "cluster": self.cfg.id, "fn": fn, "args": args, "kwargs": kwargs},
                       timeout=timeout + ssh_async.longest_wait(timeout) + ANSWER_WAIT)
        except TimeoutError:
            raise subprocess.TimeoutExpired(command, timeout)
        except (OSError, ValueError) as e:
            self._state = None
            return subprocess.CompletedProcess(command, 255, "", f"connection to the cluster broke: {e}")
        if "slurm_path" in ans:
            self.slurm_path = str(ans["slurm_path"] or "")
        if "has_slurm" in ans:
            self.has_slurm = ans["has_slurm"]
        kind = ans.get("kind")
        if kind == "timeout":
            raise subprocess.TimeoutExpired(command, timeout)
        if kind == "none":
            return None
        if kind == "bool":
            return bool(ans.get("value"))
        if kind == "proc":
            out = base64.b64decode(ans["out"]).decode("utf-8", errors="replace")
            err = base64.b64decode(ans["err"]).decode("utf-8", errors="replace")
            return subprocess.CompletedProcess(command, int(ans["rc"]), out, err)
        return subprocess.CompletedProcess(command, 255, "", str(ans.get("error") or t("backend.ssh.notConnected")))

    def find_slurm(self, waits: tuple[float, ...] = (1.0, 3.0)) -> bool:
        return bool(self._remote_cmd("find_slurm", "", 120.0, [], {"waits": list(waits)}))

    def run(self, command: str, timeout: float = 60, fast: bool | None = None) -> subprocess.CompletedProcess:
        return self._remote_cmd("run", command, timeout, [command], {"timeout": timeout, "fast": fast})

    def on_login(self, command: str, timeout: float = 60, fast: bool | None = None) -> subprocess.CompletedProcess:
        return self._remote_cmd("on_login", command, timeout, [command], {"timeout": timeout, "fast": fast})

    def read(self, command: str, timeout: float = 60, fast: bool | None = None) -> subprocess.CompletedProcess:
        return self._remote_cmd("read", command, timeout, [command], {"timeout": timeout, "fast": fast})

    def run_on_node(self, job_id: str, command: str, timeout: float = 900) -> subprocess.CompletedProcess:
        return self._remote_cmd("run_on_node", command, timeout, [job_id, command], {"timeout": timeout})

    def run_on_host(self, node: str, command: str, timeout: float = 15) -> subprocess.CompletedProcess | None:
        return self._remote_cmd("run_on_host", command, timeout, [node, command], {"timeout": timeout})

    def once_on_host(self, node: str, command: str, timeout: float = 30) -> subprocess.CompletedProcess | None:
        return self._remote_cmd("once_on_host", command, timeout, [node, command], {"timeout": timeout})

    def close_shells(self) -> None:
        state = self._get_state()
        if state:
            try:
                _rpc(state, {"op": "cmd", "cluster": self.cfg.id, "fn": "close_shells", "args": [], "kwargs": {}},
                     timeout=10.0)
            except (OSError, ValueError):  # quiet: keeper unavailable
                pass

    def node_argv(self, command: str) -> list[str]:
        state = self._get_state()
        if self.work_node and state:
            try:
                ans = _rpc(state, {"op": "node_argv", "cluster": self.cfg.id}, timeout=25.0)
                if ans.get("on_node") and ans.get("node"):
                    command = f"{NODE_SSH} {shlex.quote(ans['node'])} {shlex.quote(command)}"
            except (OSError, ValueError):  # quiet: fall back to login node
                pass
        return self.argv(command)

    def forward(self, remote_host: str, remote_port: int) -> int:
        state = self._get_state()
        if not state:
            raise SshError(t("backend.ssh.notConnected"))
        try:
            ans = _rpc(state, {"op": "forward", "cluster": self.cfg.id, "host": remote_host,
                               "port": int(remote_port)}, timeout=35.0)
        except (OSError, ValueError) as e:
            raise SshError(t("backend.ssh.forwardFailedWhy", error=str(e))) from e
        if "port" in ans:
            return int(ans["port"])
        raise SshError(str(ans.get("error") or t("backend.ssh.forwardFailed")))

    def open_stream(self, command: str) -> socket.socket:
        """The keeper's open_stream (ssh_async.AsyncSshMaster.open_stream), over a connection to the keeper that
        gave its token: after the keeper's answer line, the socket carries the command's input and output."""
        state = self._get_state()
        if not state:
            raise SshError(t("backend.ssh.notConnected"))
        try:
            sock = socket.create_connection(("127.0.0.1", state["port"]), timeout=10.0)
        except OSError as e:
            raise SshError(t("backend.ssh.notConnected")) from e
        req = {"token": state["token"], "op": "stream", "cluster": self.cfg.id, "command": command}
        try:
            sock.settimeout(35.0)
            sock.sendall((json.dumps(req, separators=(",", ":")) + "\n").encode("utf-8"))
            line = b""
            while not line.endswith(b"\n") and len(line) < 65536:  # a byte at a time: what follows is the stream's
                got = sock.recv(1)
                if not got:
                    break
                line += got
            ans = json.loads(line.decode("utf-8")) if line else {}
        except (OSError, ValueError) as e:
            sock.close()
            raise SshError(str(e)) from e
        if not ans.get("ok"):
            sock.close()
            raise SshError(str(ans.get("error") or t("backend.ssh.notConnected")))
        sock.settimeout(None)
        return sock

    def open_channel(self, command: str, cols: int, rows: int, on_data: Callable[[bytes], None],
                     on_exit: Callable[[int], None]) -> _KeeperChannel:
        state = self._get_state()
        if not state:
            raise SshError(t("backend.ssh.notConnected"))
        try:
            sock = socket.create_connection(("127.0.0.1", state["port"]), timeout=10.0)
        except OSError as e:
            raise SshError(t("backend.ssh.notConnected")) from e
        sock.settimeout(30.0)
        req = {"token": state["token"], "op": "pty", "cluster": self.cfg.id, "command": command,
               "cols": int(cols), "rows": int(rows)}
        try:
            sock.sendall((json.dumps(req, separators=(",", ":")) + "\n").encode("utf-8"))
            reader = sock.makefile("rb")
            line = reader.readline()
            ans = json.loads(line.decode("utf-8")) if line else {}
        except (OSError, ValueError) as e:
            sock.close()
            raise SshError(str(e)) from e
        if not ans.get("ok"):
            sock.close()
            raise SshError(str(ans.get("error") or t("backend.ssh.notConnected")))
        sock.settimeout(None)
        return _KeeperChannel(sock, reader, on_data, on_exit)


# -- server side (detached keeper process) -----------------------------------------------------------------


def _safe_write(writer: asyncio.StreamWriter, data: bytes) -> None:
    if writer.is_closing():
        return
    try:
        writer.write(data)
    except (OSError, RuntimeError):  # quiet: transport closed meanwhile
        pass


class KeeperServer:
    def __init__(self, path: Path, token: str, bridge_token: str | None = None, idle_exit: float = IDLE_EXIT,
                 tag: str | None = None, lock_wait: float = 5.0):
        self.path = path
        self.token = token
        self.bridge_token = bridge_token if (bridge_token and bridge_token != token) else secrets.token_hex(32)
        self.idle_exit = idle_exit
        self.tag = code_tag() if tag is None else tag
        self.draining = False
        self.lock_wait = lock_wait
        self._file_lock = _FileLock(_lock_path(path))
        self.masters: dict[str, ssh_async.AsyncSshMaster] = {}
        self._lock = threading.Lock()
        self._last_active = time.monotonic()
        self._busy = 0  # requests still running (a sign-in, a command, a terminal): the keeper stays for them
        self._stop_event: asyncio.Event | None = None

    def _touch(self) -> None:
        self._last_active = time.monotonic()

    def _idle(self) -> bool:
        """No login kept and nothing running: a sign-in still waiting for a password or Duo counts as running
        (2026-12-17 review: the keeper quit 15 s into a slow sign-in, and the approved Duo push was lost)."""
        return self._busy == 0 and self._live_count() == 0

    def _live_count(self) -> int:
        dead = [cid for cid, m in list(self.masters.items()) if not m.alive()]
        for cid in dead:
            self.masters.pop(cid, None)
        return len(self.masters)

    def _maybe_finish_drain(self) -> None:
        if self.draining and self._idle() and self._stop_event:
            self._stop_event.set()

    async def _send_json(self, writer: asyncio.StreamWriter, obj: dict) -> None:
        writer.write((json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8"))
        await writer.drain()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        op = None
        try:
            sock = writer.get_extra_info("socket")
            # its token, too, below; the owner beside the loop (lsof can take seconds)
            if sock is None or not await loopback.sock_yours(sock, "ssh-keeper"):
                return
            req = await asyncio.wait_for(ssh_async.read_request(reader, self.token), 10.0)
            if req is None:  # no token, a wrong one, or nothing: nothing more is read from it
                return
            ssh_turns.small_reads(reader)
            op = req.get("op")
            self._touch()
            ssh_async.asker_gone.set(reader.at_eof)  # for the threads that work for this request
            self._busy += 1
            try:
                await self._dispatch(op, req, reader, writer)
                await ssh_async._last_words(reader, writer)  # still busy: a draining keeper ends only after them
            finally:
                self._busy -= 1
                self._touch()
        except (ConnectionError, asyncio.IncompleteReadError, TimeoutError):  # quiet: client closed
            pass
        except Exception as e:  # noqa: BLE001 - keep the keeper alive across bad requests
            applog.note(f"ssh-keeper: request failed: {type(e).__name__}: {e}")
        finally:
            try:
                writer.close()
            except OSError:  # quiet: already closed
                pass
        if op is not None:
            self._maybe_finish_drain()  # a draining keeper ends when its last login and request are done

    async def _dispatch(self, op, req: dict, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if op == "ping":
            await self._send_json(writer, {
                "ok": True, "version": VERSION, "pid": os.getpid(), "tag": self.tag,
                "live": self._live_count(), "draining": self.draining, "bridge_token": self.bridge_token,
            })
        elif op == "drain":
            self.draining = True
            live = self._live_count()
            await self._send_json(writer, {"ok": True, "live": live})
            self._maybe_finish_drain()
        elif op == "alive":
            await self._op_alive(req, writer)
        elif op == "connect":
            await self._op_connect(req, reader, writer)
        elif op == "cmd":
            await self._op_cmd(req, writer)
        elif op == "node_argv":
            await self._op_node_argv(req, writer)
        elif op == "work_node":
            m = self.masters.get(str(req.get("cluster", "")))
            if m:
                m.work_node = str(req.get("node") or "")
            await self._send_json(writer, {"ok": True})
        elif op == "forward":
            await self._op_forward(req, writer)
        elif op == "pace":
            await self._op_pace(req, writer)
        elif op == "stop":
            await self._op_stop(req, writer)
        elif op == "pty":
            await self._op_pty(req, reader, writer)
        elif op == "stream":
            await self._op_stream(req, reader, writer)
        elif op == "shutdown":
            await self._send_json(writer, {"ok": True})
            if self._stop_event:
                self._stop_event.set()
        else:
            await self._send_json(writer, {"error": f"Unknown op {op}"})

    async def _op_alive(self, req: dict, writer: asyncio.StreamWriter) -> None:
        cid = str(req.get("cluster", ""))
        m = self.masters.get(cid)
        ok = bool(m and m.alive()
                  and m.cfg.host == req.get("host")
                  and m.cfg.port == req.get("port")
                  and m.username == req.get("username"))
        if ok:
            await self._send_json(writer, {
                "alive": True, "bridge_port": m._port, "bridge_token": self.bridge_token, "bridge_one_time": True,
                "slurm_path": m.slurm_path, "has_slurm": m.has_slurm,
            })
        else:
            await self._send_json(writer, {"alive": False})
            self._maybe_finish_drain()

    async def _op_connect(self, req: dict, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        cid = str(req["cluster"])
        old = self.masters.pop(cid, None)
        if old:
            await asyncio.to_thread(old.stop)
        cfg = ClusterConfig(
            id=cid, name=cid, host=str(req["host"]), port=int(req.get("port") or 22),
            ssh_key=str(req.get("ssh_key") or ""), kind="server" if req.get("is_server") else "cluster",
        )
        tunnel_port = req.get("tunnel_port")
        if tunnel_port:
            tunnels.use(cfg.host, cfg.port, int(tunnel_port))
        else:
            tunnels.drop(cfg.host, cfg.port)

        lp = asyncio.get_running_loop()
        cancel_ev = threading.Event()
        ask_lock = threading.Lock()
        pending: list[tuple[threading.Event, list] | None] = [None]

        def send_line(obj: dict) -> None:
            data = (json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8")
            lp.call_soon_threadsafe(_safe_write, writer, data)

        def deliver(val) -> None:
            cur = pending[0]
            if cur is not None:
                cur[1].append(val)
                cur[0].set()

        def on_log(line: str) -> None:
            send_line({"log": line})

        def on_ask(prompt: str) -> str | None:
            with ask_lock:
                if cancel_ev.is_set():
                    return None
                ev, box = threading.Event(), []
                pending[0] = (ev, box)
                send_line({"ask": prompt})
                try:
                    if not ev.wait(600.0):
                        return None
                    return box[0] if box else None
                finally:
                    pending[0] = None

        async def read_client() -> None:
            """The client's answers. Anything but {"answer": text} or {"cancel": true} ends the sign-in, so a
            question never waits its 600 s for an answer that can't come (a line that was JSON but not an
            object ended this reader with AttributeError, and nobody answered)."""
            try:
                while raw := await reader.readline():
                    msg = json.loads(raw.decode("utf-8"))
                    if not isinstance(msg, dict) or msg.get("cancel"):
                        if not isinstance(msg, dict):
                            applog.note(f"ssh-keeper[{cid}]: the sign-in's client sent a line that isn't an object")
                        break
                    if "answer" in msg:
                        answer = msg["answer"]
                        deliver(answer if answer is None or isinstance(answer, str) else None)
            except (OSError, ValueError):  # quiet: client closed, or sent what isn't JSON: the sign-in ends below
                pass
            cancel_ev.set()
            deliver(None)

        m = ssh_async.AsyncSshMaster(cfg, str(req["username"]), {}, on_log, ask=on_ask)
        reader_task = asyncio.create_task(read_client())
        try:
            await asyncio.to_thread(m.start, float(req.get("timeout") or 180.0), cancel_ev.is_set)
        except SshError as e:
            await self._send_json(writer, {"error": str(e), "errors": list(m._errors)})
            return
        finally:
            reader_task.cancel()
        m.log = lambda line: applog.note(f"ssh-keeper[{cid}]: {line}")
        ka = req.get("keepalive")
        if isinstance(ka, list) and len(ka) == 2:
            m.pace((int(ka[0]), int(ka[1])))
        self.masters[cid] = m
        await self._send_json(writer, {"ok": True, "bridge_port": m._port, "bridge_token": self.bridge_token,
                                       "bridge_one_time": True})

    async def _op_cmd(self, req: dict, writer: asyncio.StreamWriter) -> None:
        cid, fn = str(req.get("cluster", "")), str(req.get("fn", ""))
        m = self.masters.get(cid)
        if not m or not m.alive():
            await self._send_json(writer, {"error": t("backend.ssh.notConnected")})
            return
        if fn not in ALLOWED_CMDS:
            await self._send_json(writer, {"error": f"Disallowed command {fn}"})
            return
        args, kwargs = req.get("args") or [], req.get("kwargs") or {}
        if fn == "find_slurm" and "waits" in kwargs:
            kwargs = {**kwargs, "waits": tuple(kwargs["waits"])}
        try:
            res = await asyncio.to_thread(getattr(m, fn), *args, **kwargs)
        except subprocess.TimeoutExpired:
            await self._send_json(writer, {"kind": "timeout"})
            return
        extra = {"slurm_path": m.slurm_path, "has_slurm": m.has_slurm}
        if res is None:
            await self._send_json(writer, {"kind": "none", **extra})
        elif isinstance(res, bool):
            await self._send_json(writer, {"kind": "bool", "value": res, **extra})
        elif isinstance(res, subprocess.CompletedProcess):
            await self._send_json(writer, {
                "kind": "proc", "rc": res.returncode,
                "out": base64.b64encode((res.stdout or "").encode("utf-8", errors="replace")).decode("ascii"),
                "err": base64.b64encode((res.stderr or "").encode("utf-8", errors="replace")).decode("ascii"),
                **extra,
            })
        else:
            await self._send_json(writer, {"kind": "none", **extra})

    async def _op_node_argv(self, req: dict, writer: asyncio.StreamWriter) -> None:
        m = self.masters.get(str(req.get("cluster", "")))
        if m and m.alive() and m.work_node:
            ok = bool(await asyncio.to_thread(m._shell_on, m.work_node))
            await self._send_json(writer, {"on_node": ok, "node": m.work_node})
        else:
            await self._send_json(writer, {"on_node": False, "node": ""})

    async def _op_forward(self, req: dict, writer: asyncio.StreamWriter) -> None:
        m = self.masters.get(str(req.get("cluster", "")))
        if not m or not m.alive():
            await self._send_json(writer, {"error": t("backend.ssh.notConnected")})
            return
        try:
            port = await asyncio.to_thread(m.forward, str(req["host"]), int(req["port"]))
            await self._send_json(writer, {"port": port})
        except SshError as e:
            await self._send_json(writer, {"error": str(e)})

    async def _op_pace(self, req: dict, writer: asyncio.StreamWriter) -> None:
        cid = str(req.get("cluster", ""))
        ka = (int(req.get("interval") or 0), int(req.get("count_max") or 0))
        targets = list(self.masters.values()) if cid == "*" else ([self.masters[cid]] if cid in self.masters else [])
        for m in targets:
            m.pace(ka)
        await self._send_json(writer, {"ok": True})

    async def _op_stop(self, req: dict, writer: asyncio.StreamWriter) -> None:
        m = self.masters.pop(str(req.get("cluster", "")), None)
        if m:
            await asyncio.to_thread(m.stop)
        await self._send_json(writer, {"ok": True})
        self._maybe_finish_drain()

    async def _op_stream(self, req: dict, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """A stream to a command (open_stream): the answer line, then its bytes both ways until either end closes."""
        m = self.masters.get(str(req.get("cluster", "")))
        if not m or not m.alive():
            await self._send_json(writer, {"error": t("backend.ssh.notConnected")})
            return
        try:
            stream = await asyncio.to_thread(m.open_stream, str(req.get("command") or ""))
        except SshError as e:
            await self._send_json(writer, {"error": str(e)})
            return

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while data := await src.read(65536):
                    dst.write(data)
                    await dst.drain()
                if dst.can_write_eof():
                    dst.write_eof()
            except (OSError, RuntimeError):  # quiet: one end went away (or was reset): the stream's end
                dst.close()  # the other end must hear of it, or a command that says nothing more stays open

        far_writer = up = None
        try:
            await self._send_json(writer, {"ok": True})
            far_reader, far_writer = await asyncio.open_connection(sock=stream)
            up = asyncio.create_task(pipe(reader, far_writer))
            await pipe(far_reader, writer)  # until the command's output ended (or its end went away)
        finally:  # whatever happened, the client gone before the answer included: the command must not stay open
            if up:
                up.cancel()
            (far_writer or stream).close()

    async def _op_pty(self, req: dict, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        m = self.masters.get(str(req.get("cluster", "")))
        if not m or not m.alive():
            await self._send_json(writer, {"error": t("backend.ssh.notConnected")})
            return
        lp = asyncio.get_running_loop()
        ended = asyncio.Event()
        ready = False
        queued: list[bytes] = []

        def emit_frame(frame_bytes: bytes, is_exit: bool = False) -> None:
            if ready:
                _safe_write(writer, frame_bytes)
            else:
                queued.append(frame_bytes)
            if is_exit:
                ended.set()

        def on_data(chunk: bytes) -> None:
            lp.call_soon_threadsafe(emit_frame, ssh_bridge.frame(b"o", chunk), False)

        def on_exit(code: int) -> None:
            lp.call_soon_threadsafe(emit_frame, ssh_bridge.frame(b"x", str(code).encode("ascii")), True)

        try:
            channel = await asyncio.to_thread(
                m.open_channel, str(req.get("command") or ""), int(req.get("cols") or 80),
                int(req.get("rows") or 24), on_data, on_exit,
            )
        except SshError as e:
            await self._send_json(writer, {"error": str(e)})
            return
        await self._send_json(writer, {"ok": True})
        ready = True
        for frame_bytes in queued:
            _safe_write(writer, frame_bytes)
        queued.clear()

        async def pump_in() -> None:
            try:
                while True:
                    head = await reader.readexactly(ssh_bridge.HEAD.size)
                    kind, size = ssh_bridge.HEAD.unpack(head)
                    data = await reader.readexactly(size) if size else b""
                    if kind == b"i":
                        channel.write(data.decode("utf-8", errors="replace"))
                    elif kind == b"r":
                        parts = data.decode("ascii", errors="replace").split()
                        if len(parts) == 2:
                            channel.resize(int(parts[0]), int(parts[1]))
                    elif kind == b"c":
                        await asyncio.to_thread(channel.close, 0.5)
                        return
            except (OSError, asyncio.IncompleteReadError):  # quiet: client disconnected; detach tmux cleanly
                await asyncio.to_thread(channel.close, 0.5)

        in_task = asyncio.create_task(pump_in())
        end_task = asyncio.create_task(ended.wait())
        try:
            await asyncio.wait({in_task, end_task}, return_when=asyncio.FIRST_COMPLETED)
            try:
                await writer.drain()
            except OSError:  # quiet: client closed
                pass
        finally:
            in_task.cancel()
            end_task.cancel()
            await asyncio.to_thread(channel.close, 0.5)

    async def _reaper(self) -> None:
        while not self._stop_event.is_set():
            step = 0.5 if self.draining else min(5.0, max(0.5, self.idle_exit / 4))
            await asyncio.sleep(step)
            cur = _read_raw_state(self.path)
            if cur and cur.get("pid") != os.getpid():
                applog.note(f"ssh-keeper: superseded by pid {cur.get('pid')}; exiting")
                self._stop_event.set()
                return
            if not self._idle():
                self._touch()
            elif self.draining or time.monotonic() - self._last_active >= self.idle_exit:
                self._stop_event.set()
                return

    async def serve(self) -> None:
        self._stop_event = asyncio.Event()
        if not self._file_lock.acquire(wait=self.lock_wait):
            applog.note("ssh-keeper: another keeper already holds the lock; exiting")
            return
        prev_bridge_token = ssh_async.TOKEN
        ssh_async.TOKEN = self.bridge_token
        server = None
        reaper = None
        since = _started(os.getpid())
        try:
            server = await asyncio.start_server(self._handle, "127.0.0.1", 0, limit=ssh_async.LINE_LIMIT)
            port = server.sockets[0].getsockname()[1]
            _remember_token(self.path, os.getpid(), self.token)
            _save_keyring_token(self.path, os.getpid(), since, self.token)
            note = {"pid": os.getpid(), "port": port, "version": VERSION, "tag": self.tag}
            if since:
                note["since"] = since
            _write_state(self.path, note)
            reaper = asyncio.create_task(self._reaper())
            await self._stop_event.wait()
        finally:
            if reaper:
                reaper.cancel()
            if server:
                server.close()
            for m in list(self.masters.values()):
                await asyncio.to_thread(m.stop)
            self.masters.clear()
            ssh_async.TOKEN = prev_bridge_token
            _clear_keyring_token(self.path, os.getpid(), since)
            try:
                if (_read_raw_state(self.path) or {}).get("pid") == os.getpid():
                    self.path.unlink()
            except OSError:  # quiet: state file already removed
                pass
            self._file_lock.release()


def _read_stdin_tokens() -> tuple[str, str]:
    """Read one-time JSON credentials from the parent's stdin pipe (never env vars or argv) and close stdin."""
    token, bridge_token = "", ""
    try:
        if sys.stdin and not sys.stdin.isatty():
            raw = sys.stdin.buffer.readline()
            if raw:
                data = json.loads(raw.decode("utf-8"))
                if isinstance(data, dict):
                    token = str(data.get("token") or "")
                    bridge_token = str(data.get("bridge_token") or "")
    except (OSError, ValueError) as e:
        applog.note(f"ssh-keeper: couldn't read startup tokens from stdin: {type(e).__name__}: {e}")
    finally:
        try:
            if sys.stdin and not sys.stdin.closed:
                sys.stdin.close()
        except OSError:  # quiet: stdin already closed
            pass
    if not token:
        token = secrets.token_hex(32)
    if not bridge_token or bridge_token == token:
        bridge_token = secrets.token_hex(32)
    return token, bridge_token


def main(args: list[str]) -> int:
    path = Path(args[0]) if args else state_file()
    token, bridge_token = _read_stdin_tokens()
    os.environ.pop(TOKEN_ENV, None)
    os.environ.pop(ssh_bridge.TOKEN_ENV, None)
    ssh_async.TOKEN = bridge_token
    idle = float(os.environ.get("HPC_HUB_SSH_KEEPER_IDLE") or IDLE_EXIT)
    asyncio.run(KeeperServer(path, token, bridge_token=bridge_token, idle_exit=idle).serve())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
