"""Jobs here, a box on each cluster in the Turbo window (on unless you turn it off): off, that cluster stays in the run
(it may hold the project or run the agent, it gets the sync clone and shows on the board) but no job is ever sent
there, and the size check doesn't apply to it. Like the SU cap it is yours: it comes from your picks only, never
from the agent. The owner's case: the project and the agent on Yale, whose queue takes no 128-core job; the jobs
on Wulver only."""

import json
import shutil
import subprocess

import pytest

from hpc_hub.agents import permissions
from hpc_hub.compute.limits import Limits
from hpc_hub.core.config import AgentSettings, ClusterConfig, ComputeProfile
from hpc_hub.multirun import handlers, ops, picks, run_files, visits
from hpc_hub.multirun.mailbox import Request
from hpc_hub.multirun.plan import make_plan
from tests.multirun import test_ops
from tests.multirun.test_handlers import World
from tests.multirun.world import RUN, jobs
from tests.multirun.world import World as Slurm

PROJECT = "/home/jdoe/proj"
BIG = [{"name": "train-1", "mem": "200G", "cores": 128}, {"name": "train-2", "mem": "200G", "cores": 128}]


def a_pick(cid, rank, **kw):
    return {"id": cid, "rank": rank, "folder": "~/proj", "partition": "", "account": "", "qos": "", "agent": "", **kw}


@pytest.fixture
def file(tmp_path, monkeypatch):
    monkeypatch.setattr(picks, "PICKS_FILE", tmp_path / "cluster-picks.json")  # never the real settings


# -- the window ------------------------------------------------------------------------------------------------

def test_the_window_keeps_jobs_here_off_and_nothing_where_it_is_on(file):
    got = picks.save("yale", PROJECT, [a_pick("yale", 1, agent="claude", jobs=False), a_pick("wulver", 2, jobs=True)])
    assert [p.get("jobs") for p in got] == [False, None]  # on is the default: picks as before
    assert [p.get("jobs") for p in picks.load("yale", PROJECT)] == [False, None]
    assert "jobs" not in picks.cleaned([a_pick("wulver", 1, jobs="no")])[0]  # only false turns it off


def test_every_cluster_off_is_refused_in_the_window(file):
    with pytest.raises(ValueError, match="Jobs here"):
        picks.save("yale", PROJECT, [a_pick("yale", 1, jobs=False), a_pick("wulver", 2, jobs=False)])
    assert picks.load("yale", PROJECT) == []


def test_the_chat_line_says_which_cluster_takes_no_jobs():
    got = picks.cleaned([a_pick("yale", 1, agent="claude", jobs=False), a_pick("wulver", 2, su_cap=900)])
    text = picks.message(got, {"yale": "Yale", "wulver": "Wulver"})
    assert "folder ~/proj; agent Claude; no jobs here). 2. Wulver [wulver]" in text
    assert text.endswith("folder ~/proj; SU cap 900). HPC Hub keeps them: hpchub clusters lists them under \"picked\".")


def test_the_windows_rows_show_the_box(file):
    picks.save("yale", PROJECT, [a_pick("yale", 1, agent="claude", jobs=False), a_pick("wulver", 2)])
    sessions = {c: World().up[c] for c in ("wulver", "yale")}
    for s in sessions.values():
        s.connected = True
    rows = {r["id"]: r for r in picks.rows(sessions, "yale", PROJECT, "/home/jdoe", "")}
    assert rows["yale"]["jobs"] is False and rows["wulver"]["jobs"] is True


# -- a new run: the project and the agent on Yale, the jobs on Wulver --------------------------------------------

YALE = Limits(partitions={"day": 1440}, default_partition="day", cores={"day": 64}, memory_gb={"day": 990})
SETUP = {"jobs": BIG, "clusters": [{"id": "wulver", "rank": 1}, {"id": "yale", "rank": 2, "agent": "claude"}],
         "data": "none"}


