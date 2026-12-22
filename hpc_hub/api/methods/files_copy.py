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
from ...files import place, remote_fs, transfer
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
    note: str = ""  # what a finished copy left out, for the app to say instead of "Copied x"

    def json(self) -> dict:
        """cancelling: a cancel is asked and the copy still runs; cancelled: it ended by a cancel. The app goes by
        these, not by the words, which come in your language."""
        p = self.progress
        stopped = p.cancelled.is_set() or getattr(p.error, "key", "") == CANCELLED
        return {"id": self.id, "title": self.title, "name": self.name, "local": self.local, "how": self.how,
                "note": self.note, "done": p.done,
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


def _signed_in_globus() -> globus.Globus | None:
    cid = config.load_app().globus_client_id
    client = globus.Globus(cid) if cid else None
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
         how: str = "laptop", folder: bool = True, total: int = 0, exists: str = "") -> dict:
    """Start a copy of src_path into dst_dir; answers its id and its name there. exists: replace, keep (both) or
    skip when its name is taken there; without one a taken name is refused. A copy into its own folder always keeps
    both."""
    h = hub()
    src, dst = h.session(src_cluster), h.session(dst_cluster)
    name = posixpath.basename(src_path.rstrip("/"))
    if src_cluster == dst_cluster:
        where = _where(h.connected(src_cluster).ssh, src_path, dst_dir)
        if where == "inside":
            raise ValueError(text.t("backend.files.cantGoInside", name=name))
        if where == "same" and exists != "skip":
            exists = "keep"
    if how == "globus" and src_cluster != dst_cluster:
        for c in (src, dst):
            if not c.cfg.globus.collection_id:
                raise RuntimeError(text.t("backend.globus.pickCollectionOf", cluster=c.cfg.name))
    else:
        folder = {"d": True, "f": False}.get(transfer.kind(h.connected(src_cluster).ssh, src_path), folder)
    if how == "globus" and not dst.connected:
        client, b = _globus_client(), dst.cfg.globus.collection_id
        spot = globus_methods.settle(client, b, posixpath.join(
            globus_methods.named_path(client, dst_cluster, b, dst_dir), name), folder, exists)
    else:
        spot = place.settle(h.connected(dst_cluster).ssh, dst_dir, name, folder, exists)
    title = text.t("backend.files.copyTitle", name=name, source=src.cfg.short_name, target=dst.cfg.short_name,
                   folder=dst_dir)
    if src_cluster == dst_cluster:
        how = "cluster"
        work = partial(_on_cluster, ssh=h.connected(src_cluster).ssh, src_path=src_path, dst_dir=dst_dir,
                       name=spot.name, folder=folder, answer=spot.answer)
    elif how == "globus":
        title = text.t("backend.files.globusTitle", title=title)
        work = partial(_globus, client=_globus_client(), a=src.cfg.globus.collection_id, src_path=src_path,
                       b=dst.cfg.globus.collection_id, dst_path=posixpath.join(dst_dir, spot.name),
                       label=f"{name} to {dst.cfg.name}", folder=folder, skip=skip, src_cluster=src_cluster,
                       dst_cluster=dst_cluster, answer=spot.answer, ssh=src.ssh if src.connected else None)
    else:
        work = partial(_laptop, src=h.connected(src_cluster).ssh, src_path=src_path,
                       dst=h.connected(dst_cluster).ssh, dst_dir=dst_dir, skip=skip, total=total,
                       name=spot.name, answer=spot.answer, folder=folder)
    if spot.skipped:
        work = _skipped
    return {"id": start(title, how, work, name=name).id, "name": spot.name}


def _skipped(t: Transfer) -> None:
    t.status = t.note = text.t("backend.files.skipped", name=t.name)


# $1 source, $2 folder: "same" when the source is in that folder, "inside" when the folder is the source or in it
WHERE_SH = r"""
[ -d "$2" ] || exit 0
to=$(readlink -f -- "$2"); what=$(readlink -f -- "$1")
if [ -d "$1" ]; then case "$to/" in "${what%/}"/*) echo inside; exit 0;; esac; fi
[ "$(readlink -f -- "$(dirname -- "$1")")" != "$to" ] || echo same
"""


def _where(ssh, src_path: str, dst_dir: str) -> str:
    args = f"{remote_fs.q(src_path.rstrip('/') or '/')} {remote_fs.q(dst_dir)}"
    return ssh.run(f"bash -c {remote_fs.q(WHERE_SH)} _ {args}", timeout=60).stdout.strip()


