"""A whole run on several clusters with nothing of HPC Hub stood in for: the agent's hpchub command writes to the
mailbox, the laptop's reader (mailbox.Poller) answers through the real handlers, part A's real ops and scripts do
the work, and the Projects page's real copy brings the data. Each "cluster" is the local bash with its own home and
fake Slurm, gh and claude (tests/multirun/world.py), its SSH a shell in that home; bare repos stand in for GitHub,
and the app's question is answered by the test."""

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import multirun as api
from hpc_hub.api.methods import projects as project_list
from hpc_hub.api.methods import projects_copy
from hpc_hub.compute.limits import Limits
from hpc_hub.core.config import ClusterConfig, ComputeProfile
from hpc_hub.multirun import install, mailbox, run_files, visits
from hpc_hub.projects import store
from hpc_hub.projects.store import Project
from tests.multirun.world import git, make_fakes, system_path

# macOS: its BSD tools differ from the clusters' GNU ones and the submit step fails there only; HPC Hub has no macOS
# users (owner, 2026-12-08), so it is not chased. Clusters run Linux, where this runs.
pytestmark = pytest.mark.skipif(sys.platform in ("win32", "darwin") or not shutil.which("git"),
                                reason="the local bash stands in for the clusters (Linux tools); needs git")

JOBS = [{"name": f"g{i:02d}", "script": "run.slurm", "args": f"--gene {i}", "mem": "64G", "cores": 8,
         "time": "12:00:00"} for i in range(3)]
RANKED = [{"id": "wulver", "rank": 1, "agent": "claude"}, {"id": "expanse", "rank": 2}, {"id": "bouchet", "rank": 3}]


class ClusterShell:
    """SSH to one stand-in cluster: every command runs in the local bash with that cluster's environment only."""

    def __init__(self, env: dict):
        self.env = env
        self.commands: list[str] = []

    def argv(self, command: str, tty: bool = False) -> list[str]:
        return ["env", "-i", *[f"{k}={v}" for k, v in self.env.items()], "bash", "-c", command]
    node_argv = argv

    def run(self, command: str, timeout: float = 60, fast=None) -> subprocess.CompletedProcess:
        self.commands.append(command)
        return subprocess.run(self.argv(command), capture_output=True, text=True, timeout=timeout)
    read = on_login = run

    def popen(self, command: str, **kwargs) -> subprocess.Popen:
        return subprocess.Popen(self.argv(command), stdin=subprocess.DEVNULL, text=True, **kwargs)


class Session:
    def __init__(self, cid: str, env: dict, mem_gb: int):
        self.cfg = ClusterConfig(id=cid, name=cid.capitalize(), profile=ComputeProfile(account="ab12",
                                                                                       partition="general"))
        self.ssh = ClusterShell(env)
        self.connected = True
        self.limits = Limits(partitions={"general": 4320}, default_partition="general", cores={"general": 64},
                             memory_gb={"general": mem_gb}, default_account="ab12")


class Hub:
    """The app's side the handlers talk to: your answer to each question, the clusters' logs, the copy events."""
    blocked = False

    def __init__(self, sessions: dict):
        self.sessions = sessions
        self.yes, self.asked, self.lines, self.events = True, [], [], []

    def yes_no(self, title, text, yes="", cluster="", name=""):
        self.asked.append((title, text, cluster))
        return self.yes

    def log(self, s, line):
        self.lines.append((s.cfg.id, line))

    def emit(self, name, data):
        self.events.append((name, data))

    def connected(self, cluster):
        return self.sessions[cluster]


