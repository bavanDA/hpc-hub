"""Run on several clusters (hpc_hub/multirun): the mailbox the clusters' hpchub writes to, the runs' board on the
Jobs page, and the chat a run starts in."""

import posixpath
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from ...core import applog, config
from ...core.text import message, t
from ...files import remote_fs
from ...multirun import handlers, install, mailbox, picks, visits
from ...projects import store
from ..hub import CONNECTED, hub
from ..server import method
from . import files_copy, projects_copy, tools
from . import globus as globus_methods
from . import jobs as job_list
from . import projects as project_list

_poller: mailbox.Poller | None = None
_lock = threading.Lock()


def _up() -> dict:
    """The connected clusters' sessions. None before the backend started or while another HPC Hub holds them. A
    server without Slurm isn't one: a run's jobs need Slurm (for now)."""
    try:
        h = hub()
    except RuntimeError:  # quiet: not started yet: nothing to read
        return {}
    return {} if h.blocked else {i: s for i, s in list(h.sessions.items())
                                 if s.connected and getattr(s, "runs_slurm", True)}


def _ask(cid: str, title: str, text: str, yes: str) -> bool:
    s = hub().sessions.get(cid)
    return hub().yes_no(title, text, yes, cid, s.cfg.name if s else cid)


def _say(cid: str, line: str) -> None:
    s = hub().sessions.get(cid)
    if s:
        hub().log(s, line)
    else:
        applog.note(f"{cid}: {line}")


_copies: dict[str, list[str]] = {}  # run id -> its data copies' transfer ids


def _project(cid: str, folder: str) -> str:
    """The id of the project in your Projects list that is this folder on the cluster ("" when it isn't listed): a
    copy goes through the Projects page's copy, which knows a project only by its place in that list."""
    mine = [p for p in project_list._load() if p.cluster == cid]
    for p in mine:
        if p.path.rstrip("/") == folder.rstrip("/"):
            return project_list._id(p)
    if not mine:
        return ""
    # the same folder by another name (/scratch a link to /mmfs1/scratch): ask the cluster where each one really is
    paths = [folder, *[p.path for p in mine]]
    line = "; ".join(f"(cd -- {remote_fs.q(x)} 2>/dev/null && pwd -P) || echo" for x in paths)
    real = hub().connected(cid).ssh.run(line, timeout=30).stdout.split("\n")
    if len(real) < len(mine) + 1 or not real[0].strip():
        return ""
    return next((project_list._id(p) for p, r in zip(mine, real[1:]) if r.strip() == real[0].strip()), "")


def _listed(cid: str, run: dict, folder: str) -> tuple[str, str]:
    """The run's folder put on the Projects page, as you said yes to its setup and its data copy: the copy goes
    through that page. (its project id, "") or ("", why it couldn't be added)."""
    name = str(run.get("project") or posixpath.basename(folder.rstrip("/")) or folder)
    try:
        got = project_list.add(name=name, cluster=cid, path=folder)
    except (ValueError, RuntimeError, OSError) as e:
        return "", str(t("backend.multirun.mailbox.notAdded", folder=folder, why=message(e)))
    _say(cid, str(t("backend.multirun.mailbox.addedProject", folder=got["path"])))
    hub().emit("projects", {"cluster": cid})
    return got["id"], ""


def _copy(cid: str, run: dict, step: dict) -> dict:
    """The data ops.setup left to copy (step: its result["data"]), with the Projects page's copy: into the same
    folder name on each cluster, leaving out .git (git carried the code). Started in the background; the app shows
    each copy, and hpchub submit waits until they are done."""
    started: dict[str, dict] = {}
    skipped: list[dict] = []
    folder = next(c["folder"] for c in run["clusters"] if c["id"] == cid)
    pid = _project(cid, folder)
    added = ""
    if not pid and step["to"]:
        pid, added = _listed(cid, run, folder)
    chats: list[str] = []
    if pid and step.get("chats"):
        chats = [c["id"] for c in projects_copy.copy_plan(pid)["chats"]]
    for to in step["to"]:
        if not pid:
            why = added or t("backend.multirun.mailbox.notAProject", folder=folder)
        elif not step["same_name"].get(to):
            why = t("backend.multirun.mailbox.otherName", name=step["name"])
        else:
            try:
                got = projects_copy.copy(id=pid, to=to, into=step["into"][to], how=step["how"], skip=step["skip"],
                                         chats=chats, exists="skip")  # git made the folder: add what it left out
            except (ValueError, RuntimeError, OSError) as e:
                why = message(e)
            else:
                started[to] = got
                _copies.setdefault(run["id"], []).extend(x for x in got.values() if x)
                continue
        skipped.append({"id": to, "why": str(why)})
    return {"started": started, "skipped": skipped}


