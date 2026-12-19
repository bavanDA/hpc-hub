"""One desktop per cluster: desktop.start looks for a running one first (slurm.find_job), and desktop.find tells the
Desktop page whether there is one. Both after a wake, when Slurm may be too busy to answer: the trace sees a
second desktop job as two jobs for one intent, and the page losing the desktop as a removal on an unknown poll."""

from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import desktop
from hpc_hub.core.config import ComputeProfile
from tests.helpers import on_linux_cluster
from tests.trace.slurm import BUSY, FakeSlurm

pytestmark = on_linux_cluster
BUG = ("find_job reads squeue's output without its exit code (hpc_hub/compute/slurm.py:38-43): a squeue that "
       "fails (Slurm busy, 'Socket timed out') reads as no desktop")


class Hub:
    def __init__(self, session):
        self.s = session

    def connected(self, cluster):
        return self.s


@pytest.fixture
def cluster(tmp_path, trace, monkeypatch):
    slurm = FakeSlurm(tmp_path / "cluster", trace)
    s = SimpleNamespace(cfg=SimpleNamespace(id="t", short_name="Test", profile=ComputeProfile()), ssh=slurm,
                        fit=lambda p: p, _log=lambda line: None)
    monkeypatch.setattr(hub_mod, "_hub", Hub(s))
    with slurm.intent_of("desktop"):
        job = desktop.start("t")["job"]
    slurm.jobs[job]["state"] = "RUNNING"
    return slurm, job


def start_again(slurm):
    with slurm.intent_of("desktop"):  # the same one desktop: pressed again, or the page's retry
        try:
            desktop.start("t")
        except RuntimeError as e:
            return str(e)
    return ""


def test_a_second_start_while_one_runs_is_refused(cluster):
    slurm, job = cluster
    assert job in start_again(slurm) and len(slurm.jobs) == 1


def test_the_page_finds_the_running_desktop(cluster, trace):
    slurm, job = cluster
    shown = trace.watch_list()
    for _ in range(2):
        found = desktop.find("t")["job"]
        shown.answer([{"job_id": found["id"]}] if found else [])
    assert found["id"] == job


@pytest.mark.xfail(strict=True, reason=f"{BUG}, so a second desktop job is submitted")
def test_slurm_busy_never_starts_a_second_desktop(cluster, trace):
    slurm, job = cluster
    slurm.next_polls(BUSY)
    start_again(slurm)
    trace.verify()


@pytest.mark.xfail(strict=True, reason=f"{BUG}, so the Desktop page says there is none")
def test_slurm_busy_keeps_the_desktop_on_the_page(cluster, trace):
    slurm, job = cluster
    shown = trace.watch_list()
    slurm.next_polls("answer", BUSY)
    for _ in range(2):
        try:
            found = desktop.find("t")["job"]
        except Exception:  # noqa: BLE001 - an error is the right answer: the page says it couldn't tell
            continue
        shown.answer([{"job_id": found["id"]}] if found else [])
    trace.verify()
