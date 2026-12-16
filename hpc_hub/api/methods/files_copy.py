"""Copies of the Files page: on one cluster, between clusters through this laptop or with Globus. Each is a
Transfer in one list, reported as `transfer` events."""

import posixpath
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass, field
from functools import partial

from ...core import applog, config, text
from ...files import remote_fs, transfer
from ...files.status import size_text, task_line
from ...globus import api as globus
from ..hub import hub
from ..server import method
from . import globus as globus_methods

GLOBUS_POLL = 3.0
UPDATE_EVERY = 0.3
CANCELLED = "backend.files.cancelled"


@dataclass
class Transfer:
    id: str
    title: str
    how: str  # laptop, globus, cluster (both ends on one cluster)
    status: str = field(default_factory=lambda: text.t("backend.files.starting"))
    task: str = ""  # Globus task id
    progress: transfer.Progress = field(default_factory=transfer.Progress)
    name: str = ""  # what is copied (a file or folder's name, "3 items"), for the app's "Copied x"
    local: str = ""  # upload or download: between this computer and a cluster ("" for a copy between clusters)

    def json(self) -> dict:
        """cancelling: a cancel is asked and the copy still runs; cancelled: it ended by a cancel. The app goes by
        these, not by the words, which come in your language."""
        p = self.progress
        stopped = p.cancelled.is_set() or getattr(p.error, "key", "") == CANCELLED
        return {"id": self.id, "title": self.title, "name": self.name, "local": self.local, "how": self.how,
                "done": p.done,
                "total": p.total,
                "status": self.status, "finished": p.finished, "error": p.error,
                "cancelling": p.cancelled.is_set() and not p.finished,
                "cancelled": bool(p.finished and p.error and stopped)}


_transfers: dict[str, Transfer] = {}
_lock = threading.Lock()
_resumed = False


def emit(t: Transfer) -> None:
    hub().emit("transfer", t.json())


def start(title: str, how: str, work, task: str = "", status: str = "", name: str = "", local: str = "") -> Transfer:
    """Add a transfer to the list and run work(t) in a thread; a raised error ends up on its row. name: what is
    copied, for the app's messages; local: upload or download."""
    t = Transfer(secrets.token_hex(6), title, how, status=status or text.t("backend.files.starting"), task=task,
                 name=name, local=local)
    with _lock:
        _transfers[t.id] = t
    emit(t)
    threading.Thread(target=_run, args=(t, work), daemon=True, name=f"copy-{t.id}").start()
    return t


def _run(t: Transfer, work) -> None:
    try:
        work(t)
    except Exception as e:  # noqa: BLE001 - shows on the transfer's row, and in HPC Hub's log for a bug report
        applog.note(f"files: copy {t.id} ({t.how}) stopped: {type(e).__name__}: {e}")
        t.progress.error = t.progress.error or text.message(e)
        t.status = (text.t(CANCELLED) if t.progress.cancelled.is_set()
                    else text.t("backend.files.failed", error=t.progress.error))
    t.progress.finished = True
    emit(t)


_REAL_GLOBUS = globus.Globus


def _signed_in_globus() -> globus.Globus | None:
    cid = config.load_app().globus_client_id
    if not cid:
        return None
    client = globus_methods.shared_client() if globus.Globus is _REAL_GLOBUS else globus.Globus(cid)
    return client if client and client.logged_in else None


def _globus_client() -> globus.Globus:
    client = _signed_in_globus()
    if not client:
        raise RuntimeError(text.t("backend.globus.signInFirstOnPage"))
    return client


def _resume_globus() -> None:
    """Once a run: follow the Globus copies still running from before the app was closed."""
    global _resumed
    if _resumed:
        return
    _resumed = True
    client = _signed_in_globus()
    if not client:
        return
    try:
        tasks = client.tasks(10)
    except globus.GlobusError as e:  # those copies run on at Globus; only their rows here are missing
        applog.note(f"files: Globus copies from before couldn't be listed: {e}")
        return
    for task in reversed(tasks):
        if task.get("status") not in ("ACTIVE", "INACTIVE"):
            continue
        with _lock:
            if any(x.task == task["task_id"] for x in _transfers.values()):
                continue
        label = task.get("label") or task["task_id"]
        start(text.t("backend.files.globusTitle", title=label), "globus", partial(_watch, client=client),
              task=task["task_id"], status=text.t("backend.files.askingGlobus"), name=label)


@method("files.copy_plan", slow=True)
def copy_plan(cluster: str, path: str) -> dict:
    """What is inside a folder and how big, so big parts can stay behind."""
    sizes = transfer.subfolder_sizes(hub().connected(cluster).ssh, path)
    return {"sizes": [{"name": n, "size": s} for n, s in sizes], "total": sum(s for _, s in sizes)}


@method("files.transfers")
def transfers() -> list[dict]:
    """Newest first."""
    _resume_globus()
    with _lock:
        return [t.json() for t in reversed(_transfers.values())]


