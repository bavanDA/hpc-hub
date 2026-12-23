"""The weekly scratch check, a scheduled job on the cluster, and the alerts worked out between checks."""

import subprocess
import time as clock  # set_reminders has a time parameter

from ...agents import schedules
from ...backup import remind
from ...connect.session import say
from ...core.ssh import SshError
from ...core.text import t
from ..hub import hub
from ..server import method
from .backup import _scratch_policy, latest_summaries, weekly_check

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


def _weekly_checks() -> dict[str, dict]:
    """The newest weekly check of each connected cluster. One that can't be asked now is asked the next time."""
    out = {}
    for cluster, s in list(hub().sessions.items()):
        if not s.connected:
            continue
        try:
            if found := weekly_check(cluster):
                out[cluster] = found
        except (OSError, SshError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
            say(s, f"Backup: could not read the weekly check: {e}")
    return out


@method("backup.alerts", slow=True)
def alerts() -> list[dict]:
    """What goes within a week, from the newest summary of each cluster and today's date; and of each weekly check
    whether it saw all of scratch (kind weekly, without a text when it did). The app tells the same thing once."""
    now = clock.time()
    checks = _weekly_checks()
    out = []
    for cluster, data in latest_summaries().items():
        a = remind.alert(data, now)
        if a:
            title, text = remind.message(_name(cluster), a)
            out.append({"cluster": cluster, **a, "kind": "at_risk", "scan": data.get("id", ""),
                        "title": title, "text": text})
    return out + [{"cluster": c, "kind": "weekly", "scan": check["id"], **remind.weekly(_name(c), check)}
                  for c, check in checks.items()]
