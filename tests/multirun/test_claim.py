"""The claim protocol of a run on several clusters (multirun/bin/claim.sh, job-wrap.sh) with real git: a bare repo
stands in for GitHub and each cluster has its own clone. Only one copy of a job may ever run in a round, whatever the
clocks, the ranks and GitHub do: no watcher is there to stop a second one."""

import shutil
import subprocess

import pytest

from tests.multirun.world import RUN, World, git

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def claim_of(w: World, job: str) -> list[str]:
    return w.shared(f"claims/{job}").split()


def github_gone(w: World, c: str) -> None:
    git("remote", "set-url", "origin", str(w.tmp / "gone.git"), cwd=w.sync(c))


def test_the_first_to_start_wins_and_a_later_one_loses(w):
    a = w.claim("expanse", "g00", 1000)
    assert (a.returncode, a.stdout.strip()) == (0, "claimed"), a.stderr
    assert claim_of(w, "g00") == ["expanse", "1000", "2", "0"]
    b = w.claim("bouchet", "g00", 1500)
    assert (b.returncode, b.stdout.strip()) == (3, "lost"), b.stderr
    assert claim_of(w, "g00") == ["expanse", "1000", "2", "0"]
    [row] = w.events("claimed")
    assert row[1:4] == ["expanse", "claimed", "g00"] and row[4] == "first"


@pytest.mark.parametrize("now", [999, 1000, 1001])  # the clusters' clocks are never quite the same
def test_the_first_cluster_in_your_list_takes_no_job_from_another(w, now):
    assert w.claim("bouchet", "g00", 1000).returncode == 0
    late = w.claim("wulver", "g00", now)
    assert (late.returncode, late.stdout.strip()) == (3, "lost")
    assert claim_of(w, "g00")[0] == "bouchet"


def test_its_own_claim_is_taken_again(w):
    """Slurm started the same job again (its node died)."""
    assert w.claim("expanse", "g00", 1000).returncode == 0
    again = w.claim("expanse", "g00", 9000)
    assert (again.returncode, again.stdout.strip()) == (0, "claimed")
    assert claim_of(w, "g00") == ["expanse", "9000", "2", "0"]


def test_a_fix_opens_the_job_again_for_every_cluster(w):
    assert w.claim("expanse", "g00", 1000).returncode == 0
    w.change("events.log", "1100 wulver fixed g00 try 1\n")
    assert w.claim("bouchet", "g00", 1200).stdout.strip() == "claimed"
    assert claim_of(w, "g00") == ["bouchet", "1200", "3", "1"]
    assert w.claim("expanse", "g00", 1300).stdout.strip() == "lost"  # the job is another cluster's now


def test_a_finished_job_never_starts_again(w):
    w.change("events.log", "1100 wulver finished g00 job 7\n")
    assert w.claim("bouchet", "g00", 1200).stdout.strip() == "lost"
    w.change("events.log", "1100 wulver failed g01 gave up after 2 fixes\n")
    assert w.claim("bouchet", "g01", 1200).stdout.strip() == "lost"


def test_a_push_race_is_tried_again_and_only_one_claim_stands(w):
    """All three pull the same state, claim and push at once: every push waits a second in the hub, so two of them
    are turned down and must pull and look again."""
    hook = w.hub / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\ncat >/dev/null\nsleep 1\n")
    hook.chmod(0o755)
    procs = {c: w.start(c, "claim.sh", RUN, "g00", c, str(rank), HPCHUB_NOW=1000)
             for c, rank in (("wulver", 1), ("expanse", 2), ("bouchet", 3))}
    out = {c: (p.wait(120), p.stdout.read().strip()) for c, p in procs.items()}
    for c in procs:  # every clone still pulls cleanly, with no rebase left half done and no lock left
        git("pull", "-q", "--rebase", cwd=w.sync(c))
        assert not (w.sync(c) / ".git" / "rebase-merge").exists()
        assert not (w.sync(c) / ".git" / "hpchub.lock").exists()
    assert sorted(out.values()) == [(0, "claimed"), (3, "lost"), (3, "lost")], out
    [winner] = [c for c, o in out.items() if o[1] == "claimed"]
    assert claim_of(w, "g00")[0] == winner
    assert len(w.events("claimed")) == 1


def test_concurrent_claims_of_different_jobs_all_win_and_keep_every_event(w):
    procs = [w.start(c, "claim.sh", RUN, job, c, str(rank), HPCHUB_NOW=1000)
             for c, rank, job in (("wulver", 1, "g00"), ("expanse", 2, "g01"), ("bouchet", 3, "g02"))]
    assert [(p.wait(120), p.stdout.read().strip()) for p in procs] == [(0, "claimed")] * 3
    assert sorted(r[3] for r in w.events("claimed")) == ["g00", "g01", "g02"]  # events.log merged, none lost


