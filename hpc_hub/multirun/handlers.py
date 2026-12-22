"""What HPC Hub answers to each hpchub op (mailbox.py reads them). Ops that spend compute time or copy data
(setup, submit, stop) ask you first in the app and say what will happen; the others only read.

Part A's modules do the work: plan.make_plan, ops.setup/submit/status/stop/runs (see their docstrings)."""

import hashlib
import importlib
import json
import posixpath
import time
from collections.abc import Callable
from dataclasses import dataclass

from ..compute import limits as slurm_limits
from ..core.text import message, t, tn
from ..files import remote_fs
from ..files.status import size_text
from . import picks, visits
from .mailbox import Request, still_waiting
from .picks import folder_on

ASKS = ("setup", "submit", "stop", "copy")
OPS = ("clusters", "plan", *ASKS, "status", "notes", "ls", "transfers")
DATA = ("none", "globus", "laptop")
COPY_HOW = ("auto", "globus", "laptop")
PICKED = ("partition", "account", "qos")  # what a picked cluster carries into run.json (empty: the cluster's own)


@dataclass
class Context:
    sessions: Callable[[], dict]  # cluster id -> session (.cfg, .ssh, .limits), the connected ones
    ask: Callable[[str, str, str, str], bool]  # (cluster id, title, text, button words) -> you said yes
    say: Callable[[str, str], None]  # (cluster id, line) into that cluster's log
    # (source cluster id, run, ops.setup's data step) -> {"started": {cluster id: transfer id}, "skipped": [{"id",
    # "why"}]}: the data copies, started in the background. None: nothing can copy here
    copy: Callable[[str, dict, dict], dict] | None = None
    copying: Callable[[str], int] = lambda run_id: 0  # the run's data copies still going
    sent: Callable[[], None] = lambda: None  # a run was submitted: look after its clusters (visits.py)
    # hpchub copy: (source cluster id, its path, destination cluster id, folder there, *, skip, how, folder,
    # wait_until, fallback) -> the transfer; None: nothing can copy here
    file_copy: Callable[..., dict] | None = None
    # hpchub transfers: (transfer id or "") -> the copies hpchub started, or that one
    file_transfers: Callable[[str], dict] | None = None
    # (source cluster id, its path, destination cluster id, folder there, how) -> (the route: cluster, globus or
    # laptop; why it isn't Globus), known before the copy starts and nothing started
    copy_route: Callable[[str, str, str, str, str], tuple[str, str]] | None = None


class Declined(Exception):
    pass


def _a(name: str):
    """Part A's plan or ops module, imported when used, so a test can put a stand-in in its place."""
    return importlib.import_module(f"{__package__}.{name}")


def handle(req: Request, cid: str, ctx: Context) -> dict:
    """The answer hpchub prints: {"ok": True, "result": ...}, or {"ok": False, "error": why}."""
    if req.op not in OPS:
        return {"ok": False, "error": str(t("backend.multirun.mailbox.noOp", op=req.op, ops=", ".join(OPS)))}
    try:
        return {"ok": True, "result": HANDLERS[req.op](req, cid, ctx)}
    except Declined as e:
        return {"ok": False, "error": str(e)}
    except (ValueError, RuntimeError, KeyError, OSError) as e:
        return {"ok": False, "error": str(message(e))}


# -- what the clusters allow -----------------------------------------------------------------------------------

def limits_of(s, partition: str = "", qos: str = "", account: str = "") -> dict:
    """The contract's limits for plan.make_plan: the biggest node one job may have on the queue (none named: on any
    that is yours and not GPU-only), and how many jobs may wait at once. None where Slurm wasn't read yet."""
    lim = getattr(s, "limits", None) or slurm_limits.cached(s.cfg.id)
    out = {"max_node_mem_gb": None, "max_node_cores": None, "max_waiting_jobs": None, "scrontab": None}
    if not lim or not lim.partitions:
        return out
    sizes = [lim.biggest(partition, qos)] if partition else [
        lim.biggest(p) for p in lim.partitions if lim.yours(p) and p not in lim.gpu_only]
    cores = [c for c, _ in sizes if c]
    mem = [m for _, m in sizes if m]
    qos = qos or lim.default_qos or lim.qos_to_name(lim.default_partition, lim.default_account)
    caps = [x.get("submitted") for x in (lim.qos_jobs.get(qos, {}),
                                         lim.account_jobs.get(account or lim.default_account, {}))]
    caps = [c for c in caps if c]
    return {**out, "max_node_mem_gb": max(mem) if mem else None, "max_node_cores": max(cores) if cores else None,
            "max_waiting_jobs": min(caps) if caps else None}


