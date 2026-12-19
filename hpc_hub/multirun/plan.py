"""Which cluster starts which job first. Pure: no SSH, no files.

Rotation: with N clusters that can take the jobs, in your rank order, and J jobs, cluster i starts at job
floor(i*J/N) and goes around, so each cluster begins with a different slice of the list. Slurm's --nice keeps that
order inside each cluster (0 for its first job, then 1, 2...): you may only raise your jobs' nice, never lower it."""

import math
import re

from ..compute.job_text import joined
from ..core.text import t, tn

NICE_STEP = 1  # nice between a cluster's job and its next: jobs sent together otherwise tie, and go by job id
NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,39}$")  # goes into Slurm job names, file names and git paths
RESERVED = {"watch"}  # hpc-hub-run-<run>-watch is the run's watcher job
MEMORY = re.compile(r"^(\d+(?:\.\d+)?)\s*([KMGT]?)B?$", re.I)
MB_IN = {"K": 1 / 1024, "": 1, "M": 1, "G": 1024, "T": 1024 * 1024}  # Slurm's --mem: no unit is MB


def memory_gb(text) -> int | None:
    """GB (rounded up) of a Slurm memory size: "500G", "512000M", "1T", 16000 (MB). None when it isn't one."""
    m = MEMORY.match(str(text).strip())
    if not m:
        return None
    mb = float(m.group(1)) * MB_IN[m.group(2).upper()]
    return max(1, math.ceil(mb / 1024)) if mb > 0 else None


def label(cluster: dict) -> str:
    return str(cluster.get("name") or cluster["id"])


def listed(items: list[str]) -> str:
    return joined("backend.multirun.joinComma", items)


def _cores(job: dict) -> int | None:
    c = job.get("cores", 1)
    return c if isinstance(c, int) and not isinstance(c, bool) and c > 0 else None


def _valid_jobs(jobs: list[dict], checks: list[dict]) -> list[dict]:
    """The jobs that can be planned, each with mem_gb; a check for each one that can't."""
    out, seen = [], set()
    for job in jobs:
        name = str(job.get("name", ""))
        if not NAME.fullmatch(name) or name in RESERVED:
            checks.append({"ok": False, "text": t("backend.multirun.plan.badName", job=name)})
        elif name in seen:
            checks.append({"ok": False, "text": t("backend.multirun.plan.sameName", job=name)})
        elif memory_gb(job.get("mem", "")) is None:
            checks.append({"ok": False, "text": t("backend.multirun.plan.badMemory", job=name,
                                                  mem=str(job.get("mem", "")))})
        elif _cores(job) is None:
            checks.append({"ok": False, "text": t("backend.multirun.plan.badCores", job=name)})
        else:
            seen.add(name)
            out.append({**job, "name": name, "cores": _cores(job), "mem_gb": memory_gb(job["mem"])})
    return out


def _fit(cluster: dict, jobs: list[dict], lim: dict) -> tuple[list[str], str]:
    """(names of the jobs its biggest node can take, why it takes none)."""
    mem, cores = lim.get("max_node_mem_gb"), lim.get("max_node_cores")
    fit = [j["name"] for j in jobs if (not mem or j["mem_gb"] <= mem) and (not cores or j["cores"] <= cores)]
    if fit or not jobs:
        return fit, ""
    need_mem, need_cores = min(j["mem_gb"] for j in jobs), min(j["cores"] for j in jobs)
    if mem and need_mem > mem:
        return [], t("backend.multirun.plan.tooMuchMemory", cluster=label(cluster), have=mem, need=need_mem)
    return [], t("backend.multirun.plan.tooManyCores", cluster=label(cluster), have=cores, need=need_cores)


def rotation(names: list[str], i: int, n: int) -> list[str]:
    """The order cluster i of n starts the jobs in."""
    start = i * len(names) // n if n else 0
    return names[start:] + names[:start]


