import posixpath
import re
import subprocess
import time
from dataclasses import asdict

from ...agents import notes, permissions, schedules
from ...agents.catalog import AGENTS, BY_ID
from ...agents.schedules import PRESETS, Schedule, Status
from ...connect.session import ClusterSession
from ...core import applog
from ...core.text import t
from ..hub import hub
from ..server import method

TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MAX_MINUTES = 99 * 1440
LOG_TAIL = 200_000  # bytes of the newest answer


def _json(st: Status) -> dict:
    sc = st.schedule
    agent = BY_ID.get(sc.agent, AGENTS[0])
    return {**asdict(sc), "compute": sc.compute if isinstance(sc.compute, dict) else {}, "agent_name": agent.name,
            "when": sc.when, "job_id": st.job_id, "state": st.state, "start": st.start, "last_run": st.last_run,
            "last_log": st.last_log, "problem": st.problem}


def _profile_json(p) -> dict:
    return {k: v for k, v in asdict(p).items() if k != "extra_args"}


def _run(s: ClusterSession, command: str, failed: str) -> str:
    res = s.ssh.run(command, timeout=60)
    if res.returncode != 0:
        raise ValueError(res.stderr.strip() or failed)
    return res.stdout.strip()


def _find(s: ClusterSession, name: str) -> Status:
    st = next((x for x in schedules.list_schedules(s.ssh) if x.schedule.name == name), None)
    if not st:
        raise ValueError(t("backend.schedules.noSchedule", name=name, cluster=s.cfg.name))
    return st


def _queue(s: ClusterSession, sc: Schedule) -> None:
    notes.prepare(s.ssh)  # a scheduled agent may submit jobs too
    if sc.agent == "claude":  # it runs with nobody watching: an older HPC Hub's broad list narrowed
        permissions.migrate_quietly(s.ssh)
    schedules.save(s.ssh, sc, getattr(s.cfg, sc.agent), s.cfg.profile, t("backend.schedules.notSaved", name=sc.name))


RETRY = 600  # seconds before a schedule that couldn't be saved again is tried again
_failed: dict[tuple[str, str], tuple[float, str]] = {}  # (cluster, schedule): when, and why


def _renew(s: ClusterSession, found: list[Status]) -> bool:
    """A schedule an older HPC Hub saved keeps queueing its old script, without the checks before the agent starts: it
    is saved again as it is (its waiting job is queued anew). True when any was. One that couldn't be keeps its old
    script and waiting job, says why on the tab, and is tried again later."""
    done = False
    for st in found:
        key = (s.cfg.id, st.schedule.name)
        if not st.old or st.schedule.agent not in BY_ID:
            _failed.pop(key, None)
            continue
        failed = _failed.get(key)  # once: another list may take it away meanwhile
        if not failed or time.monotonic() - failed[0] > RETRY:
            try:
                _queue(s, st.schedule)
                _failed.pop(key, None)
                done = True
                continue
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
                why = str(e).strip().splitlines() or ["?"]
                failed = _failed[key] = (time.monotonic(), why[-1][:200])
                applog.note(f"Schedules: {st.schedule.name} still has an older HPC Hub's script; it couldn't be saved "
                            f"again: {e}")
        st.problem = failed[1]
    return done


def clean(raw: dict) -> Schedule:
    """A schedule from the UI, checked, or ValueError saying what to fix."""
    name = schedules.slug(str(raw.get("name", "")))
    task = str(raw.get("task", "")).strip()
    at = str(raw.get("time", "")).strip()
    agent = str(raw.get("agent", "claude"))
    if agent not in BY_ID:
        raise ValueError(t("backend.agents.noAgent", agent=agent))
    if not task:
        raise ValueError(t("backend.schedules.writeTask"))
    if not TIME_RE.fullmatch(at):
        raise ValueError(t("backend.schedules.timeFormat"))
    days = raw.get("days") or []
    if not isinstance(days, list) or any(isinstance(d, bool) or d not in range(1, 8) for d in days):
        raise ValueError(t("backend.schedules.days"))
    days = sorted(set(days))
    minutes = raw.get("minutes", 120)
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= MAX_MINUTES:
        raise ValueError(t("backend.schedules.atLeastMinute"))
    compute = raw.get("compute") or {}
    if not isinstance(compute, dict):
        raise ValueError(t("backend.schedules.computeShape"))
    keys = schedules.COMPUTE_INTS + schedules.COMPUTE_TEXT
    sc = Schedule(name, agent, str(raw.get("folder", "")).strip() or "~", task, at, [] if len(days) == 7 else days,
                  minutes, bool(raw.get("enabled", True)), {k: v for k, v in compute.items() if k in keys})
    return sc