def _queues(s) -> list[dict]:
    lim = getattr(s, "limits", None) or slurm_limits.cached(s.cfg.id)
    if not lim:
        return []
    out = []
    for p in lim.partitions:
        if lim.yours(p):
            cores, mem = lim.biggest(p)
            out.append({"name": p, "cores": cores, "memory_gb": mem, "gpu_only": p in lim.gpu_only,
                        "max_minutes": lim.longest(p, "")[0]})
    return out


def clusters(req: Request, cid: str, ctx: Context) -> dict:
    """The connected clusters, and the ones you picked for this project in the chat's Clusters window ("picked", in
    their order: each {"id", "rank", "folder", "partition", "account", "qos", "agent", "su_cap"}, the agent on one of
    them, and "jobs": False where Jobs here is off; [] when none were picked)."""
    return {"clusters": [{"id": i, "name": s.cfg.name, "here": i == cid, "limits": limits_of(s), "queues": _queues(s)}
                         for i, s in ctx.sessions().items()],
            "picked": _picked(req, cid)}


# -- the run ---------------------------------------------------------------------------------------------------

def connected(ctx: Context, ids: list[str]) -> dict:
    up = ctx.sessions()
    missing = [i for i in ids if i not in up]
    if missing:
        raise RuntimeError(t("backend.multirun.mailbox.notConnected", clusters=", ".join(missing)))
    return {i: up[i] for i in ids}


def _jobs(args: dict) -> list[dict]:
    jobs = args.get("jobs")
    if not isinstance(jobs, list) or not jobs or not all(isinstance(j, dict) and j.get("name") for j in jobs):
        raise ValueError(t("backend.multirun.mailbox.needJobs",
                           example='"jobs": [{"name": "g07", "script": "run.slurm"}]'))
    return jobs


def _agent_on(given: list[dict], picked: dict[str, dict], here: str) -> tuple[str, str]:
    """(the cluster the agent runs on, which agent). The request's, when it names one; else the one you picked, when
    that cluster is in the run; else Claude where the project is."""
    for agent in (c.get("agent") for c in given if c.get("agent")):
        if agent not in picks.AGENTS:
            raise ValueError(t("backend.multirun.mailbox.badAgent", agent=agent))
    named = [(str(c["id"]), c["agent"]) for c in given if c.get("agent")]
    if len(named) > 1:
        raise ValueError(t("backend.multirun.mailbox.oneAgent", example='"agent": "claude"'))
    ids = [str(c["id"]) for c in given]
    mine = [(i, p["agent"]) for i, p in picked.items() if p.get("agent") and i in ids]
    return (named or mine or [(here if here in ids else ids[0], picks.AGENTS[0])])[0]


def _ranked(args: dict, ctx: Context, here: str, picked: list[dict] | None = None) -> list[dict]:
    """The clusters as you ranked them, each with its name, and the agent on one of them. A cluster you picked in the
    chat's Clusters window (picked) keeps the queue, group and priority you picked there unless the request names its
    own (and the folder picked there): the group billed never changes because the agent left it out. A queue nobody
    picked is the one the window would show. The SU cap and Jobs here ("jobs": False) come from your picks only."""
    given = args.get("clusters")
    if not isinstance(given, list) or not given or not all(isinstance(c, dict) and c.get("id") for c in given):
        raise ValueError(t("backend.multirun.mailbox.needClusters",
                           example='"clusters": [{"id": "wulver", "rank": 1, "agent": "claude"}]'))
    up = connected(ctx, [str(c["id"]) for c in given])
    mine = {p["id"]: p for p in picked or []}
    boss, agent = _agent_on(given, mine, here)
    out = []
    for n, c in enumerate(given, 1):
        # the SU cap and the Jobs here box are yours, from the window: never the agent's
        cap = mine.get(str(c["id"]), {}).get("su_cap")
        off = mine.get(str(c["id"]), {}).get("jobs") is False
        c = {**{k: mine[str(c["id"])][k] for k in (*PICKED, "folder") if mine.get(str(c["id"]), {}).get(k)},
             **{k: v for k, v in c.items() if k not in ("su_cap", "su_per", "jobs")}}
        for k in PICKED:
            if k in c and not isinstance(c[k], str):
                raise ValueError(t("backend.multirun.picks.notText", field=k))
        rank = c.get("rank", n)
        s = up[str(c["id"])]
        lim = getattr(s, "limits", None)
        if not c.get("partition") and lim and lim.partitions:
            c["partition"] = picks.default_queue(lim, s.cfg.profile)
        out.append({**c, "id": str(c["id"]), "name": s.cfg.name, "rank": rank if isinstance(rank, int) else n,
                    "agent": agent if str(c["id"]) == boss else "",
                    **({"su_cap": cap} if cap is not None else {}), **({"jobs": False} if off else {}),
                    "su_per": int(getattr(s.cfg, "billing_per_su", 1) or 1)})
    return sorted(out, key=lambda c: c["rank"])