@method("files.copy")
def copy(src_cluster: str, src_path: str, dst_cluster: str, dst_dir: str, skip: list[str] | None = None,
         how: str = "laptop", folder: bool = True, total: int = 0) -> dict:
    """Start a copy of src_path into dst_dir; answers its id."""
    h = hub()
    src, dst = h.session(src_cluster), h.session(dst_cluster)
    name = posixpath.basename(src_path.rstrip("/"))
    title = text.t("backend.files.copyTitle", name=name, source=src.cfg.short_name, target=dst.cfg.short_name,
                   folder=dst_dir)
    if src_cluster == dst_cluster:
        how = "cluster"
        work = partial(_on_cluster, ssh=h.connected(src_cluster).ssh, src_path=src_path, dst_dir=dst_dir)
    elif how == "globus":
        for c in (src, dst):
            if not c.cfg.globus.collection_id:
                raise RuntimeError(text.t("backend.globus.pickCollectionOf", cluster=c.cfg.name))
        title = text.t("backend.files.globusTitle", title=title)
        work = partial(_globus, client=_globus_client(), src_cluster=src_cluster, a=src.cfg.globus.collection_id,
                       src_path=src_path, dst_cluster=dst_cluster, b=dst.cfg.globus.collection_id,
                       dst_path=posixpath.join(dst_dir, name), label=f"{name} to {dst.cfg.name}",
                       folder=folder, skip=skip)
    else:
        work = partial(_laptop, src=h.connected(src_cluster).ssh, src_path=src_path,
                       dst=h.connected(dst_cluster).ssh, dst_dir=dst_dir, skip=skip, total=total)
    return {"id": start(title, how, work, name=name).id}


def _cp_command(src_path: str, dst_dir: str) -> str:
    """Prints the process id first, so a cancel can stop it. With rsync, copying again picks up where it stopped."""
    src, dst = remote_fs.q(src_path.rstrip("/")), remote_fs.q(dst_dir.rstrip("/") + "/")
    return (f"if command -v rsync >/dev/null; then rsync -rlt --partial -- {src} {dst} & "
            f"else cp -r -- {src} {dst} & fi; echo $!; wait $!")


def _on_cluster(t: Transfer, ssh, src_path: str, dst_dir: str) -> None:
    t.status = text.t("backend.files.copyingOnCluster")
    emit(t)
    proc = ssh.popen(_cp_command(src_path, dst_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    pid = (proc.stdout.readline() or "").strip()
    while proc.poll() is None:
        if t.progress.cancelled.is_set() and pid.isdigit():
            ssh.on_login(f"kill {int(pid)}", timeout=30)
            proc.wait(timeout=30)
            raise RuntimeError(text.t(CANCELLED))
        time.sleep(0.5)
    if proc.returncode != 0:
        err = proc.stderr.read().strip()
        raise RuntimeError(err.splitlines()[-1] if err else text.t("backend.files.copyFailed"))
    t.status = text.t("backend.files.done")


def _laptop(t: Transfer, src, src_path: str, dst, dst_dir: str, skip, total: int) -> None:
    last = 0.0

    def update(p: transfer.Progress) -> None:
        nonlocal last
        now = time.monotonic()
        if not p.finished and now - last > UPDATE_EVERY:
            last = now
            t.status = ""  # the UI shows "x of y"
            emit(t)
    transfer.copy(src, src_path, dst, dst_dir, t.progress, update, skip, total)
    t.status = text.t("backend.files.doneSize", size=size_text(t.progress.done))


def _globus(t: Transfer, client: globus.Globus, a: str, src_path: str, b: str, dst_path: str, label: str,
            folder: bool, skip, src_cluster: str = "", dst_cluster: str = "") -> None:
    t.status = text.t("backend.files.sendingToGlobus")
    emit(t)
    for attempt in range(2):
        try:
            t.task = client.submit(a, client.path_for(a, src_path), b, client.path_for(b, dst_path), label, folder,
                                   sync_level=2, skip=skip)
            break
        except globus.NeedsSignIn as e:
            if src_cluster:
                globus_methods.note_want(src_cluster, e)
            raise
        except globus.GlobusError as e:
            if attempt == 0 and (
                (src_cluster and globus_methods.ensure_personal(src_cluster, src_path, str(e)))
                or (dst_cluster and globus_methods.ensure_personal(dst_cluster, dst_path, str(e)))
            ):
                continue
            raise
    if t.progress.cancelled.is_set():  # cancelled while it was being sent
        client.cancel(t.task)
    _watch(t, client)


def _watch(t: Transfer, client: globus.Globus) -> None:
    p = t.progress
    while True:
        try:
            info = client.task(t.task)
        except globus.GlobusError as e:  # quiet: shown on the transfer's row; the next look tries again
            t.status = text.t("backend.files.globusSays", error=text.message(e))
        else:
            p.done, p.total = info.files_done, info.files
            if info.finished:
                p.error = ("" if info.status == "SUCCEEDED" else text.t(CANCELLED) if info.cancelled
                           else text.t("backend.files.failedPlain"))
                t.status = task_line(info)
                return
            t.status = text.t("backend.files.cancelling") if p.cancelled.is_set() else task_line(info)
        emit(t)
        time.sleep(GLOBUS_POLL)


@method("files.cancel_transfer")
def cancel_transfer(id: str) -> None:
    """Stops a running copy; a finished one leaves the list."""
    with _lock:
        t = _transfers.get(id)
        if t and t.progress.finished:
            del _transfers[id]
            return
    if not t or t.progress.cancelled.is_set():
        return
    t.progress.cancelled.set()
    t.status = text.t("backend.files.cancelling")
    emit(t)
    if t.how == "globus" and t.task:
        try:
            _globus_client().cancel(t.task)
        except Exception:
            t.progress.cancelled.clear()
            raise
