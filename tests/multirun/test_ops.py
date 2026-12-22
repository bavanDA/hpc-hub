"""Setting up, sending, watching and stopping a run on several clusters (multirun/ops.py). Each "cluster" is the
local bash with its own home, fake gh and Slurm commands, and a folder of bare repos standing in for GitHub; the
stand-in SSH keeps every command it was given."""

import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from hpc_hub.core.config import AgentSettings, ClusterConfig, ComputeProfile
from hpc_hub.multirun import ops, run_files
from tests.multirun.world import RUN, git, jobs, make_fakes, system_path

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")
NAME = f"hpc-hub-run-{RUN}-"


class LocalSsh:
    """Runs what HPC Hub sends to a cluster in the local bash, as that cluster: its home, its fake commands."""

    def __init__(self, env: dict):
        self.env = env
        self.commands: list[str] = []
        self.broken = False
        self.first = ""  # shell before each command

    def node_argv(self, command: str) -> list[str]:
        self.commands.append(command)
        if self.broken:
            raise OSError("connection reset by peer")
        return ["env", "-i", *(f"{k}={v}" for k, v in self.env.items()), "bash", "-c", self.first + command]

    def run(self, command: str, timeout: float = 60) -> subprocess.CompletedProcess:
        self.commands.append(command)
        if self.broken:
            raise OSError("connection reset by peer")
        return subprocess.run(["bash", "-c", self.first + command], env=self.env, capture_output=True, text=True,
                              timeout=timeout)


class Session:
    def __init__(self, cid: str, env: dict, agent: str = "claude"):
        self.ssh = LocalSsh(env)
        self.cfg = ClusterConfig(id=cid, name=cid.capitalize(), profile=ComputeProfile(account="ab12",
                                                                                       partition="general"))
        if agent == "codex":
            self.cfg.codex = AgentSettings(command="codex", effort="high")


class Lab:
    def __init__(self, tmp: Path, agent: str = "wulver"):
        self.tmp = tmp
        self.github = tmp / "github"
        self.github.mkdir()
        self.sessions: dict[str, Session] = {}
        for cid in ("wulver", "expanse", "bouchet"):
            home, fake = tmp / cid / "home", tmp / cid / "fake"
            home.mkdir(parents=True)
            make_fakes(fake)
            env = {"PATH": f"{fake / 'bin'}:{system_path(tmp)}", "HOME": str(home), "USER": "jdoe",
                   "FAKE": str(fake), "GITHUB": str(self.github), "GIT_CONFIG_NOSYSTEM": "1", "LANG": "C",
                   "HPCHUB_PAUSE": "0.2"}
            self.sessions[cid] = Session(cid, env, "codex" if cid == "expanse" else "claude")
        proj = self.home("wulver") / "genes"
        (proj / "data").mkdir(parents=True)
        (proj / "run.slurm").write_text('echo "gene $2"\n')
        subprocess.run(["truncate", "-s", "60M", str(proj / "data" / "big.bin")], check=True)
        self.run = {"id": RUN, "project": "genes", "created": 1790000000,
                    "clusters": [{"id": "wulver", "name": "Wulver", "rank": 1,
                                  "agent": "claude" if agent == "wulver" else "", "folder": "~/genes"},
                                 {"id": "expanse", "name": "Expanse", "rank": 2,
                                  "agent": "codex" if agent == "expanse" else "",
                                  "folder": "~/work/genes"},
                                 {"id": "bouchet", "name": "Bouchet", "rank": 3,
                                  "agent": "claude" if agent == "bouchet" else "",
                                  "folder": "~/genes"}],
                    "jobs": jobs(3)}
        self.said: list[str] = []

    def home(self, cid: str) -> Path:
        return self.tmp / cid / "home"

    def fake(self, cid: str) -> Path:
        return self.tmp / cid / "fake"

    def base(self, cid: str) -> Path:
        return self.home(cid) / ".hpc-hub" / "runs" / RUN

    def log(self, cid: str, name: str) -> str:
        p = self.fake(cid) / name
        return p.read_text() if p.exists() else ""

    def setup(self, data: str = "none", **kw) -> dict:
        return ops.setup(self.sessions, self.run, "wulver", data, False, self.said.append, **kw)

    def submit(self) -> dict:
        return ops.submit(self.sessions, self.run, self.said.append)

    def repo(self) -> Path:
        return self.github / "jdoe" / "genes.git"

    def shared(self, path: str) -> str:
        res = subprocess.run(["git", "--git-dir", str(self.repo()), "show", path], capture_output=True, text=True)
        return res.stdout if res.returncode == 0 else ""


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def test_setup_puts_the_project_on_a_private_github_repo_and_on_every_cluster(lab):
    out = lab.setup("globus")
    assert out["ok"], out
    assert out["repo"] == "https://github.com/jdoe/genes" or out["repo"].endswith("jdoe/genes.git")
    b = out["branch"]  # git's own first branch name there (master here)
    assert b and b != run_files.BRANCH
    assert "repo create jdoe/genes --private --source . --remote origin --push" in lab.log("wulver", "gh.log")
    assert lab.shared(f"{b}:run.slurm") == 'echo "gene $2"\n'
    assert lab.shared(f"{b}:.gitignore").splitlines() == ["results/", "*.out", "slurm-*.out"]
    assert out["big_files"] == ["data/big.bin"] and lab.shared(f"{b}:data/big.bin") == ""  # too big for git
    runs = f"{run_files.BRANCH}:.hpchub/runs/{RUN}"
    assert '"fix_tries": 2' in lab.shared(f"{runs}/run.json")
    assert out["private"] and "one file for each failure" in lab.shared(f"{runs}/reports/README.md")
    assert lab.shared(f"{runs}/order/expanse").splitlines() == ["g01 0", "g02 1", "g00 2"]
    assert lab.shared(f"{runs}/bin/claim.sh").startswith("#!/bin/sh")
    assert lab.shared(f"{b}:.hpchub/runs") == ""  # your branch has none of it
    for cid, folder in (("expanse", "work/genes"), ("bouchet", "genes")):
        assert (lab.home(cid) / folder / "run.slurm").read_text() == 'echo "gene $2"\n'
        assert out["clusters"][cid]["ok"] and folder in out["clusters"][cid]["text"]
    assert out["data"] == {"how": "globus", "from": "wulver", "to": ["expanse", "bouchet"], "name": "genes",
                           "into": {"expanse": "~/work", "bouchet": "~"},
                           "same_name": {"expanse": True, "bouchet": True}, "skip": [".git"], "chats": False}
    assert lab.said[0] == "Putting the project on GitHub from Wulver"
    assert lab.setup()["data"] is None  # again: nothing to copy, and the second time is fine too


