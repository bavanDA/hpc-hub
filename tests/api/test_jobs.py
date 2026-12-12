import subprocess
from dataclasses import fields
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import jobs as m
from hpc_hub.compute import jobs
from hpc_hub.compute.jobs import JobInfo
from hpc_hub.compute.slurm import Allocation

SQUEUE = ("7|vs|jdoe|general|RUNNING|1:30:00|4:00:00|4|16G|n1|standard\n"
          "9|wait|jdoe|general|PENDING|0:00|1-00:00:00|8|32G|(Priority)|low\n"
          "8|theirs|asmith|gpu|RUNNING|0:10:00|1:00:00|2|8G|n2|standard\n"
          f"{jobs.BILLING}\n7|cpu=4,billing=6|\n{jobs.QOS_LIST}\nlow|0.000000\nstandard|1.000000\n")
USAGE = "mygroup|60000|30000|7200\n"  # minutes, minutes, seconds
SCONTROL = ("JobId=7 JobName=vs\n   JobState=RUNNING Reason=None\n   RunTime=01:30:00 TimeLimit=04:00:00\n"
            "   StartTime=2026-10-19T17:07:01 EndTime=2026-10-19T21:07:01\n   NodeList=n1 NumCPUs=4\n"
            "   AllocTRES=cpu=4,mem=16G,node=1,billing=6,gres/gpu:a100=2\n   WorkDir=/home/jdoe/run\n"
            "   StdErr=/home/jdoe/run/out.txt StdOut=/home/jdoe/run/out.txt\n")


LOAD = ("HPCHUB_UP\ngeneral*|up\nHPCHUB_NODES\n"
        "NodeName=n1 CPUAlloc=64 CPUTot=128 Gres=(null) Partitions=general State=MIXED AllocTRES=cpu=64\n"
        "HPCHUB_QUEUE\n      2 RUNNING\n      1 PENDING\n")


class FakeSsh:
    username = "jdoe"

    def __init__(self):
        self.ran: list[str] = []

    def run(self, command, timeout=60, fast=None):
        self.ran.append(command)
        out = (SQUEUE if command.startswith("squeue -h -u") else USAGE if "expanse-client" in command
               else SCONTROL if command.startswith("scontrol show job") else LOAD if "scontrol -o show nodes" in command
               else "")
        return subprocess.CompletedProcess(command, 0, out, "")
    on_login = run
    read = run


class FakeSession:
    def __init__(self, connected=True):
        self.cfg = SimpleNamespace(id="wulver", name="Wulver", billing_per_su=1)
        self.ssh = FakeSsh()
        self.connected = connected
        self.allocation = None
        self.changed = 0
        self.listener = SimpleNamespace(state_changed=lambda s: setattr(s, "changed", s.changed + 1))


class FakeHub:
    def __init__(self, session):
        self.s = session

    def connected(self, cluster):
        if not self.s.connected:
            raise RuntimeError(f"Connect to {self.s.cfg.name} first")
        return self.s


@pytest.fixture
def session(monkeypatch):
    s = FakeSession()
    monkeypatch.setattr(hub_mod, "_hub", FakeHub(s))
    m._usage.clear()
    return s


def test_list_mine(session):
    got = m.list_jobs("wulver")
    a, b, c = got["jobs"]  # newest first
    assert [a["job_id"], b["job_id"], c["job_id"]] == ["9", "8", "7"]
    assert c["su"] == "9.0 / 24" and c["seconds"] == 5400 and c["cancellable"]
    assert a["su"] == "free" and a["cancellable"] and not b["cancellable"]  # not yours
    assert got["user"] == "jdoe" and got["accounts"][0] == {
        "account": "mygroup", "quota": 1000, "used": 500, "mine": 2, "period": "", "rate": 0.0}
    m.list_jobs("wulver")
    assert sum("sacctmgr -n -P show assoc" in c for c in session.ssh.ran) == 1  # totals are cached


def test_the_clusters_load_is_read_once_a_minute(session):
    """2026-12-12: how busy each queue is, as OnDemand's System Status shows it."""
    m._load.clear()
    got = m.cluster_load("wulver")
    assert got["rows"] == [{"partition": "general", "gpu": "", "unit": "cores", "used": 64, "total": 128,
                            "nodes_used": 1, "nodes_total": 1, "offline": 0, "up": True, "order": 0}]
    assert (got["running"], got["pending"]) == (2, 1)
    m.cluster_load("wulver")
    assert sum("scontrol -o show nodes" in c for c in session.ssh.ran) == 1
    m.cluster_load("wulver", fresh=True)
    assert sum("scontrol -o show nodes" in c for c in session.ssh.ran) == 2


