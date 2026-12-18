"""NCSA Delta, built in (2026-11-23, owner: "can you add NCSA Delta as well"). Its facts are from NCSA's Delta docs
(hpc_hub/clusters/delta.py)."""

from urllib.parse import urlsplit

from hpc_hub import clusters
from hpc_hub.connect import prompts
from hpc_hub.core import config

DELTA = next(c for c in config.default_clusters() if c.id == "delta")


def test_delta_is_offered_with_the_others():
    assert [c.id for c in config.default_clusters()] == ["wulver", "yale", "sdsc", "delta"]
    assert DELTA.name == "NCSA Delta" and DELTA.short == "Delta" and DELTA.org == "NCSA"


def test_it_signs_in_with_the_ncsa_password_and_duo_no_keys_no_vpn():
    assert DELTA.host == "login.delta.ncsa.illinois.edu" and DELTA.port == 22
    assert DELTA.username_label == "NCSA username"
    assert DELTA.password_only and not DELTA.key_login and not DELTA.key_page  # keys are off for general use
    assert DELTA.second_factor == "duo" and DELTA.duo_answer == "push"
    assert not DELTA.vpn.enabled and "login.delta.ncsa.illinois.edu" not in clusters.vpn_gateways()


def test_ncsas_duo_menu_gets_push():
    """The shape of the prompt NCSA's docs show: Duo Push is option 1."""
    menu = ("Duo two-factor login for jdoe\n\nEnter a passcode or select one of the following options:\n\n"
            " 1. Duo Push to XXX-XXX-1234\n 2. Phone call to XXX-XXX-1234\n\nPasscode or option (1-2): ")
    assert prompts.classify(menu) == prompts.DUO
    assert prompts.duo_reply(menu, DELTA.duo_answer) == "1"
    assert prompts.classify("jdoe@login.delta.ncsa.illinois.edu's password: ") == prompts.PASSWORD


def test_jobs_go_to_its_queues():
    assert DELTA.profile.partition == "cpu" and DELTA.vscode.compute.partition == "cpu"
    site = clusters.site("delta")
    assert {queue for _, queue in site.gpu_docs} == {"gpuA100x4", "gpuA40x4", "gpuA100x8", "gpuH200x8", "gpuMI100x8"}
    assert site.help_email == "help@ncsa.illinois.edu"
    assert site.purge and site.purge.days == 0
    assert urlsplit(site.purge.source_url).hostname == "docs.ncsa.illinois.edu"


# sinfo -h -o '%P|%G' on Delta, 2026-12-06 (the owner's of the report, with a GPU allocation only)
SINFO = """cpu|(null)
full|(null)
full|gpu:h200:8(S:0,2)
full|gpu:mi100:8(S:1,3,5,7),gpu:mi210:1(S:5)
full|gpu:nvidia_a100:4(S:0-3)
full|gpu:nvidia_a100:8(S:1,3,5,7)
full|gpu:nvidia_a40:4(S:0-3)
gpuA100x4*|gpu:nvidia_a100:4(S:0-3)
gpuA100x4-interactive|gpu:nvidia_a100:4(S:0-3)
gpuA100x8-interactive|gpu:nvidia_a100:8(S:1,3,5,7)
gpuA100x8|gpu:nvidia_a100:8(S:1,3,5,7)
gpuA40x4-interactive|gpu:nvidia_a40:4(S:0-3)
gpuA40x4-preempt|gpu:nvidia_a40:4(S:0-3)
gpuA40x4|gpu:nvidia_a40:4(S:0-3)
gpuH200x8-interactive|gpu:h200:8(S:0,2)
gpuH200x8|gpu:h200:8(S:0,2)
gpuMI100x8-interactive|gpu:mi100:8(S:1,3,5,7),gpu:mi210:1(S:5)
gpuMI100x8|gpu:mi100:8(S:1,3,5,7),gpu:mi210:1(S:5)
"""


def test_its_gpus_have_their_names_and_memory_smallest_first():
    """Only the H200 had a memory (Delta's names for the others weren't known), so the GPU size picked it for any
    memory asked, and the quick GPU size started on it (2026-12-06 report)."""
    from hpc_hub.compute import gpus
    found = gpus.options(gpus.parse(SINFO), "delta")
    assert [(g.type, g.label, g.memory_gb, g.max_per_job) for g in found] == [
        ("mi100", "MI100", 32, 8), ("nvidia_a100", "A100", 40, 8), ("nvidia_a40", "A40", 48, 4),
        ("h200", "H200", 141, 8), ("mi210", "MI210", 0, 1)]
    assert not any(g.slice for g in found)
    assert gpus.amount("gres/gpu=2,gres/gpu:nvidia_a40=2", "delta") == "2 × A40"
    assert gpus.describe("nvidia_a100") == ("NVIDIA A100", 0, False)  # elsewhere: no memory taken from Delta's


def test_a_gpus_first_queue_is_its_own_not_the_catch_all():
    """The queue picked with a GPU was "full", every node's, which Delta's docs don't list."""
    from hpc_hub.compute import gpus
    queues = {g.type: g.partitions for g in gpus.options(gpus.parse(SINFO), "delta")}
    assert queues["nvidia_a40"][0] == "gpuA40x4" and queues["h200"][0] == "gpuH200x8"
    assert queues["mi100"][0] == "gpuMI100x8" and queues["nvidia_a100"][0] in ("gpuA100x4", "gpuA100x8")
    assert all(q[-1] == "full" for q in queues.values())


def test_before_the_first_sign_in_the_docs_name_the_same_gpus():
    from hpc_hub.compute import gpus
    assert [(g.type, g.label, g.memory_gb, g.partitions) for g in gpus.from_docs("delta")] == [
        ("mi100", "MI100", 32, ["gpuMI100x8"]), ("nvidia_a100", "A100", 40, ["gpuA100x4", "gpuA100x8"]),
        ("nvidia_a40", "A40", 48, ["gpuA40x4"]), ("h200", "H200", 141, ["gpuH200x8"])]