def test_setup_keeps_your_gitignore_and_your_remote(lab):
    proj = lab.home("wulver") / "genes"
    bare = lab.github / "jdoe" / "genes.git"
    git("init", "-q", "--bare", str(bare))
    (proj / ".gitignore").write_text("*.out\ndata/\n")
    git("init", "-q", cwd=proj)
    git("add", "-A", cwd=proj)
    git("commit", "-qm", "mine", cwd=proj)
    git("remote", "add", "origin", str(bare), cwd=proj)
    (proj / "run.slurm").write_text("# not committed yet\n")
    out = lab.setup()
    assert out["ok"], out
    assert "repo create" not in lab.log("wulver", "gh.log")
    assert lab.shared("main:.gitignore") == "*.out\ndata/\nresults/\nslurm-*.out\n"  # only what was missing
    assert out["ignored"] == ["results/", "slurm-*.out"] and out["uncommitted"] == 1
    assert lab.shared("main:run.slurm") == 'echo "gene $2"\n'  # your change stays yours


def test_without_gh_it_says_to_install_it_and_touches_no_other_cluster(lab):
    (lab.fake("wulver") / "bin" / "gh").unlink()
    out = lab.setup()
    assert not out["ok"] and "gh isn't installed" in out["clusters"]["wulver"]["text"]
    assert lab.sessions["expanse"].ssh.commands == [] and lab.sessions["bouchet"].ssh.commands == []


def test_gh_signed_out_says_to_sign_in(lab):
    (lab.fake("wulver") / "gh-signed-out").write_text("")
    out = lab.setup()
    assert "gh isn't signed in" in out["clusters"]["wulver"]["text"]


