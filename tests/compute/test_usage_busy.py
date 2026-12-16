"""How busy a cluster is (compute/usage/busy.py). 2026-12-12: OnDemand's System Status, each queue's cores or GPUs in
use, for Usage's Queues tab."""

import os
import shutil
import stat
import subprocess
import sys

import pytest

from hpc_hub.compute.usage import busy as load
from hpc_hub.core.ssh import SLURM_MISSING

TEXT = """HPCHUB_UP
general*|up
gpu|up
bigmem|down
HPCHUB_NODES
NodeName=n1 CPUAlloc=128 CPUTot=128 Gres=(null) Partitions=general,debug State=ALLOCATED AllocTRES=cpu=128,mem=500G
NodeName=n2 CPUAlloc=16 CPUTot=128 Gres=(null) Partitions=general State=MIXED AllocTRES=cpu=16,mem=64G
NodeName=n3 CPUAlloc=0 CPUTot=128 Gres=(null) Partitions=general State=IDLE AllocTRES=
NodeName=n4 CPUAlloc=0 CPUTot=128 Gres=(null) Partitions=general State=DOWN* Reason=broken AllocTRES=
NodeName=g1 CPUAlloc=32 CPUTot=64 Gres=gpu:a100:4(S:0-1) Partitions=gpu State=MIXED AllocTRES=gres/gpu=3,gres/gpu:a100=3
NodeName=g2 CPUAlloc=0 CPUTot=128 Gres=gpu:a100:4 Partitions=gpu State=IDLE AllocTRES=
NodeName=g3 CPUTot=64 Gres=gpu:a100_10g:14,gpu:a100_20g:2 Partitions=gpu State=MIXED AllocTRES=gres/gpu:a100_10g=5
NodeName=g4 CPUAlloc=4 CPUTot=64 Gres=gpu:l40:8 Partitions=gpu State=DRAINING AllocTRES=cpu=4,gres/gpu=1
NodeName=b1 CPUAlloc=0 CPUTot=256 Gres=(null) Partitions=bigmem State=IDLE AllocTRES=
HPCHUB_QUEUE
    270 general|RUNNING
   1399 general|PENDING
      3 gpu|COMPLETING
     12 gpu,general|PENDING
      5 gpu|RUNNING
"""


def rows(cluster=""):
    return {(r.queue, r.gpu): r for r in load.parse(TEXT, cluster).rows}


def test_each_queue_has_its_cores_in_use_and_its_nodes():
    r = rows()[("general", "")]
    assert (r.used, r.total, r.unit) == (144, 384, "cores")
    assert (r.nodes_used, r.nodes_total, r.offline) == (2, 3, 1)  # n4 is down: not counted, told apart
    assert r.up
    d = rows()[("debug", "")]
    assert (d.used, d.total, d.nodes_used, d.nodes_total) == (128, 128, 1, 1)


def test_a_gpu_queue_has_a_row_per_gpu_type_in_gpus_or_slices():
    got = rows("wulver")
    a100 = got[("gpu", "A100")]
    assert (a100.used, a100.total, a100.unit, a100.nodes_used, a100.nodes_total) == (3, 8, "GPUs", 1, 2)
    small = got[("gpu", "A100, 10 GB slice")]
    assert (small.used, small.total, small.unit) == (5, 14, "slices")
    assert got[("gpu", "A100, 20 GB slice")].used == 0  # the untyped count went to the typed entry
    l40 = got[("gpu", "L40")]
    # draining with a job on it: up and busy, taking no new jobs (it was offline, and a queue of such nodes showed Down)
    assert (l40.used, l40.total, l40.offline, l40.nodes_total, l40.draining) == (1, 8, 0, 1, 1)