class Lab:
    def __init__(self, tmp: Path, monkeypatch):
        self.tmp = tmp
        github = tmp / "github"
        github.mkdir()
        sessions = {}
        for cid, mem in (("wulver", 512), ("expanse", 256), ("bouchet", 32)):  # bouchet's nodes are too small
            home, fake = self.home(cid), self.fake(cid)
            home.mkdir(parents=True)
            make_fakes(fake)
            env = {"PATH": f"{fake / 'bin'}:{system_path(tmp)}", "HOME": str(home), "USER": "jdoe",
                   "FAKE": str(fake), "GITHUB": str(github), "GIT_CONFIG_NOSYSTEM": "1", "LANG": "C",
                   "HPCHUB_PAUSE": "0.2"}
            sessions[cid] = Session(cid, env, mem)
        self.hub = Hub(sessions)
        monkeypatch.setattr(hub_mod, "_hub", self.hub)
        monkeypatch.setattr(api, "_poller", None)
        monkeypatch.setattr(api, "_copies", {})
        monkeypatch.setattr(visits, "FILE", tmp / "turbo-runs.json")
        monkeypatch.setattr(api, "rounds", lambda: visits.Visits(dict, every=0.01))  # the test goes round itself
        # the project on wulver: a job script that fails when asked to, and data git doesn't carry
        self.project = self.home("wulver") / "genes"
        (self.project / "data").mkdir(parents=True)
        (self.project / "run.slurm").write_text('echo "gene $2"\n[ -z "${FAIL:-}" ]\n')
        (self.project / ".gitignore").write_text("data/\n")
        (self.project / "data" / "input.txt").write_text("ACGT\n")
        monkeypatch.setattr(store, "PROJECTS_FILE", tmp / "projects.toml")
        # each cluster's shared list of projects is in its own home here (each lab signs in anew, and the home folder is
        # kept by sign-in), whatever ran before
        monkeypatch.setattr(project_list, "_synced", {})
        store.save([Project("genes", "wulver", str(self.project))], store.PROJECTS_FILE)
        # hpchub and its skill on each cluster, as the app's Run on several clusters puts them
        for s in sessions.values():
            assert s.ssh.run(install.install_line()).returncode == 0
        ctx = api.context()
        self.poller = mailbox.Poller(api._up, lambda req, cid: api.handlers.handle(req, cid, ctx))

    def home(self, cid: str) -> Path:
        return self.tmp / cid / "home"

    def fake(self, cid: str) -> Path:
        return self.tmp / cid / "fake"

    def log(self, cid: str, name: str) -> str:
        p = self.fake(cid) / name
        return p.read_text() if p.exists() else ""

    def hpchub(self, op: str, args: dict | None = None, cid: str = "wulver", folder: Path | None = None) -> dict:
        """The agent runs hpchub in the project's folder on cid; the laptop's mailbox reader answers it."""
        env = self.hub.sessions[cid].ssh.env
        argv = [sys.executable, str(self.home(cid) / install.BIN), op, *([json.dumps(args)] if args else [])]
        proc = subprocess.Popen(argv, cwd=folder or self.project, env=env, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        end = time.monotonic() + 180
        while proc.poll() is None and time.monotonic() < end:
            for c in self.hub.sessions:
                self.poller.lively(c)  # read now: no waiting for the next tick
            self.poller.pass_once(wait=True)
            time.sleep(0.05)
        out, err = proc.communicate(timeout=30)
        assert proc.returncode in (0, 1), (proc.returncode, err)
        return {"ok": proc.returncode == 0, "out": json.loads(out) if proc.returncode == 0 else None, "err": err}

    def base(self, cid: str, rid: str) -> Path:
        return self.home(cid) / run_files.HOME_RUNS / rid

    def run_job(self, cid: str, rid: str, job: str, slurm_id: str, **env) -> subprocess.CompletedProcess:
        """Slurm starts the copy of job on cid: it leaves the queue and job.sh runs (claim first, then the script)."""
        q = self.fake(cid) / "squeue.txt"
        q.write_text("".join(line + "\n" for line in q.read_text().splitlines()
                             if not line.startswith(f"{slurm_id}|")))
        return subprocess.run(["sh", str(self.base(cid, rid) / "job.sh"), job], capture_output=True, text=True,
                              env={**self.hub.sessions[cid].ssh.env, "SLURM_JOB_ID": slurm_id, **env}, timeout=120)

    def watch(self, cid: str, rid: str) -> None:
        """One look of the cluster's watcher, as scrontab starts it."""
        res = subprocess.run(["sh", str(self.base(cid, rid) / "sync" / run_files.RUNS / rid / "bin" / "watch.sh"),
                              rid, cid], capture_output=True, text=True, env=self.hub.sessions[cid].ssh.env,
                             timeout=120)
        assert res.returncode == 0, res.stderr


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "laptop"))  # the app's own files: never the real ones
    return Lab(tmp_path, monkeypatch)