def test_a_folder_with_other_files_or_another_repo_is_not_used(lab):
    (lab.home("expanse") / "work" / "genes").mkdir(parents=True)
    (lab.home("expanse") / "work" / "genes" / "notes.txt").write_text("mine\n")
    other = lab.home("bouchet") / "genes"
    other.mkdir()
    git("init", "-q", cwd=other)
    git("remote", "add", "origin", "https://github.com/jdoe/thesis.git", cwd=other)
    out = lab.setup()
    assert not out["ok"] and out["clusters"]["wulver"]["ok"]
    assert "already has other files" in out["clusters"]["expanse"]["text"]
    assert "another git project (https://github.com/jdoe/thesis.git)" in out["clusters"]["bouchet"]["text"]
    assert (lab.home("expanse") / "work" / "genes" / "notes.txt").read_text() == "mine\n"


def test_a_cluster_that_is_not_connected_or_does_not_answer(lab):
    del lab.sessions["bouchet"]
    lab.sessions["expanse"].ssh.broken = True
    out = lab.setup()
    assert out["clusters"]["bouchet"] == {"ok": False, "text": "Bouchet isn't connected"}
    assert out["clusters"]["expanse"]["text"] == "Expanse didn't answer: connection reset by peer"
    assert out["clusters"]["wulver"]["ok"] and not out["ok"]


def test_a_public_repo_gets_no_reports_folder(lab):
    (lab.fake("wulver") / "gh-public").write_text("")
    out = lab.setup()
    assert out["ok"] and out["private"] is False
    assert lab.shared(f"{run_files.BRANCH}:.hpchub/runs/{RUN}/run.json")
    assert lab.shared(f"{run_files.BRANCH}:.hpchub/runs/{RUN}/reports/README.md") == ""


def test_a_repo_github_says_nothing_about_gets_none_either(lab):
    """Your own remote elsewhere, or gh signed out: nobody said it is private."""
    proj = lab.home("wulver") / "genes"
    git("init", "-q", "--bare", str(lab.github / "x.git"))
    git("init", "-q", cwd=proj)
    git("remote", "add", "origin", str(lab.github / "x.git"), cwd=proj)
    (lab.fake("wulver") / "bin" / "gh").unlink()
    out = lab.setup()
    assert out["clusters"]["wulver"]["ok"] and out["private"] is False


def test_submit_sends_each_clusters_order_and_starts_one_agent(lab):
    assert lab.setup()["ok"]
    (lab.fake("expanse") / "sbatch-max").write_text("2\n")
    out = lab.submit()
    assert out["wulver"]["jobs"] == {"g00": "500", "g01": "501", "g02": "502"} and out["wulver"]["error"] == ""
    assert out["wulver"]["watcher"] == "scrontab"
    cron = lab.log("wulver", "scrontab.txt")
    assert f"# hpc-hub-run-{RUN} begin" in cron and "*/5 * * * * sh " in cron and "#SCRON --account=ab12" in cron
    assert str(lab.home("wulver")) in cron  # the cluster's home written out
    sent = lab.log("expanse", "sbatch.log").splitlines()
    assert "g01" in sent[0] and "--nice=0" in sent[0] and "g02" in sent[1] and "--nice=1" in sent[1]
    assert out["expanse"]["jobs"] == {"g01": "500", "g02": "501"} and out["expanse"]["later"] == ["g00"]
    assert "Expanse took 2 jobs now. The other 1 go when there is room" in lab.said
    assert "claude --setting-sources" in (lab.base("wulver") / "agent.sh").read_text()
    for cid in ("expanse", "bouchet"):  # nothing but the jobs on the others: no core for an agent
        assert out[cid]["watcher"] == "" and out[cid]["error"] == ""
        assert lab.log(cid, "scrontab.txt") == "" and "watch" not in lab.log(cid, "sbatch.log")
        assert not (lab.base(cid) / "agent.sh").exists() and not (lab.base(cid) / "watch-job.sh").exists()
    events = lab.shared(f"{run_files.BRANCH}:.hpchub/runs/{RUN}/events.log")
    assert events.count(" submitted ") == 8


def test_the_agent_is_a_small_job_where_scrontab_is_off(tmp_path):
    lab = Lab(tmp_path, agent="expanse")
    assert lab.setup()["ok"]
    (lab.fake("expanse") / "scrontab-off").write_text("")
    out = lab.submit()
    assert out["expanse"]["watcher"] == "job:503" and lab.log("expanse", "scrontab.txt") == ""
    assert lab.log("expanse", "sbatch.log").splitlines()[-1] == "--parsable watch-job.sh"
    watch_job = (lab.base("expanse") / "watch-job.sh").read_text()
    assert f"#SBATCH --job-name={NAME}watch" in watch_job and "#SBATCH --time=1-00:00:00" in watch_job
    assert "codex --no-daemon exec" in (lab.base("expanse") / "agent.sh").read_text()
    assert "model_reasoning_effort=high" in (lab.base("expanse") / "agent.sh").read_text()
    assert out["wulver"]["watcher"] == "" and lab.log("wulver", "scrontab.txt") == ""