def test_without_github_the_job_is_not_claimed(w):
    github_gone(w, "wulver")
    res = w.claim("wulver", "g00", 1000, HPCHUB_CLAIM_WAIT=1)
    assert (res.returncode, res.stdout.strip()) == (4, "unreached"), res.stderr
    assert not (w.runs("wulver") / "claims" / "g00").exists()  # never a claim that could conflict later
    assert not (w.sync("wulver") / ".git" / "hpchub.lock").exists()


def test_it_waits_for_github_to_come_back(w):
    github_gone(w, "wulver")
    p = w.start("wulver", "claim.sh", RUN, "g00", "wulver", "1", HPCHUB_NOW=1000)
    with pytest.raises(subprocess.TimeoutExpired):
        p.wait(1.5)
    git("remote", "set-url", "origin", str(w.hub), cwd=w.sync("wulver"))
    assert (p.wait(60), p.stdout.read().strip()) == (0, "claimed")
    assert len(w.events("claimed")) == 1


def test_a_busy_sync_clone_is_not_a_claim(w):
    (w.sync("wulver") / ".git" / "hpchub.lock").mkdir()
    res = w.claim("wulver", "g00", 1000, HPCHUB_LOCK_WAIT=2, HPCHUB_CLAIM_WAIT=1)
    assert (res.returncode, res.stdout.strip()) == (4, "unreached")


def test_a_lock_left_by_a_dead_job_is_taken_over(w):
    lock = w.sync("wulver") / ".git" / "hpchub.lock"
    lock.mkdir()
    subprocess.run(["touch", "-d", "20 minutes ago", str(lock)], check=True)
    assert w.claim("wulver", "g00", 1000).stdout.strip() == "claimed"


def test_an_empty_claim_file_is_claimed_over(w):
    w.change("claims/g00", "\n")
    assert w.claim("expanse", "g00", 1000).stdout.strip() == "claimed"


def job_wrap(w: World, c: str, job: str, now: int, *command: str, **env) -> subprocess.CompletedProcess:
    rank = next(x["rank"] for x in w.run["clusters"] if x["id"] == c)
    return w.sh(c, "job-wrap.sh", RUN, job, c, str(rank), *command, HPCHUB_NOW=now, SLURM_JOB_ID="4242",
                SLURMD_NODENAME="n0042", **env)


def test_job_wrap_runs_the_command_when_it_wins_and_logs_how_it_ended(w):
    marker = w.tmp / "ran"
    res = job_wrap(w, "expanse", "g00", 1000, "sh", "-c", f"echo ran > {marker}; exit 7")
    assert res.returncode == 7 and marker.read_text() == "ran\n"  # Slurm sees the failure
    kinds = [(r[1], r[2]) for r in w.events() if r[3] == "g00"]
    assert kinds == [("expanse", "claimed"), ("expanse", "started"), ("expanse", "failed")]
    assert w.events("failed")[0][4] == "job 4242 exit 7" and "n0042" in w.events("started")[0][4]
    ok = job_wrap(w, "expanse", "g01", 1000, "true")
    assert ok.returncode == 0 and w.events("finished")[0][3] == "g01"


def test_job_wrap_stops_without_running_when_another_cluster_has_the_job(w):
    assert w.claim("wulver", "g00", 1000).returncode == 0
    marker = w.tmp / "ran"
    res = job_wrap(w, "bouchet", "g00", 2000, "sh", "-c", f"touch {marker}")
    assert res.returncode == 0 and not marker.exists()
    [lost] = w.events("lost")
    assert lost[1:4] == ["bouchet", "lost", "g00"]


def test_without_github_the_job_does_not_run_and_can_go_again(w):
    github_gone(w, "bouchet")
    w.mine("bouchet", "g00", "4242")
    marker = w.tmp / "ran"
    res = job_wrap(w, "bouchet", "g00", 1000, "sh", "-c", f"touch {marker}", HPCHUB_CLAIM_WAIT=1)
    assert res.returncode == 75 and not marker.exists(), res.stderr
    assert "GitHub could not be reached" in res.stderr
    assert not (w.base("bouchet") / "ids" / "g00").exists() and not (w.base("bouchet") / "sent" / "g00").exists()
    assert " bouchet noclaim g00 " in (w.runs("bouchet") / "events.log").read_text()  # pushed with the next push


def test_a_failed_jobs_last_80_lines_go_in_reports(w):
    w.mine("bouchet", "g00", "4242")
    w.push_project('for i in $(seq 100); do echo "line $i"; done; exit 3\n')
    git("pull", "-q", cwd=w.project("bouchet"))
    assert w.job("bouchet", "g00", "4242").returncode == 3
    report = w.shared("reports/g00-bouchet-4242.txt")
    assert report.startswith("Job g00 on bouchet, Slurm job 4242: exit code 3\n")
    assert "line 100\n" in report and "line 21\n" in report and "line 5\n" not in report
    assert len(report.splitlines()) <= 82


