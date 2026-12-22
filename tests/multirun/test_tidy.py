"""The housekeeping of a run on a cluster without the agent (multirun/bin/tidy.sh): its jobs call it as they end, and
HPC Hub over SSH. Real git, fake Slurm commands (tests/multirun/world.py); bouchet has no agent."""

import shutil

import pytest

from tests.multirun.world import RUN, World, git

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")
NAME = f"hpc-hub-run-{RUN}-"
FIXED = "1100 wulver fixed g00 try 1\n"


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def tidy(w: World, c: str = "bouchet", **env) -> str:
    res = w.sh(c, "tidy.sh", RUN, c, **env)
    assert res.returncode == 0, res.stderr
    return res.stdout.strip()


def all_sent(w: World, c: str = "bouchet", start: int = 101) -> None:
    for i, job in enumerate(("g00", "g01", "g02")):
        w.mine(c, job, str(start + i))
    w.queue(c, *[f"{start + i}|{NAME}{job}|PENDING" for i, job in enumerate(("g00", "g01", "g02"))])


def sent(w: World, c: str = "bouchet") -> list[str]:
    return [line.split()[-1] for line in w.log(c, "sbatch.log").splitlines()]


def test_cancels_its_waiting_copy_of_a_job_another_cluster_has_and_nothing_else(w):
    assert w.claim("wulver", "g00", 1000).returncode == 0
    all_sent(w)
    rows = (w.fake("bouchet") / "squeue.txt").read_text()
    (w.fake("bouchet") / "squeue.txt").write_text(rows + "55|bench|PENDING\n77|hpc-hub-run-rffffff-g00|PENDING\n"
                                                  "78|hpc-hub|RUNNING\n")
    (w.project("bouchet") / "run.slurm").write_text("# your change, not committed\n")
    assert tidy(w) == "state=open"
    assert w.log("bouchet", "scancel.log") == "101\n"  # only its copy of g00
    [row] = w.events("cancelled")
    assert row[1:4] == ["bouchet", "cancelled", "g00"] and "wulver has it" in row[4]
    assert not (w.base("bouchet") / "ids" / "g00").exists() and (w.base("bouchet") / "ids" / "g01").exists()
    assert (w.project("bouchet") / "run.slurm").read_text() == "# your change, not committed\n"
    tidy(w)
    assert w.log("bouchet", "scancel.log") == "101\n" and sent(w) == []  # once, and it isn't sent again


def test_a_running_copy_is_never_cancelled(w):
    """It just started: its own claim stops it."""
    assert w.claim("wulver", "g00", 1000).returncode == 0
    all_sent(w)
    w.queue("bouchet", f"101|{NAME}g00|RUNNING")
    tidy(w)
    assert w.log("bouchet", "scancel.log") == ""


def test_nothing_is_cancelled_or_sent_when_slurm_or_github_does_not_answer(w):
    assert w.claim("wulver", "g00", 1000).returncode == 0
    all_sent(w)
    (w.fake("bouchet") / "squeue-fails").write_text("")
    tidy(w)
    assert w.log("bouchet", "scancel.log") == ""
    git("remote", "set-url", "origin", str(w.tmp / "gone.git"), cwd=w.sync("expanse"))
    tidy(w, "expanse")  # none of its jobs went yet, but another cluster may have them by now
    assert sent(w, "expanse") == []


def test_a_job_that_never_went_here_goes_when_nobody_has_it(w):
    w.mine("bouchet", "g00", "101")
    w.queue("bouchet", f"101|{NAME}g00|PENDING")
    assert w.claim("wulver", "g01", 1000).returncode == 0
    tidy(w)
    assert sent(w) == ["g02"] and "--nice=" in w.log("bouchet", "sbatch.log")
    assert [r[3] for r in w.events("submitted")] == ["g02"]


def test_a_full_queue_is_tried_again_next_time(w):
    (w.fake("bouchet") / "sbatch-max").write_text("1\n")
    tidy(w)
    assert len(w.events("submitted")) == 1
    (w.fake("bouchet") / "sbatch-max").unlink()
    tidy(w)
    assert sorted(r[3] for r in w.events("submitted")) == ["g00", "g01", "g02"]


def test_a_copy_you_cancelled_is_not_sent_again(w):
    all_sent(w)
    w.queue("bouchet", f"102|{NAME}g01|PENDING", f"103|{NAME}g02|PENDING")
    w.ended("bouchet", "101", "CANCELLED by 1000")
    tidy(w)
    tidy(w)
    assert sent(w) == [] and not (w.base("bouchet") / "ids" / "g00").exists()


