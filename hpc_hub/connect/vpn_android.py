"""VPN on Android without a VpnService: openconnect hands the tunnel to ocproxy, which forwards a local port to the
cluster's SSH port (core/tunnels.py), so only HPC Hub's SSH uses it and several clusters can be up at once."""

import atexit
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from ..core import applog, ssh_bridge, tunnels
from ..core.config import ClusterConfig
from ..core.paths import runtime_dir
from ..core.text import message, t
from . import network
from .vpn import Vpn, VpnError, check_ca, is_server_pin, nm_secrets

OPENCONNECT = "libhpchub_openconnect.so"
OCPROXY = "libhpchub_ocproxy.so"
UP_TIMEOUT = 60  # seconds from starting openconnect to the cluster answering through it
RESUME_TIMEOUT = 30  # the same, when it starts again with the sign-in it had (resume)
KEEPALIVE = 30  # ocproxy's TCP keepalive, seconds
# On the phone it stays out of the way of the SSH login's own keepalives (ssh_async: every 15 s, or 3 minutes while
# the app is out of sight), which go down the same connection: a 30 s one would wake the radio every 30 s anyway.
PHONE_KEEPALIVE = 300
RECONNECT = 3600  # seconds openconnect keeps trying to get back in after the network dropped (its default is 300)
NO_VPN = t("backend.vpn.noVpnHere")

_started: dict[str, subprocess.Popen] = {}  # cluster id -> openconnect, started by this backend
_stoppers: dict[str, Callable[[int, subprocess.Popen | None], None]] = {}  # cluster id -> how it stops
_signed: dict[str, dict[str, str]] = {}  # cluster id -> the sign-in its openconnect runs on (memory only)
_said_gone: set[tuple[str, int]] = set()  # (cluster id, pid) of an openconnect whose end the log already told
_said_note: set[str] = set()  # what the log said already about notes that can't be read (once each, not every check)
_lock = threading.Lock()


def programs_dir() -> Path:
    """The native libraries folder, where the backend's launcher is (HPC_HUB_VPN_DIR: tests)."""
    if os.environ.get("HPC_HUB_VPN_DIR"):
        return Path(os.environ["HPC_HUB_VPN_DIR"])
    return Path(os.environ.get("HPC_HUB_LAUNCHER") or sys.executable).parent


def free_ports(count: int) -> list[int]:
    """Reserve `count` distinct ephemeral loopback ports at once so consecutive picks never collide."""
    sockets: list[socket.socket] = []
    try:
        for _ in range(count):
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            sockets.append(s)
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


def free_port() -> int:
    return free_ports(1)[0]


def _state_file(cluster: str) -> Path:
    return runtime_dir() / f"vpn-{cluster}.json"


def _read_state(cluster: str) -> dict | None:
    """The note of the VPN this HPC Hub (or one before it) started, or None. A note that can't be read means that
    VPN isn't picked up again, and the next Connect starts a second one: the log says why (2026-12-06)."""
    path = _state_file(cluster)
    try:
        state = json.loads(path.read_text())
    except FileNotFoundError:  # quiet: no note, no VPN of ours from before
        return None
    except (OSError, ValueError) as e:
        _note_once(f"vpn: {cluster}: the note of its VPN ({path.name}) couldn't be read, so that VPN isn't picked "
                   f"up: {type(e).__name__}: {e}")
        return None
    if isinstance(state, dict) and isinstance(state.get("pid"), int) and isinstance(state.get("port"), int):
        return state
    _note_once(f"vpn: {cluster}: the note of its VPN ({path.name}) has no pid and port, so that VPN isn't picked up")
    return None


def _note_once(line: str) -> None:
    with _lock:
        if line in _said_note:
            return
        _said_note.add(line)
    applog.note(line)


def _is_openconnect(pid: int) -> bool:
    """pid is a running openconnect of ours (not a pid reused since, and not a zombie: its cmdline is empty)."""
    try:
        return OPENCONNECT.encode() in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:  # quiet: no such process, which is the answer
        return False


def ssh_answers(port: int, timeout: float = 5) -> bool:
    """The cluster's SSH server greets through the tunnel ("SSH-2.0-..."): the tunnel works end to end."""
    try:
        with network.connect_socket("127.0.0.1", port, timeout=timeout) as s:
            return network.recv_cancelable(s, 64, timeout).startswith(b"SSH-")
    except OSError:  # quiet: not yet; up() waits and says when it never does
        return False


