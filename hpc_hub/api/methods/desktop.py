"""The Desktop: a Linux desktop on a compute node (compute/desktop_job.py), shown in the app's viewer. One per
cluster. Opening it puts the local bridge (compute/vnc_bridge.py) in front of VNC, so the viewer gets
ws://127.0.0.1:<port>/<one-time token> and the desktop's password; nothing listens beyond this computer. The bridge
reaches VNC over the SSH login, through ssh to the node and straight to VNC's socket file there
(desktop_job.relay_command), which only you can open. A viewer for which that doesn't work (the cluster doesn't let it
through, the login has no session free, or DIRECT_VIEWERS go that way already) goes to the desktop's gate instead: its
port, forwarded over SSH, with its key sent first."""

import socket
import subprocess
import threading
import time

from ...compute import desktop_job, sbatch, slurm, vnc_bridge
from ...core.ssh import REFUSED, REFUSED_WAITS, STREAM_SESSIONS, SshError
from ...core.text import t
from ..hub import hub
from ..server import method
from .clusters import _profile

DIRECT_VIEWERS = STREAM_SESSIONS  # viewers at once straight to VNC: each holds a session of the SSH login
PROBE_WAITS = (1, 3)  # opening tries the way straight to VNC again after these, before the gate
WAY_SECONDS = 30  # no new try after this long: a node that hangs


def _login(s):
    """The cluster's SSH login. SshError when it is gone: Disconnect, or a drop, can come at any moment, and a viewer
    even later."""
    ssh = s.ssh
    if ssh is None:
        raise SshError(t("backend.ssh.notConnected"))
    return ssh


class DesktopBridge(vnc_bridge.Bridge):
    """The bridge of one desktop: finds each viewer its way to VNC."""

    def __init__(self, s, node: str, job: str, gate_port: int):
        self.s, self.node, self.job, self.gate_port = s, node, job, gate_port
        self.command = desktop_job.relay_command(node, job)
        self.direct = False  # the last try reached VNC straight
        self._free = threading.BoundedSemaphore(DIRECT_VIEWERS)
        self._gate_at: tuple[int, bytes] | None = None  # the gate's port, forwarded here, and its key
        self._gate_lock = threading.Lock()
        super().__init__(opener=self._for_viewer)

    def look(self, waits: tuple[float, ...] = ()) -> None:
        """Is the way straight to VNC there? If not, the gate is made ready (RuntimeError or SshError: it can't be)."""
        stream, _, why = self._straight(waits, True)
        self.direct = stream is not None
        if stream:
            stream.close()
        else:
            self._say(why)
            self._gate()

    def _for_viewer(self) -> vnc_bridge.Reached | None:
        why = f"{DIRECT_VIEWERS} viewers go that way already"
        if self._free.acquire(blocking=False):
            stream = None
            try:
                # where it didn't work before, one try: the viewer shouldn't wait for what the cluster never allows
                stream, first, why = self._straight(REFUSED_WAITS, self.direct)
            finally:
                if not stream:
                    self._free.release()
            self.direct = stream is not None
            if stream:
                return vnc_bridge.Reached(stream, first, self._free.release)
        self._say(why)
        try:
            return self._through_gate()
        except (OSError, SshError, RuntimeError, subprocess.SubprocessError) as e:
            self.s._log(f"Desktop: job {self.job}'s gate couldn't be reached: {type(e).__name__}: {e}")
            return None

    def _straight(self, waits: tuple[float, ...], again: bool) -> tuple[socket.socket | None, bytes, str]:
        """(a stream on which VNC said hello, what it said, ""), or (None, b"", why not). Tried again after each of
        waits: always (again), or only while the login has no session free."""
        end = time.monotonic() + WAY_SECONDS
        for wait in (*waits, None):
            stream, first, why = self._try()
            if stream or wait is None or not (again or REFUSED in why) or time.monotonic() + wait > end:
                break
            time.sleep(wait)
        return stream, first, why

    def _try(self) -> tuple[socket.socket | None, bytes, str]:
        try:
            stream = _login(self.s).open_stream(self.command)
        except (SshError, OSError) as e:
            return None, b"", f"{type(e).__name__}: {e}"
        first, why = vnc_bridge.hello(stream)
        if first.startswith(b"RFB "):
            return stream, first, ""
        stream.close()
        return None, b"", f"it said {first[:80]!r}" if first else why

    def _say(self, why: str) -> None:
        self.s._log(f"Desktop: job {self.job}'s VNC socket on {self.node} couldn't be reached over SSH ({why}): "
                    "using the desktop's gate")

    def _gate(self, anew: bool = False) -> tuple[int, bytes]:
        with self._gate_lock:
            if anew or not self._gate_at:
                ssh = _login(self.s)
                key = ssh.run(desktop_job.key_command(self.job), timeout=30).stdout.strip()
                if not key:
                    raise RuntimeError(t("backend.desktop.noPassword"))
                self._gate_at = ssh.forward(self.node, self.gate_port), key.encode()
            return self._gate_at

    def _through_gate(self) -> vnc_bridge.Reached | None:
        port, key = self._gate()
        try:
            return vnc_bridge.connect("127.0.0.1", port, key)
        except OSError:  # quiet: the forwarded port ended with an earlier login: forwarded again
            port, key = self._gate(anew=True)
            return vnc_bridge.connect("127.0.0.1", port, key)