def wait_for_copies(rid: str) -> None:
    end = time.monotonic() + 60
    while api._copying(rid) and time.monotonic() < end:
        time.sleep(0.1)
    assert not api._copying(rid)


def test_a_run_from_the_agents_first_question_to_stop(lab):
    # what the clusters allow, and the plan: bouchet's 32G nodes take none of the 64G jobs
    found = lab.hpchub("clusters")["out"]["clusters"]
    assert {c["id"]: c["limits"]["max_node_mem_gb"] for c in found} == {"wulver": 512, "expanse": 256, "bouchet": 32}
    assert [c["here"] for c in found] == [True, False, False]
    planned = lab.hpchub("plan", {"jobs": JOBS, "clusters": RANKED})["out"]
    assert [(c["id"], c["eligible"], c["order"]) for c in planned["clusters"]] == [
        ("wulver", True, ["g00", "g01", "g02"]), ("expanse", True, ["g01", "g02", "g00"]), ("bouchet", False, [])]
    assert lab.hub.asked == []  # reading asks nothing

    # setup: you say yes in the app; the project goes on GitHub and to expanse; the data the Projects page copies
    got = lab.hpchub("setup", {"jobs": JOBS, "clusters": RANKED, "data": "laptop"})
    assert got["ok"], got["err"]
    setup = got["out"]
    rid = setup["run"]
    (title, text, cid), = lab.hub.asked
    assert cid == "wulver" and "genes on Wulver, Expanse" in text and "Left out" in text and "Bouchet" in text
    assert setup["clusters"] == ["wulver", "expanse"] and setup["left_out"][0]["id"] == "bouchet"
    assert setup["setup"]["ok"] and setup["setup"]["clusters"]["expanse"]["folder"] == "~/genes"
    clone = lab.home("expanse") / "genes"
    assert (clone / "run.slurm").read_text() == (lab.project / "run.slurm").read_text()
    assert setup["copies"]["skipped"] == [] and list(setup["copies"]["started"]) == ["expanse"]
    wait_for_copies(rid)
    assert (clone / "data" / "input.txt").read_text() == "ACGT\n"  # git left it out; the copy brought it
    assert not (lab.home("bouchet") / "genes").exists()
    shared = json.loads(git("--git-dir", str(lab.tmp / "github" / "jdoe" / "genes.git"), "show",
                            f"{run_files.BRANCH}:{run_files.RUNS}/{rid}/run.json"))
    assert [c["id"] for c in shared["clusters"]] == ["wulver", "expanse"]
    assert shared["clusters"][1]["max_node_mem_gb"] == 256

    # submit: asked again, then every job on both clusters, the agent on wulver only
    got = lab.hpchub("submit", {"run": rid})
    assert got["ok"], got["err"]
    sent = got["out"]
    assert "3 jobs on Wulver, Expanse (6 copies in all)" in lab.hub.asked[-1][1]
    assert sent["wulver"]["jobs"] == {"g00": "500", "g01": "501", "g02": "502"} and sent["wulver"]["error"] == ""
    assert sent["expanse"]["jobs"] == {"g01": "500", "g02": "501", "g00": "502"}
    assert "The run's agent: Claude on Wulver." in lab.hub.asked[-1][1]
    assert sent["wulver"]["watcher"] == "scrontab" and sent["expanse"]["watcher"] == "" and "bouchet" not in sent
    assert visits.load()[rid]["clusters"] == ["expanse"]
    assert f"--job-name=hpc-hub-run-{rid}-g00" in lab.log("wulver", "sbatch.log")
    assert lab.log("bouchet", "sbatch.log") == ""

    # g00 starts on wulver, so HPC Hub's visit cancels expanse's waiting copy (502 there)
    job = lab.run_job("wulver", rid, "g00", "500")
    assert job.returncode == 0 and "gene 0" in job.stdout, job.stderr
    assert visits.visit(api._up()) == 1
    assert lab.log("expanse", "scancel.log") == "502\n"
    board = lab.hpchub("status", {"run": rid})["out"]
    cells = {j["name"]: j["cells"] for j in board["jobs"]}
    assert cells["g00"] == {"wulver": "done", "expanse": "cancelled"}
    assert cells["g01"] == {"wulver": "waiting", "expanse": "waiting"}
    assert board["jobs"][0]["claimed_by"] == "wulver" and all(c["answered"] for c in board["clusters"].values())
    assert board["watchers"]["expanse"]["agent"] == "" and board["watchers"]["wulver"]["kind"] == "scrontab"

    # g01 starts first on expanse and fails: the agent on wulver reads why on GitHub, writes a note and opens it again
    job = lab.run_job("expanse", rid, "g01", "500", FAIL="1")
    assert job.returncode == 1
    (lab.fake("expanse") / "sacct" / "500").write_text("FAILED\n")
    (lab.fake("wulver") / "agent-note").write_text("g01 failed: FAIL was set. Unset it.\n")
    lab.watch("wulver", rid)
    assert (lab.fake("expanse") / "prompts").exists() is False  # no agent there
    assert "failed on expanse (Slurm job 500, exit 1)" in (lab.fake("wulver") / "prompts" / "1.md").read_text()
    notes = lab.hpchub("notes", {"run": rid})["out"]["notes"]
    assert [n["text"] for n in notes] == ["g01 failed: FAIL was set. Unset it."] and "on wulver" in notes[0]["who"]
    visits.visit(api._up())
    board = lab.hpchub("status", {"run": rid})["out"]
    assert any(" wulver fixed g01 " in e for e in board["events"])
    g01 = next(j for j in board["jobs"] if j["name"] == "g01")
    assert g01["cells"] == {"wulver": "fixed", "expanse": "fixed"} and g01["claimed_by"] == ""  # waits on both again

    # stop: asked, then every waiting copy and the agent go
    asked = len(lab.hub.asked)
    got = lab.hpchub("stop", {"run": rid})
    assert got["ok"], got["err"]
    assert len(lab.hub.asked) == asked + 1 and lab.hub.asked[-1][0] == "Stop the run?"
    stopped = got["out"]
    assert stopped["wulver"]["ok"] and set(stopped["wulver"]["cancelled"]) == {"g01", "g02"}
    assert stopped["expanse"]["ok"] and set(stopped["expanse"]["cancelled"]) == {"g01", "g02"}
    assert f"hpc-hub-run-{rid}" not in lab.log("wulver", "scrontab.txt") + lab.log("expanse", "scrontab.txt")
    assert (lab.fake("wulver") / "squeue.txt").read_text() == ""
    assert visits.visit(api._up()) == 0 and visits.load() == {}  # nothing left to visit
    # the Jobs page finds the run in the project, and no other: the projects are this test's own
    assert {p.path for p in store.load(store.PROJECTS_FILE)} <= {str(lab.project), str(clone), "~/genes"}
    listed = api.runs()
    assert [r["id"] for r in listed["runs"]] == [rid], "\n".join(  # what each listed run is, when one is too many
        f"{r['id']} folder={r['folder']} created={r['created']} jobs={r['jobs']} clusters={r['clusters']}"
        for r in listed["runs"])


def test_a_no_in_the_app_runs_nothing(lab):
    lab.hub.yes = False
    got = lab.hpchub("setup", {"jobs": JOBS, "clusters": RANKED, "data": "laptop"})
    assert not got["ok"] and "said no" in got["err"]
    assert len(lab.hub.asked) == 1
    assert lab.log("wulver", "gh.log") == "" and not (lab.project / ".git").exists()
    assert not (lab.home("expanse") / "genes").exists() and not (lab.tmp / "github" / "jdoe").exists()
    assert projects_copy._running == {}

    # a run set up with your yes, then a no to submit: no job goes anywhere
    lab.hub.yes = True
    got = lab.hpchub("setup", {"jobs": JOBS, "clusters": RANKED})
    assert got["ok"], got["err"]
    rid = got["out"]["run"]
    lab.hub.yes = False
    got = lab.hpchub("submit", {"run": rid})
    assert not got["ok"] and "said no" in got["err"]
    assert lab.log("wulver", "sbatch.log") == lab.log("expanse", "sbatch.log") == ""
    assert lab.log("wulver", "scrontab.txt") == ""