def test_a_huge_line_of_output_stays_small_in_reports(w):
    w.push_project("head -c 300000 /dev/zero | tr '\\0' x; exit 3\n")
    git("pull", "-q", cwd=w.project("bouchet"))
    w.job("bouchet", "g00", "4242")
    assert 0 < len(w.shared("reports/g00-bouchet-4242.txt")) < 21000


def test_no_output_goes_to_github_when_the_repo_is_not_private(tmp_path):
    w = World(tmp_path, private=False)
    w.push_project("echo $((111 * 1001)); exit 3\n")
    git("pull", "-q", cwd=w.project("bouchet"))
    assert w.job("bouchet", "g00", "4242").returncode == 3
    assert w.events("failed")[0][4] == "job 4242 exit 3"  # that it failed is still said
    assert "111111" in (w.base("bouchet") / "logs" / "g00-4242.out").read_text()
    assert "111111" not in git("--git-dir", str(w.hub), "log", "-p", "--all")
    assert "reports" not in git("--git-dir", str(w.hub), "ls-tree", "-rd", "--name-only", "hpc-hub-runs")


def test_a_successful_job_leaves_no_report(w):
    assert w.job("bouchet", "g00", "4242").returncode == 0
    assert w.shared("reports/g00-bouchet-4242.txt") == ""


def test_a_copy_with_the_old_options_is_sent_again_instead_of_running(w):
    """The agent gave the job more memory while this copy waited, and HPC Hub was closed."""
    w.mine("bouchet", "g00", "4242")
    w.change("opts/g00", "--mem=600G")
    w.change("events.log", "1100 wulver fixed g00 try 1\n")
    res = w.job("bouchet", "g00", "4242")
    assert res.returncode == 0 and "gene 0" not in res.stdout
    [sent] = w.log("bouchet", "sbatch.log").splitlines()
    assert "--mem=600G" in sent and sent.endswith(" g00")
    assert (w.base("bouchet") / "ids" / "g00").read_text().strip() == "500"
    assert w.shared("claims/g00") == ""
    again = w.job("bouchet", "g00", "500")  # the new copy has them: it runs
    assert again.returncode == 0 and "gene 0" in again.stdout


def test_a_job_gets_the_fixed_project_files_before_it_runs(w):
    w.push_project('echo "fixed gene $2"\n')
    assert "\ngene 0" in "\n" + w.job("bouchet", "g00", "4242").stdout  # no fix in this run: your files stay
    w.change("events.log", "1100 wulver fixed g01 try 1\n")
    assert "fixed gene 1" in w.job("bouchet", "g01", "4243").stdout


def test_your_own_changes_stay_when_the_fixed_files_cant_come_in(w):
    w.push_project('echo "fixed gene $2"\n')
    w.change("events.log", "1100 wulver fixed g01 try 1\n")
    (w.project("bouchet") / "run.slurm").write_text('echo "yours $2"\n')
    assert "yours 1" in w.job("bouchet", "g01", "4243").stdout
    assert any("git pull failed" in r[4] for r in w.events("note"))


def test_a_job_does_its_clusters_housekeeping_as_it_ends_where_there_is_no_agent(w):
    """Nothing else runs there: expanse's waiting copy of g02 goes as its own g01 ends."""
    name = f"hpc-hub-run-{RUN}-"
    assert w.claim("wulver", "g02", 1000).returncode == 0
    for c in ("expanse", "wulver"):
        for job, slurm_id in (("g00", "100"), ("g01", "101"), ("g02", "102")):
            w.mine(c, job, slurm_id)
        w.queue(c, f"100|{name}g00|PENDING", f"101|{name}g01|RUNNING", f"102|{name}g02|PENDING")
    assert w.job("expanse", "g01", "101").returncode == 0
    assert w.log("expanse", "scancel.log") == "102\n"
    assert w.job("wulver", "g00", "100").returncode == 0  # the agent's cluster has its watcher for that
    assert w.log("wulver", "scancel.log") == ""


@pytest.mark.parametrize("script", ["common.sh", "claim.sh", "job-wrap.sh", "tidy.sh", "watch.sh", "send.sh",
                                    "stop.sh", "cap.sh"])
def test_scripts_are_posix_sh(script):
    from hpc_hub.multirun.run_files import BIN
    assert subprocess.run(["sh", "-n", str(BIN / script)]).returncode == 0
    checker = shutil.which("shellcheck")
    if checker:
        res = subprocess.run([checker, "-s", "sh", "-x", "-P", "SCRIPTDIR", str(BIN / script)], capture_output=True,
                             text=True)
        assert res.returncode == 0, res.stdout
