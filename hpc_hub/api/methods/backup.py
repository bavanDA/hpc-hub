"""The backup agent's scan: scratch's purge rule and space, then a Slurm job that finds what the timer is about to
delete. Its files live in ~/.hpc-hub/backup/<id>/ on the cluster, so it goes on with the app closed."""

import json
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass

from ...agents import catalog
from ...backup import agent as backup_agent
from ...backup import policy, remind, scan, summarize
from ...backup.model import Destination
from ...compute import limits
from ...compute.usage import storage as quotas
from ...connect.session import say
from ...core.text import t
from ...files import remote_fs
from ..hub import hub
from ..server import method

_summaries: dict[str, dict] = {}  # cluster -> the newest summary fetched, for alerts without a new scan
_weekly: dict[str, dict] = {}  # cluster -> what its newest weekly check found, as the job wrote it
_lock = threading.Lock()
ASK_EVERY = 30  # seconds between two questions to Slurm about the scans that run
SETTLE = 60  # seconds in which Slurm may not list a new job yet, or another machine not show what a job wrote last
_asked: dict[str, float] = {}  # cluster -> when Slurm was asked last
_gone: dict[tuple[str, str], float] = {}  # (cluster, scan) -> since when Slurm has had its job no more, with no end
clock = time.monotonic


def _run(ssh, command: str, timeout: int = 120) -> str:
    return _said(ssh.run(command, timeout=timeout))


def _said(res: subprocess.CompletedProcess) -> str:
    if res.returncode != 0:
        said = (res.stderr or res.stdout).strip()
        raise RuntimeError(said.splitlines()[-1] if said else t("backend.backup.clusterSaidNo"))
    return res.stdout


def _job_id(out: str) -> str:
    """sbatch --parsable prints "id" or "id;cluster" as its last line."""
    return out.strip().splitlines()[-1].split(";")[0] if out.strip() else ""


def _fetch(cluster: str, scan_id: str, name: str) -> str:
    res = hub().connected(cluster).ssh.run(scan.fetch_command(scan.check_id(scan_id), name), timeout=120)
    if res.returncode == 255:  # ssh's own: the connection broke, which doesn't mean that there is no such file
        raise RuntimeError(res.stderr.strip() or t("backend.backup.clusterSaidNo"))
    return res.stdout


def _fetch_json(cluster: str, scan_id: str, name: str) -> dict:
    text = _fetch(cluster, scan_id, name)
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as e:  # shown as empty: the log says it wasn't
        s = hub().sessions.get(cluster)
        if s:
            say(s, f"Backup: {name} of scan {scan_id} couldn't be read: {e}")
        data = {}
    return data if isinstance(data, dict) else {}


def _row_for(rows: list[quotas.Storage], kind: str) -> quotas.Storage | None:
    for r in rows:
        if r.kind == kind:
            return r
    return None


def _destination(p: remote_fs.Place, r: quotas.Storage | None) -> Destination:
    used, quota = (float(r.used), float(r.quota)) if r else (0.0, 0.0)
    return Destination(path=p.path, label=p.label, kind=p.kind, used_gb=used, quota_gb=quota,
                       free_gb=max(quota - used, 0.0) if quota else 0.0,
                       files=r.files if r else 0, file_limit=r.file_limit if r else 0,
                       shared_with=len(r.people) if r else 0, backed_up=bool(r and r.backup == "Yes"))


def _policy(cluster: str) -> dict:
    """Scratch, the purge rule and where copies can go, with their space."""
    s = hub().connected(cluster)
    rows, _ = quotas.storage(s.ssh, s.cfg.profile.account)
    found = remote_fs.storage(remote_fs.places(s.ssh))
    scratch_row = _row_for(rows, "scratch")
    purge = policy.resolve(s.cfg.id)
    if scratch_row and scratch_row.purged:
        purge.days, purge.from_cluster = scratch_row.purged, True
    scratch = next((p.path for p in found if p.kind == "scratch"), "")
    dests = [_destination(p, _row_for(rows, p.kind)) for p in found if p.kind in ("project", "home")]
    fill = int(100 * scratch_row.used / scratch_row.quota) if scratch_row and scratch_row.quota else 0
    return {"scratch": scratch, "destinations": [asdict(d) for d in dests], "purge": asdict(purge),
            "scratch_fill_pct": fill, "files_in_scratch": scratch_row.files if scratch_row else 0,
            "no_tricks": t("backend.backup.noTricks")}


def _scratch_policy(cluster: str) -> tuple[dict, policy.Purge]:
    pol = _policy(cluster)
    if not pol["scratch"]:
        raise RuntimeError(t("backend.backup.noScratch", cluster=hub().connected(cluster).cfg.name))
    return pol, policy.Purge(**pol["purge"])


