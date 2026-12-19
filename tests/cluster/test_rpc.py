"""The app's calls (api/methods) over a real sign-in to the fake cluster: what the Jobs page and the node form get."""

import time

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import jobs as m_jobs
from hpc_hub.api.methods import slurm_limits as m_limits

from .signin import limits_read

STD = ("-q", "standard", "--mem=500M", "--time=00:10:00")


class OneHub:
    """The app's hub with this one session in it."""

    def __init__(self, s):
        self.s = s
        self.sessions = {s.cfg.id: s}

    def session(self, cluster):
        return self.s

    def connected(self, cluster):
        return self.s


@pytest.fixture
def app(sessions, monkeypatch):
    s, rec = sessions.connect()
    monkeypatch.setattr(hub_mod, "_hub", OneHub(s))
    m_jobs._usage.clear()
    return s, rec


def test_jobs_list_marks_mine_cancellable_and_free_ones_free(cluster, app):
    s, _ = app
    mine = cluster.sbatch("jdoe", *STD)
    free = cluster.sbatch("jdoe", "-q", "low", "--mem=500M", "--time=00:10:00")
    theirs = cluster.sbatch("asmith", *STD)
    cluster.wait_state(mine, "RUNNING")
    got = m_jobs.list_jobs(s.cfg.id, "all")
    rows = {j["job_id"]: j for j in got["jobs"]}
    assert got["user"] == "jdoe" and rows[mine]["cancellable"] and not rows[theirs]["cancellable"]
    assert rows[free]["su"] == "free" and rows[mine]["su"] != "free"
    assert rows[mine]["limit_text"] == "10 min"


def test_jobs_list_of_a_waiting_job_gives_its_reason(cluster, app):
    s, _ = app
    held = cluster.sbatch("jdoe", "--hold", *STD)
    rows = {j["job_id"]: j for j in m_jobs.list_jobs(s.cfg.id)["jobs"]}
    assert rows[held]["reason"] == "On hold by you" and rows[held]["elapsed_text"] == ""


def test_details_of_a_finished_job_say_what_it_used(cluster, app):
    s, _ = app
    job = cluster.sbatch("jdoe", "-q", "standard", "--mem=1G", "--time=00:10:00",
                         wrap="python3 -c 'import time; b = bytearray(300 << 20); time.sleep(12)'")
    cluster.wait_state(job, "COMPLETED", "", seconds=90)
    used = []
    for _ in range(20):  # sacct's MaxRSS comes with the job's end
        got = m_jobs.details(s.cfg.id, job)
        used = [g for g in got["groups"] if g["id"] == "used"]
        if used and any(r["id"] == "memory" for r in used[0]["rows"]):
            break
        time.sleep(1)
    assert used, got["groups"]
    memory = {r["id"]: r["value"] for r in used[0]["rows"]}["memory"]
    assert "of 1" in memory, memory  # "0.3 GB of 1 GB"


def test_cancel_through_the_app_and_it_is_gone(cluster, app):
    s, _ = app
    job = cluster.sbatch("jdoe", *STD)
    cluster.wait_state(job, "RUNNING")
    assert m_jobs.cancel(s.cfg.id, job) == {"gone": True}
    assert cluster.state(job) in ("", "CANCELLED")


def test_submit_a_script_from_its_own_folder(cluster, app):
    s, _ = app
    cluster.as_user("jdoe", "mkdir -p ~/proj && printf '#!/bin/bash -l\\n#SBATCH -q standard\\n#SBATCH --mem=500M\\n"
                            "#SBATCH -t 5\\ncommand -v squeue > out.txt\\n' > ~/proj/run.sh")
    job = m_jobs.submit(s.cfg.id, "~/proj/run.sh")["job_id"]
    cluster.wait_state(job, "COMPLETED", "", seconds=90)
    out = cluster.as_user("jdoe", "cat ~/proj/out.txt").stdout.strip()
    assert out.endswith("/squeue")  # the job's login shell has Slurm, as #!/bin/bash -l promises


def test_submit_refused_by_slurm_says_why(cluster, app):
    s, _ = app
    cluster.as_user("jdoe", "printf '#!/bin/bash\\n#SBATCH -p nosuchqueue\\ntrue\\n' > ~/bad.sh")
    with pytest.raises(ValueError) as e:
        m_jobs.submit(s.cfg.id, "~/bad.sh")
    assert "partition" in str(e.value).lower(), str(e.value)


def test_the_node_forms_choices_for_the_debug_queue(cluster, app):
    s, rec = app
    limits_read(s, rec)
    got = m_limits.partitions(s.cfg.id, "debug")
    assert got["known"] and got["longest"] == 30 and got["qos"] == ["debug"]
    assert got["cores"] == 2 and got["memory_gb"] == 1
    assert set(got["partitions"]) == {"general", "gpu", "debug", "course"}
    assert got["default_account"] == "lab" and got["default_qos"] == "debug"


def test_the_node_form_names_standard_where_the_group_has_no_default(cluster, app):
    s, rec = app
    limits_read(s, rec)
    got = m_limits.partitions(s.cfg.id, "general")
    assert got["default_qos"] == "standard" and not got["qos_refused"]
    assert got["billing"]["weights"] == {"cpu": 1.0, "mem": 0.25}
    assert got["account_notes"]["2025-spring-cs-100-jdoe"].startswith("Ended")


def test_the_gpu_list_comes_from_slurm(cluster, app):
    s, rec = app
    limits_read(s, rec)
    got = m_limits.gpus(s.cfg.id)
    assert got["known"] and [g["type"] for g in got["gpus"]] == ["a100"]


def test_the_limits_tab_reads_every_queue(cluster, app):
    s, _ = app
    got = m_limits.guide_for(s.cfg.id)
    assert got["known"]
    assert {q["name"] for q in got["queues"]} >= {"general", "gpu", "debug"}
