"""Slurm job fields in plain words, as the Jobs page shows them."""

import re
from datetime import datetime

from ..core.text import Text, t, tn
from . import gpus
from .jobs import JobInfo, seconds
from .slurm import NOT_OVER

# (prefix of the pending reason, what it means: its text in hpc_hub/locales/en.json, backend.jobs.reason.*)
REASONS = [
    ("Priority", "priority"),
    ("Resources", "resources"),
    ("DependencyNeverSatisfied", "dependencyFailed"),
    ("Dependency", "dependency"),
    ("BeginTime", "beginTime"),
    ("JobHeldUser", "heldByYou"),
    ("JobHeldAdmin", "heldByAdmins"),
    ("launch failed requeued held", "heldAfterFailedStart"),
    ("job requeued in held state", "requeuedHeld"),
    ("JobArrayTaskLimit", "arrayLimit"),  # --array=1-10%2
    ("ReqNodeNotAvail, Reserved for maintenance", "maintenance"),
    ("ReqNodeNotAvail", "nodesNotAvailable"),
    ("Reservation", "reservation"),
    ("PartitionTimeLimit", "tooLong"),
    # the same job asked for more time than its priority (QoS) allows: Slurm names whichever limit it checked first,
    # so a job too long for both may say either (https://slurm.schedmd.com/job_reason_codes.html lists both)
    ("QOSMaxWallDurationPerJobLimit", "tooLongForPriority"),
    ("PartitionNodeLimit", "tooManyNodes"),
    ("PartitionDown", "queueDown"),
    ("PartitionInactive", "queueClosed"),
    ("QOSMaxJobsPerUser", "jobLimit"),
    ("QOSMaxSubmitJobPerUser", "jobLimit"),
    ("AssocMaxJobs", "jobLimit"),
    ("QOSMaxCpuPerUser", "coreLimit"),
    ("QOSMaxGRESPerUser", "gpuLimit"),
    ("AssocGrpBilling", "groupOutOfSu"),
    ("QOSGrpBilling", "groupOutOfSu"),
    ("AssocGrp", "groupAtLimit"),
    ("QOSGrp", "queueAtLimit"),
    ("Nodes required for job are DOWN", "nodesDown"),
    # the queue refuses the job's priority or group: it never starts there. Slurm 26 says it in words, "Job's QOS
    # not permitted to use this partition (general denies debug,course including debug)", as Wulver does today
    ("Job's QOS not permitted", "priorityRefused"),
    ("Job's account not permitted", "accountRefused"),
    ("InvalidQOS", "priorityRefused"),
    ("InvalidAccount", "accountRefused"),
]

# Slurm's state -> its text, backend.jobs.state.*
STATES = {"RUNNING": "running", "COMPLETED": "completed", "COMPLETING": "completing", "FAILED": "failed",
          "CANCELLED": "cancelled", "TIMEOUT": "timeout", "OUT_OF_MEMORY": "outOfMemory", "NODE_FAIL": "nodeFail",
          "PREEMPTED": "preempted", "SUSPENDED": "suspended", "REQUEUED": "requeued", "BOOT_FAIL": "bootFail",
          "CONFIGURING": "configuring",
          "DEADLINE": "deadline"}

EMPTY = ("(null)", "None", "N/A", "Unknown")


def joined(key: str, items: list) -> str:
    """Several texts as one, each kept a value (so each stays translatable): key's text is "{first}<between>{rest}",
    as backend.compute.joinSemicolon is "{first}; {rest}". One item is itself."""
    out = items[-1]
    for item in reversed(items[:-1]):
        out = t(key, first=item, rest=out)
    return out


def duration_parts(days: int, h: int, m: int) -> Text:
    """"1 day 6 h 30 min" from its parts (those that are 0 left out); "0 min" when all are."""
    parts = (([tn("backend.compute.duration.days", days)] if days else [])
             + ([t("backend.compute.duration.hours", h=h)] if h else [])
             + ([t("backend.compute.duration.minutes", m=m)] if m else []))
    if not parts:
        return t("backend.compute.duration.minutes", m=0)
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return t("backend.compute.duration.two", a=parts[0], b=parts[1])
    return t("backend.compute.duration.three", a=parts[0], b=parts[1], c=parts[2])


def duration_text(total: int) -> Text:
    """"3 days", "1 day 2 h", "4 h", "1 h 12 min", "12 min", "under 1 min"."""
    days, rest = divmod(max(0, int(total)), 86400)
    h, rest = divmod(rest, 3600)
    m = rest // 60
    if days:
        return duration_parts(days, h, 0)
    if h:
        return duration_parts(0, h, m)
    return duration_parts(0, 0, m) if m else t("backend.compute.duration.underMinute")


def reason_text(where: str) -> str:
    """squeue's "(Priority)" in words; "" when where is a node list."""
    raw = where.strip()
    if not (raw.startswith("(") and raw.endswith(")")):
        return ""
    raw = raw[1:-1].strip()
    if raw in ("", "None", "null"):
        return t("backend.jobs.reason.start")
    for prefix, key in REASONS:
        if raw.startswith(prefix):
            return t(f"backend.jobs.reason.{key}")
    return t("backend.jobs.reason.slurm", reason=raw)


