"""The clusters you picked for a project's runs, in the chat's Clusters window: which ones, their order (1 = best;
the first one starts at the top of the job list), where the project goes on each, the queue, the group billed and the
priority (QoS), the one cluster the agent runs on ("agent" is "" on the others), and "jobs": False on a cluster whose
Jobs here box is off (it stays in the run but no job goes there; absent: on). Kept in HPC Hub's own
settings per project (the chat's cluster and folder), in cluster-picks.json;
`hpchub clusters` hands them to the agent as "picked", so it never has to ask for them again.

Course priorities and groups are never picked on their own here (compute/groups.py): you may pick one yourself."""

import json
import posixpath
import re
from pathlib import Path

from ..compute import groups
from ..compute.limits import NEVER_PICKED
from ..core import applog
from ..core.config import CONFIG_DIR
from ..core.text import t
from ..core.toml_file import write_atomic

PICKS_FILE = CONFIG_DIR / "cluster-picks.json"
AGENTS = ("claude", "codex")
AGENT_NAMES = {"claude": "Claude", "codex": "Codex"}


def key(cluster: str, folder: str) -> str:
    return f"{cluster}:{folder.rstrip('/') or '/'}"


def _file(path: Path | None) -> Path:
    return path or PICKS_FILE


def load_all(path: Path | None = None) -> dict[str, list[dict]]:
    p = _file(path)
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:  # quiet: nothing picked yet
        return {}
    except (OSError, ValueError) as e:  # a broken file: no picks, said in the log, never an error in the chat
        applog.note(f"Cluster picks: {p} couldn't be read: {e}")
        return {}
    return got if isinstance(got, dict) else {}


def su_cap(value) -> int | None:
    """A cluster's SU cap: whole SU, None for none. Raises ValueError for anything else (a fraction, a minus, words)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, str) and re.fullmatch(r"\d[\d,]*", value.strip()):
        return int(value.replace(",", ""))
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    raise ValueError(value)


YES, NO = ("true", "yes", "1", "on"), ("false", "no", "0", "off")


def flag(value, default: bool, field: str) -> bool:
    """A yes or no an agent sent (copy_chats, wait, apply_fixes_to_waiting): true or false, or the words for them
    ("false", "no", "0"). Anything else is ValueError, never read as yes (bool("false") is True)."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in YES + NO:
        return value.strip().lower() in YES
    raise ValueError(t("backend.multirun.picks.notYesNo", field=field))


def cleaned(picks: object) -> list[dict]:
    """The picks in their order, ranks 1, 2, 3...: each {"id", "rank", "folder", "partition", "account", "qos",
    "agent", "su_cap"}, and "jobs": False where Jobs here is off (only false turns it off). One of them has the agent:
    the first that names one (picks kept by an older HPC Hub name one on every cluster), else the first. Raises
    ValueError for anything else, and when no cluster takes jobs."""
    if not isinstance(picks, list) or not all(isinstance(p, dict) and str(p.get("id") or "").strip() for p in picks):
        raise ValueError(t("backend.multirun.picks.bad"))
    ids = [str(p["id"]).strip() for p in picks]
    if len(set(ids)) < len(ids):
        raise ValueError(t("backend.multirun.picks.twice"))
    for p in picks:
        if (p.get("agent") or "claude") not in AGENTS:
            raise ValueError(t("backend.multirun.mailbox.badAgent", agent=p.get("agent")))
        try:
            su_cap(p.get("su_cap"))
        except (ValueError, TypeError):
            raise ValueError(t("backend.multirun.capBad", cluster=p["id"])) from None
    if picks and all(p.get("jobs") is False for p in picks):
        raise ValueError(t("backend.multirun.picks.allOff"))

    def rank(p: dict) -> int:
        r = p.get("rank")
        return r if isinstance(r, int) and not isinstance(r, bool) else 1 << 30
    ordered = sorted(picks, key=rank)  # stable: equal or missing ranks keep their order
    boss = next((p for p in ordered if p.get("agent")), ordered[0] if ordered else None)
    return [{"id": str(p["id"]).strip(), "rank": n, "folder": str(p.get("folder") or "").strip(),
             **{k: str(p.get(k) or "").strip() for k in ("partition", "account", "qos")},
             "agent": (p.get("agent") or "claude") if p is boss else "", "su_cap": su_cap(p.get("su_cap")),
             **({"jobs": False} if p.get("jobs") is False else {})}
            for n, p in enumerate(ordered, 1)]


