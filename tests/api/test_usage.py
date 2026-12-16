import subprocess
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import usage as m

GROUP = "@QOS\nlow|0.000000\nstandard|1.000000\n@JOBS\njdoe|standard|100.0\njdoe|low|40.0\n@NAMES\njdoe|Jane Doe\n"
STORAGE = ("@QUOTA\nUsage for account: mygroup\n   PROJECT Storage: 1463 GB (of 2048 GB quota)\n"
           "     User jdoe Usage: 31 GB (No quota)\n@USERS\n")
LOAD = "@PART\ngeneral*|up|97|11682/734/0/12416\n@GPU\n@PEND\n    102 general\n@RUN\n    211 general\n"
BUSY = ("HPCHUB_UP\ngeneral*|up\nHPCHUB_NODES\n"
        "NodeName=n1 CPUAlloc=64 CPUTot=128 Gres=(null) Partitions=general State=MIXED AllocTRES=cpu=64\n"
        "HPCHUB_QUEUE\n      2 general|RUNNING\n      1 general|PENDING\n")
YALE = ('@USER jdoe\n@ACCOUNT mygroup\n'
        '{"fy": "FY27", "bill_rate": 0.01, "rows": [{"username": "jdoe", "su_hours": 40}]}\n')


class FakeSsh:
    username = "jdoe"

    def __init__(self):
        self.ran: list[str] = []
        self.answer: subprocess.CompletedProcess | None = None  # set: every command gives this

    def run(self, command, timeout=60, fast=None):
        self.ran.append(command)
        if self.answer is not None:
            return self.answer
        out = (YALE if "getusage" in command else GROUP if "@JOBS" in command else STORAGE if "@QUOTA" in command
               else LOAD if "@PART" in command else BUSY if "scontrol -o show nodes" in command else "")
        return subprocess.CompletedProcess(command, 0, out, "")
    on_login = run
    read = run


class FakeHub:
    def __init__(self, connected=True):
        self.ok = connected
        self.s = SimpleNamespace(ssh=FakeSsh(), cfg=SimpleNamespace(paid_partitions="priority", billing_per_su=1))

    def connected(self, cluster):
        if not self.ok:
            raise RuntimeError("Connect to Yale first")
        return self.s


@pytest.fixture
def fake(monkeypatch):
    h = FakeHub()
    monkeypatch.setattr(hub_mod, "_hub", h)
    return h


def test_accounts(fake):
    assert m.accounts("yale") == [
        {"account": "mygroup", "quota": 0, "used": 40, "mine": 40, "period": "FY27", "rate": 0.01}]
    fake.ok = False
    with pytest.raises(RuntimeError, match="Connect to Yale first"):
        m.accounts("yale")


def test_people_storage_load(fake):
    got = m.people("wulver", "mygroup", 30)
    assert got["me"] == "jdoe" and got["people"] == [{"user": "jdoe", "name": "Jane Doe", "charged": 100.0,
                                                      "hours": 140.0}]
    rows = m.storage("wulver", "mygroup")
    assert rows["raw"] == "" and rows["rows"][0] == {"label": "mygroup project", "used": 1463, "quota": 2048,
                                                     "mine": 31, "people": {}, "files": 0, "file_limit": 0,
                                                     "backup": "", "purged": 0, "account": "mygroup",
                                                     "kind": "project"}
    part = m.load("wulver")[0]
    assert (part["name"], part["cpus_used"], part["running"], part["pending"]) == ("general", 11682, 211, 102)


def test_how_busy_the_cluster_is_is_read_once_a_minute(fake):
    """2026-12-12: how busy each queue is, as OnDemand's System Status shows it, for Usage's Queues tab."""
    m._busy.clear()
    got = m.cluster_busy("wulver")
    assert got["rows"] == [{"queue": "general", "gpu": "", "unit": "cores", "used": 64, "total": 128,
                            "nodes_used": 1, "nodes_total": 1, "offline": 0, "draining": 0, "up": True, "order": 0,
                            "running": 2, "pending": 1}]
    assert (got["running"], got["pending"]) == (2, 1)
    m.cluster_busy("wulver")
    assert sum("scontrol -o show nodes" in c for c in fake.s.ssh.ran) == 1
    m.cluster_busy("wulver", fresh=True)
    assert sum("scontrol -o show nodes" in c for c in fake.s.ssh.ran) == 2


def test_a_failed_read_of_the_queues_says_so_and_is_not_kept(fake):
    """Review of PR 12: a read that failed or timed out (exit 255, nothing printed) became an empty answer, kept for
    a minute, and the tab said "Slurm lists no queues"."""
    m._busy.clear()
    fake.s.ssh.answer = subprocess.CompletedProcess("", 255, "", "ssh: connect to host login.example.edu: timed out")
    with pytest.raises(RuntimeError, match="The cluster didn't say how busy its queues are: ssh: connect to host "
                                           "login.example.edu: timed out"):
        m.cluster_busy("wulver")
    assert "wulver" not in m._busy
    fake.s.ssh.answer = None
    assert m.cluster_busy("wulver")["rows"][0]["queue"] == "general"  # read again, not the failure kept


def test_queues_whose_nodes_could_not_be_read_say_so(fake):
    """scontrol failed (Slurm's controller away): the markers print, nothing under them."""
    m._busy.clear()
    fake.s.ssh.answer = subprocess.CompletedProcess("", 1, "HPCHUB_UP\nHPCHUB_NODES\nHPCHUB_QUEUE\n", "")
    with pytest.raises(RuntimeError, match=r"The cluster didn't say how busy its queues are \(exit code 1\)"):
        m.cluster_busy("wulver")


def test_a_server_without_slurm_has_no_queues(fake):
    fake.sessions = {"myserver": SimpleNamespace(runs_slurm=False, cfg=SimpleNamespace(name="My server"))}
    with pytest.raises(RuntimeError, match="My server doesn't have Slurm"):
        m.cluster_busy("myserver")
    assert fake.s.ssh.ran == []


def test_allocations(fake, monkeypatch):
    from hpc_hub.compute.usage import weekly
    monkeypatch.setattr(weekly, "_weekly_cache", {})
    asked = []
    monkeypatch.setattr(weekly, "weekly", lambda ssh, cluster, accounts, fresh=False, paid="", per_su=1:
                        asked.append(paid) or {
        "mygroup": weekly.Weekly([0.0] * 8 + [70.0] * 4, {"jdoe": 280.0})})
    got = m.allocations("yale")
    assert got["me"] == "jdoe"
    g = got["groups"][0]
    assert (g["account"], g["used"], g["rate"], g["per_day"], g["days_left"], g["people"]) == (
        "mygroup", 40, 0.01, 10.0, None, {"jdoe": 280.0})
    assert g["weeks"][-1] == 70.0 and len(g["weeks"]) == 12
    assert asked == ["priority"]  # Yale's public partitions are free: only priority jobs count