def test_list_needs_a_connection(session):
    session.connected = False
    with pytest.raises(RuntimeError, match="Connect to Wulver first"):
        m.list_jobs("wulver")
    with pytest.raises(ValueError):
        m.list_jobs("wulver", "nope")


def test_details(session):
    got = m.details("wulver", "7")
    groups = {g["title"]: {r["label"]: r["value"] for r in g["rows"]} for g in got["groups"]}
    assert groups["Status"] == {"State": "Running", "Run time": "1 h 30 min of 4 h",
                                "Started": "Oct 19, 17:07", "Ends": "Oct 19, 21:07"}
    assert groups["Resources"]["Memory"] == "16 GB" and groups["Resources"]["GPU"] == "2 × A100"
    assert groups["Files"] == {"Work folder": "/home/jdoe/run", "Output": "/home/jdoe/run/out.txt"}
    assert got["text"].startswith("JobId=7")
    with pytest.raises(jobs.SlurmError):
        m.details("wulver", "7; rm -rf ~")


def test_cancel_frees_the_app_node(session, monkeypatch):
    monkeypatch.setattr(jobs, "wait_gone", lambda ssh, job_id: True)
    session.allocation = Allocation("7", "n1")
    assert m.inside("wulver", "7")["app_node"] and not m.inside("wulver", "9")["app_node"]
    assert m.cancel("wulver", "7") == {"gone": True}
    assert "scancel 7" in session.ssh.ran and session.allocation is None and session.changed == 1


def test_submit_answers_the_job_id(session, monkeypatch):
    from hpc_hub.compute import sbatch, slurm
    monkeypatch.setattr(sbatch, "submit_file", lambda ssh, path: "4242" if path == "~/run.sbatch" else
                        (_ for _ in ()).throw(slurm.SlurmError("sbatch: error: invalid partition")))
    assert m.submit("wulver", "~/run.sbatch") == {"job_id": "4242"}
    with pytest.raises(ValueError, match="invalid partition"):
        m.submit("wulver", "~/bad.sbatch")


def test_details_of_a_finished_job_say_what_it_used(session, monkeypatch):
    from hpc_hub.compute import job_size
    assert all(g["title"] != "What it used" for g in m.details("wulver", "7")["groups"])  # still running
    done = ("JobID|JobName|State|Elapsed|Timelimit|AllocCPUS|ReqMem|NodeList\n"
            "11|train|COMPLETED|01:00:00|04:00:00|16|256G|n0042\n")
    used = ("11|train|COMPLETED|01:00:00|02:00:00|16|256G||1||n0042|general|/home/jdoe/run\n"
            "11.batch|batch|COMPLETED|01:00:00|02:00:00|16||36000000K|1|1|n0042||\n"
            f"{job_size.CORES}\nn0042|128\n")
    monkeypatch.setattr(jobs, "job_details", lambda ssh, job_id: done)
    session.ssh.read = lambda command, timeout=60, fast=None: subprocess.CompletedProcess(command, 0, used, "")
    got = m.details("wulver", "11")
    titles = [g["title"] for g in got["groups"]]
    assert titles.index("What it used") == titles.index("Resources") + 1
    rows = {r["label"]: r["value"] for r in got["groups"][titles.index("What it used")]["rows"]}
    assert rows["Memory"] == "34 GB of 256 GB asked for" and rows["Next time"] == "Ask for about 42 GB and 3 cores"


def test_size_asks_hpchub_size_about_the_script(session, monkeypatch):
    from hpc_hub.compute import job_size
    with pytest.raises(ValueError, match="Open a job script first"):
        job_size.check(session.ssh, " ")
    asked = {}

    def check(ssh, path, text=""):
        asked.update(path=path, text=text)
        return {"match": "none", "advice": []}

    monkeypatch.setattr(job_size, "check", check)
    assert m.size("wulver", "~/run.sh", "#!/bin/bash\n") == {"match": "none", "advice": []}
    assert asked == {"path": "~/run.sh", "text": "#!/bin/bash\n"}


ROWS = ("7|vs|jdoe|general|RUNNING|1:30:00|4:00:00|4|16G|n0042|standard\n"
        "9|wait|jdoe|general|PENDING|0:00|1-00:00:00|8|32G|(Priority)|low\n"
        "8|hpc-hub-node|asmith|gpu|RUNNING|0:10:00|UNLIMITED|2|8G|n0043|gpu\n"
        "12|old|jdoe|general|COMPLETED|2-03:04:05|3-00:00:00|16|4G|n0044|standard|cpu=16,billing=32\n"
        f"{jobs.BILLING}\n7|cpu=4,billing=6|\n{jobs.QOS_LIST}\nlow|0.000000\nstandard|1.000000\n")


