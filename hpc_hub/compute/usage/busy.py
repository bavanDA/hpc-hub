"""How busy a cluster is, for Usage's Queues tab: each queue's cores or GPUs in use, its nodes in use and offline,
its jobs running and waiting, as OnDemand's System Status shows them (2026-12-12: "there is a part for showing how
much the system is busy by showing the busyness of different partitions. Add sth like that"). load.py is the
shorter reading behind the Overview's one line per cluster.

One command: sinfo for whether each queue is up, scontrol for every node (its queues, state, cores and GPUs, and
what is allocated on it), squeue for the jobs' queues and states. A queue's nodes with GPUs make a row per GPU
type ("gpu · A100"), its nodes without one make a row of cores."""

import re
from dataclasses import asdict, dataclass, field

from ... import clusters
from ...core.ssh import SshMaster
from ...core.text import t
from .. import gpus
from .sections import answer

UP, NODES, QUEUE = "HPCHUB_UP", "HPCHUB_NODES", "HPCHUB_QUEUE"
# its exit code is scontrol's, 127 with a tool missing (ssh.read then asks the login node, and ssh looks for Slurm's
# PATH again): ending in `sort | uniq -c` it was always 0, and a failed read showed as "no queues" (review of PR 12)
COMMAND = ("if command -v sinfo >/dev/null 2>&1 && command -v scontrol >/dev/null 2>&1 "
           "&& command -v squeue >/dev/null 2>&1; then "
           f"echo {UP}; sinfo -h -o '%P|%a' 2>/dev/null; echo {NODES}; scontrol -o show nodes; s=$?; "
           f"echo {QUEUE}; squeue -h -a -o '%P|%T' 2>/dev/null | sort | uniq -c; (exit $s); "
           "else echo 'scontrol: command not found' >&2; (exit 127); fi")
OFFLINE = re.compile(r"DOWN|DRAIN|MAINT|NOT_RESPONDING|POWER|INVAL|FAIL|FUTURE|UNKNOWN")
# draining with jobs still on it (MIXED+DRAIN, ALLOCATED+DRAIN, sinfo's "draining"): up and busy, it takes no new jobs.
# Yale, 2026-12-16: a queue whose two nodes were MIXED+DRAIN+REBOOT_REQUESTED showed Down, No node is up
GONE = re.compile(r"DOWN|MAINT|NOT_RESPONDING|POWER|INVAL|FAIL|FUTURE|UNKNOWN")


def _draining(state: str) -> bool:
    busy = state.startswith(("MIXED", "ALLOCATED", "COMPLETING")) and "DRAIN" in state
    return (busy or state.startswith("DRAINING")) and not GONE.search(state)
FIELD = re.compile(r"\b(\w+)=(\S*)")


@dataclass
class Row:
    queue: str
    gpu: str = ""  # the GPU type's name (gpus.describe), "" for a row of cores
    unit: str = "cores"  # cores, GPUs or slices
    used: int = 0
    total: int = 0
    nodes_used: int = 0
    nodes_total: int = 0  # the nodes not offline
    offline: int = 0
    draining: int = 0  # up, with jobs, taking no new ones (counted in nodes_total too)
    up: bool = True
    order: int = 0  # the queue's place in sinfo's list
    running: int = 0  # the queue's jobs
    pending: int = 0


@dataclass
class Load:
    rows: list[Row] = field(default_factory=list)
    running: int = 0
    pending: int = 0


def _node(line: str) -> dict[str, str]:
    return dict(FIELD.findall(line))


def _gpus(gres: str) -> list[tuple[str, int]]:
    """Gres=gpu:a100:4(S:0-1),gpu:a100_10g:2 -> [(a100, 4), (a100_10g, 2)]."""
    out = []
    for g in re.split(r",(?=gpu)", gres):
        m = gpus.GRES.match(g.split("(")[0].strip())
        if m:
            out.append((m.group(1) or "", int(m.group(2))))
    return out


