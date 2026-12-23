"""The backup's trial run and copy, as Slurm jobs. A copy needs a trial run of the same plan, and a plan that
does not fit is refused."""

import time
from dataclasses import asdict

from ...backup import copy, plan, scan
from ...core import noted
from ...core.text import t
from ..hub import hub
from ..server import method
from .backup import _cached_summary, _fetch, _fetch_json, _job_id, _run, unseen
from .backup_plan import made_plan

ASK_EVERY = 10  # seconds between two questions to Slurm about one copy
_asked: dict[tuple[str, str], float] = {}  # (cluster, copy) -> when Slurm was asked last
_gone: dict[tuple[str, str], float] = {}  # -> since when Slurm has had its job no more, while no end can be read
clock = time.monotonic


def _job(kind: str, cluster: str, scan_id: str, p: plan.Plan) -> str:
    s = hub().connected(cluster)
    data = _cached_summary(cluster, scan_id)
    to_home = any(r.get("to") == "home" and r.get("keep") for r in p.rules)
    home = next((plan.dest_path(d["path"]) for d in data.get("destinations", [])
                 if d.get("kind") == "home" or not d.get("kind") and d.get("label") == "Home"), "")
    return copy.script(kind, scan_id, data.get("scratch", ""), p.dest, home if to_home else "", p.hash,
                       s.cfg.profile, cluster_id=s.cfg.id, hardlinks=bool(data.get("hardlinks")),
                       total_bytes=p.bytes, unseen=unseen(data, p.scope), unread=data.get("unread_count", 0))


@method("backup.dry_run", slurm=True)
def dry_run(cluster: str, id: str) -> dict:
    """The exact files and bytes, and what would be replaced. Nothing is copied."""
    ssh = hub().connected(cluster).ssh
    p = made_plan(cluster, id)
    out = _run(ssh, copy.start_command(id, "dry", _job("dry", cluster, id, p), plan.rules_json(p)))
    return {"job_id": _job_id(out)}


@method("backup.start", slurm=True)
def start(cluster: str, id: str, confirm: str) -> dict:
    """Copy the plan the trial run checked. confirm: that plan's hash, as the app showed it."""
    hub().connected(cluster)
    p = made_plan(cluster, id)
    if confirm != p.hash:
        raise RuntimeError(t("backend.backup.planChanged"))
    if p.space and not p.space.fits:
        raise RuntimeError(p.space.warn or t("backend.backup.doesNotFit"))
    if _fetch_json(cluster, id, "dry.json").get("hash") != p.hash:
        raise RuntimeError(t("backend.backup.tryFirst"))
    out = _run(hub().connected(cluster).ssh, copy.start_command(id, "copy", _job("copy", cluster, id, p)))
    _asked.pop((cluster, id), None)
    _gone.pop((cluster, id), None)
    return {"copy_id": id, "job_id": _job_id(out)}


@method("backup.progress", slurm=True)
def progress(cluster: str, copy_id: str) -> dict:
    """How far it is. A copy whose job was killed can't write its end: it comes as failed once Slurm has had the job no
    more for a while, each time it was asked."""
    ssh, key, now = hub().connected(cluster).ssh, (cluster, copy_id), clock()
    ask = key not in _asked or now - _asked[key] >= ASK_EVERY
    out = _run(ssh, copy.progress_command(scan.check_id(copy_id), ask))
    p = copy.parse_progress(out)
    if ask:
        _asked[key] = now
        if copy.is_gone(out):
            _gone.setdefault(key, now)
        else:
            _gone.pop(key, None)
    if p.state not in copy.ENDS and key in _gone and now - _gone[key] >= copy.SETTLE:
        p = copy.no_word()
    return asdict(p)


@method("backup.result", slurm=True)
def result(cluster: str, copy_id: str) -> dict:
    return asdict(copy.parse_result(_fetch(cluster, copy_id, "result.json")))


@method("backup.last_copy", slurm=True)
def last_copy(cluster: str) -> dict:
    """The copy that started last: how it ended, or that it runs, whichever check it was of and whatever ran since; {}
    when there was none."""
    return copy.parse_last(_run(hub().connected(cluster).ssh, copy.last_command()))


@method("backup.cancel", slow=True, slurm=True)
def cancel(cluster: str, id: str) -> dict:
    """Stop the scan, trial run or copy. Files already copied stay in project. A scan that ran on a node outside a
    job of its own is stopped there; when it can't be, the error says so and what became of it."""
    ssh = hub().connected(cluster).ssh
    res = ssh.run(copy.cancel_command(scan.check_id(id)), timeout=60)
    if f"hh={scan.UNASKED}" in res.stdout.split():
        raise RuntimeError(t("backend.backup.stopNotAsked"))
    got = noted.ask(ssh, scan.cancel_command(id), timeout=60)
    if not got.word:
        raise RuntimeError(t("backend.backup.clusterSaidNo"))
    if got.word == scan.UNASKED:
        raise RuntimeError(t("backend.backup.stopNotAsked"))
    if got.word == scan.NO_NUMBER:
        raise RuntimeError(t("backend.backup.weeklyNoNumber", name=scan.WEEKLY))
    if got.word == noted.RUNNING:
        raise RuntimeError(t("backend.backup.scanStillRuns"))
    if got.word == noted.OLD:
        ssh.run(scan.give_up_command(id), timeout=60)
        raise RuntimeError(t("backend.backup.scanUnknown", minutes=scan.SCAN_MINUTES))
    if got.unreachable:
        there = ssh.on_login(noted.job_there_command(got.host), timeout=60).stdout.strip()
        if there != "jobs=":  # your job is still there, or Slurm didn't say: it may run on, so it stays a running scan
            raise RuntimeError(t("backend.backup.scanElsewhere", node=got.host))
        ssh.run(scan.give_up_command(id), timeout=60)
        raise RuntimeError(t("backend.backup.scanNodeGone", node=got.host))
    return {}