def _picked(req: Request, cid: str) -> list[dict]:
    return picks.load(cid, str((req.args or {}).get("folder") or req.cwd))


def _limits(ranked: list[dict], up: dict) -> dict[str, dict]:
    return {c["id"]: limits_of(up[c["id"]], *(c.get(k, "") for k in ("partition", "qos", "account"))) for c in ranked}


def plan(req: Request, cid: str, ctx: Context) -> dict:
    ranked = _ranked(req.args or {}, ctx, cid, _picked(req, cid))
    return _a("plan").make_plan(_jobs(req.args or {}), ranked, _limits(ranked, ctx.sessions()))


def new_run(args: dict, cid: str, req: Request, clusters: list[dict]) -> dict:
    """run.json for a new run of clusters (the eligible ones, ranked). A cluster may name its own folder."""
    folder = str(args.get("folder") or req.cwd).rstrip("/") or req.cwd
    return {"id": _a("run_files").new_run_id(),
            "project": str(args.get("project") or posixpath.basename(folder)), "created": int(time.time()),
            "clusters": [{**c, "folder": str(c.get("folder") or folder_on(c["id"], cid, folder, req.home))}
                         for c in clusters],
            "jobs": _jobs(args), **{k: args[k] for k in ("fix_tries",) if k in args},
            # a yes or no read now, before the question: "false" is no
            **({"apply_fixes_to_waiting": picks.flag(args["apply_fixes_to_waiting"], True, "apply_fixes_to_waiting")}
               if "apply_fixes_to_waiting" in args else {})}


def _agent_text(run: dict) -> str:
    """"Claude on Wulver": where the run's agent is (a run of an older HPC Hub has one on every cluster)."""
    return ", ".join(str(t("backend.multirun.mailbox.agentOn", agent=picks.AGENT_NAMES.get(c["agent"], c["agent"]),
                           cluster=c.get("name") or c["id"])) for c in run["clusters"] if c.get("agent"))


def _names(run: dict) -> str:
    return ", ".join(c.get("name") or c["id"] for c in run["clusters"])


def _no_jobs(text: str, run: dict) -> str:
    """The question, with the clusters that get no job (Jobs here off) named, where there are any."""
    off = [c.get("name") or c["id"] for c in run["clusters"] if c.get("jobs") is False]
    return str(t("backend.multirun.mailbox.noJobsAt", text=text, clusters=", ".join(off))) if off else text


def _asked(req: Request, cid: str, ctx: Context, title: str, text: str, yes: str) -> None:
    """Your yes in the app, while hpchub still waits for it (a late yes runs nothing)."""
    if not ctx.ask(cid, title, text, yes):
        raise Declined(t("backend.multirun.mailbox.declined"))
    if not still_waiting(ctx.sessions()[cid].ssh, req.id):
        raise Declined(t("backend.multirun.mailbox.gaveUp"))