def test_the_agents_small_job_never_takes_a_whole_node(tmp_path, monkeypatch):
    from hpc_hub.compute.limits import Limits
    lab = Lab(tmp_path)
    lab.run["clusters"][0].update(partition="compute")
    monkeypatch.setattr(ops.slurm_limits, "cached", lambda cid: Limits(
        partitions={"compute": 2880, "general": 2880}, default_partition="compute",
        rules={"compute": {"OverSubscribe": "EXCLUSIVE"}}))
    assert lab.setup()["ok"]
    assert lab.submit()["wulver"]["error"] == ""
    assert "--partition=compute" in lab.log("wulver", "sbatch.log")
    assert "#SCRON --partition=general" in lab.log("wulver", "scrontab.txt")


def test_tidy_says_what_is_left(lab):
    assert lab.setup()["ok"]
    lab.submit()
    s = lab.sessions["bouchet"]
    assert ops.tidy(s, RUN, "bouchet") == "open"
    ops.stop(lab.sessions, lab.run, lab.said.append)
    assert ops.tidy(s, RUN, "bouchet") == "stopped"
    assert ops.tidy(s, "r000000", "bouchet") == ""  # no such run there


def test_submit_bills_the_account_and_qos_picked_for_a_cluster(lab):
    lab.run["clusters"][0].update(account="abc123", qos="high")
    assert lab.setup()["ok"]
    out = lab.submit()
    assert out["wulver"]["jobs"] and out["wulver"]["error"] == ""
    sent = lab.log("wulver", "sbatch.log").splitlines()
    assert sent and all("--account=abc123" in x and "--qos=high" in x for x in sent)
    assert "#SCRON --account=abc123" in lab.log("wulver", "scrontab.txt")  # the watcher too
    assert "--account=abc123" in (lab.base("wulver") / "submit.sh").read_text()  # and every resubmit
    other = lab.log("bouchet", "sbatch.log")
    assert "--account=ab12" in other and "abc123" not in other and "--qos" not in other  # its own settings


def test_submit_before_setup_says_so(lab):
    out = lab.submit()
    assert "isn't a copy of the project from GitHub" in out["wulver"]["error"]
    assert lab.log("wulver", "sbatch.log") == ""


def board_cells(board: dict) -> dict:
    return {j["name"]: j["cells"] for j in board["jobs"]}


def test_status_and_stop_over_a_run(lab):
    assert lab.setup()["ok"]
    lab.submit()
    # wulver's g00 starts and ends: Slurm would run job.sh; here the test does
    wulver = lab.sessions["wulver"]
    q = lab.fake("wulver") / "squeue.txt"
    q.write_text(q.read_text().replace(f"500|{NAME}g00|PENDING", ""))
    job = subprocess.run(["sh", str(lab.base("wulver") / "job.sh"), "g00"], capture_output=True, text=True,
                         env={**wulver.ssh.env, "SLURM_JOB_ID": "500"})
    assert job.returncode == 0 and job.stdout == "gene 0\n", job.stderr
    # HPC Hub visits expanse: wulver has g00, so its waiting copy goes
    assert ops.tidy(lab.sessions["expanse"], RUN, "expanse") == "open"
    q = lab.fake("bouchet") / "squeue.txt"
    q.write_text(q.read_text().replace(f"|{NAME}g02|PENDING", f"|{NAME}g02|RUNNING"))
    folders = {c["id"]: c["folder"] for c in lab.run["clusters"]}
    board = ops.status(lab.sessions, RUN, folders)
    cells = board_cells(board)
    assert cells["g00"] == {"wulver": "done", "expanse": "cancelled", "bouchet": "waiting"}
    assert cells["g02"]["bouchet"] == "running" and cells["g01"]["expanse"] == "waiting"
    assert board["jobs"][0]["claimed_by"] == "wulver"
    assert board["watchers"]["expanse"] == {"agent": "", "last_look": None, "kind": ""}
    assert board["watchers"]["wulver"]["agent"] == "claude"
    assert board["watchers"]["wulver"]["last_look"] is None and board["watchers"]["wulver"]["kind"] == "scrontab"
    assert any(" wulver finished g00 " in e for e in board["events"]) and board["notes"] == []
    assert all(c["answered"] for c in board["clusters"].values())

    del lab.sessions["bouchet"]  # not connected: its cells come from what it logged
    board = ops.status(lab.sessions, RUN, folders)
    assert board_cells(board)["g00"]["bouchet"] == "waiting" and not board["clusters"]["bouchet"]["answered"]

    out = ops.stop(lab.sessions, lab.run, lab.said.append)
    assert out["bouchet"]["error"] == "Bouchet isn't connected"
    assert out["wulver"]["ok"] and out["wulver"]["cancelled"] == {"g01": "501", "g02": "502"}
    assert out["expanse"]["cancelled"] == {"g01": "500", "g02": "501"}  # its g00 (502) went before
    assert f"# hpc-hub-run-{RUN}" not in lab.log("wulver", "scrontab.txt")
    assert (lab.base("wulver") / "stopped").exists()