def test_job_json_as_the_page_gets_it():
    running, pending, unlimited, done = (m.job_json(j, "jdoe") for j in jobs.parse_jobs(ROWS, per_su=2))
    assert running == {
        "job_id": "7", "name": "vs", "user": "jdoe", "partition": "general", "state": "RUNNING", "elapsed": "1:30:00",
        "limit": "4:00:00", "cpus": "4", "mem": "16G", "where": "n0042", "qos": "standard", "billing": 3.0,
        "factor": 1.0, "gpu": "", "from_app": False, "su_spent": 4.5, "su_max": 12.0, "su": "4.5 / 12", "seconds": 5400,
        "limit_seconds": 14400, "elapsed_text": "1 h 30 min", "limit_text": "4 h", "reason": "",
        "qos_shown": "standard", "cancellable": True}
    assert list(running)[:13] == [f.name for f in fields(JobInfo) if f.name != "tres"]  # its own fields first
    assert pending == {
        "job_id": "9", "name": "wait", "user": "jdoe", "partition": "general", "state": "PENDING", "elapsed": "0:00",
        "limit": "1-00:00:00", "cpus": "8", "mem": "32G", "where": "(Priority)", "qos": "low", "billing": 0.0,
        "factor": 0.0, "gpu": "", "from_app": False, "su_spent": 0.0, "su_max": 0.0, "su": "free", "seconds": 0,
        "limit_seconds": 86400, "elapsed_text": "", "limit_text": "1 day",
        "reason": "Waiting: higher-priority jobs go first", "qos_shown": "low", "cancellable": True}
    assert unlimited == {
        "job_id": "8", "name": "hpc-hub-node", "user": "asmith", "partition": "gpu", "state": "RUNNING",
        "elapsed": "0:10:00", "limit": "UNLIMITED", "cpus": "2", "mem": "8G", "where": "n0043", "qos": "gpu",
        "billing": 0.0, "factor": 1.0, "gpu": "", "from_app": True, "su_spent": 0.33, "su_max": 0.0, "su": "0.3 / 0",
        "seconds": 600, "limit_seconds": 0, "elapsed_text": "10 min", "limit_text": "no limit", "reason": "",
        "qos_shown": "", "cancellable": False}
    assert done == {
        "job_id": "12", "name": "old", "user": "jdoe", "partition": "general", "state": "COMPLETED",
        "elapsed": "2-03:04:05", "limit": "3-00:00:00", "cpus": "16", "mem": "4G", "where": "n0044",
        "qos": "standard", "billing": 16.0, "factor": 1.0, "gpu": "", "from_app": False,
        "su_spent": 817.09, "su_max": 1152.0,
        "su": "817.1", "seconds": 183845, "limit_seconds": 259200, "elapsed_text": "2 days 3 h",
        "limit_text": "3 days", "reason": "", "qos_shown": "standard", "cancellable": False}


def test_job_json_matches_the_jobs_own_numbers():
    for j in jobs.parse_jobs(ROWS, per_su=2):
        got = m.job_json(j, "jdoe")
        assert (got["su_spent"], got["su_max"]) == (round(j.su_spent, 2), round(j.su_max, 2))
        assert got["su"] == m.su_text(j)


def test_job_json_reads_each_duration_once(monkeypatch):
    """A busy cluster's "All jobs" has thousands of rows, refreshed every 15 s: no duration is parsed again for the
    SUs."""
    parsed = []
    real = jobs.seconds
    monkeypatch.setattr(jobs, "seconds", lambda text: parsed.append(text) or real(text))
    found = jobs.parse_jobs(ROWS)
    for j in found:
        m.job_json(j, "jdoe")
    assert len(parsed) == 2 * len(found)


def test_a_job_with_a_gpu_says_so_in_the_list(session, monkeypatch):
    """2026-12-09 report: "some of these jobs are GPUs, but it shows all of them as CPUs"."""
    listing = ("21|train|jdoe|gpu|RUNNING|1:00:00|4:00:00|8|64G|n0042|standard|21\n"
               "20|prep|jdoe|general|RUNNING|1:00:00|4:00:00|8|64G|n0043|standard|20\n"
               f"{jobs.BILLING}\n21|cpu=8,mem=64G,node=1,billing=40,gres/gpu=2,gres/gpu:a100=2|\n"
               "20|cpu=8,mem=64G,node=1,billing=8|\n")
    monkeypatch.setattr(session.ssh, "read", lambda command, timeout=60, fast=None: subprocess.CompletedProcess(
        command, 0, listing if command.startswith("squeue") else "", ""))
    train, prep = m.list_jobs("wulver")["jobs"]
    assert (train["name"], train["gpu"]) == ("train", "2 × A100")
    assert prep["gpu"] == ""
    assert "tres" not in train  # only the words go to the window