def state_text(state: str, reason: str = "") -> str:
    if state == "PENDING":
        return reason_text(f"({reason})") if reason else t("backend.jobs.reason.start")
    word = state.split()[0] if state else ""  # "CANCELLED by 123"
    return t(f"backend.jobs.state.{STATES[word]}") if word in STATES else word.capitalize()


def shown_qos(j: JobInfo) -> str:
    """The QoS unless it is the usual one (empty, "normal" or the queue's own name)."""
    return "" if j.qos in ("", "normal", j.partition) else j.qos


def priority_name(qos: str) -> str:
    """low, standard, high_mygroup -> "Low", "Standard", "High (mygroup)", as clusters/priority.ts does."""
    if qos.startswith("high_"):
        return t("backend.jobs.priorityHigh", group=qos[5:])
    return qos[:1].upper() + qos[1:].replace("_", " ")


def exit_text(code: str) -> str:
    """Slurm's exit code:signal in words."""
    if not code:
        return ""
    main, _, signal = code.partition(":")
    if signal not in ("", "0"):
        return t("backend.jobs.exit.signal", signal=signal)
    if main == "0":
        return t("backend.jobs.exit.ok")
    return t("backend.jobs.exit.error", code=main)


MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def month_text(month: int) -> str:
    """"Oct" for 10, in the app's language (backend.dates.month.*)."""
    return t(f"backend.dates.month.{MONTHS[month - 1]}")


def date_text(v: str) -> str:
    """"Oct 24, 09:31" for "2026-10-24T09:31:05"."""
    try:
        when = datetime.strptime(v[:16], "%Y-%m-%dT%H:%M")
    except ValueError:  # quiet: Unknown, None: shown as Slurm wrote it
        return v.replace("T", " ")[:16]
    return t("backend.dates.dayTime", month=month_text(when.month), day=when.day, clock=f"{when:%H:%M}")


def mem_text(v: str) -> str:
    """"64 GB" for "64G", "500 MB" for "500M", "1.5 TB" for "1536G"."""
    m = re.fullmatch(r"([\d.]+)(?![\d.])([KMGT]?)\w*", v.strip())
    if not m:
        return v
    mb = float(m.group(1)) * {"K": 1 / 1024, "M": 1, "G": 1024, "T": 1024 ** 2, "": 1}[m.group(2)]
    for unit, size in (("TB", 1024 ** 2), ("GB", 1024)):
        if mb >= size:
            return f"{mb / size:.1f}".removesuffix(".0") + f" {unit}"
    return f"{mb:.0f} MB"


def detail_groups(d: dict[str, str], cluster_id: str = "") -> list[dict]:
    """The fields people look at, from scontrol or sacct, grouped; empty ones left out."""
    def get(*keys: str) -> str:
        return next((d[k] for k in keys if d.get(k) and d[k] not in EMPTY), "")

    def when(*keys: str) -> str:
        v = get(*keys)
        return date_text(v) if v else ""

    tres = get("AllocTRES", "ReqTRES")
    mem = re.search(r"mem=([^,]+)", tres)
    state, reason = get("JobState", "State"), get("Reason")
    active = state in NOT_OVER
    ran, limit = seconds(get("RunTime", "Elapsed")), seconds(get("TimeLimit", "Timelimit"))
    if state == "PENDING":
        run_time = t("backend.jobs.details.asked", time=duration_text(limit)) if limit else ""
    else:
        run_time = (t("backend.jobs.details.ranOf", ran=duration_text(ran), limit=duration_text(limit)) if limit
                    else duration_text(ran))
    queue, qos = get("Partition"), get("QOS")
    # each group and row has an id the app goes by: their words come in the language the app is in
    groups = [
        ("status", [
            ("state", state_text(state, reason)),
            ("runTime", run_time),
            ("estimatedStart" if state == "PENDING" else "started", when("StartTime", "Start")),
            ("ends" if active else "ended", when("EndTime", "End")),
            ("submitted", when("SubmitTime", "Submit")),
            ("exitCode", "" if active else exit_text(get("ExitCode"))),
        ]),
        ("resources", [
            ("node", get("NodeList")),
            ("cores", get("NumCPUs", "AllocCPUS")),
            ("memory", mem_text(mem.group(1) if mem else get("ReqMem"))),
            ("gpu", gpus.amount(tres, cluster_id)),
            ("queue", queue),
            ("priority", "" if qos in ("", "normal", queue) else priority_name(qos)),
            ("chargedTo", get("Account")),
        ]),
        ("files", [
            ("workFolder", get("WorkDir")),
            ("output", get("StdOut")),
            ("errors", get("StdErr") if get("StdErr") != get("StdOut") else ""),
        ]),
    ]
    return [{"id": g, "title": t(f"backend.jobs.details.group.{g}"),
             "rows": [{"id": k, "label": t(f"backend.jobs.details.row.{k}"), "value": v} for k, v in rows if v]}
            for g, rows in groups]
