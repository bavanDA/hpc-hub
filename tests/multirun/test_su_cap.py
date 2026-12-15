"""The SU cap of a run on a cluster (bin/cap.sh, common.sh capped, tidy.sh, send.sh): what the run spent there counts
(sacct, as the cluster bills it), and at the cap no new job starts there while running ones finish. Real git, fake
Slurm commands (tests/multirun/world.py); bouchet has no agent."""

import shutil

import pytest

from tests.multirun.world import RUN, World

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")
NAME = f"hpc-hub-run-{RUN}-"


def used(w: World, c: str, *rows: str) -> None:
    """What sacct says the jobs since the run began used: JobName|QOS|ElapsedRaw|AllocTRES."""
    (w.fake(c) / "usage.txt").write_text("".join(r + "\n" for r in rows))


def at(su: int) -> str:
    """One hour of one of this run's jobs that bills su SU an hour."""
    return f"{NAME}g00|normal|3600|cpu=8,mem=64G,node=1,billing={su}"


def tidy(w: World, c: str = "bouchet") -> str:
    res = w.sh(c, "tidy.sh", RUN, c)
    assert res.returncode == 0, res.stderr
    return res.stdout.strip()


def sent(w: World, c: str = "bouchet") -> list[str]:
    return [line.split()[-1] for line in w.log(c, "sbatch.log").splitlines()]


def capped(cap: int = 100, tmp=None) -> World:
    return World(tmp, extra={"bouchet": {"su_cap": cap}})


def test_no_new_job_starts_on_a_cluster_at_its_cap(tmp_path):
    w = capped(100, tmp_path)
    used(w, "bouchet", at(100))
    assert tidy(w) == "state=open"
    assert sent(w) == []
    [row] = w.events("capped")
    assert row[1] == "bouchet" and row[4] == "100 of 100 SU"


def test_below_the_cap_jobs_go_as_always(tmp_path):
    w = capped(100, tmp_path)
    used(w, "bouchet", at(99))
    tidy(w)
    assert sorted(sent(w)) == ["g00", "g01", "g02"]
    assert w.events("capped") == []


def test_at_the_cap_waiting_copies_are_cancelled_and_running_ones_go_on(tmp_path):
    w = capped(100, tmp_path)
    for i, job in enumerate(("g00", "g01", "g02")):
        w.mine("bouchet", job, str(101 + i))
    w.queue("bouchet", f"101|{NAME}g00|RUNNING", f"102|{NAME}g01|PENDING", f"103|{NAME}g02|PENDING",
            "55|bench|PENDING")
    used(w, "bouchet", at(150))
    tidy(w)
    assert sorted(w.log("bouchet", "scancel.log").split()) == ["102", "103"]  # never 101, never your own bench
    why = [r[4] for r in w.events("cancelled")]
    assert len(why) == 2 and all("SU cap on bouchet" in x for x in why)
    tidy(w)
    assert sent(w) == [] and len(w.events("capped")) == 1  # said once


def test_a_higher_cap_lets_the_held_jobs_go(tmp_path):
    w = capped(100, tmp_path)
    for i, job in enumerate(("g00", "g01")):
        w.mine("bouchet", job, str(101 + i))
    w.queue("bouchet", f"101|{NAME}g00|PENDING", f"102|{NAME}g01|PENDING")
    used(w, "bouchet", at(120))
    tidy(w)
    assert sorted(w.log("bouchet", "scancel.log").split()) == ["101", "102"] and sent(w) == []
    res = w.sh("bouchet", "cap.sh", RUN, "bouchet", "500")
    assert res.returncode == 0, res.stderr
    assert res.stdout.split() == ["cap=500", "spent=120"]
    assert w.shared("caps/bouchet") == "500\n"  # on GitHub, for the board on the other clusters
    tidy(w)
    assert sorted(sent(w)) == ["g00", "g01", "g02"]


def test_no_cap_means_none(tmp_path):
    w = capped(100, tmp_path)
    used(w, "bouchet", at(5000))
    res = w.sh("bouchet", "cap.sh", RUN, "bouchet", "none")
    assert res.stdout.split() == ["cap=", "spent=5000"]
    assert w.shared("caps/bouchet") == ""
    tidy(w)
    assert len(sent(w)) == 3


@pytest.mark.parametrize("bad", ["-5", "1.5", "lots", ""])
def test_a_cap_that_is_not_a_whole_number_is_refused(tmp_path, bad):
    w = capped(100, tmp_path)
    res = w.sh("bouchet", "cap.sh", RUN, "bouchet", bad)
    assert res.returncode == 2 and (w.runs("bouchet") / "caps" / "bouchet").read_text() == "100\n"


def test_only_this_runs_jobs_count_as_the_cluster_bills_them(tmp_path):
    """The priority's usage factor, and the cluster's billing for 1 SU an hour (Delta: 1000)."""
    w = World(tmp_path, extra={"bouchet": {"su_cap": 100, "su_per": 1000}})
    (w.fake("bouchet") / "qos.txt").write_text("normal|1.000000\nhigh|2.000000\nfree|0.000000\n")
    used(w, "bouchet",
         f"{NAME}g00|high|3600|cpu=8,billing=1000",      # 1 SU an hour, twice the rate: 2
         f"{NAME}g01|normal|1800|cpu=8,billing=4000",    # 4 SU an hour, half an hour: 2
         f"{NAME}g02|free|36000|cpu=8,billing=9000",     # free
         f"{NAME}g02|normal|0|cpu=8,billing=9000",       # never started
         "bench|normal|3600|cpu=128,billing=999000",     # your own job, not the run's
         "hpc-hub-run-rffffff-g00|normal|3600|cpu=8,billing=999000")  # another run
    res = w.sh("bouchet", "cap.sh", RUN, "bouchet")
    assert res.stdout.split() == ["cap=100", "spent=4"]
    assert " -S 2026-09-21T" in w.log("bouchet", "sacct.log")  # since the run began (created 1790000000)


def test_sacct_not_answering_never_stops_a_run(tmp_path):
    w = capped(100, tmp_path)
    used(w, "bouchet", at(500))
    (w.fake("bouchet") / "sacct-fails").write_text("")
    tidy(w)
    assert len(sent(w)) == 3


def test_send_at_the_cap_sends_nothing_and_says_so(tmp_path):
    w = capped(0, tmp_path)
    res = w.sh("bouchet", "send.sh", RUN, "bouchet", "g00", "g01")
    assert res.returncode == 2 and res.stdout.split() == ["capped", "g00"]
    assert sent(w) == []


def test_a_cluster_without_a_cap_never_asks_sacct(tmp_path):
    w = World(tmp_path)
    tidy(w)
    assert len(sent(w)) == 3 and w.log("bouchet", "sacct.log") == ""