def _eligible(args: dict, cid: str, ctx: Context, picked: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    """(the ranked clusters whose biggest node takes some of the jobs, and those with Jobs here off, [{"id", "why"} of
    the others]), planned with each cluster's real limits: ops.setup and ops.submit take every cluster in the run as
    able. The cluster hpchub runs on holds the project, so it must be one of them, and so must the agent's; each of
    them must take jobs unless Jobs here is off for it. The clusters that take jobs must take every job."""
    ranked = _ranked(args, ctx, cid, picked)
    if cid not in [c["id"] for c in ranked]:
        raise ValueError(t("backend.multirun.mailbox.hereMissing", cluster=ctx.sessions()[cid].cfg.name))
    if all(c.get("jobs") is False for c in ranked):
        raise ValueError(t("backend.multirun.mailbox.allOff"))
    up = ctx.sessions()
    jobs = _jobs(args)
    limits = _limits(ranked, up)
    planned = _a("plan").make_plan(jobs, ranked, limits)
    if len(planned["jobs"]) < len(jobs):
        bad = [str(x["text"]) for x in planned["checks"] if not x["ok"]]
        raise ValueError(t("backend.multirun.mailbox.badJobs", why=" ".join(bad)))
    able = {c["id"]: c for c in planned["clusters"]}
    kept = {i for i, c in able.items() if c["eligible"] or c.get("jobs") is False}
    if cid not in kept:
        raise ValueError(t("backend.multirun.mailbox.hereTooSmall", cluster=up[cid].cfg.name,
                           why=able[cid]["why"]))
    boss = next(c for c in ranked if c["agent"])
    if boss["id"] not in kept:
        raise ValueError(t("backend.multirun.mailbox.agentTooSmall", cluster=boss["name"],
                           why=able[boss["id"]]["why"]))
    if any(x.get("nowhere") for x in planned["checks"]):  # a job no cluster that takes jobs can run
        bad = [str(x["text"]) for x in planned["checks"] if not x["ok"]]
        raise ValueError(t("backend.multirun.mailbox.badJobs", why=" ".join(bad)))
    sizes = _a("run_files").SIZES  # kept in run.json: setup's and submit's plan leaves out what is too big
    return ([{**c, **{k: limits[c["id"]][k] for k in sizes if limits[c["id"]].get(k)}}
             for c in ranked if c["id"] in kept],
            [{"id": c["id"], "why": str(able[c["id"]]["why"])} for c in ranked if c["id"] not in kept])


def setup(req: Request, cid: str, ctx: Context) -> dict:
    """The run on GitHub and the project on each cluster able to take its jobs (ops.setup), then the data copies
    git doesn't carry (ctx.copy, the Projects page's copy)."""
    args = req.args or {}
    data = args.get("data", "none")
    if data not in DATA:
        raise ValueError(t("backend.multirun.mailbox.badData", data=data))
    clusters, left_out = _eligible(args, cid, ctx, _picked(req, cid))
    run = new_run(args, cid, req, clusters)
    sessions = connected(ctx, [c["id"] for c in run["clusters"]])
    chats = picks.flag(args.get("copy_chats"), False, "copy_chats")
    text = t("backend.multirun.mailbox.setupText", project=run["project"], clusters=_names(run),
             data=t(f"backend.multirun.mailbox.data.{data}"),
             chats=t("backend.multirun.mailbox.chatsYes" if chats else "backend.multirun.mailbox.chatsNo"))
    if left_out:
        names = {i: s.cfg.name for i, s in ctx.sessions().items()}
        text = t("backend.multirun.mailbox.leftOut", text=text,
                 clusters=", ".join(names.get(x["id"], x["id"]) for x in left_out))
    text = _no_jobs(text, run)
    _asked(req, cid, ctx, t("backend.multirun.mailbox.setupTitle"), text, t("backend.multirun.mailbox.setUp"))
    done = _a("ops").setup(sessions, run, cid, data, chats, lambda line: ctx.say(cid, line))
    here = done["clusters"].get(cid) or {}
    if not here.get("ok"):  # nothing on GitHub: there is no run
        raise RuntimeError(here.get("text") or t("backend.multirun.mailbox.setupFailed"))
    step = done.get("data")
    copies = None
    if step:
        step = {**step, "to": [x for x in step["to"] if done["clusters"].get(x, {}).get("ok")]}
        copies = ctx.copy(cid, run, step) if ctx.copy else {
            "started": {}, "skipped": [{"id": x, "why": t("backend.multirun.mailbox.noCopy")} for x in step["to"]]}
    return {"run": run["id"], "clusters": [c["id"] for c in run["clusters"]], "left_out": left_out,
            "setup": done, "copies": copies}


def runs_in(ssh, folder: str) -> list[dict]:
    """run.json of each run in the project folder."""
    return _a("ops").runs(ssh, folder)


def find_run(ssh, folder: str, rid: str) -> dict:
    """run.json of the run rid in the project folder."""
    rid = rid.strip()
    if not rid:
        raise ValueError(t("backend.multirun.mailbox.needRun", example='{"run": "r3fa91c"}'))
    for run in runs_in(ssh, folder):
        if run.get("id") == rid:
            return run
    raise ValueError(t("backend.multirun.mailbox.noRun", run=rid, folder=folder))


def _run(req: Request, cid: str, ctx: Context) -> dict:
    """The run named in the request, in the project where hpchub ran (or the folder it names)."""
    args = req.args or {}
    return find_run(ctx.sessions()[cid].ssh, str(args.get("folder") or req.cwd), str(args.get("run", "")))


def _hours(time_text: str) -> float:
    m = slurm_limits.minutes(str(time_text or ""))
    return (m or 0) / 60


def core_hours(run: dict) -> float:
    """Every job's cores times its time limit, once: the most the run uses, since each job runs on one cluster."""
    return sum(int(j.get("cores") or 1) * _hours(j.get("time", "")) for j in run.get("jobs", []))


def _digest(run: dict) -> str:
    return hashlib.sha256(json.dumps(run, sort_keys=True, default=str).encode()).hexdigest()


def submit(req: Request, cid: str, ctx: Context) -> dict:
    run = _run(req, cid, ctx)
    if busy := ctx.copying(run["id"]):  # the jobs would start without their data
        raise RuntimeError(tn("backend.multirun.mailbox.stillCopying", busy, run=run["id"]))
    sessions = connected(ctx, [c["id"] for c in run["clusters"]])
    jobs = len(run.get("jobs", []))
    hours = core_hours(run)
    copies = sum(len(c["order"]) for c in _a("run_files").plan_of(run)["clusters"])
    text = t("backend.multirun.mailbox.submitText", run=run["id"], jobs=tn("backend.multirun.mailbox.jobs", jobs),
             clusters=_names(run), copies=copies, agent=_agent_text(run))
    text = _no_jobs(text, run)
    if hours:
        text = t("backend.multirun.mailbox.withHours", text=text, hours=f"{hours:,.0f}")
    # the exact command of each job, and the run read again after your yes: what is sent is what you saw
    commands = "; ".join(f"{j.get('name', '')}: {_a('run_files').job_command(j)}" for j in run.get("jobs", []))
    text = t("backend.multirun.mailbox.submitCommands", text=text, commands=commands)
    seen = _digest(run)
    _asked(req, cid, ctx, t("backend.multirun.mailbox.submitTitle"), text, t("backend.multirun.mailbox.submit"))
    if _digest(_run(req, cid, ctx)) != seen:
        raise RuntimeError(t("backend.multirun.mailbox.runChanged", run=run["id"]))
    # visited from now on, not only once it is all sent: with HPC Hub closed in the middle, the next one goes on
    visits.add(run, sessions)
    done = _a("ops").submit(sessions, run, lambda line: ctx.say(cid, line),
                            (req.since or time.monotonic()) + COPY_WAIT)
    visits.add(run, done)
    ctx.sent()
    return done


def folders(run: dict) -> dict[str, str]:
    return {c["id"]: c.get("folder", "") for c in run.get("clusters", [])}


def sessions_of(run: dict, up: dict) -> dict:
    """The run's clusters that are connected now (up): the board can't read the others."""
    return {c["id"]: up[c["id"]] for c in run.get("clusters", []) if c["id"] in up}


def board(run: dict, up: dict) -> dict:
    return _a("ops").status(sessions_of(run, up), run["id"], folders(run))


def status(req: Request, cid: str, ctx: Context) -> dict:
    if not str((req.args or {}).get("run", "")).strip():  # no run named: the runs in this project
        found = runs_in(ctx.sessions()[cid].ssh, str((req.args or {}).get("folder") or req.cwd))
        return {"runs": [{"id": r.get("id"), "created": r.get("created"), "jobs": len(r.get("jobs", [])),
                          "clusters": [c.get("name") or c.get("id") for c in r.get("clusters", [])]} for r in found]}
    return board(_run(req, cid, ctx), ctx.sessions())


def notes(req: Request, cid: str, ctx: Context) -> dict:
    return {"notes": board(_run(req, cid, ctx), ctx.sessions()).get("notes", [])}


def set_cap(run: dict, up: dict, cid: str, cap: int | None) -> dict:
    """A new SU cap on one cluster of a run, from the Jobs page: {"cap", "spent"} as that cluster has them now."""
    if cid not in [c["id"] for c in run.get("clusters", [])]:
        raise ValueError(t("backend.multirun.capNoRun", run=run.get("id", ""), cluster=cid))
    if cid not in up:
        raise RuntimeError(t("backend.multirun.mailbox.notConnected", clusters=cid))
    return _a("ops").set_cap(up[cid], run, cid, cap)


def stop_text(run: dict) -> str:
    return t("backend.multirun.mailbox.stopText", run=run["id"], clusters=_names(run))


def stop(req: Request, cid: str, ctx: Context) -> dict:
    run = _run(req, cid, ctx)
    sessions = connected(ctx, [c["id"] for c in run["clusters"]])
    _asked(req, cid, ctx, t("backend.multirun.mailbox.stopTitle"), stop_text(run), t("backend.multirun.mailbox.stop"))
    return _a("ops").stop(sessions, run, lambda line: ctx.say(cid, line))


def stop_from_app(run: dict, ctx: Context, cid: str) -> dict | None:
    """Stop all on the Jobs page: the same question, then the same stop. None: you said no."""
    sessions = connected(ctx, [c["id"] for c in run["clusters"]])
    if not ctx.ask(cid, t("backend.multirun.mailbox.stopTitle"), stop_text(run), t("backend.multirun.mailbox.stop")):
        return None
    return _a("ops").stop(sessions, run, lambda line: ctx.say(cid, line))


_SYSTEM_ROOTS = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/opt", "/proc", "/root",
                 "/run", "/sbin", "/srv", "/sys", "/usr", "/var")
