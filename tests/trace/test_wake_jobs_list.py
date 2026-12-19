"""After a wake, does the Jobs page keep a running job? The same start each time: jobs.list showed job 812345, and
the page asks again (every 15 s, and the terminal bar every 30 s). The fake scheduler knows whether the job really
ended or the poll got no real answer. A job missing from the next answer is one the page let go (ListWatch); an
answer that fails shows "Couldn't load jobs" instead and lets nothing go."""

from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import jobs as m
from tests.helpers import on_linux_cluster
from tests.trace.slurm import BUSY, CUT, TIMEOUT, FakeSlurm

pytestmark = on_linux_cluster
JOB = "812345"


class Hub:
    def __init__(self, session):
        self.s = session

    def connected(self, cluster):
        return self.s


@pytest.fixture
def page(tmp_path, trace, monkeypatch):
    slurm = FakeSlurm(tmp_path / "cluster", trace)
    slurm.start(JOB, node="n0042")
    s = SimpleNamespace(cfg=SimpleNamespace(id="t", name="Test", billing_per_su=1), ssh=slurm, allocation=None,
                        limits=None, healthy=lambda: True, mark_lost=lambda: None)
    monkeypatch.setattr(hub_mod, "_hub", Hub(s))
    m._usage.clear()
    shown = trace.watch_list()

    def ask():
        got = m.list_jobs("t")["jobs"]
        shown.answer(got)
        return [j["job_id"] for j in got]

    assert ask() == [JOB]
    return slurm, ask


def test_genuine_end_leaves_the_list(page):
    slurm, ask = page
    slurm.end(JOB)
    assert ask() == []


@pytest.mark.parametrize("outcome", [TIMEOUT, CUT])
def test_no_answer_is_an_error_not_an_empty_list(page, outcome):
    slurm, ask = page
    slurm.next_polls(outcome)
    with pytest.raises(Exception):  # noqa: B017 - any error: the page shows it and keeps no list
        ask()
    assert ask() == [JOB]


@pytest.mark.xfail(strict=True, reason=(
    "Slurm busy after a wake (squeue: Socket timed out) reads as no jobs: jobs_command joins its parts with ';' "
    "(hpc_hub/compute/jobs.py:82-84), so the command's exit code is the last `date`'s, and list_jobs raises only "
    "on a nonzero code with no output (hpc_hub/compute/jobs.py:145). The page says No jobs, the terminal bar says "
    "the job ended."))
def test_slurm_busy_keeps_the_job(page, trace):
    slurm, ask = page
    slurm.next_polls(BUSY)
    try:
        shown = ask()
    except Exception:  # noqa: BLE001 - an error is the right answer: the page says it couldn't load
        shown = None
    trace.verify()
    assert shown in (None, [JOB])
