"""The weekly scratch check, a scheduled job on the cluster, and the alerts worked out between checks."""

import subprocess
import threading
import time as clock  # set_reminders has a time parameter

from ...agents import schedules
from ...backup import copy, remind
from ...connect.session import say
from ...core import applog
from ...core.ssh import SshError
from ...core.text import t
from ..hub import hub
from ..server import method
from .backup import Weekly, _scratch_policy, latest_summaries, weekly_check

HORIZON_DAYS = 14


def _reminder(cluster: str) -> schedules.Status | None:
    found = schedules.list_schedules(hub().connected(cluster).ssh)
    return next((st for st in found if st.schedule.name == remind.NAME), None)


@method("backup.reminders", slurm=True)
def reminders(cluster: str) -> dict:
    st = _reminder(cluster)
    if st is None:
        return {"enabled": False, "days": remind.DEFAULT_DAYS, "time": remind.DEFAULT_TIME,
                "horizon_days": HORIZON_DAYS}
    return {"enabled": st.schedule.enabled, "days": st.schedule.days, "time": st.schedule.time,
            "horizon_days": remind.options(st.schedule).get("horizon", HORIZON_DAYS), "next": st.start}


@method("backup.set_reminders", slurm=True)
def set_reminders(cluster: str, enabled: bool, days: list[int] | None = None, time: str = remind.DEFAULT_TIME,
                  horizon_days: int = HORIZON_DAYS) -> dict:
    """Check scratch on these days (1 = Monday) at this time."""
    s = hub().connected(cluster)
    pol, purge = _scratch_policy(cluster)
    sc = remind.schedule(pol["scratch"], purge, s.cfg.id, enabled=bool(enabled), days=days, time=time,
                         horizon=int(horizon_days))
    try:  # the reminder's options (its task) go on stdin, as every schedule's
        schedules.save(s.ssh, sc, s.cfg.claude, s.cfg.profile, t("backend.backup.clusterSaidNo"))
    except ValueError as e:
        said = str(e).strip().splitlines()
        raise RuntimeError(said[-1] if said else t("backend.backup.clusterSaidNo")) from e
    return reminders(cluster)


def _name(cluster: str) -> str:
    try:
        return hub().session(cluster).cfg.name
    except (KeyError, ValueError, RuntimeError):  # quiet: a cluster no longer shown goes by its id
        return cluster


BROKEN = (OSError, SshError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError)
WAIT = 45.0  # seconds for all clusters together: one that doesn't answer is asked again at the next look


def _weekly_checks() -> dict[str, Weekly]:
    """The weekly check of each connected cluster, asked side by side."""
    out: dict[str, Weekly] = {}

    def look(cluster: str, s) -> None:
        try:
            out[cluster] = weekly_check(cluster)
        except BROKEN as e:
            say(s, f"Backup: could not read the weekly check: {type(e).__name__}: {e}")
    threads = [threading.Thread(target=look, args=(c, s), daemon=True)
               for c, s in list(hub().sessions.items()) if s.connected]
    for th in threads:
        th.start()
    until = clock.monotonic() + WAIT
    for th in threads:
        th.join(max(until - clock.monotonic(), 0))
    return dict(out)


def _known(owner: str, cluster: str) -> str:
    """The cluster that a check is for, when HPC Hub has it; else the one that it was read on."""
    try:
        hub().session(owner)
        return owner
    except (KeyError, ValueError, RuntimeError):  # quiet: that cluster isn't here, so the other one's name stays
        return cluster


def _newest(found: list[tuple[str, str, dict]]) -> dict[str, tuple[str, dict]]:
    """owner -> (the cluster it was read on, what was read), from (owner, cluster, that): its newest one."""
    out: dict[str, tuple[str, dict]] = {}
    for owner, cluster, data in found:
        if owner not in out or str(data.get("id", "")) > str(out[owner][1].get("id", "")):
            out[owner] = (cluster, data)
    return out


def _not_copied(cluster: str, data: dict) -> dict:
    """The summary data with only the deadlines of files that the last copy, from this check or a newer one, left out
    of its plan. All of them when it didn't end well, or when what it left out isn't known."""
    scan_id = str(data.get("id", ""))
    ssh = hub().connected(cluster).ssh

    def said(command: str) -> str:
        res = ssh.run(command, timeout=30)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or f"exit code {res.returncode}")
        return res.stdout
    try:
        last = copy.parse_last(said(copy.last_command()))
        if not last or last["copy_id"] < scan_id or last["progress"]["state"] != "done":
            return data
        r = last["result"]
        if not r["verified"] or any(r[k] for k in ("mismatches", "busy_count", "failed_count", "differ_count")):
            return data
        plan = said(copy.plan_command(last["copy_id"]))
        if copy.took_all(plan, int(data.get("horizon_days", HORIZON_DAYS))):
            return {**data, "deadlines": []}
        left = copy.left_out(plan) if last["copy_id"] == scan_id else None
        return data if left is None else {**data, "deadlines": left}
    except BROKEN as e:  # then what is at risk is told
        applog.note(f"backup: could not read the last copy: {type(e).__name__}: {e}")
        return data


def _at_risk(owner: str, cluster: str, data: dict, now: float, lasts: int) -> list[dict]:
    if now - data.get("started", now) > lasts:  # by now other files are there, and the timer has taken some
        return []
    a = remind.alert(data, now) and remind.alert(_not_copied(cluster, data), now)
    if not a:
        return []
    title, text = remind.message(_name(owner), a)
    return [{"cluster": owner, **a, "kind": "at_risk", "scan": data.get("id", ""), "title": title, "text": text}]


def _of_weekly(owner: str, w: Weekly, now: float) -> list[dict]:
    """What a fresh weekly check didn't see; or that it is on and doesn't run."""
    if w.since and now - max(w.since, w.began) > w.lasts:
        return [{"cluster": owner, "kind": "weekly", "scan": w.scan, "unseen": "late", "last": w.began, "places": [],
                 "count": 0, "files": 0, "title": t("backend.backup.weeklyTitle", cluster=_name(owner)), "text": ""}]
    if not w.check or now - w.check["began"] > w.lasts:
        return []
    return [{"cluster": owner, "kind": "weekly", "scan": w.check["id"], **remind.weekly(_name(owner), w.check)}]


@method("backup.alerts", slow=True)
def alerts() -> list[dict]:
    """What goes within a week, from the newest summary of each cluster and today's date, unless that one is old or
    all of it was copied; and of each weekly check whether it saw all of scratch (kind weekly, without a text when it
    did) or when it last ran (unseen late), when it should have run since. The app tells the same thing once."""
    now = clock.time()
    checks = _weekly_checks()
    weekly: dict[str, Weekly] = {}
    for cluster, w in checks.items():
        owner = _known(w.cluster, cluster)
        if owner not in weekly or w.scan > weekly[owner].scan:
            weekly[owner] = w
    out = []
    found = [(_known(str(d.get("cluster") or c), c), c, d) for c, d in latest_summaries().items()]
    for owner, (cluster, data) in _newest(found).items():
        lasts = weekly[owner].lasts if owner in weekly else remind.lasts(remind.DEFAULT_DAYS)
        try:
            out += _at_risk(owner, cluster, data, now, lasts)
        except BROKEN as e:
            applog.note(f"backup: what the check {data.get('id')} found can't be read: {type(e).__name__}: {e}")
    for owner, w in weekly.items():
        try:
            out += _of_weekly(owner, w, now)
        except BROKEN as e:
            applog.note(f"backup: what the weekly check {w.scan} saw can't be read: {type(e).__name__}: {e}")
    return out