COPY_WAIT = 540.0  # seconds after hpchub wrote its request: it waits 600 (hpchub WAIT), so the answer goes before
VIA_COMPUTER_MAX = 50 * 1000 ** 3  # bytes: a bigger copy through this computer is refused (Globus, or ask the person)
SIZE_WAIT = 60  # seconds du may take to size the source; longer: unknown size


def _bad_chars(raw: str) -> bool:
    return any(c in raw for c in ("\x00", "\n", "\r"))


def _clean_path(raw: str) -> str:
    if not raw or _bad_chars(raw):
        raise ValueError(t("backend.multirun.mailbox.badChars"))
    if not raw.startswith(("/", "~")):
        raise ValueError(t("backend.multirun.mailbox.notAbsolute", path=raw))
    return raw


def _canonical(ssh, path: str, *, existing: bool) -> str:
    """The real path on the cluster, links and '..' resolved, so the checks see where it really goes. Nothing usable
    printed (a readlink without -f/-m, a path that isn't there, an error): refused, never checked by its name only."""
    flag = "-f" if existing else "-m"
    res = ssh.run(f"readlink {flag} -- {remote_fs.q(path)}", timeout=30)
    out = (res.stdout or "").strip()
    if res.returncode != 0 or not out.startswith("/") or _bad_chars(out):
        raise ValueError(t("backend.multirun.mailbox.cantCheck", path=path))
    return posixpath.normpath(out)