def make_plan(jobs: list[dict], clusters: list[dict], limits: dict[str, dict]) -> dict:
    """jobs: [{"name", "script", "args", "mem": "500G", "cores": 32, "time"}]; clusters: [{"id", "name", "rank",
    "agent"}, and "jobs": False where Jobs here is off: it gets no jobs], rank 1 the best; limits: {cluster id:
    {"max_node_mem_gb", "max_node_cores", "max_waiting_jobs", "scrontab"}}, any of them None or missing when not
    known (then it isn't checked).
    Returns {"clusters": [{"id", "rank", "eligible", "why", "order", "nice", "now"}, plus the cluster's "partition",
    "account" and "qos" when it has them, and "jobs": False with Jobs here off (never eligible)], "checks": [{"ok",
    "text"}, "nowhere": True on one that says a job can go to no cluster],
    "jobs": the jobs that can run, each with mem_gb}. "now": how many of its jobs go in its queue at once (the
    rest go when there is room, bin/tidy.sh)."""
    checks: list[dict] = []
    good = _valid_jobs(jobs, checks)
    if not jobs:
        checks.append({"ok": False, "text": t("backend.multirun.plan.noJobs")})
    ranked = sorted(clusters, key=lambda c: int(c.get("rank") or 0))  # stable: equal ranks keep your order
    off = {c["id"] for c in ranked if c.get("jobs") is False}
    fits = {c["id"]: ([], "") if c["id"] in off else _fit(c, good, limits.get(c["id"]) or {}) for c in ranked}
    eligible = [c for c in ranked if fits[c["id"]][0]]
    names = [j["name"] for j in good]
    out = []
    for c in ranked:
        fit, why = fits[c["id"]]
        entry = {"id": c["id"], "rank": c.get("rank"), "eligible": bool(fit), "why": why, "order": [], "nice": {},
                 "now": 0, **{k: c[k] for k in ("partition", "account", "qos") if c.get(k)}}
        if c["id"] in off:
            entry["jobs"] = False
            checks.append({"ok": True, "text": t("backend.multirun.plan.noJobsHere", cluster=label(c))})
        elif fit:
            order = [n for n in rotation(names, eligible.index(c), len(eligible)) if n in fit]
            cap = (limits.get(c["id"]) or {}).get("max_waiting_jobs")
            entry.update(order=order, nice={n: k * NICE_STEP for k, n in enumerate(order)},
                         now=min(len(order), cap) if cap else len(order))
            if left := [n for n in names if n not in fit]:
                checks.append({"ok": True, "text": tn("backend.multirun.plan.someTooBig", len(left),
                                                      cluster=label(c), jobs=listed(left))})
            if entry["now"] < len(order):
                checks.append({"ok": True, "text": t("backend.multirun.plan.waitingCap", cluster=label(c),
                                                     n=entry["now"], rest=len(order) - entry["now"])})
        elif why:
            checks.append({"ok": False, "text": why})
        out.append(entry)
    if good and not eligible:
        key = "allOff" if ranked and len(off) == len(ranked) else "noCluster"
        checks.append({"ok": False, "text": t(f"backend.multirun.plan.{key}"), "nowhere": True})
    elif nowhere := [n for n in names if not any(n in fits[c["id"]][0] for c in eligible)]:
        checks.append({"ok": False, "nowhere": True,
                       "text": tn("backend.multirun.plan.fitsNowhere", len(nowhere), jobs=listed(nowhere))})
    if len(eligible) == 1:
        checks.append({"ok": True, "text": t("backend.multirun.plan.oneCluster", cluster=label(eligible[0]))})
    unknown = [label(c) for c in eligible if not (limits.get(c["id"]) or {}).get("max_node_mem_gb")]
    if unknown:
        checks.append({"ok": True, "text": t("backend.multirun.plan.sizesUnknown", clusters=listed(unknown))})
    return {"clusters": out, "checks": checks, "jobs": good}