@method("schedules.options", slurm=True)
def options(cluster: str) -> dict:
    """What the edit dialog offers: agents, ready-made tasks, the default folder and the cluster's node settings."""
    cfg = hub().session(cluster).cfg
    return {"agents": [{"id": a.id, "name": a.name} for a in AGENTS],
            "presets": [{"id": role, "label": t(f"backend.schedules.preset.{role}"), "role": role, "task": text}
                        for role, text in PRESETS],
            "days": [t(f"backend.schedules.day.{day}") for day in schedules.DAY_KEYS],
            "folder": cfg.claude.workdir or "~", "profile": _profile_json(cfg.profile),
            "root": f"~/{schedules.ROOT}"}


@method("schedules.list", slurm=True)
def list_schedules(cluster: str) -> list[dict]:
    """Every schedule on the cluster with its queued job and newest answer."""
    s = hub().connected(cluster)
    found = schedules.list_schedules(s.ssh)
    if _renew(s, found):
        why = {st.schedule.name: st.problem for st in found}
        found = schedules.list_schedules(s.ssh)
        for st in found:
            st.problem = why.get(st.schedule.name, "")
    return [_json(st) for st in found]


@method("schedules.save", slurm=True)
def save(cluster: str, schedule: dict, old_name: str = "") -> list[dict]:
    """Write the schedule and queue its next run. old_name: the one being edited (renaming removes it)."""
    s = hub().connected(cluster)
    sc = clean(schedule)
    schedules.profile_for(sc, s.cfg.profile)  # bad cores or queue names stop here
    old = schedules.slug(old_name) if old_name else ""
    taken = {st.schedule.name for st in schedules.list_schedules(s.ssh)}
    if sc.name in taken and sc.name != old:
        raise ValueError(t("backend.schedules.exists", name=sc.name))
    if old and old != sc.name and old in taken:
        s.ssh.run(schedules.delete_command(Schedule(old)), timeout=60)
    _queue(s, sc)
    return list_schedules(cluster)


@method("schedules.toggle", slurm=True)
def toggle(cluster: str, name: str, enabled: bool) -> list[dict]:
    """On: queue the next run. Off: cancel the waiting job; it stays saved."""
    s = hub().connected(cluster)
    sc = _find(s, name).schedule
    sc.enabled = bool(enabled)
    _queue(s, sc)
    return list_schedules(cluster)


@method("schedules.run_now", slurm=True)
def run_now(cluster: str, name: str) -> dict:
    """One extra run right now, which does not queue another."""
    s = hub().connected(cluster)
    _find(s, name)
    return {"job": _run(s, schedules.run_now_command(name), t("backend.schedules.notStarted", name=name))}


@method("schedules.delete", slurm=True)
def delete(cluster: str, name: str) -> None:
    """Stop it and remove its task and logs from the cluster."""
    s = hub().connected(cluster)
    s.ssh.run(schedules.delete_command(_find(s, name).schedule), timeout=60)


@method("schedules.log", slurm=True)
def log(cluster: str, name: str) -> dict:
    """The newest answer of a schedule (its end, when long). Empty path: it has not run yet."""
    s = hub().connected(cluster)
    res = s.ssh.run(f'd={schedules.folder_of(schedules.slug(name))}; {schedules.NEWEST}; [ -n "$f" ] || exit 0; '
                    f'echo "$f"; tail -c {LOG_TAIL} "$f"', timeout=60)
    if res.returncode != 0:
        raise ValueError(res.stderr.strip() or t("backend.schedules.logUnread"))
    path, _, text = res.stdout.partition("\n")
    kept = "logs" if posixpath.basename(posixpath.dirname(path)) == "logs" else "runs"  # logs: an older HPC Hub's
    return {"path": path, "text": text, "folder": f"~/{schedules.ROOT}/{schedules.slug(name)}/{kept}"}
