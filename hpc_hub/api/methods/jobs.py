import time
from dataclasses import asdict, fields

from ...compute import gpus, job_size, job_text, jobs, sbatch, slurm
from ...compute.jobs import JobInfo
from ...compute.usage.accounts import account_usage
from ...connect.session import ClusterSession, say
from ...core import applog
from ...core.text import message, t
from ...files import remote_fs
from ...terminals import tmux
from ..hub import hub
from ..server import method

ACTIVE = ("RUNNING", "PENDING", "SUSPENDED", "REQUEUED", "COMPLETING")
CANCELLABLE = ("RUNNING", "PENDING", "SUSPENDED", "REQUEUED")
USAGE_SECONDS = 300  # account totals change slowly
_usage: dict[str, tuple[float, list[dict]]] = {}  # cluster -> (when, accounts)
_usage_said: dict[str, str] = {}  # cluster -> why its totals couldn't be read, as the log said it last


def su_text(j: JobInfo, spent: float | None = None, most: float | None = None) -> str:
    """SU = core hours charged. Free QoS (usage factor 0) costs nothing. spent, most: j.su_spent and j.su_max when
    the caller has them already."""
    if j.factor == 0:
        return t("backend.jobs.free")
    spent = j.su_spent if spent is None else spent
    if j.state in ACTIVE:
        return f"{spent:,.1f} / {j.su_max if most is None else most:,.0f}"
    return f"{spent:,.1f}"


# GPUs in words; estimated_start is added below
FIELDS = tuple(f.name for f in fields(JobInfo) if f.name not in ("tres", "start_time"))


def job_json(j: JobInfo, me: str, cluster_id: str = "") -> dict:
    # each duration parsed once, the SUs worked out once: a busy cluster's "All jobs" has thousands of rows
    ran, limit, pending = jobs.seconds(j.elapsed), jobs.seconds(j.limit), j.state == "PENDING"
    rate = j.su_rate()
    spent, most = rate * ran, rate * limit
    return {**{k: getattr(j, k) for k in FIELDS},  # asdict without its deep copy: every field is a plain value
            "gpu": gpus.amount(j.tres, cluster_id), "from_app": j.from_app,
            "su_spent": round(spent, 2), "su_max": round(most, 2),
            "su": su_text(j, spent, most), "seconds": ran, "limit_seconds": limit,
            "elapsed_text": "" if pending else job_text.duration_text(ran),
            "limit_text": job_text.duration_text(limit) if limit else t("backend.jobs.noLimit"),
            "estimated_start": j.start_time if pending else "",
            "reason": job_text.reason_text(j.where) if pending else "", "qos_shown": job_text.shown_qos(j),
            "cancellable": bool(me) and j.user == me and j.state in CANCELLABLE}


def su_totals(s: ClusterSession) -> list[dict]:
    """Your groups' SU totals on the cluster (account_usage), read again after USAGE_SECONDS."""
    when, got = _usage.get(s.cfg.id, (0.0, []))
    if when and time.monotonic() - when < USAGE_SECONDS:
        return got
    try:
        got = [asdict(a) for a in account_usage(s.ssh)]
        _usage[s.cfg.id] = (time.monotonic(), got)
        _usage_said.pop(s.cfg.id, None)
    except Exception as e:  # noqa: BLE001 - totals are a nice to have; the log says why they're missing, once
        why = f"{type(e).__name__}: {e}"
        if _usage_said.get(s.cfg.id) != why:
            _usage_said[s.cfg.id] = why
            say(s, f"Your groups' SU totals couldn't be read: {why}")
    return got


@method("jobs.list", slurm=True)
def list_jobs(cluster: str, scope: str = jobs.MINE, account: str = "") -> dict:
    """Jobs of one scope (mine, group, history, all), newest first, plus the SU totals of your accounts. account:
    one of your groups (groups) for the group scope; none means all of them."""
    if scope not in jobs.SCOPES:
        raise ValueError(t("backend.jobs.noScope", scope=scope))
    s = hub().connected(cluster)
    try:
        found = jobs.list_jobs(s.ssh, scope, account=account.strip(), per_su=s.cfg.billing_per_su)
    except Exception:
        try:
            lost = not s.healthy()  # the link died, not Slurm: let the cluster card say so
        except Exception:  # noqa: BLE001 # quiet: can't tell, so not marked lost; the first error goes to the UI
            lost = False
        if lost:
            s.mark_lost()
        raise
    me = s.ssh.username
    lim = getattr(s, "limits", None)
    groups = sorted(lim.account_qos) if lim else []
    return {"jobs": [job_json(j, me, s.cfg.id) for j in found], "user": me, "accounts": su_totals(s), "groups": groups,
            "app_job": s.allocation.job_id if s.allocation else ""}