@pytest.mark.parametrize("state", ["TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL", "PREEMPTED"])
def test_a_job_slurm_killed_is_said_with_the_end_of_its_output(w, state):
    all_sent(w)
    assert w.claim("bouchet", "g00", 1000).returncode == 0
    w.queue("bouchet", f"102|{NAME}g01|PENDING", f"103|{NAME}g02|PENDING")
    w.ended("bouchet", "101", state)
    (w.base("bouchet") / "logs").mkdir(exist_ok=True)
    (w.base("bouchet") / "logs" / "g00-101.out").write_text("loading genes\n")
    tidy(w)
    tidy(w)
    [row] = w.events("failed")
    assert row[1:] == ["bouchet", "failed", "g00", f"job 101 {state}"]
    assert "loading genes" in w.shared("reports/g00-bouchet-101.txt") and sent(w) == []


def test_a_failure_the_job_said_itself_is_not_said_twice(w):
    all_sent(w)
    w.push_project("exit 3\n")
    git("pull", "-q", cwd=w.project("bouchet"))
    w.job("bouchet", "g00", "101")
    w.queue("bouchet", f"102|{NAME}g01|PENDING", f"103|{NAME}g02|PENDING")
    w.ended("bouchet", "101", "FAILED")
    tidy(w)
    assert len(w.events("failed")) == 1


def test_sacct_not_knowing_yet_waits_for_the_next_round(w):
    all_sent(w)
    assert w.claim("bouchet", "g00", 1000).returncode == 0
    w.queue("bouchet")
    tidy(w)
    assert w.events("failed") == [] and (w.base("bouchet") / "ids" / "g00").exists()


def test_a_fixed_job_goes_again_here_once(w):
    all_sent(w)
    assert w.claim("bouchet", "g00", 1000).returncode == 0
    w.change("events.log", "1050 bouchet failed g00 job 101 exit 1\n" + FIXED)
    w.queue("bouchet", f"102|{NAME}g01|PENDING", f"103|{NAME}g02|PENDING")
    w.ended("bouchet", "101", "FAILED")
    tidy(w)
    tidy(w)
    assert sent(w) == ["g00"] and [r[3] for r in w.events("resubmitted")] == ["g00"]


def test_an_old_copys_late_failure_is_nobodys_business(w):
    """The job was fixed and opened again before this cluster could say how its copy ended."""
    all_sent(w)
    assert w.claim("bouchet", "g00", 1000).returncode == 0
    w.change("events.log", FIXED)
    w.queue("bouchet", f"102|{NAME}g01|PENDING", f"103|{NAME}g02|PENDING")
    w.ended("bouchet", "101", "TIMEOUT")
    tidy(w)
    assert w.events("failed") == [] and sent(w) == ["g00"]


def test_a_waiting_copy_gets_the_new_options(w):
    all_sent(w)
    w.change("opts/g00", "--mem=600G")
    tidy(w)
    assert w.log("bouchet", "scancel.log") == "101\n" and sent(w) == ["g00"]
    assert "--mem=600G" in w.log("bouchet", "sbatch.log")
    tidy(w)
    assert sent(w) == ["g00"]  # the new copy has them


def test_no_more_copies_go_where_github_cant_be_reached(w):
    for i in range(3):
        tidy(w)
        assert sent(w).count("g00") == i + 1
        for d in ("ids", "sent"):  # as the job does when it can't reach GitHub (job-wrap.sh)
            (w.base("bouchet") / d / "g00").unlink()
        w.change("events.log", f"{1000 + i} bouchet noclaim g00 job {i}\n")
    tidy(w)
    assert sent(w).count("g00") == 3


def test_says_done_when_nothing_is_left_here(w):
    all_sent(w)
    w.change("events.log", "1000 wulver finished g00 job 1\n1000 wulver finished g01 job 2\n"
                           "1000 wulver failed g02 gave up after 2 fixes\n")
    assert tidy(w) == "state=done"  # its three waiting copies went
    assert sorted(w.log("bouchet", "scancel.log").split()) == ["101", "102", "103"]


def test_a_stopped_run_is_left_alone(w):
    (w.base("bouchet") / "stopped").write_text("")
    assert tidy(w) == "state=stopped" and sent(w) == []


def test_never_runs_an_agent(w):
    all_sent(w)
    assert w.claim("bouchet", "g00", 1000).returncode == 0
    w.queue("bouchet")
    w.ended("bouchet", "101", "FAILED")
    tidy(w)
    assert w.prompts("bouchet") == []
    assert not (w.base("bouchet") / "agent.sh").exists() and not (w.base("bouchet") / "last-look").exists()


def test_an_id_that_is_another_job_now_is_left_alone(w):
    """Slurm counts from the start again after its highest id: the noted id is a job of yours with another name."""
    assert w.claim("wulver", "g00", 1000).returncode == 0
    all_sent(w)
    w.queue("bouchet", "101|bench|PENDING", f"102|{NAME}g01|PENDING", f"103|{NAME}g02|PENDING")
    tidy(w)
    assert w.log("bouchet", "scancel.log") == ""
