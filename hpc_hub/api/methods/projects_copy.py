"""Copy or sync a project and its Claude chats to another cluster, through this laptop or with Globus, or into
another group's folder on the same cluster. Copies report `transfer` events."""

import posixpath
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from ...agents import chat_copy
from ...agents import chats as chat_list
from ...core import applog, config, text
from ...files import place, remote_fs, transfer
from ...files.status import size_text, task_line
from ...globus import api as globus
from ..hub import hub
from ..server import method
from . import globus as globus_methods
from .projects import _find, _load, _lock, _save

GLOBUS_POLL = 3
GLOBUS_TRIES = 20  # Globus errors in a row before we stop asking
CHAT_LIMIT = 400
REPORT_EVERY = 0.3

_running: dict[str, transfer.Progress] = {}  # by transfer id


def _globus_client() -> globus.Globus | None:
    cid = config.load_app(config.APP_FILE).globus_client_id
    return globus.Globus(cid) if cid else None


def listed(items: list) -> str:
    """"a, b, c" as one text (each comma from the words file), "" for none."""
    if not items:
        return ""
    out = items[-1]
    for item in reversed(items[:-1]):
        out = text.t("backend.projects.list", first=item, rest=out)
    return out


def _globus_missing(src: config.ClusterConfig, dst: config.ClusterConfig) -> str:
    client = _globus_client()
    missing = [] if client else [text.t("backend.projects.globusAppId")]
    if client and not client.logged_in:
        missing.append(text.t("backend.projects.signingIn"))
    missing += [text.t("backend.projects.globusCollectionFor", cluster=c.name) for c in (src, dst)
                if not c.globus.collection_id]
    return listed(missing)


def _globus_cant(client: globus.Globus | None, src: config.ClusterConfig, path: str) -> str:
    """Why Globus can't take this folder from src, before anything starts (2026-12-08: a project in the home folder
    on Expanse, whose collection has only projects and scratch, failed after Globus was chosen). Also surfaces
    Globus sign-in/consent requirements (e.g. Yale's yale.edu session) so the user isn't led into a failing sync."""
    if not (client and client.logged_in and src.globus.collection_id):
        return ""
    try:
        client.path_for(src.globus.collection_id, path)
    except globus.NotInCollection as e:
        return text.t("backend.projects.globusCantReach", cluster=src.name, path=e.path, top=e.top)
    except globus.NeedsSignIn as e:
        globus_methods.note_want(src.id, e)
        return str(text.message(e))
    except Exception as e:  # noqa: BLE001 - Globus away: the transfer itself says it
        applog.note(f"projects: couldn't ask Globus about {src.name}'s folder first: {text.message(e)}")
    return ""


def _globus_needs(client: globus.Globus | None, cfg: config.ClusterConfig) -> str:
    """Check whether a destination collection requires Globus sign-in or consent before starting."""
    if not (client and client.logged_in and cfg.globus.collection_id):
        return ""
    ask = getattr(client, "needs", None)
    need = ask(cfg.globus.collection_id) if callable(ask) else None
    if need:
        globus_methods.note_want(cfg.id, need)
        return str(text.message(need))
    return ""


@method("projects.copy_targets")
def copy_targets(id: str) -> dict:
    """Clusters it can go to and what Globus still needs for each. Its own cluster comes first (same: true), for a
    copy into another group's folder there."""
    p = _find(_load(), id)
    src = hub().session(p.cluster)
    others = [s for s in hub().sessions.values() if s is not src]
    missing = {s.cfg.id: _globus_missing(src.cfg, s.cfg) for s in others}
    client = _globus_client()
    src_cant = _globus_cant(client, src.cfg, p.path) if any(not m for m in missing.values()) else ""
    dst_cant = {s.cfg.id: ("" if missing[s.cfg.id] or src_cant else _globus_needs(client, s.cfg)) for s in others}
    return {"name": posixpath.basename(p.path.rstrip("/")), "copy_to": p.copy_to, "copy_into": p.copy_into,
            "targets": [{"id": s.cfg.id, "name": s.cfg.name, "connected": s.connected, "same": s is src,
                         "globus_missing": "" if s is src else missing[s.cfg.id],
                         "globus_cant": "" if s is src or missing[s.cfg.id] else (src_cant or dst_cant[s.cfg.id])}
                        for s in [src, *others]]}


