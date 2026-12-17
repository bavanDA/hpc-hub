"""Connect, disconnect and compute nodes per cluster, the settings the Clusters page may change, and its log."""

import threading
from dataclasses import fields, replace

from ...compute import gpus as gpu_list
from ...compute import slurm, slurm_args
from ...connect import vpn_helper
from ...connect.state import State
from ...core import applog, credentials
from ...core.config import ComputeProfile, default_clusters
from ...core.paths import log_dir
from ...core.text import t
from ..hub import hub
from ..server import method
from .app import cluster_json
from .logins import for_connect, forget_logins, set_login

# extra_args stays out: free text that ends up on a command line
PROFILE_KEYS = {f.name for f in fields(ComputeProfile)} - {"extra_args"}
INT_KEYS = {"cpus", "mem_gb", "gpus"}
LOG_TAIL = 200_000  # bytes read from the end of a log file
RESET_WAIT = 60  # seconds Reset waits for the disconnect (the VPN going down) before it changes anything


def _blocker(session):
    """Another VPN that can't run beside this one: one of them sends all traffic or all DNS through itself
    (vpn_helper.side_by_side), so starting this one would take the other's cluster away."""
    cfg = session.cfg
    for s in hub().sessions.values():
        if (s is not session and s.cfg.vpn.enabled and cfg.vpn.enabled
                and s.state not in (State.DISCONNECTED, State.ERROR)
                and not (vpn_helper.side_by_side(s.cfg) and vpn_helper.side_by_side(cfg))):
            return s
    return None


@method("clusters.connect", slow=True)
def connect(cluster: str, vpn_only: bool = False, switch: bool = False, username: str = "",
            setup: bool = False) -> dict | None:
    """Start connecting; progress comes as session and log events. When another VPN is in the way, answers
    {"switch": {id, name}} and does nothing, unless switch is true: then that one is disconnected first.
    username: typed in setup, saved first when none is: setup brings the VPN up for the key page before its last
    step, which saves it, and a VPN that signs in with it can't start without (2026-11-22, Connect Yale VPN did
    nothing). Yale's VPN has a login of its own, typed on its Microsoft page: nothing is needed for it here."""
    s = hub().session(cluster)
    saved = credentials.load(s.cfg.id, credentials.SSH)
    if username.strip() and (not saved or not saved.username):
        set_login(s.cfg.id, credentials.SSH, username)
    ssh, vpn = for_connect(s.cfg, vpn_only or setup)
    other = _blocker(s)
    def start():
        if setup:
            s.connect(ssh, vpn, vpn_only, setup=True)
        else:
            s.connect(ssh, vpn, vpn_only)

    if not other:
        start()
        return None
    if not switch:
        return {"switch": {"id": other.cfg.id, "name": other.cfg.name}}
    other.disconnect(on_done=start)
    return None


@method("clusters.disconnect")
def disconnect(cluster: str) -> None:
    hub().session(cluster).disconnect()


@method("clusters.cancel")
def cancel(cluster: str) -> None:
    """Stop signing in, or stop waiting for a node: also ends a wait for the sign-in window or a code."""
    h = hub()
    h.session(cluster).cancel()
    h.drop_questions(cluster)


@method("clusters.resend_duo", slow=True)
def resend_duo(cluster: str) -> dict:
    """Send the Duo push again: {sent, in}. The session keeps the wait between two (connect/duo_resend.py), whatever
    window or phone asks; "in" is what is left of it."""
    return hub().session(cluster).resend_duo()


@method("clusters.stop_waiting", slow=True)
def stop_waiting(cluster: str, job: str = "") -> None:
    """The card's Stop waiting: cancel, then answer once the node request has ended. StopFailed when its job
    couldn't be cancelled (it may still wait, or run, on your SUs). job: Try again after that, which cancels that
    job once more (only a request of the app's own whose stop failed)."""
    h = hub()
    s = h.session(cluster)
    if job:
        s.stop_again(job)
        return
    waiting = s.state == State.ALLOCATING
    s.cancel()
    h.drop_questions(cluster)
    if waiting:
        s.stopped_waiting()


def _profile(base: ComputeProfile, changes: dict) -> ComputeProfile:
    unknown = set(changes) - PROFILE_KEYS
    if unknown:
        raise ValueError(f"Can't change {', '.join(sorted(unknown))}")
    clean = {}
    for k, v in changes.items():
        if k in INT_KEYS:
            if isinstance(v, bool) or not isinstance(v, int):
                raise ValueError(f"{k} must be a whole number")
            clean[k] = v
        else:
            clean[k] = str(v).strip()
    p = replace(base, **clean)
    if p.gpus < 0:
        raise ValueError("GPUs can't be negative")
    if not p.gpus:
        p = replace(p, gpu_type="")
    elif p.gpu_type and gpu_list.describe(p.gpu_type)[2] and p.gpus > 1:
        raise ValueError("One GPU slice per job. Pick a bigger slice or a whole GPU")
    errors = slurm_args.validate(p)
    if errors:
        raise ValueError(". ".join(errors))
    return p


class AlreadyWaiting(RuntimeError):
    """A node asked for earlier is still in the queue; the UI asks: keep waiting for it, or cancel it."""
    kind = "already-waiting"


@method("clusters.waiting_node", slurm=True)
def waiting_node(cluster: str) -> dict | None:
    """The app's node request still in the queue, if any: {job, reason, start}."""
    w = slurm.waiting_job(hub().connected(cluster).ssh)
    return {"job": w.job_id, "reason": "" if w.reason in ("", "None") else w.reason, "start": w.start} if w else None


