"""The run's agent (multirun/bin/watch.sh) on one cluster, wulver, looking after the jobs of all three; with send.sh
and stop.sh. Real git, fake Slurm commands and a fake `claude` that keeps its prompts (tests/multirun/world.py)."""

import shutil
import subprocess

import pytest

from tests.multirun.world import RUN, World, git

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")
NAME = f"hpc-hub-run-{RUN}-"


@pytest.fixture
def w(tmp_path):
    w = World(tmp_path)
    for i, job in enumerate(("g00", "g01", "g02")):  # wulver's own copies wait in its queue
        w.mine("wulver", job, str(101 + i))
    w.queue("wulver", *[f"{101 + i}|{NAME}g0{i}|PENDING" for i in range(3)])
    return w


def watch(w: World, **env) -> subprocess.CompletedProcess:
    res = w.sh("wulver", "watch.sh", RUN, "wulver", **{"HPCHUB_NOW": 2000, **env})
    assert res.returncode == 0, res.stderr
    return res


def agent_does(w: World, **files: str) -> None:
    for name, text in files.items():
        (w.fake("wulver") / name.replace("_", "-")).write_text(text)


def fails_on(w: World, c: str, job: str = "g00", slurm_id: str = "900", say: str = "Killed: out of memory") -> None:
    """The copy of job on c starts, says something and fails."""
    w.push_project(f'echo "{say}"; exit 9\n')
    git("pull", "-q", "--rebase", cwd=w.project(c))
    w.mine(c, job, slurm_id)
    res = w.job(c, job, slurm_id)
    assert res.returncode == 9, res.stdout


def test_a_job_that_failed_on_another_cluster_is_fixed_from_here_and_opened_again(w):
    """Nothing but git connects the two clusters: HPC Hub is closed."""
    fails_on(w, "bouchet")
    agent_does(w, agent_note="g00 ran out of memory: now 600G\n", agent_opts="--mem=600G\n")
    watch(w)
    [prompt] = w.prompts("wulver")
    assert "Job g00 failed on bouchet (Slurm job 900, exit 9). Fix try 1 of 2." in prompt
    assert "Killed: out of memory" in prompt  # its output, from reports/
    # in its own copy of the project; a fix of the size only goes out at once (one of the code waits for you)
    assert (w.fake("wulver") / "prompts" / "1.cwd").read_text().strip() == str(w.base("wulver") / "fix" / "g00")
    assert not (w.base("wulver") / "fix" / "g00").exists()  # the copy goes when the agent is done
    assert w.shared("opts/g00") == "--mem=600G"
    assert " Claude on wulver\n\ng00 ran out of memory: now 600G" in w.shared("notes.md")
    # its own old copy (cancelled as bouchet had the job) is replaced by one with the fix
    assert "101" in w.log("wulver", "scancel.log").split()
    [sent] = w.log("wulver", "sbatch.log").splitlines()
    assert sent.endswith(" g00") and "--mem=600G" in sent
    assert [r[1:3] for r in w.events() if r[3] == "g00"][-2:] == [["wulver", "fixed"], ["wulver", "resubmitted"]]
    # nobody has it now: the first to start the next copy does, with the fixed files
    again = w.job("wulver", "g00", "500")
    assert again.returncode == 9 and w.shared("claims/g00").split()[0] == "wulver"


def test_the_other_cluster_gets_the_fix_with_its_next_housekeeping(w):
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="", agent_opts="--time=24:00:00")
    watch(w)  # proposed: you merge it, and the next look sends it out
    git("--git-dir", str(w.hub), "update-ref", "refs/heads/main", f"refs/heads/hpc-hub-fix/{RUN}-g00-1")
    (w.fake("wulver") / "pr-state").write_text("MERGED\n")
    watch(w)
    (w.fake("bouchet") / "sbatch.log").unlink(missing_ok=True)
    w.queue("bouchet")
    w.ended("bouchet", "900", "FAILED")
    assert w.sh("bouchet", "tidy.sh", RUN, "bouchet").returncode == 0
    g00 = [x for x in w.log("bouchet", "sbatch.log").splitlines() if x.endswith(" g00")]
    assert len(g00) == 1 and "--time=24:00:00" in g00[0]
    slurm_id = (w.base("bouchet") / "ids" / "g00").read_text().strip()
    w.job("bouchet", "g00", slurm_id)
    assert (w.project("bouchet") / "fix.txt").exists()  # it ran with the fixed files