@method("jobs.details", slurm=True)
def details(cluster: str, job_id: str) -> dict:
    """scontrol (or sacct for finished jobs): grouped fields, and the whole text for "All fields". A finished job
    also says what it used of what it asked for."""
    ssh = hub().connected(cluster).ssh
    text = jobs.job_details(ssh, job_id)
    fields = jobs.parse_details(text)
    groups = job_text.detail_groups(fields, cluster)
    if fields.get("JobState", fields.get("State", "")).split(" ")[0] not in ACTIVE:
        try:
            used = job_size.usage_rows(ssh.read(job_size.usage_command(job_id), timeout=30).stdout)
        except Exception as e:  # noqa: BLE001 - the rest of the details still help
            applog.note(f"jobs: {cluster}: what job {job_id} used couldn't be read: {type(e).__name__}: {e}")
            used = []
        if used:
            at = next((i + 1 for i, g in enumerate(groups) if g["id"] == "resources"), len(groups))
            groups.insert(at, {"id": "used", "title": t("backend.jobs.details.group.used"), "rows": used})
    return {"groups": groups, "text": text}


@method("jobs.size", slurm=True)
def size(cluster: str, path: str, text: str = "") -> dict:
    """Before submitting the job script at path: what earlier runs of it used, and advice with fixes (memory,
    cores) when it asks for much more or less. Never stops a submit. text: the script as the editor has it."""
    return job_size.check(hub().connected(cluster).ssh, path, text)


@method("jobs.inside", slurm=True)
def inside(cluster: str, job_id: str) -> dict:
    """What stops with this job: terminals and agents the app started in it, and the app's own node."""
    s = hub().connected(cluster)
    try:  # the app names them hpchub-<agent>-<job>-...
        also = s.allocation.node if s.allocation else ""
        titles = [t.title for t in tmux.list_sessions(s.ssh, also).sessions if f"-{job_id}-" in t.name]
    except Exception as e:  # noqa: BLE001 - the dialog still works without them
        say(s, f"The terminals in job {job_id} couldn't be listed: {type(e).__name__}: {e}")
        titles = []
    return {"sessions": titles, "app_node": s.allocation is not None and s.allocation.job_id == job_id}


@method("jobs.submit", slow=True, slurm=True)
def submit(cluster: str, path: str) -> dict:
    """sbatch the job script at path (on the cluster), from its folder. Answers {job_id}."""
    try:
        return {"job_id": sbatch.submit_file(hub().connected(cluster).ssh, path)}
    except slurm.SlurmError as e:
        raise ValueError(message(e)) from e


@method("jobs.submit_script", slow=True, slurm=True)
def submit_script(cluster: str, folder: str, name: str, script: str) -> dict:
    """Write script to folder/name on the cluster and sbatch it from folder. Answers {job_id, path}."""
    clean_name = name.strip()
    if not clean_name or "/" in clean_name or "\\" in clean_name or "\x00" in clean_name or clean_name in (".", ".."):
        raise ValueError(t("backend.jobs.badScriptName"))
    body = script.replace("\r\n", "\n")
    if not body.strip():
        raise ValueError(t("backend.jobs.emptyScript"))
    if not body.endswith("\n"):
        body += "\n"
    ssh = hub().connected(cluster).ssh
    dest_dir = remote_fs.expand(ssh, folder.strip() or "~").rstrip("/") or "/"
    remote_fs.mkdir(ssh, dest_dir)
    full = f"{'' if dest_dir == '/' else dest_dir}/{clean_name}"
    remote_fs.write_bytes(ssh, full, body.encode("utf-8"))
    try:
        return {"job_id": sbatch.submit_file(ssh, full), "path": full}
    except slurm.SlurmError as e:
        raise ValueError(message(e)) from e


@method("jobs.cancel", slurm=True)
def cancel(cluster: str, job_id: str) -> dict:
    """scancel, then wait a little for Slurm to drop it. gone False: still stopping."""
    s = hub().connected(cluster)
    jobs.cancel_job(s.ssh, job_id)
    if s.allocation and s.allocation.job_id == job_id:
        s.allocation = None
        s.listener.state_changed(s)
    return {"gone": jobs.wait_gone(s.ssh, job_id)}
