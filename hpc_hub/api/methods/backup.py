"""The backup agent's scan: scratch's purge rule and space, then a Slurm job that finds what the timer is about to
delete. Its files live in ~/.hpc-hub/backup/<id>/ on the cluster, so it goes on with the app closed."""

import json
import subprocess
import threading
from collections.abc import Callable
from dataclasses import asdict

from ...agents import catalog
from ...backup import agent as backup_agent
from ...backup import policy, scan
from ...backup.model import Destination
from ...compute import limits
from ...compute.usage import storage as quotas
from ...connect.session import say
from ...core.text import t
from ...files import remote_fs
from ..hub import hub
from ..server import method

_summaries: dict[str, dict] = {}  # cluster -> the newest summary fetched, for alerts without a new scan
_lock = threading.Lock()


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
    return hub().connected(cluster).ssh.run(scan.fetch_command(scan.check_id(scan_id), name), timeout=120).stdout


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
    return scan.parse_list(_run(hub().connected(cluster).ssh, scan.list_command(int(limit))))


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
    data["scratch_fill_pct"] = fill if isinstance(fill, (int, float)) and not isinstance(fill, bool) else 0
    data["destinations"] = part(pol, "destinations", list, [])
    with _lock:
        _summaries[cluster] = data
    return data


def latest_summaries() -> dict[str, dict]:
    with _lock:
        return dict(_summaries)


def _cached_summary(cluster: str, scan_id: str) -> dict:
    with _lock:
        data = _summaries.get(cluster)
    return data if data and data.get("id") == scan_id else _summary(cluster, scan_id)


@method("backup.summary", slurm=True)
def summary(cluster: str, id: str) -> dict:
    return _summary(cluster, id)