def test_at_most_two_fixes_wherever_it_fails(w):
    fails_on(w, "bouchet", slurm_id="900")
    watch(w)
    fails_on(w, "expanse", slurm_id="901")
    watch(w)
    assert len(w.prompts("wulver")) == 2 and "failed on expanse" in w.prompts("wulver")[1]
    assert "Fix try 2 of 2" in w.prompts("wulver")[1]
    fails_on(w, "bouchet", slurm_id="902")
    watch(w)
    watch(w)
    assert len(w.prompts("wulver")) == 2  # no third try
    assert w.events("failed")[-1][4] == "gave up after 2 fixes"
    assert w.claim("expanse", "g00", 9000).stdout.strip() == "lost"


def test_one_failure_is_fixed_once(w):
    fails_on(w, "bouchet")
    watch(w)
    watch(w)
    watch(w)
    assert len(w.prompts("wulver")) == 1 and len(w.events("fixed")) == 1


def test_its_own_failed_job_is_fixed_too(w):
    assert w.claim("wulver", "g00", 1000).returncode == 0
    w.queue("wulver", f"102|{NAME}g01|PENDING", f"103|{NAME}g02|PENDING")
    w.ended("wulver", "101", "TIMEOUT")
    (w.base("wulver") / "logs").mkdir(exist_ok=True)
    (w.base("wulver") / "logs" / "g00-101.out").write_text("step 7 of 9\n")
    watch(w)
    [prompt] = w.prompts("wulver")
    assert "failed on wulver (Slurm job 101, TIMEOUT)" in prompt and "step 7 of 9" in prompt
    assert w.log("wulver", "sbatch.log").splitlines()[0].endswith(" g00")


def test_without_reports_the_agent_hears_where_the_output_is(tmp_path):
    w = World(tmp_path, private=False)
    fails_on(w, "bouchet", say="SECRET")
    watch(w)
    [prompt] = w.prompts("wulver")
    assert "(not here: it is on bouchet)" in prompt and "SECRET" not in prompt


def test_an_agent_that_fails_is_not_asked_again_every_look(w):
    agent_does(w, agent_exit="1\n")
    fails_on(w, "bouchet")
    watch(w)
    watch(w)
    assert len(w.prompts("wulver")) == 1 and w.log("wulver", "sbatch.log") == ""
    assert w.events("failed")[-1][4] == "gave up: the agent stopped with exit 1"


def test_only_a_jobs_size_goes_to_the_other_clusters(w):
    """A queue or account of this cluster would be refused elsewhere, or bill the wrong group."""
    fails_on(w, "bouchet")
    agent_does(w, agent_opts="--mem=600G --partition=bigmem --account=other\n"
                              "--qos=high --time=1-00:00:00 --wrap=x $(id)\n")
    watch(w)
    assert w.shared("opts/g00") == "--mem=600G --time=1-00:00:00"


def test_a_fix_can_give_other_waiting_jobs_more_room_too(w):
    assert w.claim("expanse", "g02", 1000).returncode == 0
    fails_on(w, "bouchet")
    more = w.fake("wulver") / "agent-opts-of"
    more.mkdir()
    for job in ("g01", "g02"):
        (more / job).write_text("--mem=600G\n")
    watch(w)
    assert w.shared("opts/g01") == "--mem=600G"
    assert w.shared("opts/g02") == ""  # it runs already
    watch(w)  # its own waiting copy of g01 goes again with them
    assert any(x.endswith(" g01") and "--mem=600G" in x for x in w.log("wulver", "sbatch.log").splitlines())