@pytest.fixture
def world(monkeypatch, tmp_path):
    w = World()
    w.up["yale"].limits = YALE  # its biggest node: 64 cores, so no 128-core job
    monkeypatch.setattr(visits, "FILE", tmp_path / "turbo-runs.json")
    monkeypatch.setattr(handlers, "_a", lambda name: w.modules[name])
    monkeypatch.setattr(handlers, "still_waiting", lambda ssh, rid: True)
    monkeypatch.setattr(picks, "PICKS_FILE", tmp_path / "cluster-picks.json")
    return w


def _ask(world, op, args, here="yale"):
    return handlers.handle(Request("a1", op, args, PROJECT, 1700000000.0, home="/home/jdoe"), here, world.ctx)


def _yale_off(**kw):
    picks.save("yale", PROJECT, [a_pick("wulver", 1), a_pick("yale", 2, folder="", agent="claude", jobs=False, **kw)])


def test_the_project_and_agent_on_a_cluster_with_jobs_here_off_set_up_a_run(world):
    _yale_off()
    got = _ask(world, "setup", SETUP)
    assert got["ok"], got
    assert got["result"]["clusters"] == ["wulver", "yale"] and got["result"]["left_out"] == []
    (_, sessions, run, source, *_), = world.did("setup")
    assert sessions == ["wulver", "yale"] and source == "yale"
    by = {c["id"]: c for c in run["clusters"]}
    assert by["yale"]["jobs"] is False and by["yale"]["agent"] == "claude" and "jobs" not in by["wulver"]
    (_, _, text, _), = world.asked
    assert "No jobs go to Yale" in text
    planned = run_files.plan_of(run_files.normalized(run))
    entry = {c["id"]: c for c in planned["clusters"]}
    assert entry["wulver"]["order"] == ["train-1", "train-2"] and entry["yale"]["order"] == []


def test_with_jobs_here_on_the_words_point_to_the_box(world):
    got = _ask(world, "setup", SETUP)
    assert not got["ok"] and "64 cores" in got["error"] and "Jobs here" in got["error"]
    assert world.did("setup") == []


def test_the_agents_cluster_too_small_points_to_the_box_and_off_lets_it_run(world):
    """The project on Wulver, the agent on Yale."""
    got = _ask(world, "setup", SETUP, here="wulver")
    assert not got["ok"] and "The run's agent is on Yale" in got["error"] and "Jobs here" in got["error"]
    picks.save("wulver", PROJECT, [a_pick("wulver", 1, folder=""), a_pick("yale", 2, agent="claude", jobs=False)])
    got = _ask(world, "setup", SETUP, here="wulver")
    assert got["ok"], got
    (_, _, run, *_), = world.did("setup")
    assert [(c["id"], c.get("jobs", True), c["agent"]) for c in run["clusters"]] == [
        ("wulver", True, ""), ("yale", False, "claude")]


def test_the_projects_cluster_must_still_be_in_the_run_and_the_words_say_the_box(world):
    _yale_off()
    got = _ask(world, "setup", {**SETUP, "clusters": [{"id": "wulver"}]})
    assert not got["ok"] and "Put Yale in the clusters" in got["error"] and "Jobs here" in got["error"]


def test_every_cluster_off_is_refused(world):
    off = [a_pick("wulver", 1, jobs=False), a_pick("yale", 2, folder="", agent="claude", jobs=False)]
    with pytest.raises(ValueError, match="every cluster"):
        handlers._eligible(SETUP, "yale", world.ctx, off)


def test_the_clusters_that_take_jobs_must_take_every_job(world):
    _yale_off()
    got = _ask(world, "setup", {**SETUP, "jobs": [{"name": "train-1", "mem": "4T", "cores": 8}]})
    assert not got["ok"] and "can't be planned" in got["error"] and "Wulver is left out" in got["error"]
    got = _ask(world, "setup", {**SETUP, "jobs": [*BIG, {"name": "train-3", "mem": "4T", "cores": 8}]})
    assert not got["ok"] and "train-3" in got["error"] and world.did("setup") == []


