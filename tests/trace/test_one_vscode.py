"""One VS Code job at a time, like the desktop: tools.vscode_start looks for a running one first (slurm.find_job),
and tools.vscode_find tells the page whether there is one. After a wake Slurm may be too busy to answer: that is
neither "none" (a second job gets submitted) nor a job that went away."""

from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import vscode
from hpc_hub.compute.slurm import SlurmError
from hpc_hub.core.cluster_settings import VsCodeSettings
from tests.helpers import on_linux_cluster
from tests.trace.slurm import BUSY, FakeSlurm

pytestmark = on_linux_cluster


class Hub:
    def __init__(self, session):
        self.s = session

    def connected(self, cluster):
        return self.s


@pytest.fixture
def cluster(tmp_path, trace, monkeypatch):
    slurm = FakeSlurm(tmp_path / "cluster", trace)
    s = SimpleNamespace(cfg=SimpleNamespace(id="t", name="Test", vscode=VsCodeSettings()), ssh=slurm,
                        fit=lambda p: p, _log=lambda line: None)
    monkeypatch.setattr(hub_mod, "_hub", Hub(s))
    monkeypatch.setattr(vscode, "_follow", lambda s, job: {"job": job})  # the log's terminal tab: not looked at
    with slurm.intent_of("vscode"):
        job = vscode.vscode_start("t", "", "browser")["job"]
    slurm.jobs[job]["state"] = "RUNNING"
    return slurm, job


def test_a_second_start_while_one_runs_is_refused(cluster):
    slurm, job = cluster
    with slurm.intent_of("vscode"), pytest.raises(RuntimeError, match=job):
        vscode.vscode_start("t", "", "browser")
    assert len(slurm.jobs) == 1


@pytest.mark.parametrize("state", ["PENDING", "CONFIGURING", "SUSPENDED"])
def test_a_second_start_is_refused_while_the_first_has_no_node_yet_or_is_paused(cluster, state):
    """CONFIGURING: its node powers up, which can take minutes."""
    slurm, job = cluster
    slurm.jobs[job]["state"] = state
    assert vscode.vscode_find("t")["job"]["id"] == job
    with slurm.intent_of("vscode"), pytest.raises(RuntimeError, match=job):
        vscode.vscode_start("t", "", "browser")
    assert len(slurm.jobs) == 1


def test_slurm_busy_never_starts_a_second_vscode_job(cluster, trace):
    slurm, job = cluster
    slurm.next_polls(BUSY)
    with slurm.intent_of("vscode"), pytest.raises(SlurmError, match="Socket timed out"):
        vscode.vscode_start("t", "", "browser")
    trace.verify()
    assert list(slurm.jobs) == [job]


def test_slurm_busy_keeps_the_vscode_job_on_the_page(cluster, trace):
    slurm, job = cluster
    shown = trace.watch_list()
    slurm.next_polls("answer", BUSY)
    for _ in range(2):
        try:
            found = vscode.vscode_find("t")["job"]
        except SlurmError:  # the right answer: the page says it couldn't tell
            continue
        shown.answer([{"job_id": found["id"]}] if found else [])
    trace.verify()