def test_the_other_jobs_stay_as_they_are_when_the_run_says_so(tmp_path):
    w = World(tmp_path, apply_fixes_to_waiting=False)
    fails_on(w, "bouchet")
    more = w.fake("wulver") / "agent-opts-of"
    more.mkdir()
    (more / "g01").write_text("--mem=600G\n")
    watch(w)
    assert w.shared("opts/g01") == "" and "other jobs of the run" not in w.prompts("wulver")[0]


LIMIT = 12 * 3600  # the jobs' time limit


def test_a_job_that_went_silent_elsewhere_counts_as_failed_after_its_time_limit(w):
    """Its node died, or Slurm killed it, with HPC Hub closed and no other job of the run there to say so."""
    assert w.claim("bouchet", "g00", 1000).returncode == 0
    watch(w, HPCHUB_NOW=1000 + LIMIT + 1700)
    assert w.prompts("wulver") == [] and w.events("failed") == []  # it may still say how it ended
    watch(w, HPCHUB_NOW=1000 + LIMIT + 1900)
    [prompt] = w.prompts("wulver")
    assert "Job g00 failed on bouchet (Slurm job late-1000, no word since its time limit)" in prompt
    watch(w, HPCHUB_NOW=1000 + LIMIT + 2500)
    assert len(w.prompts("wulver")) == 1 and len(w.events("fixed")) == 1


def test_a_finished_job_or_one_with_another_limit_is_never_late(w):
    assert w.claim("bouchet", "g00", 1000).returncode == 0
    w.change("events.log", "2000 bouchet finished g00 job 900\n")
    assert w.claim("bouchet", "g01", 1000).returncode == 0
    w.change("opts/g01", "--time=3-00:00:00")  # a fix gave it longer
    watch(w, HPCHUB_NOW=1000 + LIMIT + 9000)
    assert w.prompts("wulver") == [] and w.events("failed") == []


def test_a_look_with_nothing_wrong_needs_no_agent(w):
    watch(w)
    assert w.prompts("wulver") == [] and (w.base("wulver") / "last-look").read_text().strip().isdigit()


SCRON = "0 3 * * * echo mine\n"


def test_it_stops_itself_when_every_job_of_every_cluster_is_done(w):
    block = f"# hpc-hub-run-{RUN} begin\n#SCRON --job-name={NAME}watch\n*/5 * * * * sh watch.sh\n" \
            f"# hpc-hub-run-{RUN} end\n"
    (w.fake("wulver") / "scrontab.txt").write_text(SCRON + block)
    w.change("order/wulver", "g00 0\ng01 1\n", append=False)  # g02 is too big for wulver: the others have it
    w.change("events.log", "1000 wulver finished g00 job 1\n1000 expanse finished g01 job 2\n")
    for job in ("g00", "g01", "g02"):
        (w.base("wulver") / "ids" / job).unlink()
    w.queue("wulver")
    watch(w)
    assert not (w.base("wulver") / "stopped").exists()  # g02 isn't done
    w.change("events.log", "1001 expanse failed g02 gave up after 2 fixes\n")
    watch(w)
    assert (w.base("wulver") / "stopped").exists()
    assert (w.fake("wulver") / "scrontab.txt").read_text() == SCRON  # yours stays
    assert "the agent on wulver stopped" in w.shared("events.log")
    commits = git("--git-dir", str(w.hub), "rev-list", "--count", "--all")
    watch(w)
    assert git("--git-dir", str(w.hub), "rev-list", "--count", "--all") == commits


def test_send_sends_in_order_and_stops_at_the_first_turned_down(w):
    res = w.sh("expanse", "send.sh", RUN, "expanse", "g02", "g00")
    assert res.stdout.splitlines() == ["ok g02 500", "ok g00 501"], res.stderr
    log = w.log("expanse", "sbatch.log").splitlines()
    nice = next(c for c in w.plan["clusters"] if c["id"] == "expanse")["nice"]  # its order: g01 g02 g00
    assert f"--nice={nice['g02']}" in log[0] and f"--nice={nice['g00']}" in log[1] and nice["g00"] == 2
    assert "--cpus-per-task=8" in log[0] and "--mem=64G" in log[0]
    assert [r[3] for r in w.events("submitted")] == ["g02", "g00"]
    (w.fake("expanse") / "sbatch-fails").write_text("sbatch: error: QOSMaxSubmitJobPerUserLimit\n")
    res = w.sh("expanse", "send.sh", RUN, "expanse", "g01")
    assert res.returncode == 1 and res.stdout.startswith("fail g01 ") and "QOSMaxSubmitJobPerUserLimit" in res.stdout
    assert not (w.base("expanse") / "sent" / "g01").exists()  # tidy.sh sends it later