def test_the_agent_can_never_turn_the_box_off_or_on(world):
    _yale_off()
    sneaky = {**SETUP, "clusters": [{"id": "wulver", "rank": 1, "jobs": False},
                                    {"id": "yale", "rank": 2, "agent": "claude", "jobs": True}]}
    assert _ask(world, "setup", sneaky)["ok"]
    (_, _, run, *_), = world.did("setup")
    by = {c["id"]: c for c in run["clusters"]}
    assert "jobs" not in by["wulver"] and by["yale"]["jobs"] is False


def test_the_plan_the_agent_reads_says_so(world):
    _yale_off()
    got = _ask(world, "plan", {"jobs": BIG, "clusters": SETUP["clusters"]})["result"]
    yale = next(c for c in got["clusters"] if c["id"] == "yale")
    assert yale["jobs"] is False and yale["order"] == [] and not yale["eligible"]
    assert "Yale takes no jobs" in " ".join(str(x["text"]) for x in got["checks"])


def test_the_submit_question_names_the_clusters_with_no_jobs(world):
    world.runs = [{**world.runs[0], "clusters": [{**c, "jobs": False} if c["id"] == "yale" else c
                                                 for c in world.runs[0]["clusters"]]}]
    assert _ask(world, "submit", {"run": RUN}, here="wulver")["ok"]
    (_, _, text, _), = world.asked
    assert "2 jobs on Wulver, Yale (2 copies in all)" in text and "No jobs go to Yale: Jobs here is off there." in text


# -- the plan and run.json -------------------------------------------------------------------------------------

def test_the_plan_gives_no_jobs_to_a_cluster_with_jobs_here_off():
    clusters = [{"id": "yale", "rank": 1, "jobs": False}, {"id": "wulver", "rank": 2}, {"id": "delta", "rank": 3}]
    got = make_plan(jobs(4), clusters, {})
    by = {c["id"]: c for c in got["clusters"]}
    assert by["yale"] == {**by["yale"], "eligible": False, "jobs": False, "order": [], "now": 0}
    # the rotation is over the clusters that take jobs: Wulver starts at the top, Delta halfway
    assert by["wulver"]["order"][0] == "g00" and by["delta"]["order"][0] == "g02"
    assert all(x["ok"] for x in got["checks"])


def test_a_plan_with_every_cluster_off_has_no_place_for_the_jobs():
    got = make_plan(jobs(2), [{"id": "yale", "rank": 1, "jobs": False}], {})
    assert [x["text"] for x in got["checks"] if not x["ok"]] == [
        "Jobs here is off for every cluster, so no job can go anywhere"]


def test_run_json_keeps_the_box_only_where_it_is_off():
    run = {"id": RUN, "jobs": jobs(2), "clusters": [{"id": "yale", "rank": 1, "jobs": False}, {"id": "wulver"}]}
    norm = run_files.normalized(run)["clusters"]
    assert norm[0]["jobs"] is False and "jobs" not in norm[1]  # a run without it reads as before
    files = run_files.repo_files(run, run_files.plan_of(run))
    assert f".hpchub/runs/{RUN}/order/wulver" in files and f".hpchub/runs/{RUN}/order/yale" not in files


def test_the_data_goes_only_where_jobs_run():
    run = {"id": RUN, "jobs": jobs(1), "clusters": [{"id": "yale", "folder": "/home/jdoe/proj", "jobs": False},
                                                    {"id": "wulver", "folder": "~/proj"},
                                                    {"id": "delta", "folder": "~/proj", "jobs": False}]}
    assert ops.data_step(run, "yale", "globus", False)["to"] == ["wulver"]  # from the project, to Wulver only


def test_the_clusters_with_no_jobs_are_never_visited(tmp_path, monkeypatch):
    monkeypatch.setattr(visits, "FILE", tmp_path / "turbo-runs.json")
    run = {"id": RUN, "clusters": [{"id": "wulver", "agent": ""}, {"id": "yale", "agent": "", "jobs": False},
                                   {"id": "delta", "agent": "claude"}]}
    visits.add(run, {"wulver": {}, "yale": {}, "delta": {}})
    assert visits.load()[RUN]["clusters"] == ["wulver"]


