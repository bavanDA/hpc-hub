"""How busy a cluster is (compute/usage/busy.py). 2026-12-12: OnDemand's System Status, each queue's cores or GPUs in
use, for Usage's Queues tab."""

from hpc_hub.compute.usage import busy as load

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
    return {(r.partition, r.gpu): r for r in load.parse(TEXT, cluster).rows}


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
    assert (l40.total, l40.offline, l40.nodes_total) == (0, 1, 0)  # draining: offline


def test_a_queue_that_is_down_says_so_and_the_jobs_are_counted():
    got = load.parse(TEXT)
    assert not rows()[("bigmem", "")].up
    assert (got.running, got.pending) == (275, 1411)  # a job waiting for either queue is one job
    r = rows()
    assert (r[("general", "")].running, r[("general", "")].pending) == (270, 1411)  # but counts for both
    assert (r[("gpu", "A100")].running, r[("gpu", "A100")].pending) == (5, 12)
    assert (r[("debug", "")].running, r[("debug", "")].pending) == (0, 0)


def test_queues_keep_sinfos_order_cores_before_gpus():
    keys = [(r.partition, r.gpu) for r in load.parse(TEXT, "wulver").rows]
    assert keys == [("general", ""), ("gpu", "A100"), ("gpu", "A100, 10 GB slice"), ("gpu", "A100, 20 GB slice"),
                    ("gpu", "L40"), ("bigmem", ""), ("debug", "")]


def test_nothing_from_nothing():
    got = load.parse("")
    assert (got.rows, got.running, got.pending) == ([], 0, 0)
    assert load.as_json(got) == {"rows": [], "running": 0, "pending": 0}


def test_the_command_reads_only():
    for word in ("sinfo -h -o '%P|%a'", "scontrol -o show nodes", "squeue -h -a -o '%P|%T'"):
        assert word in load.COMMAND