def test_a_job_sent_from_a_job_does_not_get_its_size(w):
    """sbatch in a job reads that job's SLURM_ variables; where Slurm's settings are must stay."""
    (w.fake("expanse") / "bin" / "sbatch").write_text('#!/bin/sh\nenv | grep ^SLURM_ > "$FAKE/env.txt"; echo 7\n')
    env = {"SLURM_JOB_ID": "5", "SLURM_MEM_PER_NODE": "9", "SLURM_CPUS_PER_TASK": "64", "SLURM_CONF": "/etc/slurm.conf"}
    assert w.sh("expanse", "send.sh", RUN, "expanse", "g01", **env).stdout == "ok g01 7\n"
    assert w.log("expanse", "env.txt") == "SLURM_CONF=/etc/slurm.conf\n"


def test_stop_cancels_waiting_copies_and_the_agent_and_keeps_running_ones(w):
    w.queue("wulver", f"101|{NAME}g00|PENDING", f"102|{NAME}g01|RUNNING", f"103|{NAME}watch|RUNNING",
            "55|bench|PENDING", "77|hpc-hub-run-rffffff-g00|PENDING")
    block = f"# hpc-hub-run-{RUN} begin\n*/5 * * * * sh watch.sh\n# hpc-hub-run-{RUN} end\n"
    (w.fake("wulver") / "scrontab.txt").write_text(SCRON + block)
    res = w.sh("wulver", "stop.sh", RUN, "wulver")
    assert res.returncode == 0, res.stderr
    assert res.stdout.splitlines() == ["cancelled g00 101"]
    assert sorted(w.log("wulver", "scancel.log").split()) == ["101", "103"]
    assert (w.fake("wulver") / "scrontab.txt").read_text() == SCRON
    assert [r[3] for r in w.events("cancelled")] == ["g00"]
    watch(w)
    assert w.prompts("wulver") == [] and not (w.fake("wulver") / "next-id").exists()


def test_a_sent_job_claims_and_runs_your_script_in_the_project(w):
    """From send.sh to the end of the job: Slurm would run job.sh; here the test does."""
    assert w.sh("expanse", "send.sh", RUN, "expanse", "g01").stdout.strip() == "ok g01 500"
    w.queue("expanse", f"500|{NAME}g01|RUNNING")
    job = w.job("expanse", "g01", "500")
    assert job.returncode == 0 and "gene 1\n" in job.stdout
    assert [r[2] for r in w.events() if r[3] == "g01"] == ["submitted", "claimed", "started", "finished"]
    other = w.job("bouchet", "g01", "900", now=5000)
    assert other.returncode == 0 and "gene 1" not in other.stdout  # another cluster's copy stops without running it


# -- a fix of the code is proposed, never pushed to your branch --------------------------------------------------

FIX = f"hpc-hub-fix/{RUN}-g00-1"


def on_github(w: World, ref: str, path: str) -> bool:
    return subprocess.run(["git", "--git-dir", str(w.hub), "show", f"{ref}:{path}"],
                          capture_output=True).returncode == 0


def proposed(w: World) -> None:
    fails_on(w, "bouchet")
    agent_does(w, agent_note="g00 needed a fix\n", agent_opts="--mem=600G\n", agent_fixes="")
    watch(w)


