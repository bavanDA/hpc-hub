"""The weekly scratch check, a scheduled agent whose runs are scans, and the alerts worked out between them."""

import json
import shlex

from ..agents import schedules
from ..compute import slurm_args
from ..compute.job_text import joined
from ..core import applog, hub_dir
from ..core.config import ComputeProfile
from ..core.text import Text, t, tn
from . import scan
from .model import Purge

NAME = "backup-check"
DEFAULT_DAYS = [1]  # Mondays
DEFAULT_TIME = "03:00"
WARN_DAYS = 7
GRACE = 36 * 3600  # seconds a check may come later than its day: the queue is long, the cluster is down for a day


def schedule(scratch: str, purge: Purge, cluster_id: str, *, enabled: bool = True, days: list[int] | None = None,
             time: str = DEFAULT_TIME, horizon: int = 14, group: bool = False) -> schedules.Schedule:
    task = json.dumps({"scratch": scratch, "days": purge.days, "basis": purge.basis, "horizon": int(horizon),
                       "group": bool(group), "cluster": cluster_id})
    return schedules.Schedule(name=NAME, folder="~", task=task, time=time, days=list(days or DEFAULT_DAYS),
                              minutes=scan.SCAN_MINUTES, enabled=enabled, runner="backup")


def options(s: schedules.Schedule) -> dict:
    try:
        o = json.loads(s.task)
    except ValueError as e:  # the reminder then runs with the usual options: say why
        applog.note(f"backup: the reminder's options can't be read, so the usual ones apply: {e}")
        o = {}
    return o if isinstance(o, dict) else {}


def scheduled_script(s: schedules.Schedule, profile: ComputeProfile) -> str:
    """Queue the next check, then scan into a new ~/.hpc-hub/backup/<id>/ like a scan started by hand."""
    o = options(s)
    purge = Purge(days=int(o.get("days", 0)), basis=str(o.get("basis", "oldest")))
    profile = scan.job_profile(profile, str(o.get("cluster", "")))
    days = " ".join(str(d) for d in (s.days or range(1, 8)))
    meta = {"scratch": o.get("scratch", ""), "horizon": int(o.get("horizon", 14)), "group": bool(o.get("group")),
            "agent": "", "scheduled": True, "cluster": str(o.get("cluster", ""))}
    lines = [
        "#!/bin/bash -l",
        f"#SBATCH {slurm_args.directive('--job-name=' + s.job_name)}",
        "#SBATCH --output=runs/slurm-%j.out",
        *slurm_args.sbatch_lines(profile),
        "",
        f"SDIR={schedules.folder_of(s.name)}",
        f"DAYS={shlex.quote(days)}",
        f"TIME={shlex.quote(s.time)}",
        schedules.NEXT_RUN,
        'if [ -z "${HPCHUB_ONCE:-}" ] && [ -f "$SDIR/enabled" ]; then',
        '  sbatch --quiet --begin="$(next_run)" "$SDIR/run.sbatch"',
        "fi",
        'ID="$(date +%Y%m%d-%H%M%S)-$(od -An -N2 -tx1 /dev/urandom | tr -d " \\n")"',
        f'DIR="$HOME"/{scan.ROOT}/"$ID"',
        f'{hub_dir.PRIVATE} && mkdir -p "$DIR" || exit 1',
        '[ -z "${SLURM_JOB_ID:-}" ] || echo "$SLURM_JOB_ID" > "$DIR/job_id"',  # whether it still runs is asked by it
        f"printf %s {shlex.quote(scan._b64(json.dumps(meta)))} | base64 -d | "
        'python3 -I -c \'import json,sys; m=json.load(sys.stdin); m["id"]=sys.argv[1]; print(json.dumps(m))\' "$ID" '
        '> "$DIR/meta.json"',
        f'printf %s {shlex.quote(scan._b64(scan.remote_source("classify", "summarize")))} | base64 -d '
        '> "$DIR/summarize.py"',
        'cp "$SDIR/run.sbatch" "$DIR/scan.sbatch"',
        *scan.body(str(o.get("scratch", "")), purge, int(o.get("horizon", 14)), group=bool(o.get("group"))),
    ]
    return "\n".join(lines)