@method("clusters.cancel_waiting", slurm=True)
def cancel_waiting(cluster: str, job: str) -> None:
    """Cancel the app's node request that is still in the queue (only that: a waiting job named hpc-hub)."""
    s = hub().connected(cluster)
    w = slurm.waiting_job(s.ssh)
    if not w or w.job_id != job:
        raise RuntimeError(f"Job {job} isn't waiting in the queue anymore")
    s.cancel()  # in case this session is the one waiting for it
    slurm.cancel(s.ssh, job)
    s._log(f"Cancelled job {job}, which was waiting for a node")


@method("clusters.request_node", slurm=True)
def request_node(cluster: str, profile: dict | None = None, remember: bool = False,
                 keep_waiting: bool = False, fresh: bool = False, give_back: str = "") -> None:
    """Ask Slurm for a node (profile: what you picked, else the saved one); remember saves it as the default.
    With a request of the app still in the queue (asked before a connection dropped, say), never a second one:
    AlreadyWaiting, unless keep_waiting, which waits for that one. fresh: request a new node even when one is
    already active (leaving the existing node running). give_back: the job id of the session's own node, the one
    the app asked about ("Give back n0042"): that job alone is ended first (scancel by id, only while it is still
    the node this session tracks), then a new node is asked for."""
    s = hub().connected(cluster)
    if not keep_waiting and (w := slurm.waiting_job(s.ssh)):
        raise AlreadyWaiting(f"You already asked for a node on {s.cfg.short_name}: job {w.job_id} is still "
                             "waiting in the queue")
    picked = _profile(s.cfg.profile, profile) if profile else None
    if give_back:
        s.give_back(give_back)  # ValueError or StopFailed: nothing asked for, the node stays
        fresh = True  # never back onto the job just ended
    if picked and remember:
        s.cfg.profile = picked
        hub().save_clusters()
    s.request_node(picked, fresh=True) if fresh else s.request_node(picked)


@method("clusters.release_node", slow=True)
def release_node(cluster: str) -> None:
    """Cancel the node the app asked for, or just stop using your own job. You stay connected. StopFailed when the
    cancel didn't go through: the node stays, its job may still run."""
    hub().connected(cluster).release_node()


@method("clusters.reset", slow=True)
def reset(cluster: str) -> dict:
    """The card's Reset: disconnect (your jobs and the node run on, as Disconnect leaves them), forget the saved
    sign-in (usernames and passwords, in the keyring and typed in this run), and put the cluster's settings back to
    the ones HPC Hub ships. Nothing on the cluster, in ~/.ssh or of another cluster changes. A server you added has
    no shipped settings to go back to: Remove is its reset. Answers the cluster's settings."""
    s = hub().session(cluster)
    cfg = s.cfg
    if cfg.is_server:
        raise ValueError(t("backend.clusters.resetServer"))
    shipped = next((c for c in default_clusters() if c.id == cfg.id), None)
    if shipped is None:
        raise ValueError(t("backend.clusters.resetServer"))
    hub().drop_questions(cfg.id)  # a sign-in waiting for a code or the window stops first
    if s.state != State.DISCONNECTED:
        done = threading.Event()
        s.disconnect(on_done=done.set)
        if not done.wait(RESET_WAIT):  # the old VPN settings may still be needed to take it down
            raise RuntimeError(t("backend.clusters.resetStillDisconnecting", name=cfg.name))
    forget_logins(cfg.id)
    for f in fields(cfg):  # the session keeps this same object
        setattr(cfg, f.name, getattr(shipped, f.name))
    hub().save_clusters()
    applog.note(f"{cfg.id}: reset to the shipped settings, saved sign-in forgotten")
    return cluster_json(cfg)


@method("clusters.update")
def update(cluster: str, changes: dict) -> dict:
    """Change and save request_node_on_connect, ask_node, the compute profile, or vpn.same_login_as_ssh."""
    cfg = hub().session(cluster).cfg
    unknown = set(changes) - {"request_node_on_connect", "ask_node", "profile", "vpn"}
    if unknown:
        raise ValueError(f"Can't change {', '.join(sorted(unknown))}")
    vpn = changes.get("vpn") or {}
    if set(vpn) - {"same_login_as_ssh"}:
        raise ValueError("Only the VPN's same login setting can change here")
    profile = _profile(cfg.profile, changes["profile"]) if "profile" in changes else cfg.profile
    for k in ("request_node_on_connect", "ask_node"):
        if k in changes:
            setattr(cfg, k, bool(changes[k]))
    if "same_login_as_ssh" in vpn:
        cfg.vpn.same_login_as_ssh = bool(vpn["same_login_as_ssh"])
    cfg.profile = profile
    hub().save_clusters()
    return cluster_json(cfg)


@method("clusters.log")
def log(cluster: str, lines: int = 200) -> list[str]:
    """The last lines of the cluster's log file as 'HH:MM:SS  text', so the card's log survives a restart."""
    path = log_dir() / f"{hub().session(cluster).cfg.id}.log"
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, path.stat().st_size - LOG_TAIL))
            text = fh.read().decode("utf-8", "replace")
    except FileNotFoundError:  # quiet: none yet, a cluster never connected
        return []
    except OSError as e:
        applog.note(f"{cluster}: its log couldn't be read: {type(e).__name__}: {e}")
        return []
    out = []
    for line in text.splitlines()[-lines:]:
        day, _, rest = line.partition(" ")
        clock, _, rest = rest.partition(" ")
        out.append(f"{clock}  {rest}" if len(day) == 10 and len(clock) == 8 else line)
    return out