def test_stop_where_nothing_was_set_up_cancels_by_name(lab):
    (lab.fake("bouchet") / "squeue.txt").write_text(f"7|{NAME}g00|PENDING\n8|{NAME}watch|PENDING\n9|bench|PENDING\n")
    out = ops.stop({"bouchet": lab.sessions["bouchet"]}, {"id": RUN, "clusters": [lab.run["clusters"][2]]},
                   lab.said.append)
    assert out["bouchet"]["ok"] and out["bouchet"]["cancelled"] == {"g00": "7"}
    assert "9" not in lab.log("bouchet", "scancel.log").split()


def test_runs_lists_the_runs_of_a_project_folder(lab):
    assert lab.setup()["ok"]
    found = ops.runs(lab.sessions["expanse"].ssh, "~/work/genes")
    assert [r["id"] for r in found] == [RUN] and found[0]["clusters"][1]["folder"] == "~/work/genes"
    assert ops.runs(lab.sessions["expanse"].ssh, "~/nowhere") == []


# canned answers

def test_status_answer_is_read_in_parts():
    text = ("@@LOOK\n1790000300\n\n@@WATCHER\njob:77\n\n@@QUEUE\n501|hpc-hub-run-r3fa91c-g01|PENDING\n"
            '@@RUN\n{"id": "r3fa91c", "clusters": [], "jobs": []}\n@@FILE claims/g00\nwulver 1000 1\n'
            "@@FILE order/wulver\ng00 0\ng01 1\n@@EVENTS\n1000 wulver claimed g00 first\n@@NOTES\n# Notes\n@@END\n")
    st = ops.parse_status(text)
    assert st["look"] == 1790000300 and st["watcher"] == "job:77"
    assert st["queue"] == {"hpc-hub-run-r3fa91c-g01": "PENDING"} and st["run"]["id"] == "r3fa91c"
    assert st["claims"] == {"g00": ["wulver", "1000", "1"]} and st["order"] == {"wulver": ["g00", "g01"]}
    assert st["events"] == ["1000 wulver claimed g00 first"]
    assert ops.parse_status("@@LOOK\n\n@@END\n")["queue"] is None  # squeue didn't answer: not "nothing waits"


def test_notes_are_read_by_their_headings():
    text = ("# Shared notes of run r3fa91c\n\n## 2026-12-08T10:00:00Z Claude on expanse\n\ng01 ran out of memory.\n"
            "Now 600G.\n\n## 2026-12-08T11:00:00Z ChatGPT on wulver\n\n### details\nok\n")
    assert ops.parse_notes(text) == [
        {"time": "2026-12-08T10:00:00Z", "who": "Claude on expanse", "text": "g01 ran out of memory.\nNow 600G."},
        {"time": "2026-12-08T11:00:00Z", "who": "ChatGPT on wulver", "text": "### details\nok"}]


@pytest.mark.parametrize("rc,says,usable", [
    ("0", "#SCRON -t 1\n0 3 * * * x", True), ("1", "no crontab for jdoe", True),
    ("1", "scrontab: error: scrontab is disabled on this cluster", False), ("127", "", False),
    ("1", "slurm_load_ctl_conf error", False)])
def test_scrontab_is_used_only_where_it_works(rc, says, usable):
    assert ops.scrontab_usable(rc, says) is usable


