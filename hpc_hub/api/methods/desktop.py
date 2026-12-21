"""The Desktop: a Linux desktop on a compute node (compute/desktop_job.py), shown in the app's viewer. One per
cluster. Opening it puts the local bridge (compute/vnc_bridge.py) in front of VNC, so the viewer gets
ws://127.0.0.1:<port>/<one-time token> and the desktop's password; nothing listens beyond this computer. The bridge
reaches VNC over the SSH login, through ssh to the node and straight to VNC's socket file there
(desktop_job.relay_command), which only you can open. Where the cluster doesn't let that through, it goes to the
desktop's gate instead: its port, forwarded over SSH, with its key sent first."""

import threading

from ...compute import desktop_job, sbatch, slurm, vnc_bridge
from ...core.ssh import SshError
from ...core.text import t
from ..hub import hub
from ..server import method
from .clusters import _profile

_bridges: dict[str, vnc_bridge.Bridge] = {}  # "cluster/job" -> the bridge its viewer uses
_lock = threading.Lock()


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


@method("desktop.start")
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
    """What the viewer needs once the desktop is ready: {url, password, title}. The port is forwarded here over SSH
    and the bridge listens on 127.0.0.1 only, with a one-time token; opening again reuses them."""
    s = hub().connected(cluster)
    got = status(cluster, job)
    if got["phase"] != "ready":
        raise RuntimeError(got["problem"] or t("backend.desktop.notReady"))
    if not got["port"]:  # no gate: started by an older HPC Hub, its VNC port open to the cluster's other users
        raise RuntimeError(t("backend.desktop.noGate"))
    password = s.ssh.run(desktop_job.password_command(job), timeout=30).stdout.strip()
    if not password:
        raise RuntimeError(t("backend.desktop.noPassword"))
    key = f"{cluster}/{job}"
    with _lock:
        bridge = _bridges.get(key)
        if not bridge or bridge.closed:
            bridge = _bridges[key] = _bridge(s, got["node"], job, got["port"])
    return {"url": bridge.url, "password": password, "node": got["node"],
            "title": t("backend.desktop.title", cluster=s.cfg.short_name, node=got["node"])}


def _bridge(s, node: str, job: str, gate_port: int) -> vnc_bridge.Bridge:
    """Straight to VNC's socket file when the cluster lets the way there through (VNC said hello on it); else the
    gate, and the log says why."""
    command = desktop_job.relay_command(node, job)
    why = _straight(s, command)
    if not why:
        return vnc_bridge.Bridge(opener=lambda: s.ssh.open_stream(command))
    s._log(f"Desktop: job {job}'s VNC socket on {node} couldn't be reached over SSH ({why}): using the desktop's gate")
    gate_key = s.ssh.run(desktop_job.key_command(job), timeout=30).stdout.strip()
    if not gate_key:
        raise RuntimeError(t("backend.desktop.noPassword"))
    return vnc_bridge.Bridge("127.0.0.1", s.ssh.forward(node, gate_port), preface=gate_key.encode())


def _straight(s, command: str) -> str:
    """"" when a stream through command reaches VNC (it says "RFB " first); else what happened instead."""
    try:
        stream = s.ssh.open_stream(command)
    except (SshError, OSError) as e:
        return f"{type(e).__name__}: {e}"
    with stream:
        stream.settimeout(vnc_bridge.FIRST_WAIT)
        hello = b""
        try:
            while len(hello) < 4 and (part := stream.recv(4 - len(hello))):
                hello += part
        except OSError as e:
            return f"{type(e).__name__}: {e}"
    return "" if hello == b"RFB " else f"it said {hello!r}" if hello else "it ended at once"


@method("desktop.stop")
def stop(cluster: str, job: str) -> None:
    """End the desktop: its job, its private folder, and the bridge here."""
    s = hub().connected(cluster)
    slurm.cancel(s.ssh, _job(job))
    s.ssh.run(desktop_job.cleanup_command(job), timeout=30)
    with _lock:
        bridge = _bridges.pop(f"{cluster}/{job}", None)
    if bridge:
        bridge.close()
    s._log(f"Stopped desktop job {job}")