# $1 target, $2 source file. Stop kills the program at work, not this shell, so what it was writing is put back.
REPLACE_ONE_SH = place.REPLACE_SH + r"""
trap : TERM
replace_file "$1" "$2" && touch -r "$2" -- "$1"
"""


def _cp_command(src_path: str, dst_dir: str, name: str = "", folder: bool = True, answer: str = "") -> str:
    """Copy src_path into dst_dir as name. Prints the process id first, so a cancel can stop it. answer (place.py):
    "" makes it new; replace and skip go into what is there. With rsync, copying again (replace) only sends what
    changed. Half a file never gets the real name (rsync writes aside)."""
    src = remote_fs.q(src_path.rstrip("/"))
    dst = remote_fs.q(posixpath.join(dst_dir, name or posixpath.basename(src_path.rstrip("/"))))
    go = "echo $!; wait $!"
    if not folder:
        if answer == "replace":
            return f"bash -c {remote_fs.q(REPLACE_ONE_SH)} _ {dst} {src} & {go}"
        return (f"if command -v rsync >/dev/null; then rsync -tL --ignore-existing -- {src} {dst} & "
                f"else cp -nL --preserve=timestamps -- {src} {dst} & fi; {go}")
    keep = " --ignore-existing" if answer == "skip" else ""
    copy_ = (f"if command -v rsync >/dev/null; then rsync -rltK{keep} -- {src}/ {dst}/ & "
             f"else cp -r{'n' if keep else ''} -- {src}/. {dst}/ & fi; {go}")
    if answer:
        return copy_
    # private while it fills, then as open as the source
    return (f'[ -d {src} ] || {{ echo "No such folder" >&2; exit 1; }}; mkdir -m 700 -- {dst} && {{ {copy_} && '
            f'chmod "$(stat -L -c %a -- {src})" -- {dst}; }}')


def _on_cluster(t: Transfer, ssh, src_path: str, dst_dir: str, name: str = "", folder: bool = True,
                answer: str = "") -> None:
    t.status = text.t("backend.files.copyingOnCluster")
    emit(t)
    proc = ssh.popen(_cp_command(src_path, dst_dir, name, folder, answer),
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    pid = (proc.stdout.readline() or "").strip()
    while proc.poll() is None:
        if t.progress.cancelled.is_set() and pid.isdigit():
            ssh.on_login(transfer.cancel_command(int(pid)), timeout=30)
            proc.wait(timeout=30)
            raise RuntimeError(text.t(CANCELLED))
        time.sleep(0.5)
    if proc.returncode != 0:
        err = proc.stderr.read().strip()
        raise RuntimeError(err.splitlines()[-1] if err else text.t("backend.files.copyFailed"))
    t.note = transfer.links_note(ssh, src_path, None, True) if folder else ""
    t.status = t.note or text.t("backend.files.done")


def _laptop(t: Transfer, src, src_path: str, dst, dst_dir: str, skip, total: int, name: str = "",
            answer: str = "", folder: bool = True) -> None:
    last = 0.0

    def update(p: transfer.Progress) -> None:
        nonlocal last
        now = time.monotonic()
        if not p.finished and now - last > UPDATE_EVERY:
            last = now
            t.status = ""  # the UI shows "x of y"
            emit(t)
    transfer.copy(src, src_path, dst, dst_dir, t.progress, update, skip, total, name, answer)
    t.note = transfer.links_note(src, src_path, skip, False) if folder else ""
    t.status = t.note or text.t("backend.files.doneSize", size=size_text(t.progress.done))


def _globus(t: Transfer, client: globus.Globus, a: str, src_path: str, b: str, dst_path: str, label: str,
            folder: bool, skip, src_cluster: str = "", dst_cluster: str = "", answer: str = "", ssh=None) -> None:
    t.status = text.t("backend.files.sendingToGlobus")
    emit(t)
    t.task = client.submit(a, globus_methods.named_path(client, src_cluster, a, src_path), b,
                           globus_methods.named_path(client, dst_cluster, b, dst_path), label, folder,
                           sync_level=globus.SYNC[answer], skip=skip)
    if t.progress.cancelled.is_set():  # cancelled while it was being sent
        client.cancel(t.task)
    _watch(t, client)
    if folder and ssh and not t.progress.error:
        t.note = transfer.links_note(ssh, src_path, skip, False, via_globus=True)
        t.status = t.note or t.status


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