def _project_chats(ssh, path: str) -> list[chat_list.Chat]:
    """Claude chats started in the folder or below it; /scratch may be a link to /mmfs1/scratch."""
    real = ssh.run(f"readlink -f {remote_fs.q(path)}", timeout=30).stdout.strip().rstrip("/")
    roots = {path.rstrip("/"), real} - {""}
    return [c for c in chat_list.list_chats(ssh, "claude", CHAT_LIMIT, full_size=True)
            if any(c.cwd == r or c.cwd.startswith(r + "/") for r in roots)]


def _error(e: Exception) -> str:
    return text.message(e)


@method("projects.copy_plan", slow=True)
def copy_plan(id: str) -> dict:
    """What is in the project (biggest first) and its Claude chats, so some can stay behind."""
    p = _find(_load(), id)
    s = hub().connected(p.cluster)
    with ThreadPoolExecutor(2) as pool:
        sizes = pool.submit(transfer.subfolder_sizes, s.ssh, p.path)
        found = pool.submit(_project_chats, s.ssh, p.path)
    out: dict = {"parts": [], "chats": [], "parts_error": "", "chats_error": ""}
    try:
        out["parts"] = [{"name": n, "size": size, "keep": n != ".claude"} for n, size in sizes.result()]
    except Exception as e:  # noqa: BLE001 - shown in the dialog
        out["parts_error"] = _error(e)
    try:
        out["chats"] = [{"id": c.id, "name": c.name, "size": c.size} for c in found.result()]
    except Exception as e:  # noqa: BLE001 - shown in the dialog
        out["chats_error"] = _error(e)
    return out


class _Report:
    """Sends a copy's `transfer` events; now=False sends at most a few a second."""

    def __init__(self, tid: str, title: str, p: transfer.Progress):
        self.tid, self.title, self.p, self.last = tid, title, p, 0.0

    def __call__(self, status: str, error: str = "", now: bool = True) -> None:
        """cancelling and cancelled as on the Files page's copies (files_copy.Transfer.json)."""
        t = time.monotonic()
        if not now and t - self.last < REPORT_EVERY:
            return
        self.last = t
        asked = self.p.cancelled.is_set()
        hub().emit("transfer", {"id": self.tid, "title": self.title, "done": self.p.done, "total": self.p.total,
                                "status": status, "finished": self.p.finished, "error": error,
                                "cancelling": asked and not self.p.finished,
                                "cancelled": bool(asked and self.p.finished and error)})


def _start(title: str, work) -> str:
    tid = "project-" + secrets.token_hex(6)
    p = transfer.Progress()
    _running[tid] = p
    report = _Report(tid, title, p)
    report(text.t("backend.projects.starting"))

    def run():
        try:
            work(p, report)
        except Exception as e:  # noqa: BLE001 - the UI shows it, and HPC Hub's log keeps it for a bug report
            applog.note(f"projects: copy {tid} stopped: {type(e).__name__}: {e}")
            p.finished = True
            if p.cancelled.is_set():
                msg = p.error or (_error(e) if isinstance(e, transfer.TransferError)
                                  else text.t("backend.files.cancelled"))
                report(msg, error=msg)
            else:
                msg = _error(e)
                report(text.t("backend.files.failed", error=msg), error=msg)
        finally:
            _running.pop(tid, None)
    threading.Thread(target=run, daemon=True, name=tid).start()
    return tid


def _copying(report: _Report):
    return lambda pr: pr.finished or report(
        transfer.placing_line(pr) or text.t("backend.projects.copying"), now=False)