def key_page_target(cfg: ClusterConfig) -> tuple[str, int] | None:
    """(host, port) of cfg.key_page when it has a host (Yale's sshkeys.ycrc.yale.edu:443), else None."""
    parts = urlsplit(getattr(cfg, "key_page", "") or "")
    if not parts.hostname:
        return None
    try:
        port = parts.port or (80 if parts.scheme == "http" else 443)
    except ValueError:  # quiet: malformed port
        return None
    return parts.hostname, port


def forward_args(cfg: ClusterConfig, port: int, keepalive: int = KEEPALIVE, key_port: int = 0) -> list[str]:
    """What the forwarder (ocproxy, or hpc-hub-vpn-tunnel on Windows) is told: 127.0.0.1:port leads to the
    cluster's SSH port, and 127.0.0.1:key_port leads to its key page (when set)."""
    args = ["-L", f"{port}:{cfg.host}:{cfg.port}"]
    kp = key_page_target(cfg) if key_port else None
    if kp:
        args += ["-L", f"{key_port}:{kp[0]}:{kp[1]}"]
    return [*args, "-k", str(keepalive)]


def tunnel_argv(cfg: ClusterConfig, auth: dict[str, str], openconnect: str, script: str,
                extra: list[str]) -> list[str]:
    """openconnect with the sign-in's cookie (on stdin) and server pin, the tunnel going to the forwarder that
    script starts."""
    v = cfg.vpn
    secrets = nm_secrets(auth, v.gateway)
    url = secrets["gateway"] if "://" in secrets["gateway"] else f"https://{secrets['gateway']}"
    if not is_server_pin(secrets["gwcert"]):  # the tunnel checks the server against the sign-in's pin, always
        raise VpnError(t("backend.vpn.noServerPin"))
    argv = [openconnect, "--protocol", v.protocol, "--cookie-on-stdin", "--non-inter", "--script-tun",
            "--script", script, *extra, "--servercert", secrets["gwcert"]]
    check_ca(argv)
    if secrets["resolve"]:
        argv += ["--resolve", secrets["resolve"]]
    if v.useragent:
        argv += ["--useragent", v.useragent]
    return [*argv, url]