@method("backup.policy", slurm=True)
def get_policy(cluster: str) -> dict:
    return _policy(cluster)


def _node_with_time(s) -> str:
    """The node of the running job, if it has time for a whole scan; "" when the scan needs a job of its own."""
    if not s.allocation:
        return ""
    left = s.ssh.run(f"squeue -h -j {int(s.allocation.job_id)} -o %L", timeout=30).stdout.strip()
    if not left:
        return ""
    minutes = limits.minutes(left)
    return s.allocation.node if minutes is None or minutes >= scan.SCAN_MINUTES else ""


@method("backup.scan", slow=True, slurm=True)
def start_scan(cluster: str, horizon_days: int = 14, group: bool = False, agent: str = "") -> dict:
    """Start a scan job; answers its id and job id. agent: also let that agent sort the folders."""
    s = hub().connected(cluster)
    pol, purge = _scratch_policy(cluster)
    cmd = ""
    if agent:
        if agent not in catalog.BY_ID:
            raise ValueError(t("backend.backup.noAgent", agent=agent))
        cmd = backup_agent.agent_command(catalog.BY_ID[agent], getattr(s.cfg, agent))
    scan_id = scan.new_id()
    job = scan.script(scan_id, pol["scratch"], purge, int(horizon_days), scan.job_profile(s.cfg.profile, s.cfg.id),
                      group=bool(group), expected=pol["files_in_scratch"], agent_cmd=cmd)
    meta = {"id": scan_id, "cluster": s.cfg.id, "scratch": pol["scratch"], "horizon": int(horizon_days),
            "group": bool(group), "agent": agent, "policy": pol}
    node = _node_with_time(s)
    if node:
        res = _start(lambda: s.ssh.once_on_host(node, scan.start_command(scan_id, meta, job, on_node=True), 60))
        if res is not None and res.returncode == 0:
            return {"id": scan_id, "job_id": s.allocation.job_id}
    # nothing of it runs on the node: a job of its own
    res = _start(lambda: s.ssh.run(scan.start_command(scan_id, meta, job), timeout=120))
    return {"id": scan_id, "job_id": _job_id(_said(res))}


def _start(ask: Callable[[], subprocess.CompletedProcess | None]) -> subprocess.CompletedProcess | None:
    """What ask, which starts a scan, says; an error when no answer came: it may run, so it isn't started again."""
    try:
        res = ask()
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(t("backend.backup.maybeStarted")) from e
    if res is not None and res.returncode == 255 and " broke: " in res.stderr:
        raise RuntimeError(t("backend.backup.maybeStarted"))
    return res


@method("backup.scans", slurm=True)
def scans(cluster: str, limit: int = 10) -> list[dict]:
    return _listed(cluster, int(limit))


def _listed(cluster: str, limit: int = 10) -> list[dict]:
    ask = _may_ask(cluster)
    rows = scan.parse_list(_run(hub().connected(cluster).ssh, scan.list_command(limit, ask)))
    return [{k: v for k, v in row.items() if k not in ("began", "by_you")} for row in _ended(cluster, rows, ask)]


def _may_ask(cluster: str) -> bool:
    """Whether to ask Slurm again about the scans that run."""
    now = clock()
    with _lock:
        ask = cluster not in _asked or now - _asked[cluster] >= ASK_EVERY
        if ask:
            _asked[cluster] = now
    return ask


def _ended(cluster: str, rows: list[dict], ask: bool) -> list[dict]:
    """These scans. One whose job was killed can't write its end: it comes as failed once Slurm has had the job no more
    for a while, each time it was asked."""
    now = clock()
    out = []
    for row in rows:
        gone, key = row.pop("gone"), (cluster, str(row.get("id", "")))
        with _lock:
            if gone:
                _gone.setdefault(key, now)
            elif ask or row["state"] not in scan.RUNNING:
                _gone.pop(key, None)
            since = _gone.get(key)
        out.append(scan.no_word(row) if since is not None and now - since >= SETTLE else row)
    return out


def _seen_by_an_older(cluster: str, scan_id: str, data: dict, pol: dict) -> dict:
    """What a scan of an earlier version didn't see of scratch. It noted find's exit code and errors, but not those of
    lfs find, which it used where scratch has very many files; and it found nothing where scratch is a link."""
    code = _fetch(cluster, scan_id, "find.rc").strip()
    said = _fetch(cluster, scan_id, "find.err").encode("utf-8", "surrogateescape").split(b"\n")[:-1]
    unseen, unread, count = summarize.judge(code, said, str(data.get("scratch", "")))
    many = pol.get("files_in_scratch", 0)
    if not data.get("files") or isinstance(many, int) and many > scan.LFS_CANDIDATES:
        unseen = unseen or "stopped"
    return {"unseen": unseen, "partial": bool(unseen), "unread": unread, "unread_count": count}