def _laptop(src, path: str, dst, parent: str, skip: list[str], size: int, spot: place.Spot):
    def work(p: transfer.Progress, report: _Report):
        transfer.copy(src.ssh, path, dst.ssh, parent, p, _copying(report), skip, size, spot.name, spot.answer)
        report(transfer.links_note(src.ssh, path, skip, False)
               or text.t("backend.files.doneSize", size=size_text(p.done)))
    return work


def _here(s, path: str, parent: str, skip: list[str], size: int, job: str, spot: place.Spot):
    def work(p: transfer.Progress, report: _Report):
        transfer.copy_here(s.ssh, path, parent, p, _copying(report), skip, size, job, spot.name, spot.answer)
        report(transfer.links_note(s.ssh, path, skip, True)
               or text.t("backend.files.doneSize", size=size_text(p.done)))
    return work


def _globus(client: globus.Globus, src: config.ClusterConfig, path: str, dst: config.ClusterConfig, dest: str,
            skip: list[str], answer: str = "", ssh=None):
    def work(p: transfer.Progress, report: _Report):
        report(text.t("backend.projects.sendingToGlobus"))
        a, b = src.globus.collection_id, dst.globus.collection_id
        source = globus_methods.named_path(client, src.id, a, path)
        task = client.submit(a, source, b,
                             globus_methods.named_path(client, dst.id, b, dest),
                             f"{posixpath.basename(path.rstrip('/'))} to {dst.name}", True,
                             sync_level=globus.SYNC[answer], skip=skip)
        asked, fails = False, 0
        while not p.finished:
            if p.cancelled.is_set() and not asked:
                asked = True
                client.cancel(task)
            try:
                info = client.task(task)
            except Exception as e:  # noqa: BLE001 - Globus hiccups; keep asking a while
                fails += 1
                if fails >= GLOBUS_TRIES:
                    raise
                report(text.t("backend.files.globusSays", error=text.message(e)))
            else:
                fails = 0
                p.done, p.total, p.finished = info.files_done, info.files, info.finished
                line = text.t("backend.projects.cancelling") if asked and not p.finished else task_line(info)
                links = ""
                if info.status == "SUCCEEDED" and ssh:
                    links = transfer.links_note(ssh, path, skip, False, via_globus=True)
                    line = links or line
                report(line, error=line if info.status == "FAILED" else "")
                if info.status == "SUCCEEDED" and (
                        note := globus_methods.more_note(links, client, a, source, skip)):
                    report(note)
            if not p.finished:
                p.cancelled.wait(GLOBUS_POLL)  # wakes at once on cancel
    return work


def _chats(src, picked: list[str], dst, dest: str):
    def work(p: transfer.Progress, report: _Report):
        found = [c for c in chat_list.list_chats(src.ssh, "claude", CHAT_LIMIT, full_size=True) if c.id in picked]
        p.total = sum(c.size for c in found)
        for c in found:
            part = transfer.Progress(cancelled=p.cancelled)
            base = p.done

            def update(pr, base=base):
                p.done = base + pr.done
                report(transfer.placing_line(pr) or text.t("backend.projects.copying"), now=False)
            chat_copy.copy(src.ssh, c, dst.ssh, dest, part, update)
            p.done = base + part.done
        p.finished = True
        report(text.tn("backend.projects.copiedChats", len(found), cluster=dst.cfg.name))
    return work