class AndroidVpn(Vpn):
    def __init__(self, cfg: ClusterConfig, log: Callable[[str], None]):
        super().__init__(cfg, log)
        here = programs_dir()
        self.openconnect = str(here / OPENCONNECT)
        self.ocproxy = str(here / OCPROXY)
        self.external_browser = ""  # SAML gateways: the app's sign-in page (vpn_sso), as on Windows and macOS
        cafile = os.environ.get("SSL_CERT_FILE")  # the phone's certificate authorities (PythonSetup.kt)
        if cafile and os.path.isfile(cafile):
            self.extra_args = ["--cafile", cafile]
        # after the network drops (Wi-Fi to cellular, a tunnel, airplane mode) openconnect gets back in with the
        # sign-in it has for this long, so the SSH login through it goes on without Duo (network_changed hurries it)
        self.extra_args = [*self.extra_args, "--reconnect-timeout", str(RECONNECT)]

    def ensure_profile(self) -> None:
        if not self.cfg.vpn.gateway:
            raise VpnError(t("backend.vpn.addressEmpty"))
        if not (os.access(self.openconnect, os.X_OK) and os.access(self.ocproxy, os.X_OK)):
            raise VpnError(NO_VPN)

    # -- what differs on Windows (vpn_local.LocalVpn) --

    def script(self, port: int, key_port: int = 0) -> str:
        """--script: the forwarder's command line (openconnect runs it with /bin/sh)."""
        return shlex.join([self.ocproxy, *forward_args(self.cfg, port, PHONE_KEEPALIVE, key_port)])

    def _spawn(self, argv: list[str]) -> subprocess.Popen:
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                start_new_session=True, env=ssh_bridge.clean_env())

    def _running(self, pid: int) -> bool:
        return _is_openconnect(pid)

    def _stop(self, pid: int, proc: subprocess.Popen | None) -> None:
        stop(pid, proc)

    def _drop(self, pid: int, proc: subprocess.Popen | None) -> None:
        """End openconnect without logging out, so its sign-in still works for the next one (resume)."""
        try:
            kill_one(pid, getattr(signal, "SIGKILL", signal.SIGTERM))  # Windows: SIGTERM is TerminateProcess
        except OSError:  # quiet: ended already
            pass
        if proc:
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                self.log(f"vpn: openconnect (pid {pid}) didn't end within 5 s of being stopped")

    def last_words(self) -> str:
        """openconnect's last message, when the log may not have it (a VPN picked up from before): "" here."""
        return ""

    def _since(self, pid: int) -> str:
        """When pid started ("" unknown): with its program's name it tells this VPN's openconnect from another
        one that got the same pid since (vpn_local)."""
        return ""

    # --

    def _noted(self, state: dict) -> bool:
        """The openconnect the note names still runs: not one started since on its pid. On Windows the notes
        outlive a restart, and pids come back soon, so an old note's pid could be another cluster's openconnect:
        it was taken for this one's VPN, and ended with it (2026-12-06)."""
        if not self._running(state["pid"]):
            return False
        since, now = state.get("since"), self._since(state["pid"])
        return not (since and now) or since == now  # a note from before "since", or no way to tell: the name

    def is_active(self) -> bool:
        state = _read_state(self.cfg.id)
        kp = key_page_target(self.cfg)
        if state and self._noted(state):
            tunnels.use(self.cfg.host, self.cfg.port, state["port"])
            if kp and isinstance(state.get("key_port"), int) and state["key_port"] > 0:
                tunnels.use(kp[0], kp[1], state["key_port"])
            return True
        tunnels.drop(self.cfg.host, self.cfg.port)
        if kp:
            tunnels.drop(kp[0], kp[1])
        if state:
            self._say_gone(state["pid"])
        return False

    def _say_gone(self, pid: int) -> None:
        """The VPN was up and its openconnect isn't running any more: once per openconnect, the log says so, with
        its exit code when this HPC Hub started it, and its last words (2026-12-06: a VPN that dropped said
        nothing)."""
        key = (self.cfg.id, pid)
        with _lock:
            if key in _said_gone:
                return
            _said_gone.add(key)
            proc = _started.get(self.cfg.id)
        code = proc.poll() if proc and proc.pid == pid else None
        words = self.last_words()
        self.log(f"vpn: openconnect (pid {pid}) is no longer running"
                 + (f" (exit code {code})" if code is not None else "")
                 + (f"; its last words: {words}" if words else ""))

    def up(self, auth: dict[str, str], wait: float = 0,
           cancelled: Callable[[], bool] = lambda: False) -> None:
        cookie = auth.get("COOKIE") or ""
        if not cookie:
            raise VpnError(t("backend.vpn.loginFailedPlain"))
        if cancelled():
            raise VpnError(t("backend.vpn.cancelled"))
        self.down()  # one left from before (a stale note, or a tunnel that lost its sign-in)
        kp = key_page_target(self.cfg)
        if kp:
            port, key_port = free_ports(2)
        else:
            port, key_port = free_port(), 0
        line = self.script(port, key_port) if key_port else self.script(port)
        argv = tunnel_argv(self.cfg, auth, self.openconnect, line, self.extra_args)
        try:
            proc = self._spawn(argv)
        except OSError as e:
            raise VpnError(t("backend.vpn.couldNotStart", error=message(e))) from e
        last: list[str] = []
        threading.Thread(target=self._pump, args=(proc, last), daemon=True).start()
        try:
            if proc.stdin:
                proc.stdin.write((cookie + "\n").encode())
                proc.stdin.close()
        except OSError:  # quiet: it stopped already; the wait below says why
            pass
        with _lock:
            _started[self.cfg.id] = proc
            _stoppers[self.cfg.id] = self._stop
        note: dict = {"pid": proc.pid, "port": port}
        if key_port:
            note["key_port"] = key_port
        if since := self._since(proc.pid):
            note["since"] = since
        _state_file(self.cfg.id).write_text(json.dumps(note))
        deadline = time.monotonic() + (wait or UP_TIMEOUT)
        while time.monotonic() < deadline:
            if cancelled():
                self.down()
                raise VpnError(t("backend.vpn.cancelled"))
            if proc.poll() is not None:
                self.down()
                if not cancelled():
                    time.sleep(0.5)  # its last words (a file on a computer, read every 0.2 s)
                why = last[-1] if last else t("backend.vpn.openconnectStoppedCode", code=proc.returncode)
                raise VpnError(t("backend.vpn.tunnelDownWhy", why=why))
            if ssh_answers(port, timeout=min(5, max(1, deadline - time.monotonic()))):
                if cancelled():
                    self.down()
                    raise VpnError(t("backend.vpn.cancelled"))
                tunnels.use(self.cfg.host, self.cfg.port, port)
                if kp and key_port:
                    tunnels.use(kp[0], kp[1], key_port)
                with _lock:
                    _signed[self.cfg.id] = auth
                return
            if cancelled():
                self.down()
                raise VpnError(t("backend.vpn.cancelled"))
            time.sleep(0.1)
        self.down()
        raise VpnError(t("backend.vpn.hostSilent", host=self.cfg.host))

    def _pump(self, proc: subprocess.Popen, last: list[str]) -> None:
        """openconnect's and ocproxy's messages go to the log (never the cookie: that only goes in on stdin)."""
        try:
            for raw in proc.stderr:
                line = raw.decode(errors="replace").strip()
                if line:
                    last[:] = [line]
                    self.log(f"vpn: {line}")
        except (OSError, ValueError) as e:
            self.log(f"vpn: openconnect's messages couldn't be read any more: {type(e).__name__}: {e}")
        self.log(f"vpn: openconnect ended (exit code {proc.wait()})")

    def resume(self, cancelled: Callable[[], bool] = lambda: False) -> bool:
        """Start the tunnel again with the sign-in it had, asking nothing: after the network dropped, openconnect
        can stay up with a tunnel that carries nothing (2026-11-27, Windows: its DNS never answered again). The
        old one ends without logging out, so the server still takes that sign-in. False: there is none, or the
        server no longer takes it; the VPN is down then."""
        if cancelled():
            return False
        with _lock:
            auth = _signed.get(self.cfg.id)
        if not auth:  # one from an earlier window (its note): its sign-in went with that window
            # so it logs out, which frees that session on the gateway before the new sign-in; ended without, it
            # was left signed in there until it timed out (2026-12-06)
            self.down()
            return False
        self.down(logout=False)
        try:
            self.up(auth, wait=RESUME_TIMEOUT, cancelled=cancelled)
        except VpnError as e:
            self.log(f"vpn: {e}")
            return False
        return True

    def nudge(self) -> bool:
        """SIGUSR2 to this cluster's openconnect, one from an earlier window too (its note, checked: never another
        program on that pid): it drops its link and gets back in with the sign-in it has. False: not told."""
        state, sig = _read_state(self.cfg.id), getattr(signal, "SIGUSR2", None)
        if sig is None or not state or not self._noted(state):
            return False
        try:
            kill_one(state["pid"], sig)
        except OSError as e:
            self.log(f"vpn: openconnect (pid {state['pid']}) couldn't be told to reconnect: {e}")
            return False
        return True

    def down(self, logout: bool = True) -> None:
        tunnels.drop(self.cfg.host, self.cfg.port)
        if kp := key_page_target(self.cfg):
            tunnels.drop(kp[0], kp[1])
        with _lock:
            proc = _started.pop(self.cfg.id, None)
            _stoppers.pop(self.cfg.id, None)
            _signed.pop(self.cfg.id, None)
        state = _read_state(self.cfg.id)
        pid = proc.pid if proc else state["pid"] if state else None
        if pid and (proc.poll() is None if proc else self._noted(state)):  # never a pid that is another's now
            (self._stop if logout else self._drop)(pid, proc)
        try:
            _state_file(self.cfg.id).unlink()
        except FileNotFoundError:  # quiet: none, it was down already
            pass
        except OSError as e:  # the next HPC Hub finds it, and checks the pid it names before using it (_noted)
            self.log(f"vpn: the note of the VPN couldn't be removed: {type(e).__name__}: {e}")