def unseen(data: dict, scope: str) -> str:
    """model.Result's unseen for a copy of this scope from the scan's summary."""
    return data.get("unseen") or ("old" if scope == "everything" and data.get("old_only") else "")


def _summary(cluster: str, scan_id: str) -> dict:
    text = _fetch(cluster, scan_id, "summary.json")
    if not text.strip():
        raise RuntimeError(t("backend.backup.noResultsYet"))
    try:
        data = json.loads(text)
    except ValueError as e:
        raise RuntimeError(t("backend.backup.summaryUnreadable", error=str(e))) from e
    if not isinstance(data, dict):  # summary.json comes from the cluster: a cut-off job, another version, a hand edit
        raise RuntimeError(t("backend.backup.summaryUnreadable", error=f"a {type(data).__name__}, not an object"))
    if not isinstance(data.get("purge", {}), dict):
        raise RuntimeError(t("backend.backup.summaryUnreadable", error="its purge rule is not an object"))
    meta = next((m for m in scans(cluster, 50) if isinstance(m, dict) and m.get("id") == scan_id), {})
    pol = meta.get("policy")
    if not isinstance(pol, dict) or not pol:  # a scheduled check saved no policy (or one of another shape): ask now
        pol = _policy(cluster)

    def part(d: dict, key: str, kind: type, empty):
        return d.get(key) if isinstance(d.get(key), kind) else empty
    data["purge"] = {**part(data, "purge", dict, {}), **part(pol, "purge", dict, {})}
    fill = pol.get("scratch_fill_pct", 0)
    data["cluster"] = str(meta.get("cluster") or cluster)
    data["scratch_fill_pct"] = fill if isinstance(fill, (int, float)) and not isinstance(fill, bool) else 0
    data["destinations"] = part(pol, "destinations", list, [])
    if "unseen" not in data:
        data.update(_seen_by_an_older(cluster, scan_id, data, pol))
    with _lock:
        _summaries[cluster] = data
    return data


def latest_summaries() -> dict[str, dict]:
    """The newest summary known of each cluster: one that a page showed, or that of a weekly check."""
    with _lock:
        out = dict(_summaries)
        for cluster, data in _weekly.items():
            if str(data.get("id", "")) > str(out.get(cluster, {}).get("id", "")):  # an id begins with its time
                out[cluster] = data
        return out


@dataclass
class Weekly:
    """What is known of a cluster's weekly check."""
    cluster: str  # the one it is for: two clusters can have one home folder
    since: int  # when it was switched on, 0 when it is off
    lasts: int  # for how many seconds one is the newest there should be
    scan: str = ""  # its newest run, and when that began
    began: int = 0
    # its newest run that ended, not by your Stop: {id, state, began} and, when it is done, what it found
    check: dict | None = None


def weekly_check(cluster: str) -> Weekly:
    s = hub().connected(cluster)
    ask = _may_ask(cluster)
    since, days, owner, runs = remind.parse_look(_run(s.ssh, remind.look_command(ask), timeout=30))
    rows = [r for r in _ended(cluster, scan.parse_list(runs), ask) if scan.ID.match(str(r.get("id", "")))]
    out = Weekly(owner or cluster, since, remind.lasts(days))
    if not rows:
        return out
    out.cluster = str(rows[0].get("cluster") or out.cluster)
    out.scan, out.began = rows[0]["id"], rows[0]["began"]
    row = next((r for r in rows if r["state"] not in scan.RUNNING and not r["by_you"]), None)
    if row is None:
        return out
    scan_id = row["id"]
    out.check = {"id": scan_id, "state": row["state"], "began": row["began"]}
    if row["state"] != "done":
        return out
    with _lock:
        data = _weekly.get(cluster)  # each is fetched once
    if not data or data.get("id") != scan_id:
        data = _fetch_json(cluster, scan_id, "summary.json")
        if not data or not isinstance(data.get("purge", {}), dict):
            say(s, f"Backup: the weekly check {scan_id} is done, but what it found is missing or can't be read")
            out.check = None
            return out
        if "unseen" not in data:
            data.update(_seen_by_an_older(cluster, scan_id, data, {}))
        data.update(id=scan_id, cluster=out.cluster)
        with _lock:
            _weekly[cluster] = data
    out.check = {**data, **out.check}
    return out


def _cached_summary(cluster: str, scan_id: str) -> dict:
    with _lock:
        data = _summaries.get(cluster)
    return data if data and data.get("id") == scan_id else _summary(cluster, scan_id)


@method("backup.summary", slurm=True)
def summary(cluster: str, id: str) -> dict:
    return _summary(cluster, id)