def _assert_safe_agent_path(real: str, home: str, *, allow_home_root: bool) -> None:
    """Paths an agent's hpchub ls and copy can't use: hidden files and folders (~/.ssh, ~/.claude, ~/.codex,
    ~/.config, ~/.hpc-hub, .bashrc and the like), the whole home folder as a copy source, / and system folders."""
    if not real.startswith("/") or _bad_chars(real):
        raise ValueError(t("backend.multirun.mailbox.notAbsolute", path=real))
    clean = posixpath.normpath(real)
    if clean == "/" or any(clean == root or clean.startswith(root + "/") for root in _SYSTEM_ROOTS):
        raise ValueError(t("backend.multirun.mailbox.systemPath", path=clean))
    if any(p.startswith(".") for p in clean.split("/") if p):
        raise ValueError(t("backend.multirun.mailbox.hiddenPath", path=clean))
    clean_home = posixpath.normpath(home) if home and home.startswith("/") else ""
    if clean_home and not allow_home_root and (clean == clean_home or clean_home.startswith(clean + "/")):
        raise ValueError(t("backend.multirun.mailbox.wholeHome", path=clean))


def _project_folders(req: Request, cid: str, target: str, ssh, here) -> list[str]:
    """The project's folder on cluster target, as it really is there, when HPC Hub itself knows it: from the clusters
    you picked for this project in the chat's Clusters window (the folder picked there, else the same place under
    home). The request only says which of your projects it is about, never a folder: the agent writes the request, its
    folder, cwd and home too. Your home, and anything above it, is never a project's folder. here: cid's SSH."""
    top, picked = picks.project(cid, str((req.args or {}).get("folder") or req.cwd))
    mine = next((p for p in picked if p.get("id") == target), None)
    if mine is None:
        return []
    named = str(mine.get("folder") or "") or folder_on(target, cid, top, remote_fs.home(here))
    try:
        real = _canonical(ssh, remote_fs.expand(ssh, named), existing=False)
        home = _canonical(ssh, remote_fs.home(ssh), existing=False)
    except ValueError:  # quiet: then it just isn't a folder the agent may see without asking
        return []
    return [] if (home + "/").startswith(real.rstrip("/") + "/") else [real]


