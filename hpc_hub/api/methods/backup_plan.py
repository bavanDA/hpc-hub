"""The backup plan: what to copy from a scan and why, with your choices kept on the cluster for later scans."""

import json
import posixpath
import subprocess
import threading

from ...backup import agent as backup_agent
from ...backup import plan, scan
from ...backup.model import Destination
from ...connect.session import say
from ...core.text import t
from ...files import remote_fs
from ..hub import hub
from ..server import method
from .backup import _fetch, _fetch_json, _summary, unseen

CHOICES = f'"$HOME"/{scan.ROOT}/choices.json'

_plans: dict[tuple[str, str], plan.Plan] = {}
_lock = threading.Lock()


def _choices(cluster: str) -> list:
    """Your saved choices. Ones that can't be read are kept as a copy first, as the next save writes over them: no
    copy, no plan (RuntimeError). 2026-12-07: a half-written file was read as empty and the next save lost it."""
    s = hub().connected(cluster)
    text = s.ssh.run(f"cat {CHOICES} 2>/dev/null", timeout=60).stdout
    try:
        data = json.loads(text) if text.strip() else []
    except ValueError as e:
        say(s, f"Backup: your saved choices couldn't be read: {e}")
        path = f"~/{scan.ROOT}/choices.json"
        try:
            path = posixpath.join(remote_fs.home(s.ssh), scan.ROOT, "choices.json")
            kept = remote_fs.keep_bad_copy(s.ssh, path)
        except (remote_fs.FsError, OSError, subprocess.SubprocessError) as why:
            raise RuntimeError(t("backend.backup.choicesNoCopy", cluster=s.cfg.name, path=path,
                                 error=str(why))) from why
        say(s, t("backend.backup.choicesKept", cluster=s.cfg.name, path=kept))
        data = []  # they start over
    return data if isinstance(data, list) else []


def _save_choices(cluster: str, choices: list) -> None:
    """Written to a new file that then takes the old one's place, so a save cut off leaves the old one whole.
    2026-12-07: printf > file emptied it first, and one cut off left it half-written."""
    ssh = hub().connected(cluster).ssh
    folder = posixpath.join(remote_fs.home(ssh), scan.ROOT)
    remote_fs.mkdir(ssh, folder)
    remote_fs.write_bytes(ssh, posixpath.join(folder, "choices.json"), json.dumps(choices).encode())


def _merge_choices(saved: list, changes: list) -> list:
    """changes win over saved ones for the same folder and class; malformed ones are dropped."""
    merged = {(c.get("path"), c.get("class") or ""): c for c in saved}
    for c in changes:
        if isinstance(c, dict) and c.get("path") and isinstance(c.get("keep"), bool):
            cls = c.get("class") or ""
            merged[(c["path"], cls)] = {"path": c["path"], "class": cls, "keep": c["keep"]}
    return list(merged.values())


def _target(dests: list[Destination], dest: str, scratch: str) -> Destination:
    if dest:
        plan.check_dest(dest, dests, scratch)
        return next(d for d in dests if plan.dest_path(d.path) == dest)
    return ([d for d in dests if not d.home] or dests)[0]


@method("backup.plan", slurm=True)
def make_plan(cluster: str, id: str, horizon_days: int | None = None, scope: str = "at_risk",
              whole_folders: bool = True, code_to_home: bool = False, dest: str = "",
              changes: list | None = None) -> dict:
    """What to copy and why, where to, and what it does to the space there. changes: [{path, class?, keep}]
    from you, kept for later scans too."""
    data = _summary(cluster, id)
    dests = [Destination(**d) for d in data.get("destinations", [])]
    if not dests:
        raise RuntimeError(t("backend.backup.noProjectFolder"))
    target = _target(dests, dest, data.get("scratch", ""))
    home = next((d for d in dests if d.home), None)
    choices = _choices(cluster)
    if changes:
        choices = _merge_choices(choices, changes)
        _save_choices(cluster, choices)
    agent = backup_agent.validate(_fetch(cluster, id, "plan.agent.json") or "{}",
                                  [f["path"] for f in data.get("folders", [])])
    p = plan.build(data, target, horizon=horizon_days, scope=scope, whole_folders=whole_folders, agent=agent,
                   choices=choices, home=home, code_to_home=code_to_home)
    dry = _fetch_json(cluster, id, "dry.json")
    if dry.get("hash") == p.hash:
        p.exact, p.files, p.bytes = True, dry.get("files", p.files), dry.get("bytes", p.bytes)
        p.space = plan.space(target, p.bytes, p.files)
    with _lock:
        _plans[(cluster, id)] = p
    out = plan.to_dict(p)
    out["will_replace"] = dry.get("will_replace", 0) if p.exact else 0
    out["busy"] = dry.get("busy", []) if p.exact else []
    out["busy_count"] = max(dry.get("busy_count", 0), len(out["busy"])) if p.exact else 0
    for key in ("gone_count", "unread_count"):
        out[key] = dry.get(key, 0) if p.exact else 0
    out["unseen"], out["scan_unread"] = unseen(data, scope), data.get("unread_count", 0)
    out["first_time"] = dry.get("first_time", 0) if p.exact else 0
    return out


def made_plan(cluster: str, scan_id: str) -> plan.Plan:
    with _lock:
        p = _plans.get((cluster, scan.check_id(scan_id)))
    if p is None:
        raise RuntimeError(t("backend.backup.makePlanFirst"))
    return p
