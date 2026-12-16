"""Persistent SSH connection keeper for Windows (analogous to OpenSSH's ControlMaster on Linux/macOS).

Windows' built-in OpenSSH lacks ControlMaster, so HPC Hub uses asyncssh. Previously each asyncssh connection lived
inside hpc-hub-backend.exe, which meant every update, quick fix, or app restart closed every SSH login and forced a
fresh sign-in and Duo push.

This module runs a detached background keeper process (copied outside $INSTDIR on frozen Windows builds so the NSIS
update installer never kills it) that owns the AsyncSshMaster connections on its event loop. A new backend adopts the
running SSH logins through runtime_dir()/ssh-keeper.json (loopback TCP + per-keeper 256-bit secret token). When all
clusters disconnect, the keeper exits cleanly on its own.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import applog, ssh_async, ssh_bridge, tunnels
from .config import ClusterConfig
from .paths import WINDOW_ID, WINDOWS, runtime_dir
from .ssh import NODE_SSH, SshError
from .text import t

FLAG = "--ssh-keeper"
TOKEN_ENV = "HPC_HUB_SSH_KEEPER_TOKEN"
VERSION = 1
IDLE_EXIT = 120.0  # seconds with zero live connections before the keeper exits cleanly
START_WAIT = 15.0  # seconds to wait for a freshly spawned keeper to write its state file
KEEP_DAYS = 7
DONE = ".complete"
_OURS = re.compile(r"[0-9a-f]{16}")
_HALF = re.compile(r"\.[0-9a-f]{16}\.\d+")

DETACHED_PROCESS = 0x0000_0008
CREATE_NEW_PROCESS_GROUP = 0x0000_0200
CREATE_NO_WINDOW = 0x0800_0000

ALLOWED_CMDS = frozenset({
    "run", "on_login", "read", "run_on_node", "run_on_host", "once_on_host", "find_slurm", "close_shells",
})

_spawn_lock = threading.Lock()
_made: dict[tuple, Path] = {}


def enabled() -> bool:
    """Use the detached SSH keeper on Windows desktop (never on Android, disabled with HPC_HUB_SSH_PERSIST=0 or
    when tests inject in-process asyncssh.OPTIONS)."""
    if sys.platform == "android" or os.environ.get("HPC_HUB_SSH_PERSIST") == "0":
        return False
    if os.environ.get("HPC_HUB_SSH_PERSIST") == "1":
        return True
    return WINDOWS and not ssh_async.OPTIONS


def state_file() -> Path:
    return runtime_dir() / "ssh-keeper.json"


def _log_file() -> Path:
    return runtime_dir() / "ssh-keeper.log"


def _copies() -> Path:
    """Lasting copies of the frozen backend executable, outside $INSTDIR (%LOCALAPPDATA%\\HPC Hub) so Windows NSIS
    updates leave the running SSH keeper untouched."""
    if WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / WINDOW_ID / "ssh"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "hpc-hub" / "ssh"


def lasting_exe(exe: Path | None = None) -> Path:
    """Frozen Windows executable copied outside $INSTDIR; returns exe unchanged when not frozen or on copy error."""
    src = Path(exe or sys.executable)
    if not getattr(sys, "frozen", False):
        return src
    try:
        st = src.stat()
        key = (str(src), st.st_size, st.st_mtime_ns)
        if key not in _made or not (_made[key] / DONE).is_file():
            digest = hashlib.sha256()
            with open(src, "rb") as fh:
                while chunk := fh.read(1024 * 1024):
                    digest.update(chunk)
            tag = digest.hexdigest()[:16]
            home = _copies() / tag
            if not (home / DONE).is_file():
                part = _copies() / f".{tag}.{os.getpid()}"
                shutil.rmtree(part, ignore_errors=True)
                part.mkdir(mode=0o700, parents=True, exist_ok=True)
                shutil.copy2(src, part / src.name)
                (part / DONE).touch()
                shutil.rmtree(home, ignore_errors=True)
                try:
                    os.replace(part, home)
                except OSError:  # quiet: another HPC Hub made the copy meanwhile
                    shutil.rmtree(part, ignore_errors=True)
                    if not (home / DONE).is_file():
                        raise
            _made[key] = home
        home = _made[key]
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


def _started(pid: int) -> str:
    """Process start timestamp so a reused PID is never mistaken for our keeper."""
    from ..connect import vpn_local
    return vpn_local.started(pid)


def _read_state(path: Path | None = None) -> dict | None:
    path = path or state_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:  # quiet: no keeper running yet
        return None
    except (OSError, ValueError) as e:
        applog.note(f"ssh: keeper state ({path.name}) couldn't be read: {type(e).__name__}: {e}")
        return None
    if (isinstance(data, dict) and isinstance(data.get("pid"), int) and isinstance(data.get("port"), int)
            and isinstance(data.get("token"), str) and data.get("version") == VERSION):
        return data
    return None


def _write_state(path: Path, data: dict) -> None:
    tmp = path.with_suffix(f".tmp.{os.getpid()}")
    raw = json.dumps(data).encode("utf-8")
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


def _live_state(path: Path | None = None) -> dict | None:
    state = _read_state(path)
    if not state:
        return None
    since = state.get("since")
    if since:
        now = _started(state["pid"])
        if not now or now != since:
            return None
    try:
        ans = _rpc(state, {"op": "ping"}, timeout=3.0)
    except (OSError, ValueError):  # quiet: stale state file; keeper has exited
        return None
    if ans.get("ok") and ans.get("version") == VERSION:
        os.environ[ssh_bridge.TOKEN_ENV] = state["token"]
        return state
    return None


def ensure_keeper(path: Path | None = None, wait: float = START_WAIT) -> dict:
    """Return the running keeper's state, spawning a detached keeper if none is running."""
    path = path or state_file()
    if live := _live_state(path):
        return live
    with _spawn_lock:
        if live := _live_state(path):
            return live
        try:
            path.unlink()
        except OSError:  # quiet: none yet, or replaced meanwhile
            pass
        token = secrets.token_hex(32)
        env = {**os.environ, TOKEN_ENV: token, ssh_bridge.TOKEN_ENV: token}
        if getattr(sys, "frozen", False):
            argv = [str(lasting_exe()), FLAG, str(path)]
        else:
            argv = [sys.executable, "-m", "hpc_hub.core.ssh_keeper", str(path)]
        fd = os.open(_log_file(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            if WINDOWS:
                subprocess.Popen(
                    argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=fd,
                    close_fds=True, creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
                )
            else:
                subprocess.Popen(
                    argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=fd,
                    close_fds=True, start_new_session=True,
                )
        finally:
            os.close(fd)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if live := _live_state(path):
                return live
            time.sleep(0.1)
    raise SshError("The background SSH keeper did not start in time")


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
    quick fixes, and app restarts on Windows."""

    def __init__(self, cfg: ClusterConfig, username: str, env: dict, log: Callable[[str], None],
                 ask: Callable[[str], str | None] | None = None, keeper_state: Path | None = None):
        self._work_node_val = ""
        self._keeper_path = keeper_state
        self._state: dict | None = None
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
        os.environ[ssh_bridge.TOKEN_ENV] = state["token"]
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
            raise SshError(f"Could not reach SSH keeper: {e}") from e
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
                        raise SshError(f"SSH keeper disconnected during login: {e}") from e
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
                    os.environ[ssh_bridge.TOKEN_ENV] = state["token"]
                    return
                elif "error" in msg:
                    for line in msg.get("errors") or []:
                        self._errors.append(str(line))
                    raise SshError(str(msg["error"]))

    def stop(self) -> None:
        state = self._get_state()
        self._port = 0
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
            return subprocess.CompletedProcess(command, 255, "", "Not connected to the cluster")
        try:
            ans = _rpc(state, {"op": "cmd", "cluster": self.cfg.id, "fn": fn, "args": args, "kwargs": kwargs},
                       timeout=timeout + 20.0)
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
        return subprocess.CompletedProcess(command, 255, "", str(ans.get("error") or "Not connected to the cluster"))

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
    def __init__(self, path: Path, token: str, idle_exit: float = IDLE_EXIT):
        self.path = path
        self.token = token
        self.idle_exit = idle_exit
        self.masters: dict[str, ssh_async.AsyncSshMaster] = {}
        self._lock = threading.Lock()
        self._last_active = time.monotonic()
        self._stop_event: asyncio.Event | None = None

    def _touch(self) -> None:
        self._last_active = time.monotonic()

    async def _send_json(self, writer: asyncio.StreamWriter, obj: dict) -> None:
        writer.write((json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8"))
        await writer.drain()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), 10.0)
            if not raw:
                return
            req = json.loads(raw.decode("utf-8"))
            if not isinstance(req, dict) or not hmac.compare_digest(str(req.get("token", "")), self.token):
                return
            op = req.get("op")
            self._touch()
            if op == "ping":
                await self._send_json(writer, {"ok": True, "version": VERSION})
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
            elif op == "shutdown":
                await self._send_json(writer, {"ok": True})
                if self._stop_event:
                    self._stop_event.set()
            else:
                await self._send_json(writer, {"error": f"Unknown op {op}"})
        except (ConnectionError, asyncio.IncompleteReadError, TimeoutError):  # quiet: client closed
            pass
        except Exception as e:  # noqa: BLE001 - keep the keeper alive across bad requests
            applog.note(f"ssh-keeper: request failed: {type(e).__name__}: {e}")
        finally:
            try:
                writer.close()
            except OSError:  # quiet: already closed
                pass

    async def _op_alive(self, req: dict, writer: asyncio.StreamWriter) -> None:
        cid = str(req.get("cluster", ""))
        m = self.masters.get(cid)
        ok = bool(m and m.alive()
                  and m.cfg.host == req.get("host")
                  and m.cfg.port == req.get("port")
                  and m.username == req.get("username"))
        if ok:
            await self._send_json(writer, {
                "alive": True, "bridge_port": m._port, "slurm_path": m.slurm_path, "has_slurm": m.has_slurm,
            })
        else:
            await self._send_json(writer, {"alive": False})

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
            try:
                while raw := await reader.readline():
                    msg = json.loads(raw.decode("utf-8"))
                    if msg.get("cancel"):
                        cancel_ev.set()
                        deliver(None)
                        return
                    if "answer" in msg:
                        deliver(msg["answer"])
            except (OSError, ValueError):  # quiet: client closed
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
        await self._send_json(writer, {"ok": True, "bridge_port": m._port})

    async def _op_cmd(self, req: dict, writer: asyncio.StreamWriter) -> None:
        cid, fn = str(req.get("cluster", "")), str(req.get("fn", ""))
        m = self.masters.get(cid)
        if not m or not m.alive():
            await self._send_json(writer, {"error": "Not connected to the cluster"})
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
            await asyncio.sleep(min(30.0, max(1.0, self.idle_exit / 4)))
            live = any(m.alive() for m in list(self.masters.values()))
            if live:
                self._touch()
            elif time.monotonic() - self._last_active >= self.idle_exit:
                self._stop_event.set()
                return

    async def serve(self) -> None:
        self._stop_event = asyncio.Event()
        server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        note = {"pid": os.getpid(), "port": port, "token": self.token, "version": VERSION}
        if since := _started(os.getpid()):
            note["since"] = since
        _write_state(self.path, note)
        reaper = asyncio.create_task(self._reaper())
        try:
            await self._stop_event.wait()
        finally:
            reaper.cancel()
            server.close()
            for m in list(self.masters.values()):
                await asyncio.to_thread(m.stop)
            self.masters.clear()
            try:
                if (_read_state(self.path) or {}).get("pid") == os.getpid():
                    self.path.unlink()
            except OSError:  # quiet: state file already removed
                pass


def main(args: list[str]) -> int:
    path = Path(args[0]) if args else state_file()
    token = os.environ.get(TOKEN_ENV) or os.environ.get(ssh_bridge.TOKEN_ENV) or secrets.token_hex(32)
    os.environ[ssh_bridge.TOKEN_ENV] = token
    ssh_async.TOKEN = token
    idle = float(os.environ.get("HPC_HUB_SSH_KEEPER_IDLE") or IDLE_EXIT)
    asyncio.run(KeeperServer(path, token, idle_exit=idle).serve())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