def _same_cluster_job(src, path: str, parent: str) -> str:
    """The job whose node copies the project into another group's folder; refused into itself or where it is."""
    # each real path ended by a NUL: a folder's name can hold a space or a newline
    real = src.ssh.run(f"{place.NEEDS_GNU_SH}for p in {remote_fs.q(path)} {remote_fs.q(parent)}; do "
                       "readlink -m -- \"$p\" && printf '\\0' || exit 1; done", timeout=30)
    ends = [x.removesuffix("\n") for x in real.stdout.split("\0")[:-1]]
    if real.returncode != 0 or len(ends) != 2:  # never copied unchecked
        raise RuntimeError(real.stderr.strip() or text.t("backend.files.commandFailed"))
    here, there = ends
    if there == here or there.startswith(here.rstrip("/") + "/"):
        raise ValueError(text.t("backend.projects.pickOutside"))
    if posixpath.dirname(here.rstrip("/")) == there.rstrip("/"):
        raise ValueError(text.t("backend.projects.whereItIs"))
    alloc = getattr(src, "allocation", None)
    if not alloc:  # real work never runs on the login node
        raise RuntimeError(text.t("backend.projects.needsComputeNode", cluster=src.cfg.short_name))
    return alloc.job_id


@method("projects.copy_taken")
def copy_taken(id: str, to: str, into: str = "~") -> list[dict]:
    """The project's folder when it is in into already (as files.taken), to ask before copying."""
    p = _find(_load(), id)
    src, dst = hub().connected(p.cluster), hub().connected(to)
    parent = remote_fs.expand(dst.ssh, into.strip() or "~").rstrip("/") or "/"
    if src is dst:
        _same_cluster_job(src, p.path, parent)
    found = place.taken(dst.ssh, parent, [posixpath.basename(p.path.rstrip("/"))])
    return [{"name": x.name, "folder": x.folder} for x in found]


@method("projects.copy")
def copy(id: str, to: str, into: str = "~", how: str = "laptop", skip: list[str] | None = None,
         chats: list[str] | None = None, size: int = 0, exists: str = "") -> dict:
    """Start copying (laptop), syncing (globus) or, on the same cluster, rsyncing the project into a folder, leaving
    out skip (names directly inside it), plus the picked Claude chats. exists: replace, keep (both) or skip (only what
    is missing) when its folder is there already; without one that is refused. Answers the transfer ids at once."""
    into = into.strip() or "~"
    skip = skip or []
    with _lock:
        items = _load()
        p = _find(items, id)
        src, dst = hub().connected(p.cluster), hub().connected(to)
        how = "here" if src is dst else how
        client = None
        if how == "globus":
            if missing := _globus_missing(src.cfg, dst.cfg):
                raise RuntimeError(text.t("backend.projects.globusNeeds", missing=missing))
            client = _globus_client()
        p.copy_to, p.copy_into = to, into
        _save(items)
    parent = remote_fs.expand(dst.ssh, into).rstrip("/") or "/"
    job = _same_cluster_job(src, p.path, parent) if how == "here" else ""
    spot = place.settle(dst.ssh, parent, posixpath.basename(p.path.rstrip("/")), True, exists)
    if spot.skipped:  # a file has the project's name: there is no folder to add to
        raise ValueError(text.t("backend.files.fileThere", name=spot.name))
    dest = posixpath.join(parent, spot.name)
    if client:  # both ends inside their collections, or say so now instead of after it started
        for cfg, path in ((src.cfg, p.path), (dst.cfg, dest)):
            if cant := _globus_cant(client, cfg, path):
                raise RuntimeError(cant)
    title = f"{p.name}: {src.cfg.short_name} → {dst.cfg.short_name}:{dest}"
    if how == "here":
        files = _start(f"{p.name} → {dest}", _here(src, p.path, parent, skip, size, job, spot))
    elif client:
        files = _start(text.t("backend.files.globusTitle", title=title),
                       _globus(client, src.cfg, p.path, dst.cfg, dest, skip, spot.answer, src.ssh))
    else:
        files = _start(title, _laptop(src, p.path, dst, parent, skip, size, spot))
    talk = _start(text.tn("backend.projects.chatsTitle", len(chats), name=p.name, cluster=dst.cfg.short_name),
                  _chats(src, chats, dst, dest)) if chats else ""
    return {"id": files, "chats": talk}


@method("projects.cancel_copy")
def cancel_copy(id: str) -> None:
    p = _running.get(id)
    if p:
        p.cancelled.set()