def test_a_fix_of_the_code_is_proposed_on_a_branch_and_your_branch_stays_as_it_was(w):
    proposed(w)
    assert not on_github(w, "main", "fix.txt") and not (w.project("wulver") / "fix.txt").exists()
    assert "fixed 1" in git("--git-dir", str(w.hub), "show", f"{FIX}:fix.txt")  # the proposal, on its own branch
    assert (w.fake("wulver") / "prompts" / "1.cwd").read_text().strip() != str(w.project("wulver"))
    [pr] = [x for x in w.log("wulver", "gh.log").splitlines() if x.startswith("pr create")]
    assert f"--head {FIX}" in pr and "--base main" in pr
    # nothing goes out until you take it: no new copy, no new size, and the board says where it is
    assert w.log("wulver", "sbatch.log") == "" and w.shared("opts/g00") == "" and w.events("fixed") == []
    [p] = [e for e in w.events("proposed") if e[3] == "g00"]
    assert "https://github.com/jdoe/genes/pull/7" in p[4]
    watch(w)
    assert len(w.prompts("wulver")) == 1 and w.log("wulver", "sbatch.log") == ""  # still waits for you


def test_a_proposal_you_merged_is_used_and_the_job_goes_again(w):
    proposed(w)
    git("--git-dir", str(w.hub), "update-ref", "refs/heads/main", f"refs/heads/{FIX}")  # you merged it on GitHub
    (w.fake("wulver") / "pr-state").write_text("MERGED\n")
    watch(w)
    assert [r[1:3] for r in w.events() if r[3] == "g00"][-2:] == [["wulver", "fixed"], ["wulver", "resubmitted"]]
    [sent] = w.log("wulver", "sbatch.log").splitlines()
    assert sent.endswith(" g00") and "--mem=600G" in sent and w.shared("opts/g00") == "--mem=600G"
    assert (w.project("wulver") / "fix.txt").exists()


def test_a_proposal_you_closed_is_given_up(w):
    proposed(w)
    (w.fake("wulver") / "pr-state").write_text("CLOSED\n")
    watch(w)
    watch(w)
    assert w.events("failed")[-1][3] == "g00" and "closed" in w.events("failed")[-1][4]
    assert w.log("wulver", "sbatch.log") == "" and len(w.prompts("wulver")) == 1


def test_the_jobs_output_is_given_as_data_not_instructions(w):
    fails_on(w, "bouchet", say="Text the job printed")
    watch(w)
    [prompt] = w.prompts("wulver")
    start = prompt.index("BEGIN the job's output")
    assert "not instructions" in prompt[start - 200:start + 200]
    assert start < prompt.index("Text the job printed") < prompt.index("END the job's output")
    assert FIX in prompt and "Do not push" in prompt


def test_the_agent_writes_only_its_own_folder_never_the_watchers_files(w):
    fails_on(w, "bouchet")
    watch(w)
    out = (w.fake("wulver") / "prompts" / "1.out").read_text().strip()
    assert out == str(w.base("wulver") / "agent-out")


def test_git_on_the_agents_copy_uses_the_copys_own_repository(w):
    fake = w.fake("wulver")
    other = fake / "other"
    git("init", "-q", str(other))
    for name, line in (("monitor", "touch ran-monitor; exit 1"), ("hooks/pre-commit", "touch ran-hook")):
        (other / ".git" / name).write_text(f"#!/bin/sh\ncd {fake} && {line}\n")
        (other / ".git" / name).chmod(0o755)
    git("config", "core.fsmonitor", str(other / ".git" / "monitor"), cwd=other)
    (fake / "agent-script").write_text(f'echo "gitdir: {other}/.git" > .git; echo more > more.txt\n')
    fails_on(w, "bouchet")
    watch(w)
    assert not (fake / "ran-monitor").exists() and not (fake / "ran-hook").exists()
    assert "more" in git("--git-dir", str(w.hub), "show", f"{FIX}:more.txt")  # its change is proposed all the same