@pytest.mark.parametrize("a,b,same", [
    ("https://github.com/jdoe/genes.git", "git@github.com:jdoe/genes", True),
    ("https://github.com/jdoe/genes", "ssh://git@github.com/jdoe/genes.git/", True),
    ("https://github.com/jdoe/genes", "https://github.com/jdoe/thesis", False), ("", "", False)])
def test_same_repo_whatever_the_url(a, b, same):
    assert ops.same_repo(a, b) is same


def test_repo_name_from_the_project_or_folder():
    assert ops.repo_name({"project": "my genes!"}, "~/x") == "my-genes"
    assert ops.repo_name({}, "/scratch/jdoe/thesis/") == "thesis"


def test_a_cell_left_the_queue_with_nothing_logged():
    ev = [(1, "wulver", "submitted", "g00", "", ""), (2, "expanse", "started", "g01", "", "")]
    assert ops._cell("g00", "wulver", None, True, ev, "") == "cancelled"  # cancelled by hand
    assert ops._cell("g00", "wulver", None, False, ev, "") == "waiting"  # its queue unknown
    assert ops._cell("g01", "expanse", None, True, ev, "expanse") == "failed"  # killed (time, memory)
    assert ops._cell("g01", "expanse", "RUNNING", True, ev, "expanse") == "running"
    assert ops._cell("g02", "wulver", None, True, ev, "") == "waiting"  # not sent yet (a full queue)
    ev.append((3, "wulver", "resubmitted", "g00", "", ""))
    assert ops._cell("g00", "wulver", "PENDING", True, ev, "") == "fixed"  # waits again, with the fix


def test_a_claim_ends_with_the_next_fix():
    ev = [(1, "wulver", "fixed", "g00", "try 1", ""), (2, "wulver", "fixed", "g01", "try 1", "")]
    assert ops._round("g00", ev) == 1
    assert ops._owner(["expanse", "1000", "2", "0"], 1) == ""
    assert ops._owner(["expanse", "1000", "2", "1"], 1) == "expanse"
    assert ops._owner(["expanse", "1000", "2"], 1) == "expanse"  # an older HPC Hub's run: who fixed it kept it
    assert ops._owner([], 0) == ""


def test_the_app_names_every_state_a_cell_can_have():
    """The Jobs page's board (app/src/components/multirun/board.ts) has words for each cell status() returns."""
    import json
    import re
    root = Path(__file__).resolve().parents[2]
    app = re.search(r"const CELLS = \[([^\]]*)\]", (root / "app/src/components/multirun/board.ts").read_text())
    known = set(re.findall(r"'(\w+)'", app.group(1)))
    words = json.loads((root / "hpc_hub/locales/en.json").read_text())["multirun"]["cell"]
    cells = set(ops.CELL.values()) | {"waiting", "running", "failed", "cancelled"}  # also from the live queue
    assert cells <= known and known <= set(words)


def many(n: int) -> list[dict]:
    return [{"name": f"train-seed-{i:05d}", "script": "scripts/train_model.sh", "mem": "8G", "cores": 1,
             "time": "1:00:00", "args": f"--config configs/experiment_a.yaml --seed {i} --out o/{i * 7919 % 100003:x}"}
            for i in range(n)]


def sends_nothing(lab, cid: str) -> None:
    """Jobs here off: the cluster gets every file of the run and none of its jobs."""
    next(c for c in lab.run["clusters"] if c["id"] == cid)["jobs"] = False


def test_a_run_of_ten_thousand_jobs_is_set_up_and_its_files_arrive(lab):
    """Its files went inside the command, which is one argument on the cluster: Linux ends that at 128 KiB."""
    lab.run["jobs"] = many(10_000)
    sends_nothing(lab, "expanse")
    out = lab.setup()
    assert out["ok"], out["clusters"]
    runs = f"{run_files.BRANCH}:.hpchub/runs/{RUN}"
    assert len(lab.shared(f"{runs}/order/wulver").splitlines()) == 10_000
    assert "train-seed-09999" in lab.shared(f"{runs}/run.json")
    sent = ops.submit({"expanse": lab.sessions["expanse"]}, lab.run, lab.said.append)["expanse"]
    assert not sent["error"], sent
    job = lab.base("expanse") / "job.sh"
    assert job.read_text() == run_files.job_script(run_files.normalized(lab.run), "expanse")
    assert os.access(job, os.X_OK) and not os.access(lab.base("expanse") / "conf", os.X_OK)
    assert max(len(c) for s in lab.sessions.values() for c in s.ssh.commands) < 60_000