def _copying(run_id: str) -> int:
    going = [x for x in _copies.get(run_id, []) if x in projects_copy._running]
    _copies[run_id] = going
    return len(going)


_agent_copies: set[str] = set()  # transfer ids hpchub copy started: hpchub transfers shows only these


def _copy_route(src_cid: str, src_path: str, dst_cid: str, dst_dir: str, how: str) -> tuple[str, str]:
    """Which way hpchub copy goes, as far as is known before it starts (nothing is started here): "cluster" (both
    ends on one), "globus" or "laptop" (through this computer), and why it isn't Globus. "auto" takes Globus when
    both clusters have a collection that answers, else this computer; "globus" then fails with the reason."""
    if src_cid == dst_cid:
        return "cluster", ""
    if how == "laptop":
        return "laptop", ""
    h = hub()
    src, dst = h.session(src_cid), h.session(dst_cid)
    why = ""
    client = files_copy._signed_in_globus()
    if not client:
        why = t("backend.globus.signInFirstOnPage")
    else:
        dest = posixpath.join(dst_dir.rstrip("/") or "/", posixpath.basename(src_path.rstrip("/")))
        for cfg, path in ((src.cfg, src_path), (dst.cfg, dest)):
            if not cfg.globus.collection_id:
                why = t("backend.globus.pickCollectionOf", cluster=cfg.name)
                break
            try:
                client.path_for(cfg.globus.collection_id, path)
            except Exception as e:  # noqa: BLE001 - "auto" goes through this computer; "globus" says why
                why = t("backend.multirun.mailbox.globusOn", cluster=cfg.name, error=message(e))
                break
    if not why:
        return "globus", ""
    if how == "globus":
        raise RuntimeError(why)
    return "laptop", why


def _file_copy(src_cid: str, src_path: str, dst_cid: str, dst_dir: str, *, skip: list[str], how: str,
               folder: bool, wait_until: float, fallback: bool) -> dict:
    """Starts the copy you said yes to; waits for it until wait_until (time.monotonic(), 0: not at all), so hpchub
    still waits for the answer. Once it is done, the answer waits for what else there is to say about it (the links
    Globus left out). fallback: Globus can't start it, so it goes through this computer."""
    note = ""

    def start(route: str) -> dict:  # replace: the question you said yes to says so
        return files_copy.copy(src_cluster=src_cid, src_path=src_path, dst_cluster=dst_cid, dst_dir=dst_dir,
                               skip=skip, how=route, folder=folder, exists="replace")
    try:
        started = start(how)
    except Exception as e:  # noqa: BLE001 - "auto": through this computer instead; else hpchub hears why
        if not (how == "globus" and fallback):
            raise
        applog.note(f"hpchub copy: Globus couldn't start it, so it goes through this computer: {e}")
        note = t("backend.multirun.mailbox.globusFellBack", error=message(e))
        how = "laptop"
        started = start(how)
    tid = started["id"]
    with files_copy._lock:
        _agent_copies.add(tid)
        tr = files_copy._transfers.get(tid)  # kept: Clear in the app takes a done copy off the list
    while tr and time.monotonic() < wait_until:
        if tr.progress.finished:
            tr.settled.wait(globus_methods.NOTE_SECONDS + 1)  # the look itself ends after NOTE_SECONDS
            break
        time.sleep(0.5)
    snap = tr.json() if tr else {"id": tid, "finished": True, "status": "", "error": "", "done": 0, "total": 0}
    if snap.get("error"):
        raise RuntimeError(str(snap["error"]))
    dest = posixpath.join(dst_dir.rstrip("/") or "/", started["name"])
    return {"id": tid, "how": how, "from": src_cid, "to": dst_cid, "src": src_path, "dst": dest,
            "finished": bool(snap.get("finished")), "status": str(snap.get("status") or ""),
            "done": snap.get("done", 0), "total": snap.get("total", 0), **({"note": note} if note else {})}