# -- the board -------------------------------------------------------------------------------------------------

def test_the_board_says_no_jobs_here(monkeypatch):
    run = json.dumps({"id": RUN, "clusters": [{"id": "wulver"}, {"id": "yale", "jobs": False}],
                      "jobs": [{"name": "train-1"}, {"name": "train-2"}]})
    said = (f"@@LOOK\n\n@@WATCHER\n\n@@QUEUE\n@@RUN\n{run}\n@@FILE order/wulver\ntrain-1 0\ntrain-2 1\n"
            "@@EVENTS\n@@NOTES\n\n@@END\n")
    sessions = {c: type("S", (), {"cfg": type("C", (), {"id": c, "name": c.capitalize()})()})()
                for c in ("wulver", "yale")}
    monkeypatch.setattr(ops, "_run", lambda s, cmd, timeout=60: subprocess.CompletedProcess(cmd, 0, said, ""))
    got = ops.status(sessions, RUN, {"wulver": "~/proj", "yale": "~/proj"})
    assert [j["cells"] for j in got["jobs"]] == [{"wulver": "waiting", "yale": "nojobs"},
                                                 {"wulver": "waiting", "yale": "nojobs"}]


# -- the real scripts, with fake Slurm -------------------------------------------------------------------------

needs_git = pytest.mark.skipif(not shutil.which("git"), reason="needs git")


@needs_git
def test_submit_sends_nothing_there_but_starts_the_agent_there(tmp_path):
    lab = test_ops.Lab(tmp_path, agent="bouchet")
    lab.run["clusters"][2]["jobs"] = False
    assert lab.setup()["ok"]
    out = lab.submit()
    assert out["bouchet"] == {"jobs": {}, "later": [], "watcher": "scrontab", "error": ""}
    assert lab.log("bouchet", "sbatch.log") == ""  # not one job, and no agent job: scrontab looks
    assert f"# hpc-hub-run-{RUN} begin" in lab.log("bouchet", "scrontab.txt")
    assert (lab.base("bouchet") / "sync").is_dir() and (lab.base("bouchet") / "agent.sh").exists()
    assert sorted(out["wulver"]["jobs"]) == sorted(out["expanse"]["jobs"]) == ["g00", "g01", "g02"]
    assert ops.tidy(lab.sessions["bouchet"], RUN, "bouchet") == "done"
    assert lab.log("bouchet", "sbatch.log") == ""


@needs_git
def test_tidy_and_send_never_sbatch_on_a_cluster_with_jobs_here_off(tmp_path):
    w = Slurm(tmp_path, extra={"bouchet": {"jobs": False}})
    res = w.sh("bouchet", "tidy.sh", RUN, "bouchet")
    assert res.returncode == 0 and res.stdout.strip() == "state=done"
    # a job fixed by the agent goes again where it may: never here
    w.change("events.log", "1500 wulver fixed g01 try 1\n")
    assert w.sh("bouchet", "tidy.sh", RUN, "bouchet").stdout.strip() == "state=done"
    res = w.sh("bouchet", "send.sh", RUN, "bouchet", "g00")
    assert res.returncode == 1 and res.stdout.strip() == "fail g00 not a job of bouchet in this run"
    assert w.log("bouchet", "sbatch.log") == ""
    assert w.sh("expanse", "tidy.sh", RUN, "expanse").stdout.strip() == "state=open"
    assert sorted(x.split()[-1] for x in w.log("expanse", "sbatch.log").splitlines()) == ["g00", "g01", "g02"]