_bridges: dict[str, DesktopBridge] = {}  # "cluster/job" -> the bridge its viewer uses
_opening: dict[str, threading.Lock] = {}  # "cluster/job" -> held while its way to VNC is looked for; gone once stopped
_lock = threading.Lock()  # both dicts: held for a moment only, never while the cluster is asked


def _job(job: str) -> str:
    if not job.isdigit():
        raise ValueError(t("backend.jobs.badIdWords"))
    return job


@method("desktop.find")
def find(cluster: str) -> dict:
    """Your desktop on this cluster, if one is waiting or running."""
    s = hub().connected(cluster)
    job = slurm.find_job(s.ssh, [desktop_job.JOB_NAME])
    return {"job": {"id": job.job_id, "node": job.node} if job else None}


@method("desktop.start", slow=True)
def start(cluster: str, profile: dict | None = None, width: int = 1600, height: int = 900) -> dict:
    """Submit a desktop job (profile: its size and time; the cluster's usual one when not given). width x height:
    the screen, the viewer's window. One desktop per cluster."""
    s = hub().connected(cluster)
    if running := slurm.find_job(s.ssh, [desktop_job.JOB_NAME]):
        raise RuntimeError(t("backend.desktop.alreadyRunning", cluster=s.cfg.short_name, job=running.job_id))
    picked = _profile(s.cfg.profile, profile) if profile else s.cfg.profile
    job = sbatch.submit(s.ssh, s.fit(picked), desktop_job.JOB_NAME, desktop_job.body(width, height))
    s._log(f"Submitted desktop job {job}")
    return {"job": job}


@method("desktop.status")
def status(cluster: str, job: str) -> dict:
    """How far it got: queued (with Slurm's reason), starting, ready, or ended (problem says why)."""
    s = hub().connected(cluster)
    return desktop_job.status(_job(job), s.ssh.run(desktop_job.status_command(job), timeout=30).stdout)


@method("desktop.open")
def open_(cluster: str, job: str) -> dict:
    """What the viewer needs once the desktop is ready: {url, password, node, title, direct}. The bridge listens on
    127.0.0.1 only, with a one-time token; opening again reuses it. direct: straight to VNC's socket file; when not,
    note says so, for the viewer to show, and opening again tries the straight way once more."""
    s = hub().connected(cluster)
    got = status(cluster, job)
    if got["phase"] != "ready":
        raise RuntimeError(got["problem"] or t("backend.desktop.notReady"))
    if not got["port"]:  # no gate: started by an older HPC Hub, its VNC port open to the cluster's other users
        raise RuntimeError(t("backend.desktop.noGate"))
    password = _login(s).run(desktop_job.password_command(job), timeout=30).stdout.strip()
    if not password:
        raise RuntimeError(t("backend.desktop.noPassword"))
    key = f"{cluster}/{job}"
    bridge = _bridge(key, s, got["node"], job, got["port"])
    answer = {"url": bridge.url, "password": password, "node": got["node"], "direct": bridge.direct,
              "title": t("backend.desktop.title", cluster=s.cfg.short_name, node=got["node"])}
    return answer if bridge.direct else {**answer, "note": t("backend.desktop.throughGate")}


def _bridge(key: str, s, node: str, job: str, gate_port: int) -> DesktopBridge:
    """The desktop's bridge, its way to VNC looked for: other desktops aren't held up, the same one waits."""
    with _lock:
        opening = _opening.setdefault(key, threading.Lock())
    with opening:
        with _lock:
            bridge = _bridges.get(key)
        if bridge and not bridge.closed:
            if not bridge.direct:
                bridge.look()
            return bridge
        bridge = DesktopBridge(s, node, job, gate_port)
        try:
            bridge.look(PROBE_WAITS)
            with _lock:
                if _opening.get(key) is not opening:  # stopped meanwhile
                    raise RuntimeError(t("backend.desktop.notReady"))
                _bridges[key] = bridge
        except Exception:
            bridge.close()
            raise
        return bridge


@method("desktop.stop")
def stop(cluster: str, job: str) -> None:
    """End the desktop: its job, its private folder, and the bridge here."""
    s = hub().connected(cluster)
    slurm.cancel(s.ssh, _job(job))
    _login(s).run(desktop_job.cleanup_command(job), timeout=30)
    with _lock:
        bridge = _bridges.pop(f"{cluster}/{job}", None)
        _opening.pop(f"{cluster}/{job}", None)
    if bridge:
        bridge.close()
    s._log(f"Stopped desktop job {job}")