def test_a_node_draining_with_jobs_on_it_is_up_and_a_drained_one_is_offline():
    """Yale, 2026-12-16: both nodes of a queue were MIXED+DRAIN+REBOOT_REQUESTED, jobs running on them, and the queue
    showed Down, No node is up, 2 offline. They run their jobs and take no new ones; one with none left is offline."""
    text = ("HPCHUB_UP\nlab|up\nHPCHUB_NODES\n"
            "NodeName=n0042 CPUAlloc=29 CPUTot=48 Gres=(null) Partitions=lab State=MIXED+DRAIN+REBOOT_REQUESTED\n"
            "NodeName=n0043 CPUAlloc=48 CPUTot=48 Gres=(null) Partitions=lab State=ALLOCATED+DRAIN\n"
            "NodeName=n0044 CPUAlloc=0 CPUTot=48 Gres=(null) Partitions=lab State=IDLE+DRAIN\n"
            "NodeName=n0045 CPUAlloc=4 CPUTot=48 Gres=(null) Partitions=lab State=MIXED+DRAIN+NOT_RESPONDING\n"
            "HPCHUB_QUEUE\n")
    [r] = load.parse(text).rows
    assert (r.used, r.total, r.nodes_used, r.nodes_total, r.draining, r.offline) == (77, 96, 2, 2, 2, 2)


def test_a_queue_that_is_down_says_so_and_the_jobs_are_counted():
    got = load.parse(TEXT)
    assert not rows()[("bigmem", "")].up
    assert (got.running, got.pending) == (275, 1411)  # a job waiting for either queue is one job
    r = rows()
    assert (r[("general", "")].running, r[("general", "")].pending) == (270, 1411)  # but counts for both
    assert (r[("gpu", "A100")].running, r[("gpu", "A100")].pending) == (5, 12)
    assert (r[("debug", "")].running, r[("debug", "")].pending) == (0, 0)


def test_queues_keep_sinfos_order_cores_before_gpus():
    keys = [(r.queue, r.gpu) for r in load.parse(TEXT, "wulver").rows]
    assert keys == [("general", ""), ("gpu", "A100"), ("gpu", "A100, 10 GB slice"), ("gpu", "A100, 20 GB slice"),
                    ("gpu", "L40"), ("bigmem", ""), ("debug", "")]


def test_nothing_from_nothing():
    got = load.parse("")
    assert (got.rows, got.running, got.pending) == ([], 0, 0)
    assert load.as_json(got) == {"rows": [], "running": 0, "pending": 0}


def test_the_command_reads_only():
    for word in ("sinfo -h -o '%P|%a'", "scontrol -o show nodes", "squeue -h -a -o '%P|%T'"):
        assert word in load.COMMAND


def _tools(tmp_path, scontrol_exit=0, missing=""):
    """A folder of fake Slurm tools (and sort, uniq) to run the command against, as the only PATH."""
    node = "NodeName=n0042 CPUAlloc=8 CPUTot=64 Partitions=general State=MIXED"
    out = {"sinfo": "echo 'general*|up'", "squeue": "echo 'general|RUNNING'",
           "scontrol": f"echo '{node}'; exit {scontrol_exit}"}
    folder = tmp_path / "bin"
    folder.mkdir()
    for name, body in out.items():
        if name != missing:
            (folder / name).write_text(f"#!/bin/sh\n{body}\n")
            (folder / name).chmod(stat.S_IRWXU)
    for tool in ("sort", "uniq"):
        os.symlink(shutil.which(tool), folder / tool)
    return folder


def _run(folder):
    return subprocess.run([shutil.which("bash"), "-c", load.COMMAND], capture_output=True, text=True,
                          env={"PATH": str(folder)}, timeout=30)


needs_bash = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"),
                                reason="the command runs in the cluster's shell")


@needs_bash
def test_the_command_says_when_a_slurm_tool_is_missing(tmp_path):
    """Review of PR 12: the command ended in `sort | uniq -c`, so it always exited 0, and ssh.read's fallback from
    a node without Slurm to the login node (exit code 127) never fired."""
    res = _run(_tools(tmp_path, missing="scontrol"))
    assert res.returncode == 127
    assert SLURM_MISSING.search(res.stderr)  # what makes ssh look for Slurm's PATH again


@needs_bash
def test_the_command_fails_when_the_nodes_cant_be_read(tmp_path):
    res = _run(_tools(tmp_path, scontrol_exit=1))
    assert res.returncode != 0


@needs_bash
def test_the_command_reads_the_queues_and_exits_0(tmp_path):
    res = _run(_tools(tmp_path))
    assert res.returncode == 0, res.stderr
    r = load.parse(res.stdout).rows[0]
    assert (r.queue, r.used, r.total, r.running) == ("general", 8, 64, 1)