def ls_files(req: Request, cid: str, ctx: Context) -> dict:
    """List storage places (when path is empty) or non-hidden directory entries on a connected cluster."""
    args = req.args or {}
    target = str(args.get("cluster") or cid).strip()
    path = str(args.get("path") or "").strip()
    s = connected(ctx, [target])[target]
    if not path:
        places = remote_fs.storage(remote_fs.places(s.ssh))
        return {"cluster": target, "name": s.cfg.name,
                "places": [{"label": p.label, "path": p.path, "kind": p.kind} for p in places]}
    _clean_path(path)
    expanded = remote_fs.expand(s.ssh, path)
    home = _canonical(s.ssh, remote_fs.home(s.ssh), existing=False)
    _assert_safe_agent_path(expanded, home, allow_home_root=True)
    real = _canonical(s.ssh, expanded, existing=True)
    _assert_safe_agent_path(real, home, allow_home_root=True)
    if target != cid:  # another cluster, where the agent has no shell: the folder you picked there, else your yes
        folders = _project_folders(req, cid, target, s.ssh, ctx.sessions()[cid].ssh)
        if not any(real == f or real.startswith(f.rstrip("/") + "/") for f in folders):
            _asked(req, cid, ctx, t("backend.multirun.mailbox.lsTitle"),
                   t("backend.multirun.mailbox.lsText", path=real, cluster=s.cfg.name,
                     folder=", ".join(folders) or "-"), t("backend.multirun.mailbox.lsBtn"))
    entries = [e for e in remote_fs.list_dir(s.ssh, real) if not e.name.startswith(".")]
    return {"cluster": target, "name": s.cfg.name, "path": real,
            "items": [{"name": e.name, "is_dir": e.is_dir, "size": e.size} for e in entries[:200]],
            "truncated": len(entries) > 200}


def _size(ssh, path: str) -> int | None:
    """Bytes in path (du -sb), or None when du fails or takes too long."""
    try:
        res = ssh.run(f"timeout {SIZE_WAIT} du -sb -- {remote_fs.q(path)}", timeout=SIZE_WAIT + 30)
    except Exception:  # quiet: the question then says "unknown size"  # noqa: BLE001
        return None
    lines = (res.stdout or "").strip().splitlines()
    first = lines[-1].split("\t", 1)[0].strip() if lines else ""
    return int(first) if first.isdigit() else None


def _route_text(route: str, why: str, fallback: bool, cluster: str) -> str:
    if route == "cluster":
        return t("backend.multirun.mailbox.routeCluster", cluster=cluster)
    if route == "globus":
        return t("backend.multirun.mailbox.routeAuto" if fallback else "backend.multirun.mailbox.routeGlobus")
    if why:
        return t("backend.multirun.mailbox.routeComputerWhy", why=why)
    return t("backend.multirun.mailbox.routeComputer")


