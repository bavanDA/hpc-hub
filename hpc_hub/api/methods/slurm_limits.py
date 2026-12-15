"""What Slurm allows on a cluster, read at the last login: partitions, QoS, accounts, sizes, GPUs and billing."""

from dataclasses import asdict

from ...compute import gpus as gpu_list
from ...compute import groups, guide, limits, maintenance
from ...compute.job_text import joined
from ...core import config
from ...core.text import t
from ..hub import hub
from ..server import method

UNKNOWN = {"known": False, "partitions": [], "default_partition": "", "qos": [], "default_qos": "", "accounts": [],
           "default_account": "", "longest": None, "why": "", "cores": None, "memory_gb": None,
           "mem_per_core_gb": None, "gpu_caps": {}, "billing": None}


def _billing(cfg, billing: dict | None, partition: str) -> dict | None:
    """A partition the cluster doesn't bill (Yale's public ones) costs nothing, whatever the QoS says."""
    if billing and not cfg.paid(partition):
        billing = {**billing, "factor": 0, "free": "partition"}
    return billing and {**billing, "per_su": cfg.billing_per_su}


@method("clusters.partitions", slurm=True)
def partitions(cluster: str, partition: str = "", qos: str = "", account: str = "") -> dict:
    """The choices for a job on this partition and QoS: longest time (minutes), cores and GB per job, memory per
    core, GPU caps ({"l40": 0}: not with this QoS) and the cost of an hour (None: no weights). known is false until
    you connected once."""
    s = hub().session(cluster)
    lim = s.limits
    if not lim:
        return dict(UNKNOWN)
    partition, qos = partition.strip(), qos.strip()
    longest, why = lim.longest(partition, qos)
    hid = groups.hidden(config.load_app(config.APP_FILE).hidden_groups, cluster)
    # the group HPC Hub bills when you pick none: never an old course group that Slurm calls your default
    billed = groups.billed(lim.default_account, lim.account_qos, hid) or lim.default_account
    account = account.strip() or billed
    choices = lim.qos_choices(partition, account)
    refused = lim.refused_qos(partition, qos, account)
    part = partition or lim.default_partition
    cores, memory_gb = lim.biggest(part, qos)
    per_core = lim.mem_per_core_mb.get(part)
    # only your queues: not ones kept for other groups (a course queue for a courses group)
    return {"known": True, "partitions": [p for p in lim.partitions if lim.yours(p)],
            "default_partition": lim.default_partition,
            "qos": choices or lim.account_qos.get(account) or lim.allowed_qos,
            # the priority asked for (or your default) waits forever here: say so, and which one to use instead
            "qos_refused": refused, "qos_fix": choices[0] if refused and choices else "",
            "qos_note": _only(part, choices, lim.account_qos.get(account) or lim.allowed_qos),
            "needs_gpu": lim.needs_gpu(part),  # a GPU-only queue: the window adds a GPU
            "gpu_queues": [p for p in lim.gpu_only if lim.yours(p)],  # only offered with the GPU size
            # the priority your job gets with none picked: your group's default, else the one the request names
            # (connect/nodes.py), so the window shows "Standard", not "Default" (2026-12-01: Wulver has no DefaultQOS)
            "default_qos": lim.default_qos or lim.qos_to_name(part, account), "default_account": billed,
            # the groups you hid (Hide this group) stay out, unless it is the one asked about
            "accounts": [a for a in lim.account_qos if a not in hid or a == account], "hidden_accounts": hid,
            # a course group whose term is over: "Ended (spring 2026)"
            "account_notes": {a: t("backend.compute.groupEnded", term=groups.ended(a))
                              for a in lim.account_qos if groups.ended(a)},
            "longest": longest, "why": why, "cores": cores, "memory_gb": memory_gb,
            "mem_per_core_gb": round(per_core / 1024, 2) if per_core else None, "gpu_caps": lim.gpu_caps(qos),
            "billing": _billing(s.cfg, lim.billing_for(part, qos), part)}


@method("clusters.hide_group", slurm=True)
def hide_group(cluster: str, account: str, hide: bool = True) -> list[str]:
    """Leave a group to bill out of Get one (an ended course group), or bring it back. Answers the hidden ones."""
    app = config.load_app(config.APP_FILE)
    app.hidden_groups = groups.set_hidden(app.hidden_groups, cluster, account.strip(), hide)
    config.save_app(app, config.APP_FILE)
    return groups.hidden(app.hidden_groups, cluster)


def _only(partition: str, choices: list[str], yours: list[str]) -> str:
    """A partition that takes only some of your priorities says which, so the window can show why it switched."""
    if not choices or set(choices) == set(yours):
        return ""
    return t("backend.compute.queueTakesOnly", queue=partition, choices=joined("backend.compute.joinOr", choices))


@method("clusters.limits", slurm=True)
def guide_for(cluster: str, saved: bool = False) -> dict:
    """What each queue lets one job ask for, read from Slurm now (see guide.guide), with what an hour costs on it.
    Also keeps what it read for the job dialogs. known is false when Slurm answered nothing. saved: what was read last
    time instead, from this computer, at once and without the cluster (the Limits tab shows it while it reads anew;
    2026-12-03, the owner: "knowing limit is very slow")."""
    if saved:
        s = hub().session(cluster)
        got = limits.cached(s.cfg.id)
        return _answer(s, got) | {"saved": True} if got and got.partitions else {**NONE, "saved": True}
    s = hub().connected(cluster)
    got = limits.fetch(s.ssh, s.cfg.id)
    if not got.partitions:
        return dict(NONE)
    s.limits = got
    return _answer(s, got)


NONE = {"known": False, "queues": [], "qos": [], "others": 0, "accounts": []}


def _answer(s, got: limits.Limits) -> dict:
    out = guide.guide(got)
    for q in out["queues"]:
        q["billing"] = _billing(s.cfg, got.billing_for(q["name"]), q["name"])
    return {"known": True, **out}


@method("clusters.maintenance", slurm=True)
def next_maintenance(cluster: str) -> dict | None:
    """The cluster-wide maintenance Slurm has booked next, read now. None: nothing booked."""
    found = maintenance.next_maintenance(hub().connected(cluster).ssh)
    return asdict(found) if found else None


@method("clusters.gpus", slurm=True)
def gpus(cluster: str) -> dict:
    """The GPU types this cluster offers, from Slurm (known false: the docs' list)."""
    s = hub().session(cluster)
    lim = s.limits
    if lim and lim.gres:
        return {"known": True, "gpus": gpu_list.as_json(gpu_list.options(lim.gres, s.cfg.id))}
    return {"known": False, "gpus": gpu_list.as_json(gpu_list.from_docs(s.cfg.id))}