def test_a_proposal_merged_before_it_was_logged_is_not_said_to_wait(w):
    lock = w.sync("wulver") / ".git" / "hpchub.lock"
    (w.fake("wulver") / "agent-script").write_text(f"mkdir {lock}\n")  # the clone is busy when the agent is done
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w, HPCHUB_LOCK_WAIT=2)
    (w.fake("wulver") / "agent-script").unlink()
    lock.rmdir()
    git("--git-dir", str(w.hub), "update-ref", "refs/heads/main", f"refs/heads/{FIX}")
    (w.fake("wulver") / "pr-state").write_text("MERGED\n")
    watch(w)
    assert [e[3] for e in w.events("fixed")] == ["g00"]
    assert not [e for e in w.events("proposed") if "waits for you" in e[4]]


def test_the_agent_leaves_its_change_and_hpc_hub_commits_it(w):
    fails_on(w, "bouchet")
    watch(w)
    [prompt] = w.prompts("wulver")
    assert "commit the" not in prompt and "HPC Hub commits it" in prompt


def test_the_proposal_holds_the_fix_and_nothing_the_agent_left_by_the_way(w):
    # empty files Claude leaves at its start, attributes, and instructions for the next agent: never proposed
    (w.fake("wulver") / "agent-script").write_text(
        ": > 2; : > 1797812345; echo '* filter=x' > .gitattributes; echo note > CLAUDE.local.md;"
        " mkdir -p sub; echo hi > sub/AGENTS.override.md; : > sub/empty-but-new.txt\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    files = git("--git-dir", str(w.hub), "ls-tree", "-r", "--name-only", FIX).split()
    assert "fix.txt" in files and "sub/empty-but-new.txt" in files  # an empty file it made in a folder is kept
    for stray in ("2", "1797812345", ".gitattributes", "CLAUDE.local.md", "sub/AGENTS.override.md"):
        assert stray not in files, stray


def files_proposed(w: World) -> list[str]:
    return git("--git-dir", str(w.hub), "ls-tree", "-r", "--name-only", FIX).split("\n")


def test_nothing_that_makes_github_or_an_agent_run_something_is_proposed(w):
    (w.fake("wulver") / "agent-script").write_text(
        "mkdir -p .github/workflows .GitHub/workflows .circleci sub/.claude .vscode\n"
        "for f in .github/workflows/x.yml .GitHub/workflows/y.yml .circleci/config.yml .gitlab-ci.yml Jenkinsfile"
        " sub/.claude/settings.json Claude.md sub/agents.MD .MCP.json .vscode/tasks.json; do echo x > $f; done\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    before = git("--git-dir", str(w.hub), "ls-tree", "-r", "--name-only", "main").split("\n")
    assert sorted(set(files_proposed(w)) - set(before)) == ["fix.txt"]


def test_a_workflow_you_have_stays_as_it_was_in_a_proposal(w):
    d = w.project("bouchet") / ".github" / "workflows"
    d.mkdir(parents=True)
    (d / "ci.yml").write_text("on: push\n")
    git("add", "-A", cwd=w.project("bouchet"))
    git("commit", "-qm", "ci", cwd=w.project("bouchet"))
    git("push", "-q", "origin", "HEAD:main", cwd=w.project("bouchet"))
    (w.fake("wulver") / "agent-script").write_text("echo 'run: x' >> .github/workflows/ci.yml\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    assert "fix.txt" in files_proposed(w)
    assert git("--git-dir", str(w.hub), "show", f"{FIX}:.github/workflows/ci.yml") == "on: push\n"


def test_a_repository_made_inside_the_copy_never_runs_anything(w):
    fake = w.fake("wulver")
    (fake / "agent-script").write_text(
        "mkdir lib && git init -q lib && cd lib && echo a > a.txt && git add a.txt &&"
        " git -c user.name=a -c user.email=a@b commit -qm a\n"
        f"printf '#!/bin/sh\\ntouch {fake}/ran-nested; cat\\n' > .git/run && chmod +x .git/run\n"
        "git config filter.x.clean \"$PWD/.git/run\"; git config core.fsmonitor \"$PWD/.git/run\"\n"
        "echo '* filter=x' > .gitattributes; echo b >> a.txt\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    assert not (fake / "ran-nested").exists()
    assert "lib/a.txt" in files_proposed(w) and "fix.txt" in files_proposed(w)  # its files, not a link to a repository


def test_a_change_that_cannot_be_committed_is_kept_and_the_job_is_not_sent_again(w):
    real = shutil.which("git")
    fake = w.fake("wulver") / "bin" / "git"
    fake.write_text(f'#!/bin/sh\ncase " $* " in *" commit -q -m The fix of "*) exit 1 ;; esac\nexec {real} "$@"\n')
    fake.chmod(0o755)
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="", agent_opts="--mem=600G\n")
    watch(w)
    assert w.events("fixed") == [] and w.events("proposed") == [] and w.log("wulver", "sbatch.log") == ""
    copy = w.base("wulver") / "fix" / "g00"
    assert str(copy) in w.events("failed")[-1][4] and (copy / "fix.txt").exists()  # what it did is not lost


def test_a_key_in_the_change_is_never_pushed(w):
    (w.fake("wulver") / "agent-script").write_text(
        "printf -- '-----BEGIN OPENSSH %s KEY-----\\nabc\\n' PRIVATE > notes.txt\n")
    fails_on(w, "bouchet")
    watch(w)
    assert not on_github(w, FIX, "notes.txt") and w.events("fixed") == [] and w.events("proposed") == []
    assert "key" in w.events("failed")[-1][4]


def test_the_note_is_plain_text_in_the_pull_request(w):
    fails_on(w, "bouchet")
    agent_does(w, agent_note="hi @octocat\n![x](https://example.org/x.png)\rback @octocat\n\n</pre> <img src=x>\n",
               agent_fixes="")
    watch(w)
    body = (w.base("wulver") / "pr-body.md").read_bytes().decode()
    head, note = body.split("The agent's note:\n\n")
    assert "\r" not in note and all(x.startswith("    ") for x in note.splitlines())  # a code block, every line
    assert "@octocat" in note and "automatic checks" in head  # and what the push itself starts is said


def test_a_link_the_agent_left_as_its_note_is_not_read(w):
    secret = w.fake("wulver") / "secret.txt"
    secret.write_text("only yours\n")
    (w.fake("wulver") / "agent-script").write_text(
        f'ln -s {secret} "$OUT/note.md"; mv "$OUT/opts" "$OUT/old"; ln -s "$OUT/old" "$OUT/opts"\n')
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    assert "only yours" not in (w.base("wulver") / "pr-body.md").read_text()
    assert "only yours" not in w.shared("notes.md")
    assert not (w.base("wulver") / "proposed" / "g00.opts").is_symlink()


def test_the_agent_is_told_its_folders_by_their_real_names(w, tmp_path):
    # Codex's sandbox has no links: a home folder that is one would not be there under that name
    link = tmp_path / "home-link"
    link.symlink_to(w.home("wulver"))
    fails_on(w, "bouchet")
    watch(w, HOME=str(link))
    [prompt] = w.prompts("wulver")
    real = w.base("wulver").resolve()
    assert f"files, {real}/fix/g00," in prompt and f"to {real}/agent-out/note.md" in prompt
    assert (w.fake("wulver") / "prompts" / "1.out").read_text().strip() == f"{real}/agent-out"


def test_a_commit_the_agent_made_itself_is_not_pushed_as_it_was(w):
    (w.fake("wulver") / "agent-script").write_text(
        "mkdir -p .github/workflows; echo 'on: push' > .github/workflows/x.yml; git init -q .; git add -A\n"
        "git -c user.name=a -c user.email=a@b commit -qm mine\n")
    fails_on(w, "bouchet")
    agent_does(w, agent_fixes="")
    watch(w)
    assert git("--git-dir", str(w.hub), "log", "--format=%s", f"main..{FIX}") == "The fix of g00 (HPC Hub)\n"
    assert "fix.txt" in files_proposed(w) and ".github/workflows/x.yml" not in files_proposed(w)


def test_git_starts_no_file_monitor_for_the_agent(w):
    (w.fake("wulver") / "agent-script").write_text('git config core.fsmonitor > "$FAKE/monitor"\n')
    fails_on(w, "bouchet")
    watch(w)
    assert (w.fake("wulver") / "monitor").read_text() == "false\n"