def _file_transfers(tid: str) -> dict:
    """hpchub transfers: only the copies hpchub copy started; the ones started in the app stay private."""
    with files_copy._lock:
        if tid:
            tr = files_copy._transfers.get(tid) if tid in _agent_copies else None
            if not tr:
                raise ValueError(t("backend.multirun.mailbox.noTransfer", id=tid))
            return {"transfer": tr.json()}
        rows = [x.json() for x in reversed(files_copy._transfers.values()) if x.id in _agent_copies]
    return {"transfers": rows[:20]}


def context() -> handlers.Context:
    return handlers.Context(_up, _ask, _say, _copy, _copying, lambda: rounds().start(),
                            file_copy=_file_copy, file_transfers=_file_transfers, copy_route=_copy_route)


def poller() -> mailbox.Poller:
    """The one mailbox reader, started with the first cluster that connects."""
    global _poller
    with _lock:
        if _poller is None:
            ctx = context()
            _poller = mailbox.Poller(_up, lambda req, cid: handlers.handle(req, cid, ctx))
        _poller.start()
        return _poller


CONNECTED.append(lambda cluster: poller())


_rounds: visits.Visits | None = None


def rounds() -> visits.Visits:
    global _rounds
    with _lock:
        if _rounds is None:
            _rounds = visits.Visits(_up)
        return _rounds


CONNECTED.append(lambda cluster: rounds().start())  # what its run's agent fixed while HPC Hub was closed


@method("multirun.chats")
def chats(clusters: list[str]) -> None:
    """The clusters with a Claude or Codex chat open in the app: their mailbox is read every 3 s."""
    poller().chats([c for c in clusters if isinstance(c, str)])


def _summary(p: store.Project, run: dict, names: dict) -> dict:
    return {"id": run.get("id", ""), "project": run.get("project") or p.name, "cluster": p.cluster,
            "cluster_name": names.get(p.cluster, p.cluster), "folder": p.path, "created": run.get("created") or 0,
            "jobs": len(run.get("jobs") or []),
            "clusters": [{"id": c.get("id", ""), "name": c.get("name") or names.get(c.get("id"), c.get("id", "")),
                          "rank": c.get("rank"), "agent": c.get("agent", "")} for c in run.get("clusters") or []]}


@method("multirun.runs")
def runs() -> dict:
    """The runs found in your projects on the connected clusters, newest first. A run whose project is on two
    clusters is listed once."""
    up = _up()
    names = {i: s.cfg.name for i, s in up.items()}
    projects = [p for p in store.load(store.PROJECTS_FILE) if p.cluster in up]

    def read(p: store.Project) -> tuple[list[dict], str]:
        try:
            return [_summary(p, r, names) for r in handlers.runs_in(up[p.cluster].ssh, p.path)], ""
        except Exception as e:  # noqa: BLE001 - the other projects still show; this one says why
            applog.note(f"Runs: the runs in {p.path} on {p.cluster} couldn't be read: {type(e).__name__}: {e}")
            return [], t("backend.multirun.couldNotRead", project=p.name, error=message(e))

    with ThreadPoolExecutor(max_workers=8) as pool:
        found = list(pool.map(read, projects))
    out, seen = [], set()
    for got, _ in found:
        for r in got:
            if r["id"] and r["id"] not in seen:
                seen.add(r["id"])
                out.append(r)
    return {"runs": sorted(out, key=lambda r: -r["created"]), "errors": [e for _, e in found if e]}


def _run(cluster: str, folder: str, run: str) -> dict:
    return handlers.find_run(hub().connected(cluster).ssh, folder, run)


@method("multirun.status")
def status(cluster: str, folder: str, run: str) -> dict:
    """The run's board (jobs x clusters, watchers, notes, events), read now. missing: its clusters not connected,
    which the board can't read; unread: why a connected one didn't answer."""
    found = _run(cluster, folder, run)
    up = _up()
    board = handlers.board(found, up)
    return {"board": board, "checked": int(time.time()),
            "missing": [c.get("name") or c["id"] for c in found.get("clusters", []) if c["id"] not in up],
            "unread": [x.get("error", "") for i, x in (board.get("clusters") or {}).items()
                       if i in up and not x.get("answered")]}