def _gpus_used(tres: str, types: list[tuple[str, int]]) -> dict[str, int]:
    """AllocTRES's GPUs by type: typed entries, else the untyped count on the node's one type."""
    typed = {t: int(n) for t, n in re.findall(r"gres/gpu:([A-Za-z0-9_.-]+)=(\d+)", tres)}
    if typed:
        return typed
    m = re.search(r"gres/gpu=(\d+)", tres)
    return {types[0][0]: int(m.group(1))} if m and types else {}


def parse(text: str, cluster_id: str = "") -> Load:
    """The command's output -> the load. Queues in sinfo's order, each one's cores row before its GPU rows."""
    up: dict[str, bool] = {}
    order: dict[str, int] = {}
    rows: dict[tuple[str, str], Row] = {}
    counts: dict[tuple[str, str], int] = {}  # (queue, state) -> jobs
    load = Load()
    site = clusters.site(cluster_id)
    part = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line in (UP, NODES, QUEUE):
            part = line
            continue
        if part == UP and "|" in line:
            name, _, state = line.partition("|")
            name = name.rstrip("*")
            up[name] = state.strip().lower() != "down"
            order.setdefault(name, len(order))
        elif part == NODES and line.startswith("NodeName="):
            n = _node(line)
            state = n.get("State", "")
            draining = _draining(state)
            offline = not draining and bool(OFFLINE.search(state))
            cpu_used, cpu_total = int(n.get("CPUAlloc", "0") or 0), int(n.get("CPUTot", "0") or 0)
            types = _gpus(n.get("Gres", ""))
            used_by_type = _gpus_used(n.get("AllocTRES", ""), types)
            busy = cpu_used > 0 or any(used_by_type.values())
            for queue in filter(None, n.get("Partitions", "").split(",")):
                order.setdefault(queue, len(order))
                if types:
                    for gtype, count in types:
                        label, _, is_slice = gpus.describe(gtype, site.untyped_gpu, site.gpu_types)
                        r = rows.setdefault((queue, gtype), Row(queue, label, "slices" if is_slice else "GPUs"))
                        _count(r, offline, busy, used_by_type.get(gtype, 0), count, draining)
                else:
                    r = rows.setdefault((queue, ""), Row(queue))
                    _count(r, offline, busy, cpu_used, cpu_total, draining)
        elif part == QUEUE:  # "   102 gpu,general|PENDING": a waiting job may name several queues
            m = re.fullmatch(r"(\d+)\s+(\S+)\|(\w+)", line)
            if not m or m.group(3) not in ("RUNNING", "PENDING"):
                continue
            n, state = int(m.group(1)), m.group(3)
            for queue in m.group(2).split(","):
                counts[(queue, state)] = counts.get((queue, state), 0) + n
            if state == "RUNNING":
                load.running += n
            else:
                load.pending += n
    for (queue, _), r in rows.items():
        r.up = up.get(queue, True)
        r.order = order.get(queue, len(order))
        r.running, r.pending = counts.get((queue, "RUNNING"), 0), counts.get((queue, "PENDING"), 0)
    load.rows = sorted(rows.values(), key=lambda r: (r.order, r.gpu != "", r.gpu))
    return load


def _count(r: Row, offline: bool, busy: bool, used: int, total: int, draining: bool = False) -> None:
    if offline:
        r.offline += 1
        return
    r.nodes_total += 1
    r.draining += draining
    r.total += total
    r.used += min(used, total)
    if busy:
        r.nodes_used += 1


def read(ssh: SshMaster, cluster_id: str) -> Load:
    """The load, read now. A read that failed with no queue to show raises: the tab says why, not "no queues"."""
    res = ssh.read(COMMAND, timeout=60)
    load = parse(answer(ssh, res, "Queues"), cluster_id)
    if res.returncode != 0 and not load.rows:
        said = (res.stderr or "").strip().splitlines()[-1:]
        raise RuntimeError(t("backend.clusters.queuesUnread", why=said[0][:300]) if said
                           else t("backend.clusters.queuesUnreadNoReason", code=res.returncode))
    return load


def as_json(load: Load) -> dict:
    return asdict(load)