def copy_files(req: Request, cid: str, ctx: Context) -> dict:
    """Copy a file or folder between connected clusters with Globus or through this computer, after your yes. The
    question says how big it is, which way it goes and that files of the same names there are replaced. Hidden
    files and folders (~/.ssh, ~/.claude, .bashrc and the like), the whole home folder and system folders can't be
    copied."""
    if not ctx.file_copy or not ctx.copy_route:
        raise RuntimeError(t("backend.multirun.mailbox.noFileCopy"))
    args = req.args or {}
    src_cid = str(args.get("from") or cid).strip()
    dst_cid = str(args.get("to") or "").strip()
    if not dst_cid:
        raise ValueError(t("backend.multirun.mailbox.needTarget",
                           example='{"path": "results", "to": "wulver", "into": "/scratch/you"}'))
    raw_path = str(args.get("path") or (req.cwd if src_cid == cid else "")).strip()
    if not raw_path:
        raise ValueError(t("backend.multirun.mailbox.needPath",
                           example='{"from": "wulver", "path": "/scratch/you/data", "to": "yale"}'))
    if src_cid == cid and not raw_path.startswith(("/", "~")):
        raw_path = posixpath.normpath(posixpath.join(req.cwd, raw_path))
    _clean_path(raw_path)
    into = _clean_path(str(args.get("into") or "~").strip() or "~")
    how = str(args.get("how") or "auto").strip().lower()
    if how not in COPY_HOW:
        raise ValueError(t("backend.multirun.mailbox.badHow", how=how))
    skip = [str(x).strip() for x in (args.get("skip") or []) if str(x).strip()]
    for name in skip:
        if "/" in name or name in (".", "..") or name.startswith("-") or _bad_chars(name):
            raise ValueError(t("backend.multirun.mailbox.badSkip", name=name))
    wait = picks.flag(args.get("wait"), True, "wait")
    sessions = connected(ctx, list(dict.fromkeys([src_cid, dst_cid])))
    src, dst = sessions[src_cid], sessions[dst_cid]
    src_expanded = remote_fs.expand(src.ssh, raw_path)
    dst_expanded = remote_fs.expand(dst.ssh, into)
    src_home = _canonical(src.ssh, remote_fs.home(src.ssh), existing=False)
    dst_home = _canonical(dst.ssh, remote_fs.home(dst.ssh), existing=False)
    _assert_safe_agent_path(src_expanded, src_home, allow_home_root=False)
    _assert_safe_agent_path(dst_expanded, dst_home, allow_home_root=True)
    src_real = _canonical(src.ssh, src_expanded, existing=True)
    dst_dir_real = _canonical(dst.ssh, dst_expanded, existing=False)
    _assert_safe_agent_path(src_real, src_home, allow_home_root=False)
    _assert_safe_agent_path(dst_dir_real, dst_home, allow_home_root=True)
    landing = posixpath.basename(src_real.rstrip("/"))
    if not landing or landing.startswith(".") or (dst_dir_real == dst_home and landing == "bin"):
        raise ValueError(t("backend.multirun.mailbox.badLanding", name=landing, folder=dst_dir_real))
    probe = src.ssh.run(
        f"if [ -d {remote_fs.q(src_real)} ]; then echo dir; "
        f"elif [ -e {remote_fs.q(src_real)} ]; then echo file; fi",
        timeout=30,
    ).stdout.strip()
    if probe not in ("dir", "file"):
        raise ValueError(t("backend.multirun.mailbox.noPath", path=src_real, cluster=src.cfg.name))
    size = _size(src.ssh, src_real)
    route, why = ctx.copy_route(src_cid, src_real, dst_cid, dst_dir_real, how)
    big = size is not None and size > VIA_COMPUTER_MAX
    if route == "laptop" and big:
        raise ValueError(t("backend.multirun.mailbox.tooBig", size=size_text(size),
                           limit=size_text(VIA_COMPUTER_MAX)))
    fallback = route == "globus" and how == "auto" and not big  # Globus can't start it: through this computer
    _asked(
        req, cid, ctx,
        t("backend.multirun.mailbox.copyTitle"),
        t("backend.multirun.mailbox.copyText", src_cluster=src.cfg.name, src_path=src_real,
          size=size_text(size) if size is not None else t("backend.multirun.mailbox.unknownSize"),
          dst_cluster=dst.cfg.name, dst_dir=dst_dir_real, route=_route_text(route, why, fallback, src.cfg.name)),
        t("backend.multirun.mailbox.copyBtn"),
    )
    wait_until = (req.since or time.monotonic()) + COPY_WAIT if wait else 0.0
    got = ctx.file_copy(src_cid, src_real, dst_cid, dst_dir_real, skip=skip, how=route, folder=probe == "dir",
                        wait_until=wait_until, fallback=fallback)
    return {**({"note": why} if why else {}), **got}


def transfers_op(req: Request, _cid: str, ctx: Context) -> dict:
    """The copies hpchub copy started (not the ones started in the app), or one of them by id."""
    if not ctx.file_transfers:
        return {"transfers": []}
    tid = str((req.args or {}).get("id") or "").strip()
    return ctx.file_transfers(tid)


HANDLERS = {"clusters": clusters, "plan": plan, "setup": setup, "submit": submit, "status": status, "stop": stop,
            "notes": notes, "ls": ls_files, "copy": copy_files, "transfers": transfers_op}
