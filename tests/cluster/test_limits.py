"""What the node form and the Usage page read from real Slurm (compute/limits.py, compute/usage/): queues and their
time limits, the biggest node of a mixed queue, GPU-only queues, priorities and their caps, groups, billing weights,
and nodes drained, draining or down."""

from hpc_hub.compute import gpus, limits
from hpc_hub.compute.usage import busy, load

from .signin import limits_read


def test_queues_their_limits_and_the_default(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    lim = s.limits
    assert lim.default_partition == "general"
    assert lim.partitions == {"general": None, "gpu": None, "debug": 30, "course": None}
    assert lim.rules["debug"]["AllowQos"] == "debug" and lim.rules["debug"]["QoS"] == "debug"
    assert lim.rules["general"]["DenyQos"] == "debug,course"


def test_a_mixed_queue_is_read_as_its_biggest_node(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    assert s.limits.cores["general"] == 4 and s.limits.memory_gb["general"] == 3  # c2, not c1
    assert s.limits.biggest("general", "standard") == (4, 3)
    assert s.limits.biggest("debug", "debug") == (2, 1)  # the debug QoS caps a job at 2 cores and 2 GB


def test_the_gpu_queue_and_its_gpus(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    assert s.limits.gpu_only == ["gpu"]
    assert any("a100" in g for g in s.limits.gres.get("gpu", [])), s.limits.gres
    offered = gpus.options(s.limits.gres)
    assert [(o.type, o.label, o.partitions) for o in offered] == [("a100", "A100", ["gpu"])]


def test_priorities_their_time_caps_and_what_they_cost(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    lim = s.limits
    assert lim.qos["low"] == lim.qos["standard"] == 3 * 1440 and lim.qos["debug"] == 30
    assert lim.usage_factor["low"] == 0 and lim.usage_factor["standard"] == 1
    assert lim.qos_caps["debug"] == {"cpu": 2, "mem": 2}
    assert lim.qos_jobs["debug"]["running"] == 1


def test_my_groups_and_what_each_may_use(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    lim = s.limits
    assert lim.default_account == "lab" and lim.default_qos == ""  # no default priority, as on Wulver
    assert set(lim.account_qos["lab"]) == {"debug", "low", "standard"}
    assert set(lim.account_qos["biglab"]) == {"debug", "high_biglab", "normal"}
    assert lim.account_qos["2025-spring-cs-100-jdoe"] == ["course"]
    assert lim.qos_to_name("general", "lab") == "standard" and lim.qos_to_name("debug", "lab") == "debug"


def test_which_queues_are_mine(cluster, sessions):
    s, rec = sessions.connect(user="asmith")
    limits_read(s, rec)
    assert s.limits.yours("general") and s.limits.yours("debug")
    assert not s.limits.yours("course")  # no course priority


def test_billing_weights_per_queue(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    assert s.limits.billing["general"] == {"cpu": 1.0, "mem": 0.25}
    assert s.limits.billing["gpu"]["gpu:a100"] == 16.0
    assert s.limits.billing_max == "gres"  # PriorityFlags=MAX_TRES_GRES, as on Wulver


def test_the_limits_are_kept_for_before_the_next_connect(cluster, sessions):
    s, rec = sessions.connect()
    limits_read(s, rec)
    kept = limits.cached(s.cfg.id)
    assert kept and kept.partitions == s.limits.partitions


def test_queue_load_counts_cores_in_use(cluster, sessions):
    job = cluster.sbatch("jdoe", "--nodelist=c2", "-c", "3", "--mem=500M", "-q", "standard", "--time=00:10:00")
    cluster.wait_state(job, "RUNNING")
    s, _ = sessions.connect()
    parts = {p.name: p for p in load.load(s.ssh)}
    g = parts["general"]
    assert g.up and g.nodes == 4 and g.cpus_used == 3 and g.running == 1
    assert parts["gpu"].gpus_total == 2


def test_drained_and_down_nodes_are_offline_and_a_draining_one_is_still_up(cluster, sessions):
    job = cluster.sbatch("jdoe", "--nodelist=c2", "--mem=500M", "-q", "standard", "--time=00:10:00")
    cluster.wait_state(job, "RUNNING")
    cluster.sh("scontrol update nodename=c2 state=drain reason='to be rebooted'")  # MIXED+DRAIN: draining
    s, _ = sessions.connect()
    rows = {(r.queue, r.gpu): r for r in busy.read(s.ssh, "fake").rows}
    general = rows[("general", "")]
    assert general.offline == 2, general  # c3 drained, c4 down
    assert general.draining == 1 and general.up, general  # c2 drains with a job on it: not down
    assert general.used == 1