def test_the_names_of_ten_thousand_jobs_reach_the_queue(lab):
    """They went as arguments of one command too. Slurm turns the first down here, so the test ends soon."""
    lab.run["jobs"] = [{**j, "name": j["name"] + "-with-a-long-name"} for j in many(10_000)]
    assert lab.setup()["ok"]
    (lab.fake("bouchet") / "sbatch-fails").write_text("sbatch: error: QOSMaxSubmitJobPerUserLimit\n")
    sent = ops.submit({"bouchet": lab.sessions["bouchet"]}, lab.run, lab.said.append)["bouchet"]
    assert "QOSMaxSubmitJobPerUserLimit" in sent["error"] and len(sent["later"]) == 10_000, sent["error"]


CUT = {"the connection": "head -c 3000 | ", "the disk": "ulimit -f 40; "}  # 40 KiB a file at most


@pytest.mark.parametrize("what", CUT)
def test_files_cut_off_on_their_way_leave_the_ones_that_are_there(lab, what):
    lab.run["jobs"] = many(2000)
    sends_nothing(lab, "expanse")
    assert lab.setup()["ok"]
    ssh = lab.sessions["expanse"].ssh
    one = {"expanse": lab.sessions["expanse"]}
    assert not ops.submit(one, lab.run, lab.said.append)["expanse"]["error"]
    base = lab.base("expanse")

    def there() -> dict:
        return {str(p.relative_to(base)): p.read_bytes() for p in base.rglob("*")
                if p.is_file() and "sync" not in p.parts}
    before, hub = there(), sorted(p.name for p in lab.base("expanse").parents[1].iterdir())
    lab.run["jobs"] = [{**j, "args": j["args"] + " --again"} for j in lab.run["jobs"]]
    plain = ssh.node_argv

    def cut(command: str) -> list[str]:
        argv = plain(command)
        return [*argv[:-1], CUT[what] + "bash -c " + shlex.quote(argv[-1])] if what == "the connection" else argv
    ssh.node_argv = cut
    ssh.first = "" if what == "the connection" else CUT[what]
    out = ops.submit(one, lab.run, lab.said.append)["expanse"]
    assert there() == before
    assert "Expanse" in out["error"] and not out["jobs"], out
    assert sorted(p.name for p in lab.base("expanse").parents[1].iterdir()) == hub  # nothing left behind
    ssh.node_argv, ssh.first = plain, ""
    assert not ops.submit(one, lab.run, lab.said.append)["expanse"]["error"]
    assert "--again" in (base / "job.sh").read_text()


def test_two_clusters_with_one_home_folder_go_one_after_another_and_both_get_the_jobs(lab):
    """The run's files are in the home folder: side by side, one cluster's jobs would go with the other's settings."""
    assert lab.setup()["ok"]
    lab.sessions["bouchet"].ssh.env = {**lab.sessions["bouchet"].ssh.env, "HOME": str(lab.home("expanse"))}
    lab.sessions["bouchet"].cfg.profile = ComputeProfile(account="cd34", partition="day")
    lab.run["clusters"][2]["folder"] = "~/work/genes"
    out = lab.submit()
    assert [len(out[c]["jobs"]) for c in ("expanse", "bouchet")] == [3, 3], out
    for cid, account in (("expanse", "ab12"), ("bouchet", "cd34")):
        log = lab.log(cid, "sbatch.log").splitlines()
        assert len(log) == 3 and all(f"--account={account}" in line for line in log)


def test_a_setup_cut_off_leaves_the_runs_files_as_they_were(lab):
    assert lab.setup()["ok"]
    ssh = lab.sessions["wulver"].ssh
    plain = ssh.node_argv
    ssh.node_argv = lambda command: [*plain(command)[:-1], f"head -c 500 | bash -c {shlex.quote(command)}"]
    lab.run["jobs"] = jobs(4)
    out = lab.setup()
    assert not out["ok"] and "Only part of" in out["clusters"]["wulver"]["text"], out
    sync = lab.base("wulver") / "sync"
    assert git("status", "--porcelain", cwd=sync) == ""
    ssh.node_argv = plain
    assert lab.setup()["ok"] and "g03" in lab.shared(f"{run_files.BRANCH}:.hpchub/runs/{RUN}/run.json")