@method("multirun.cap", slow=True)
def cap(cluster: str, folder: str, run: str, cid: str, cap: object = None) -> dict:
    """A new SU cap on one cluster of a run (cid; cap None: no cap), from the Jobs page."""
    try:
        whole = picks.su_cap(cap)
    except ValueError:
        raise ValueError(t("backend.multirun.capBad", cluster=cid)) from None
    return handlers.set_cap(_run(cluster, folder, run), _up(), cid, whole)


@method("multirun.stop", slow=True)
def stop(cluster: str, folder: str, run: str) -> dict:
    """Stop all: asks you first. stopped is false when you said no."""
    done = handlers.stop_from_app(_run(cluster, folder, run), context(), cluster)
    return {"stopped": done is not None, "result": done}


@method("multirun.start", slow=True)
def start(cluster: str, folder: str, agent: str = "claude") -> dict:
    """A chat in the project's folder that runs its jobs on several clusters: hpchub and its skill go on the
    cluster first, then the agent starts as from the Agents page, with the run as its first task."""
    if agent not in install.SKILL_FOR:
        raise ValueError(t("backend.multirun.agentNotHere", agent=agent))
    _install(cluster)
    return tools.agent_start(cluster, agent, folder, label=t("backend.multirun.mailbox.chatLabel"),
                             task=t("backend.multirun.mailbox.task"))


# -- the chat's Clusters window: the clusters a project's runs use ---------------------------------------------

@method("multirun.picker")
def picker(cluster: str, folder: str) -> dict:
    """Every cluster HPC Hub knows, for the chat's project (folder on cluster): its order, whether it is used, where
    the project goes there, its queues with the biggest job each takes, the groups billed and their priorities, and
    the agent on one of them, as picked before or as HPC Hub would pick. What Slurm allows is what
    HPC Hub read at the last sign-in; nothing
    where it never read it."""
    folder = folder.rstrip("/") or "/"
    h = hub()
    here = h.sessions.get(cluster)
    home = ""
    if here is not None and here.connected:
        try:
            home = remote_fs.home(here.ssh)
        except Exception as e:  # noqa: BLE001 - the folders elsewhere become ~/<name>; the log says why
            applog.note(f"Clusters window: no home folder on {cluster}: {type(e).__name__}: {e}")
    hidden = config.load_app(config.APP_FILE).hidden_groups
    return {"project": folder.rsplit("/", 1)[-1] or folder,
            "rows": picks.rows(dict(h.sessions), cluster, folder, home, hidden)}


@method("multirun.su")
def su(cluster: str) -> dict:
    """SUs left and the limit of each group on a connected cluster, or what it used where there is no limit, as the
    Jobs page reads them (kept 5 minutes)."""
    return {"accounts": picks.su_left(job_list.su_totals(hub().connected(cluster)))}


def _install(cluster: str) -> None:
    """hpchub and its skill on the cluster, then the mailbox read fast: the agent's first request comes soon."""
    s = hub().connected(cluster)
    tools.progress(cluster, t("backend.multirun.installing", cluster=s.cfg.name))
    res = s.ssh.run(install.install_line(), timeout=60)
    if res.returncode != 0:
        said = res.stderr.strip().splitlines()
        raise RuntimeError(t("backend.multirun.couldNotInstall", cluster=s.cfg.name,
                             error=said[-1] if said else f"exit code {res.returncode}"))
    poller().lively(cluster)


@method("multirun.save_picks")
def save_picks(cluster: str, folder: str, picked: list) -> dict:
    """Keep the clusters picked for the chat's project, and the line to send into the chat that names them. Turbo
    shows in any Claude or Codex chat, not only one started by Run on several clusters, so hpchub and its skill go
    on the chat's cluster here too: without them the agent got a line it had no command to act on."""
    got = picks.save(cluster, folder.rstrip("/") or "/", picked)
    _install(cluster)
    names = {i: s.cfg.name for i, s in hub().sessions.items()}
    return {"picked": got, "message": picks.message(got, names)}