def project(cluster: str, folder: str, path: Path | None = None) -> tuple[str, list[dict]]:
    """The project you picked clusters for that folder on cluster is in (the agent may run hpchub in a subfolder): its
    folder as HPC Hub kept it, and its picks. ("", []) when there is none."""
    saved = load_all(path)
    at = posixpath.normpath(folder) if folder else "/"
    while True:
        got = saved.get(key(cluster, at))
        if got:
            try:
                return at, cleaned(got)
            except ValueError:  # quiet: a hand-edited entry that isn't picks: as if none were kept
                return "", []
        if at in ("/", "", ".") or not at.startswith("/"):
            return "", []
        at = posixpath.dirname(at) or "/"


def load(cluster: str, folder: str, path: Path | None = None) -> list[dict]:
    """The picks for the project at folder on cluster, or for the nearest folder above it that has some. [] when
    there are none."""
    return project(cluster, folder, path)[1]


def save(cluster: str, folder: str, picks: object, path: Path | None = None) -> list[dict]:
    """Keep the picks for this project (none: forget them). Answers them cleaned. The project's own cluster keeps
    the project's folder: that is where it is."""
    folder = folder.rstrip("/") or "/"
    got = [{**p, "folder": folder} if p["id"] == cluster else p for p in cleaned(picks)]
    all_ = load_all(path)
    if got:
        all_[key(cluster, folder)] = got
    else:
        all_.pop(key(cluster, folder), None)
    write_atomic(_file(path), json.dumps(all_, indent=1) + "\n")
    return got


# -- the message the chat gets -------------------------------------------------------------------------------

def message(picks: list[dict], names: dict[str, str]) -> str:
    """One line for the chat, the same shape each time so the agent (skill/SKILL.md) reads it: "Use these clusters,
    in this order: 1. Expanse [sdsc] (account abc123; queue shared; priority normal; folder ~/proj; agent Claude).
    2. ...". One cluster has the agent; the others say nothing about it. A cluster with Jobs here off ends with
    "; no jobs here"."""
    items = [str(t("backend.multirun.picks.itemAgent" if p["agent"] else "backend.multirun.picks.item", n=p["rank"],
                   name=names.get(p["id"], p["id"]), id=p["id"],
                   account=p["account"] or t("backend.multirun.picks.default"),
                   queue=p["partition"] or t("backend.multirun.picks.default"),
                   qos=p["qos"] or t("backend.multirun.picks.default"),
                   folder=p["folder"] or t("backend.multirun.picks.default"),
                   agent=AGENT_NAMES.get(p["agent"], p["agent"]),
                   cap=t("backend.multirun.picks.cap", cap=f"{p['su_cap']:,}") if p.get("su_cap") is not None else "",
                   jobs=t("backend.multirun.picks.noJobs") if p.get("jobs") is False else ""))
             for p in picks]
    return str(t("backend.multirun.picks.message", clusters=" ".join(items)))


# -- the window's rows ---------------------------------------------------------------------------------------

def folder_on(cid: str, here: str, folder: str, home: str) -> str:
    """Where the project goes on cluster cid: the chat's folder on its own cluster (here); elsewhere the same place
    under the home folder ("~/thesis" for /home/jdoe/thesis), or ~/<its name> when it isn't under home."""
    if cid == here:
        return folder
    home = home.rstrip("/")
    if home and folder.startswith(home + "/"):
        return "~" + folder[len(home):]
    return "~/" + (posixpath.basename(folder.rstrip("/")) or "project")


def default_qos(lim, partition: str, account: str, chosen: str = "") -> str:
    """The priority a run uses unless you pick one: the one in the cluster's compute settings (you chose it), else
    your group's default, else the one HPC Hub names when there is none (standard, then normal). Never a course
    one on its own. "" when nothing is known."""
    choices = lim.qos_choices(partition, account)
    if chosen and (chosen in choices or not choices):
        return chosen
    if lim.default_qos in choices and lim.default_qos not in NEVER_PICKED:
        return lim.default_qos
    return lim.qos_to_name(partition, account)


def default_queue(lim, profile) -> str:
    """The queue a run's jobs go to unless you pick one: the one in the cluster's compute settings, which is the one
    for getting a node. Where that one is for small jobs only (Yale's agent queue: 1 core, 8 GB), the cluster's own
    default queue."""
    mine, usual = profile.partition, lim.default_partition
    if not mine or mine == usual or not usual:
        return mine or usual
    small, big = lim.biggest(mine, profile.qos), lim.biggest(usual)
    too_small = any(a and b and a * 2 < b for a, b in zip(small, big))
    return usual if too_small and lim.yours(usual) and usual not in lim.gpu_only else mine