def reconnect(cluster_id: str) -> bool:
    """Tell one cluster's openconnect to reconnect now with its existing cookie (SIGUSR2), e.g. when a health check
    finds a stalled tunnel after a brief network blip or phone sleep."""
    with _lock:
        proc = _started.get(cluster_id)
    if proc is None or proc.poll() is not None:
        return False
    try:
        kill_one(proc.pid, signal.SIGUSR2)
        return True
    except (OSError, AttributeError):  # quiet: gone meanwhile; Windows has no SIGUSR2
        return False


def network_changed() -> int:
    """The phone moved to another network (api/away.py, from Android's network callback): each tunnel this backend
    started reconnects now, with the sign-in it has, instead of noticing the dead link a minute later. SIGUSR2 is
    openconnect's "disconnect and reconnect at once, to recover from an IP address change"; it ends no sign-in.
    How many were told."""
    with _lock:
        procs = [proc for proc in _started.values() if proc.poll() is None]
    told = 0
    for proc in procs:
        try:
            kill_one(proc.pid, signal.SIGUSR2)
            told += 1
        except (OSError, AttributeError):  # quiet: gone meanwhile; Windows has no SIGUSR2
            pass
    return told


def _began(pid: int) -> str:
    """When pid started, in clock ticks after boot (field 22; the name, field 2, may hold spaces and brackets)."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError, ValueError):  # quiet: it ended, or this system has no /proc: unknown
        return ""


def kill_one(pid: int, sig: int) -> None:
    """os.kill for one process only. kill(2) takes 0 for the caller's own process group and -1 for every process
    it may signal: a pid read from a note, or a bug, must never get there. Nor 1, which is the system's own. OSError
    like a process that is gone."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
        raise ProcessLookupError(f"not one process: {pid!r}")
    os.kill(pid, sig)