@needs_git
def test_the_agent_on_a_cluster_with_jobs_here_off_never_sends_a_fixed_job_there(tmp_path):
    w = Slurm(tmp_path, clusters=("wulver", "expanse"), extra={"wulver": {"jobs": False}})
    files = run_files.cluster_files(w.run, w.plan, "wulver", ComputeProfile(), AgentSettings(command="claude"),
                                    "scrontab")
    assert "case \"$JOB\" in\n  *)" in files["submit.sh"]  # no job of the run in its submit.sh
    w.change("events.log", "1500 expanse failed g01 job 77 FAILED\n")
    (w.fake("wulver") / "agent-note").write_text("more memory\n")
    w.sh("wulver", "watch.sh", RUN, "wulver")
    assert len(w.prompts("wulver")) == 1 and [r[3] for r in w.events("fixed")] == ["g01"]  # fixed here
    assert w.log("wulver", "sbatch.log") == ""  # and sent again on expanse only, never here


class ScriptedSsh:
    """A cluster that answers each step of a submit as the real scripts would, and keeps what was asked, in order;
    no shell, so it runs on every system."""

    def __init__(self, steps: list, scrontab: bool):
        self.steps, self.scrontab = steps, scrontab

    def run(self, command: str, timeout: float = 60) -> subprocess.CompletedProcess:
        if "echo ok=yes" in command:  # prepare_script
            self.steps.append("prepare")
            out = "home=/home/jdoe\n" + ("scrontab_rc=0\nscrontab_says=\n" if self.scrontab else
                                          "scrontab_rc=127\n") + "ok=yes\n"
        elif "/send.sh " in command:
            self.steps.append("send")
            out = "".join(f"ok {j} {100 + i}\n" for i, j in enumerate(command.split()[4:]))
        elif "watcher=scrontab" in command:
            self.steps.append("watcher")
            out = "watcher=scrontab\n"
        elif "sbatch --parsable watch-job.sh" in command:
            self.steps.append("watcher")
            out = "watcher=job:777\n"
        else:  # the run's files written
            self.steps.append("files")
            out = ""
        return subprocess.CompletedProcess(["ssh"], 0, out, "")


class ScriptedSession:
    def __init__(self, cid: str, steps: list, scrontab: bool = True):
        self.ssh = ScriptedSsh(steps, scrontab)
        self.cfg = ClusterConfig(id=cid, name=cid.capitalize(),
                                 profile=ComputeProfile(account="ab12", partition="general"))
        self.cfg.codex = AgentSettings(command="codex", effort="high")


def a_run(agents: dict[str, str]) -> dict:
    return {"id": RUN, "project": "genes", "created": 1790000000, "jobs": jobs(3),
            "clusters": [{"id": cid, "name": cid.capitalize(), "rank": i + 1, "agent": agents.get(cid, ""),
                          "folder": "~/genes"} for i, cid in enumerate(("wulver", "expanse", "bouchet"))]}


@pytest.mark.parametrize("scrontab", [True, False], ids=["scrontab", "watch-job"])
def test_a_claude_watcher_narrows_an_older_hpc_hubs_allow_list_first(monkeypatch, scrontab):
    steps: dict[str, list] = {cid: [] for cid in ("wulver", "expanse", "bouchet")}
    sessions = {cid: ScriptedSession(cid, steps[cid], scrontab) for cid in steps}
    monkeypatch.setattr(permissions, "migrate_quietly", lambda ssh: steps[next(
        c for c, s in sessions.items() if s.ssh is ssh)].append("narrowed"))
    out = ops.submit(sessions, a_run({"bouchet": "claude", "expanse": "codex"}), lambda _: None)
    assert out["bouchet"]["watcher"] == ("scrontab" if scrontab else "job:777"), out
    assert not out["bouchet"]["error"] and sorted(out["bouchet"]["jobs"]) == ["g00", "g01", "g02"]
    assert steps["bouchet"] == ["prepare", "files", "send", "narrowed", "watcher"]  # before Claude can start
    assert steps["expanse"] == ["prepare", "files", "send", "watcher"]  # Codex's watcher: no Claude list there
    assert steps["wulver"] == ["prepare", "files", "send"]  # no agent, no watcher: nothing narrowed