def settings_qos(profile, partition: str) -> str:
    """The priority in the cluster's compute settings, where it is meant for this queue."""
    return profile.qos if partition == profile.partition or not profile.partition else ""


def _queues(lim, keep: str) -> list[dict]:
    """The queues you may send a job without a GPU to (a run's jobs ask for none), and the biggest job each takes with
    each priority: {"name", "sizes": {qos: [cores, GB]}}, "" for no priority."""
    names = [p for p in lim.partitions if lim.yours(p) and p not in lim.gpu_only]
    if keep and keep not in names:
        names.append(keep)
    return [{"name": p, "sizes": {q: list(lim.biggest(p, q)) for q in ("", *lim.usable_qos(p))}} for p in names]


def _accounts(lim, queues: list[str], hidden: list[str], keep: str) -> list[dict]:
    names = [a for a in lim.account_qos if a not in groups.NO_JOBS and (a not in hidden or a == keep)]
    if keep and keep not in names:
        names.append(keep)
    return [{"name": a, "qos": {p: lim.qos_choices(p, a) for p in queues},
             "default_qos": {p: default_qos(lim, p, a) for p in queues}, "ended": groups.ended(a)} for a in names]


def row(s, here: str, folder: str, home: str, pick: dict | None, hidden: str, use: bool) -> dict:
    """One cluster in the window. s: its session (.cfg, .limits, .connected). What Slurm allows comes from the
    limits read at its last sign-in; nothing is guessed where they aren't known."""
    cid = s.cfg.id
    pick = pick or {}
    lim = getattr(s, "limits", None)
    profile = s.cfg.profile
    out = {"id": cid, "name": s.cfg.name, "connected": bool(getattr(s, "connected", False)), "here": cid == here,
           "use": use or cid == here, "rank": pick.get("rank") or 0,
           "folder": folder if cid == here else (pick.get("folder") or folder_on(cid, here, folder, home)),
           "agent": pick.get("agent", ""), "su_cap": pick.get("su_cap"), "jobs": pick.get("jobs") is not False,
           "known": bool(lim and lim.partitions),
           "account": "", "accounts": [], "partition": "", "queues": [], "qos": "", "free_qos": []}
    if not out["known"]:
        out.update({k: pick.get(k, "") for k in ("partition", "account", "qos")})
        return out
    part = pick.get("partition") or ""
    if part not in lim.partitions:
        part = default_queue(lim, profile)
    hid = groups.hidden(hidden, cid)
    billed = groups.billed(lim.default_account, lim.account_qos, hid)
    account = pick.get("account") or profile.account or billed
    queues = _queues(lim, part)
    accounts = _accounts(lim, [q["name"] for q in queues], hid, account)
    mine = next((a for a in accounts if a["name"] == account), None)
    qos = pick.get("qos") or ""
    if not qos or (mine and mine["qos"][part] and qos not in mine["qos"][part]):
        qos = default_qos(lim, part, account, settings_qos(profile, part))
    return {**out, "account": account, "accounts": accounts, "partition": part, "queues": queues, "qos": qos,
            "free_qos": sorted(q for q, f in lim.usage_factor.items() if f == 0)}


def rows(sessions: dict, here: str, folder: str, home: str, hidden: str, path: Path | None = None) -> list[dict]:
    """Every cluster HPC Hub knows, the picked ones first in their order, then the others as listed. With nothing
    picked yet, the connected ones are ticked (and always the chat's own: the project is there)."""
    saved = {p["id"]: p for p in load(here, folder, path)}
    out = [row(s, here, folder, home, saved.get(cid), hidden, cid in saved if saved else bool(s.connected))
           for cid, s in sessions.items()]
    order = {cid: n for n, cid in enumerate(sessions)}
    out.sort(key=lambda r: (0, saved[r["id"]]["rank"]) if r["id"] in saved else (1, order[r["id"]]))
    for n, r in enumerate(out, 1):
        r["rank"] = n
    if not any(r["agent"] and r["use"] for r in out):  # none picked yet: where the chat is
        for r in out:
            r["agent"] = "claude" if r["here"] else ""
    return out


def su_left(accounts: list[dict]) -> dict[str, dict]:
    """The SUs of each group (compute/usage/accounts.py): {"abc123": {"left", "cap", "used", "period"}}. cap 0: it
    has no limit there (Yale bills them instead), so used is what it used in period ("FY27"; "" for all time)."""
    return {a["account"]: {"left": max(int(a.get("quota") or 0) - int(a["used"]), 0), "cap": int(a.get("quota") or 0),
                           "used": int(a["used"]), "period": a.get("period") or ""} for a in accounts}