def look_command(ask: bool) -> str:
    """When the weekly check was switched on (nothing when it is off), its schedule, and its newest runs."""
    return (f"s={schedules.folder_of(NAME)}; {scan.SHOW}"
            '[ ! -f "$s/enabled" ] || date -r "$s/enabled" +%s; '
            "printf '\\037'; show \"$s/schedule.json\"; printf '\\035'; "
            f"{scan.list_command(5, ask, weekly=True)}")


def parse_look(text: str) -> tuple[int, list[int], str, str]:
    """From look_command: since when it is on (0: it is off), its days, the cluster it is for, and the runs' text."""
    head, _, runs = text.partition("\x1d")
    since, _, kept = head.partition("\x1f")
    try:
        raw = json.loads(kept) if kept.strip() else {}
    except ValueError as e:
        applog.note(f"backup: the weekly check's schedule can't be read: {e}")
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    days = [d for d in raw.get("days") or [] if d in range(1, 8)] if isinstance(raw.get("days"), list) else DEFAULT_DAYS
    sc = schedules.Schedule(name=NAME, task=str(raw.get("task", "")))
    return (int(since) if since.strip().isdigit() else 0, days, str(options(sc).get("cluster", "")) if sc.task else "",
            runs)


def lasts(days: list[int]) -> int:
    """For how many seconds a check on these days is the newest there should be: until the next one, and GRACE."""
    on = sorted(set(days)) or list(range(1, 8))
    gaps = [b - a for a, b in zip(on, [*on[1:], on[0] + 7], strict=True)]
    return max(gaps) * 86400 + GRACE


def alert(summary: dict, now: float, warn_days: int = WARN_DAYS, copied: int = 0) -> dict | None:
    """What the timer deletes within warn_days from now, from a scan done earlier; None when nothing.
    copied: files the last finished backup already covered."""
    if not summary or not summary.get("purge", {}).get("days"):
        return None
    passed = int((now - summary.get("started", now)) // 86400)
    files = size = 0
    soonest = None
    for d in summary.get("deadlines", []):
        left = d["days"] - passed
        if left <= warn_days:
            files += d["files"]
            size += d["bytes"]
            soonest = left if soonest is None else min(soonest, left)
    files = max(files - copied, 0)
    if not files:
        return None
    top = next((f["path"] for f in summary.get("folders", []) if f.get("at_risk_files")), "")
    return {"files": files, "bytes": size, "soonest_days": max(soonest or 0, 0), "top_folder": top}


def weekly(cluster_name: str, check: dict) -> dict:
    """What a weekly check that ended didn't see of scratch, and the notification for it: unseen (as in the summary, or
    failed), places (the first ones that it didn't read), count (of all), title, text ("" when it saw everything)."""
    unseen = check.get("unseen", "") if check["state"] == "done" else "failed"
    places = [str(p[0]) for p in check.get("unread") or []]
    count = int(check.get("unread_count") or 0)
    said: list[Text] = []
    if unseen:
        said.append(t("backend.backup.weeklyFailed" if unseen == "failed" else "backend.backup.weeklyPart"))
    if count and places:
        said.append(tn("backend.backup.weeklyUnread", count, place=places[0]))
    return {"unseen": unseen, "places": places, "count": count, "files": 0,
            "title": t("backend.backup.weeklyTitle", cluster=cluster_name) if said else "",
            "text": joined("backend.backup.weeklyJoin", said) if said else ""}


def message(cluster_name: str, a: dict) -> tuple[Text, Text]:
    """The notification: title and text."""
    gb = a["bytes"] / 1024 ** 3
    days = a["soonest_days"]
    when = t("backend.backup.anyDayNow") if days <= 0 else \
        t("backend.backup.tomorrow") if days == 1 else tn("backend.backup.inDays", days)
    return (t("backend.backup.alertTitle", cluster=cluster_name),
            tn("backend.backup.alertText", a["files"], when=when, gb=f"{gb:.0f}"))