def stop(pid: int, proc: subprocess.Popen | None = None, timeout: float = 5,
         running: Callable[[int], bool] = lambda pid: _is_openconnect(pid),
         since: Callable[[int], str] = lambda pid: _began(pid)) -> None:
    """SIGTERM: openconnect logs out of the VPN; SIGKILL if it takes too long. ocproxy stops by itself a second
    after openconnect is gone. running: is pid still that openconnect (vpn_local's knows the computer's: the
    phone's check took every one of them for gone at once, so a logout that hung was never ended, 2026-12-06).
    since: when pid started: an openconnect with another start is another one that got the number."""
    began = since(pid) if not proc and isinstance(pid, int) else ""

    def gone() -> bool:
        return proc.poll() is not None if proc else not running(pid) or since(pid) != began

    if proc and gone():  # waited for already: its number is free
        return
    try:
        kill_one(pid, signal.SIGTERM)
    except OSError:  # quiet: ended meanwhile (the callers checked it ran just before)
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if gone():
            return
        time.sleep(0.1)
    if gone():
        return
    try:
        kill_one(pid, signal.SIGKILL)
    except ProcessLookupError:  # quiet: it did end, just late
        pass
    except OSError as e:  # still running: the VPN stays up
        applog.note(f"vpn: openconnect (pid {pid}) didn't end within {timeout:g} s and couldn't be ended: {e}")


@atexit.register
def _stop_all(everywhere: bool = False) -> None:
    """The phone app is quitting: the tunnels it started go with it, signed out. On a computer they stay, like the
    SSH login and NetworkManager's VPN: HPC Hub opened again picks them up (is_active), with no new sign-in or Duo;
    Disconnect (or Disconnect all and quit) still ends them (2026-12-01). On the phone nothing could pick them up:
    Android ends an app's leftover processes with it (they share its cgroup), and the SSH login lived in this
    backend, so a tunnel left behind would only hold a sign-in on the VPN server until it timed out."""
    if sys.platform != "android" and not everywhere:
        return
    with _lock:
        procs = [(cluster, proc, _stoppers.get(cluster)) for cluster, proc in _started.items()]
        _started.clear()
        _stoppers.clear()
        _signed.clear()
    for cluster, proc, stopper in procs:
        if proc.poll() is None:
            (stopper or (lambda pid, p: stop(pid, p, timeout=2)))(proc.pid, proc)
        try:
            _state_file(cluster).unlink()
        except OSError:  # quiet: the app is quitting; a note left names a pid that is checked before use
            pass
