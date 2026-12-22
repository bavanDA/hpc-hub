"""What HPC Hub answers each hpchub op: the read-only ops answer at once, setup, submit and stop only after your yes
in the app (and while hpchub still waits), and every failure becomes an error answer. Part A's ops are stand-ins
here (tests/multirun/test_end_to_end.py runs the real ones); its plan and run files are real."""

import posixpath
import time
from types import SimpleNamespace

import pytest

from hpc_hub.compute.limits import Limits
from hpc_hub.core.config import ComputeProfile
from hpc_hub.multirun import handlers, picks, plan, run_files, visits
from hpc_hub.multirun.mailbox import Request

RUN = {"id": "r3fa91c", "project": "proj", "created": 1700000000,
       "clusters": [{"id": "wulver", "name": "Wulver", "rank": 1, "agent": "claude", "folder": "/home/jdoe/proj"},
                    {"id": "yale", "name": "Yale", "rank": 2, "agent": "", "folder": "/home/jdoe/proj"}],
       "jobs": [{"name": "g07", "mem": "500G", "cores": 32, "time": "12:00:00"},
                {"name": "g08", "mem": "64G", "cores": 8, "time": "1-00:00:00"}]}


def _session(cid, name, lim=None):
    return SimpleNamespace(cfg=SimpleNamespace(id=cid, name=name, profile=ComputeProfile()),
                           ssh=SimpleNamespace(name=cid), limits=lim)


class World:
    """Two connected clusters, part A's stand-ins that record their calls, and your answer to questions."""

    def __init__(self, yes=True):
        lim = Limits(partitions={"general": 4320, "bigmem": 2880, "gpu": 4320}, default_partition="general",
                     cores={"general": 128, "bigmem": 64, "gpu": 32}, memory_gb={"general": 512, "bigmem": 2000,
                                                                                 "gpu": 1000},
                     gpu_only=["gpu"], default_qos="standard", default_account="ab12",
                     qos_jobs={"standard": {"running": 32, "submitted": 64}}, account_jobs={"ab12": {"submitted": 40}})
        self.up = {"wulver": _session("wulver", "Wulver", lim), "yale": _session("yale", "Yale")}
        self.yes, self.asked, self.calls, self.said = yes, [], [], []
        self.runs = [dict(RUN)]
        world = self

        class Plan:
            @staticmethod
            def make_plan(jobs, clusters, limits):
                world.calls.append(("plan", jobs, clusters, limits))
                return plan.make_plan(jobs, clusters, limits)

        class Ops:
            @staticmethod
            def runs(ssh, folder):
                world.calls.append(("runs", ssh.name, folder))
                return world.runs

            @staticmethod
            def setup(sessions, run, source, data, copy_chats, say):
                say("cloned")
                world.calls.append(("setup", sorted(sessions), run, source, data, copy_chats))
                return world.set_up(run, data, copy_chats)

            @staticmethod
            def submit(sessions, run, say, until=0.0):
                world.calls.append(("submit", sorted(sessions), run["id"]))
                world.until, world.visited = until, dict(visits.load())
                return {"wulver": {"jobs": {"g07": "101"}, "watcher": "scrontab"}}

            @staticmethod
            def status(sessions, run_id, folders):
                world.calls.append(("status", sorted(sessions), run_id, folders))
                return {"jobs": [], "watchers": {}, "notes": [{"time": "t", "who": "claude", "text": "more mem"}],
                        "events": []}

            @staticmethod
            def stop(sessions, run, say):
                world.calls.append(("stop", sorted(sessions), run["id"]))
                return {"stopped": 3}
        self.modules = {"plan": Plan, "ops": Ops, "run_files": run_files}
        self.copies, self.going = [], 0
        self.ctx = handlers.Context(lambda: dict(self.up), self.ask, lambda cid, line: self.said.append((cid, line)),
                                    self.copy, lambda run_id: self.going, lambda: self.calls.append(("sent",)))
        self.broken = set()  # clusters ops.setup couldn't set up

    def set_up(self, run, data, chats):
        """What ops.setup answers: each cluster set up (or not), and the data copies it leaves to HPC Hub."""
        others = [c for c in run["clusters"] if c["id"] != "wulver"]
        return {"ok": not self.broken, "repo": "https://github.com/jdoe/proj",
                "clusters": {c["id"]: {"ok": c["id"] not in self.broken, "text": "set up", "folder": c["folder"]}
                             for c in run["clusters"]},
                "data": None if data == "none" else {
                    "how": data, "from": "wulver", "to": [c["id"] for c in others], "name": "proj",
                    "into": {c["id"]: "~" for c in others}, "same_name": {c["id"]: True for c in others},
                    "skip": [".git"], "chats": chats}}

    def copy(self, cid, run, step):
        self.copies.append((cid, run["id"], step))
        return {"started": {x: {"id": "project-1", "chats": ""} for x in step["to"]}, "skipped": []}

    def ask(self, cid, title, text, yes):
        self.asked.append((cid, title, text, yes))
        return self.yes

    def did(self, kind):
        return [c for c in self.calls if c[0] == kind]


@pytest.fixture
def world(monkeypatch, tmp_path):
    w = World()
    monkeypatch.setattr(visits, "FILE", tmp_path / "turbo-runs.json")  # never the real ~/.config/hpc-hub
    monkeypatch.setattr(picks, "PICKS_FILE", tmp_path / "cluster-picks.json")
    monkeypatch.setattr(handlers, "_a", lambda name: w.modules[name])
    monkeypatch.setattr(handlers, "still_waiting", lambda ssh, rid: True)
    return w


def _ask(world, op, args=None, cwd="/home/jdoe/proj"):
    return handlers.handle(Request("a1", op, args or {}, cwd, 1700000000.0, home="/home/jdoe"), "wulver", world.ctx)


def test_an_op_not_in_the_list_is_refused(world):
    got = _ask(world, "shell", {"cmd": "rm -rf ~"})
    assert not got["ok"] and "no op shell" in got["error"] and world.calls == []


def test_clusters_gives_each_connected_cluster_with_its_limits(world):
    got = _ask(world, "clusters")["result"]["clusters"]
    wulver, yale = got
    assert wulver["id"] == "wulver" and wulver["here"] and not yale["here"]
    # the biggest node that is yours and not GPU only; the tighter of the two waiting-job caps
    assert wulver["limits"] == {"max_node_mem_gb": 2000, "max_node_cores": 128, "max_waiting_jobs": 40,
                                "scrontab": None}
    assert {q["name"] for q in wulver["queues"]} == {"general", "bigmem", "gpu"}
    assert yale["limits"] == {"max_node_mem_gb": None, "max_node_cores": None, "max_waiting_jobs": None,
                              "scrontab": None}  # Slurm not read yet there
    assert world.asked == []


def test_plan_ranks_names_and_sizes_the_clusters_without_asking(world):
    args = {"jobs": [{"name": "g07", "mem": "500G"}], "clusters": [{"id": "yale", "rank": 2, "agent": "codex"},
                                                                  {"id": "wulver", "rank": 1}]}
    got = _ask(world, "plan", args)
    assert got["ok"] and [c["eligible"] for c in got["result"]["clusters"]] == [True, True]
    (_, jobs, clusters, limits), = world.did("plan")
    assert [(c["id"], c["name"], c["rank"], c["agent"]) for c in clusters] == [
        ("wulver", "Wulver", 1, ""), ("yale", "Yale", 2, "codex")]  # one agent, where the request puts it
    assert clusters[0]["partition"] == "general" and "partition" not in clusters[1]  # Slurm not read there
    assert limits["wulver"]["max_node_mem_gb"] == 512 and set(limits) == {"wulver", "yale"}
    assert world.asked == []


@pytest.mark.parametrize("args, said", [
    ({"clusters": [{"id": "wulver"}]}, "Give the jobs"),
    ({"jobs": [{"name": "g07"}]}, "Give the clusters"),
    ({"jobs": [{"name": "g07"}], "clusters": [{"id": "sdsc"}]}, "not connected to sdsc"),
    ({"jobs": [{"name": "g07"}], "clusters": [{"id": "wulver", "agent": "cursor"}]}, "claude or codex"),
])
def test_a_plan_with_missing_parts_says_what_to_give(world, args, said):
    got = _ask(world, "plan", args)
    assert not got["ok"] and said in got["error"] and world.did("plan") == []


SETUP = {"jobs": [{"name": "g07", "mem": "500G"}], "clusters": [{"id": "wulver", "rank": 1}, {"id": "yale", "rank": 2}],
         "data": "globus", "copy_chats": True}


def test_setup_asks_first_and_says_what_will_happen(world):
    got = _ask(world, "setup", SETUP)
    (cid, title, text, yes), = world.asked
    assert cid == "wulver" and yes == "Set up"
    assert "proj" in text and "Wulver, Yale" in text and "private GitHub repository" in text
    assert "copied with Globus" in text and "Left out" not in text
    (_, sessions, run, source, data, chats), = world.did("setup")
    assert sessions == ["wulver", "yale"] and source == "wulver" and data == "globus" and chats is True
    assert run["id"].startswith("r") and len(run["id"]) == 7 and int(run["id"][1:], 16) >= 0  # run_files.new_run_id
    assert "the last 80 lines of its output go in a reports folder" in text
    # the defaults (fix_tries...) are part A's: run_files.normalized fills them
    assert "fix_tries" not in run and run_files.normalized(run)["fix_tries"] == 2
    assert [c["agent"] for c in run["clusters"]] == ["claude", ""]  # nobody picked one: where the project is
    assert [c["folder"] for c in run["clusters"]] == ["/home/jdoe/proj", "~/proj"]  # the same place under home
    assert run["clusters"][0]["max_node_mem_gb"] == 512 and "max_node_mem_gb" not in run["clusters"][1]
    result = got["result"]
    assert got["ok"] and result["run"] == run["id"] and result["clusters"] == ["wulver", "yale"]
    assert result["left_out"] == [] and result["setup"]["ok"]
    [(src, rid, step)] = world.copies  # the data goes with the Projects page's copy
    assert src == "wulver" and rid == run["id"] and step["to"] == ["yale"] and step["how"] == "globus"
    assert result["copies"] == {"started": {"yale": {"id": "project-1", "chats": ""}}, "skipped": []}
    assert world.said == [("wulver", "cloned")]


def test_setup_with_no_data_copies_nothing(world):
    got = _ask(world, "setup", {**SETUP, "data": "none"})
    assert got["ok"] and got["result"]["copies"] is None and world.copies == []


def test_a_cluster_can_name_its_own_folder_and_one_outside_home_keeps_its_name(world):
    args = {**SETUP, "clusters": [{"id": "wulver"}, {"id": "yale", "folder": "/scratch/jdoe/p"}]}
    _ask(world, "setup", args, cwd="/scratch/jdoe/genes")
    (_, _, run, *_), = world.did("setup")
    assert [c["folder"] for c in run["clusters"]] == ["/scratch/jdoe/genes", "/scratch/jdoe/p"]
    world.calls.clear()
    _ask(world, "setup", SETUP, cwd="/scratch/jdoe/genes")
    (_, _, run, *_), = world.did("setup")
    assert [c["folder"] for c in run["clusters"]] == ["/scratch/jdoe/genes", "~/genes"]


def test_setup_leaves_out_a_cluster_whose_nodes_are_too_small_and_says_so(world):
    world.up["yale"].limits = Limits(partitions={"day": 1440}, default_partition="day", cores={"day": 36},
                                     memory_gb={"day": 180})
    got = _ask(world, "setup", SETUP)  # g07 needs 500G
    (_, _, text, _), = world.asked
    assert "Left out, as no job fits their nodes: Yale." in text and "of proj on Wulver:" in text
    (_, sessions, run, *_), = world.did("setup")
    assert sessions == ["wulver"] and [c["id"] for c in run["clusters"]] == ["wulver"]
    assert got["result"]["left_out"] == [{"id": "yale", "why": got["result"]["left_out"][0]["why"]}]
    assert "180" in got["result"]["left_out"][0]["why"]


def test_setup_needs_the_cluster_it_runs_on_and_jobs_it_can_plan(world):
    got = _ask(world, "setup", {**SETUP, "clusters": [{"id": "yale"}]})
    assert not got["ok"] and "Put Wulver in the clusters" in got["error"]
    got = _ask(world, "setup", {**SETUP, "jobs": [{"name": "g07", "mem": "lots"}]})
    assert not got["ok"] and "can't be planned" in got["error"] and "lots" in got["error"]
    got = _ask(world, "setup", {**SETUP, "jobs": [{"name": "g07", "mem": "4T"}]})
    assert not got["ok"] and "need 4096 GB. The project is on Wulver, but it can't take the jobs" in got["error"]
    assert world.asked == [] and world.did("setup") == []


def test_setup_that_failed_where_the_project_is_is_an_error(world):
    world.broken = {"wulver"}
    got = _ask(world, "setup", SETUP)
    assert got == {"ok": False, "error": "set up"} and world.copies == []


def test_data_goes_only_to_the_clusters_that_were_set_up(world):
    world.broken = {"yale"}
    got = _ask(world, "setup", SETUP)
    assert got["ok"] and not got["result"]["setup"]["ok"]  # the agent reads which cluster and why
    [(_, _, step)] = world.copies
    assert step["to"] == []


def test_without_a_copier_the_data_step_says_so(world):
    world.ctx.copy = None
    got = _ask(world, "setup", SETUP)
    assert got["result"]["copies"]["skipped"][0]["id"] == "yale"
    assert "Projects page" in got["result"]["copies"]["skipped"][0]["why"]


@pytest.mark.parametrize("op, args", [("setup", SETUP), ("submit", {"run": "r3fa91c"}), ("stop", {"run": "r3fa91c"})])
def test_nothing_runs_without_your_yes(world, op, args):
    world.yes = False
    got = _ask(world, op, args)
    assert not got["ok"] and "said no" in got["error"]
    assert len(world.asked) == 1 and world.did(op) == []


@pytest.mark.parametrize("op, args", [("setup", SETUP), ("submit", {"run": "r3fa91c"}), ("stop", {"run": "r3fa91c"})])
def test_a_yes_after_hpchub_gave_up_runs_nothing(world, monkeypatch, op, args):
    monkeypatch.setattr(handlers, "still_waiting", lambda ssh, rid: False)
    got = _ask(world, op, args)
    assert not got["ok"] and "stopped waiting" in got["error"] and world.did(op) == []


def test_submit_finds_the_run_in_the_project_and_says_its_size(world):
    got = _ask(world, "submit", {"run": "r3fa91c"})
    # read again after your yes: what is sent is what the question showed
    assert got["ok"] and world.did("runs") == [("runs", "wulver", "/home/jdoe/proj")] * 2
    (_, title, text, yes), = world.asked
    assert yes == "Submit" and "2 jobs on Wulver, Yale (4 copies in all)" in text
    assert "At most 576 core hours" in text  # 32 x 12 h + 8 x 24 h: each job runs to its end on one cluster only
    assert "The run's agent: Claude on Wulver." in text
    assert world.did("submit") == [("submit", ["wulver", "yale"], "r3fa91c")]
    assert world.did("sent") == [("sent",)]  # its clusters without the agent are visited from now on


def test_submit_ends_before_hpchub_gives_up_and_its_clusters_are_visited_already(world):
    """The minutes you took to say yes count too. HPC Hub closed while it sends: the next one goes on with the rest."""
    req = Request("a1", "submit", {"run": "r3fa91c"}, "/home/jdoe/proj", 1700000000.0, home="/home/jdoe")
    req.since = time.monotonic() - 300
    assert handlers.handle(req, "wulver", world.ctx)["ok"]
    assert 200 < world.until - time.monotonic() <= 240
    assert world.visited["r3fa91c"]["clusters"] == ["yale"]


def test_submit_counts_only_the_copies_that_fit(world):
    world.runs[0] = {**RUN, "clusters": [{**RUN["clusters"][0], "max_node_mem_gb": 2000},
                                         {**RUN["clusters"][1], "max_node_mem_gb": 180}]}
    _ask(world, "submit", {"run": "r3fa91c"})
    (_, _, text, _), = world.asked
    assert "(3 copies in all)" in text  # g07 (500G) never goes to Yale


def test_submit_waits_for_the_data_copies(world):
    world.going = 2
    got = _ask(world, "submit", {"run": "r3fa91c"})
    assert not got["ok"] and "still copies its data (2 copies going)" in got["error"]
    assert world.asked == [] and world.did("submit") == []


def test_a_run_that_isnt_there_or_a_cluster_not_connected_is_an_error(world):
    got = _ask(world, "submit", {"run": "r000000"})
    assert not got["ok"] and "No run r000000 in /home/jdoe/proj" in got["error"]
    assert not _ask(world, "submit", {})["ok"]
    del world.up["yale"]
    got = _ask(world, "submit", {"run": "r3fa91c"})
    assert not got["ok"] and "not connected to yale" in got["error"] and world.asked == []


def test_status_and_notes_read_without_asking(world):
    got = _ask(world, "status", {"run": "r3fa91c"})
    assert got["ok"] and world.did("status") == [
        ("status", ["wulver", "yale"], "r3fa91c", {"wulver": "/home/jdoe/proj", "yale": "/home/jdoe/proj"})]
    assert _ask(world, "notes", {"run": "r3fa91c"})["result"] == {"notes": [{"time": "t", "who": "claude",
                                                                              "text": "more mem"}]}
    listed = _ask(world, "status")["result"]["runs"]
    assert listed == [{"id": "r3fa91c", "created": 1700000000, "jobs": 2, "clusters": ["Wulver", "Yale"]}]
    assert world.asked == []


def test_status_reads_the_clusters_that_are_connected(world):
    del world.up["yale"]
    assert _ask(world, "status", {"run": "r3fa91c"})["ok"]
    assert world.did("status")[0][1] == ["wulver"]


def test_stop_asks_then_stops(world):
    got = _ask(world, "stop", {"run": "r3fa91c"})
    (_, title, text, yes), = world.asked
    assert yes == "Stop" and "r3fa91c" in text and "its agent" in text
    assert got == {"ok": True, "result": {"stopped": 3}}


def test_a_failure_in_part_a_becomes_an_error_answer(world):
    def broken(*a):
        raise RuntimeError("git push was refused")
    world.modules["ops"].submit = staticmethod(broken)
    got = _ask(world, "submit", {"run": "r3fa91c"})
    assert got == {"ok": False, "error": "git push was refused"}


def test_bad_data_choice_is_refused_before_asking(world):
    got = _ask(world, "setup", {**SETUP, "data": "scp"})
    assert not got["ok"] and "none, globus or laptop" in got["error"] and world.asked == []


def test_stop_from_the_app_asks_too(world):
    world.yes = False
    assert handlers.stop_from_app(RUN, world.ctx, "wulver") is None and world.did("stop") == []
    world.yes = True
    assert handlers.stop_from_app(RUN, world.ctx, "wulver") == {"stopped": 3}


# -- the clusters picked in the chat's Turbo window ------------------------------------------------------------

@pytest.fixture
def picked(tmp_path, monkeypatch):
    monkeypatch.setattr(picks, "PICKS_FILE", tmp_path / "cluster-picks.json")  # never the real settings
    picks.save("wulver", "/home/jdoe/proj", [
        {"id": "yale", "rank": 1, "folder": "~/work/proj", "account": "pi_jdoe", "qos": "", "agent": "codex"},
        {"id": "wulver", "rank": 2, "folder": "", "partition": "bigmem", "account": "abc123", "qos": "high"}])
    return picks


def test_clusters_hands_the_agent_the_projects_picks(world, picked):
    got = _ask(world, "clusters")["result"]
    assert got["picked"] == [
        {"id": "yale", "rank": 1, "folder": "~/work/proj", "partition": "", "account": "pi_jdoe", "qos": "",
         "agent": "codex", "su_cap": None},
        {"id": "wulver", "rank": 2, "folder": "/home/jdoe/proj", "partition": "bigmem", "account": "abc123",
         "qos": "high", "agent": "", "su_cap": None}]
    assert _ask(world, "clusters", cwd="/home/jdoe/proj/src")["result"]["picked"] == got["picked"]
    assert _ask(world, "clusters", cwd="/home/jdoe/other")["result"]["picked"] == []


def test_a_picked_clusters_account_and_qos_go_into_the_run(world, picked):
    _ask(world, "setup", SETUP)  # the agent named the clusters but not their account or QoS
    (_, _, run, *_), = world.did("setup")
    c = {x["id"]: x for x in run["clusters"]}
    assert (c["wulver"]["partition"], c["wulver"]["account"], c["wulver"]["qos"]) == ("bigmem", "abc123", "high")
    assert c["wulver"]["max_node_mem_gb"] == 2000  # the picked queue's biggest node
    assert (c["wulver"]["agent"], c["yale"]["agent"]) == ("", "codex")  # the agent where you put it
    assert c["yale"]["account"] == "pi_jdoe" and "qos" not in c["yale"]
    assert c["yale"]["folder"] == "~/work/proj" and c["wulver"]["folder"] == "/home/jdoe/proj"
    normal = {x["id"]: x for x in run_files.normalized(run)["clusters"]}
    assert normal["wulver"]["account"] == "abc123" and normal["wulver"]["qos"] == "high"
    world.calls.clear()
    args = {**SETUP, "clusters": [{"id": "wulver", "account": "ab12", "qos": "low"}, {"id": "yale"}]}
    _ask(world, "setup", args)  # what the request names wins
    (_, _, run, *_), = world.did("setup")
    assert (run["clusters"][0]["account"], run["clusters"][0]["qos"]) == ("ab12", "low")


def test_plan_passes_the_account_and_qos_through(world, picked):
    got = _ask(world, "plan", {"jobs": [{"name": "g07", "mem": "64G"}], "clusters": [{"id": "wulver"}]})
    assert got["ok"] and got["result"]["clusters"][0]["account"] == "abc123"
    assert got["result"]["clusters"][0]["qos"] == "high"


def test_an_account_that_is_not_text_is_refused(world, picked):
    got = _ask(world, "plan", {"jobs": [{"name": "g07"}], "clusters": [{"id": "wulver", "account": 7}]})
    assert not got["ok"] and "account must be text" in got["error"]


# -- one agent for a run ---------------------------------------------------------------------------------------

def _clusters(world, *given) -> list[dict]:
    got = _ask(world, "plan", {"jobs": [{"name": "g07", "mem": "64G"}], "clusters": list(given)})
    assert got["ok"], got
    return world.did("plan")[-1][2]


def test_two_agents_are_refused_with_what_to_do(world):
    args = {"jobs": [{"name": "g07", "mem": "64G"}], "clusters": [{"id": "wulver", "agent": "claude"},
                                                                  {"id": "yale", "agent": "claude"}]}
    got = _ask(world, "plan", args)
    assert not got["ok"] and "on one cluster only" in got["error"] and world.did("plan") == []


def test_the_requests_agent_wins_over_the_picked_one(world, picked):
    assert [(c["id"], c["agent"]) for c in _clusters(world, {"id": "wulver", "agent": "claude"}, {"id": "yale"})] == [
        ("wulver", "claude"), ("yale", "")]


def test_a_picked_agents_cluster_left_out_of_the_run_gives_the_agent_to_the_projects(world, picked):
    assert [(c["id"], c["agent"]) for c in _clusters(world, {"id": "wulver"})] == [("wulver", "claude")]


def test_the_agents_cluster_must_take_some_of_the_jobs(world):
    world.up["yale"].limits = Limits(partitions={"day": 1440}, default_partition="day", cores={"day": 36},
                                     memory_gb={"day": 180})
    args = {**SETUP, "clusters": [{"id": "wulver"}, {"id": "yale", "agent": "claude"}]}
    got = _ask(world, "setup", args)
    assert not got["ok"] and "The run's agent is on Yale, but that cluster can't take the jobs" in got["error"]
    assert world.asked == [] and world.did("setup") == []


def test_a_queue_for_small_jobs_in_the_settings_is_not_the_runs(world):
    """Yale's agent queue, 1 core and 8 GB, was the one for getting a node: every job of a run was refused there."""
    world.up["yale"].cfg.profile = ComputeProfile(partition="agent", qos="interactive")
    world.up["yale"].limits = Limits(partitions={"day": 1440, "agent": 480}, default_partition="day",
                                     cores={"day": 64, "agent": 1}, memory_gb={"day": 990, "agent": 8})
    yale = next(c for c in _clusters(world, {"id": "wulver"}, {"id": "yale"}) if c["id"] == "yale")
    assert yale["partition"] == "day"
    assert world.did("plan")[-1][3]["yale"]["max_node_cores"] == 64


# -- cross-cluster ls, copy and transfers for agents -----------------------------------------------------------

class Cluster:
    """A cluster's ssh for hpchub ls and copy: readlink resolves links like GNU readlink -f/-m does (gnu=False: a
    BSD readlink, which has no -m and prints nothing), du -sb gives size, and the rest says what the path is."""

    def __init__(self, links=None, kind="dir", size=None, gnu=True):
        self.links, self.kind, self.size, self.gnu, self.ran = links or {}, kind, size, gnu, []

    def run(self, cmd, timeout=30):
        import shlex
        import subprocess
        self.ran.append(cmd)
        words = shlex.split(cmd)
        if words[0] == "readlink":
            if not self.gnu:
                return subprocess.CompletedProcess(cmd, 1, "", "readlink: illegal option -- m\n")
            path = posixpath.normpath(words[-1])
            for link, real in self.links.items():
                if path == link or path.startswith(link + "/"):
                    path = real + path[len(link):]
            return subprocess.CompletedProcess(cmd, 0, path + "\n", "")
        if "du" in words:
            got = f"{self.size}\t{words[-1]}\n" if self.size is not None else ""
            return subprocess.CompletedProcess(cmd, 0 if got else 124, got, "")
        return subprocess.CompletedProcess(cmd, 0, self.kind + "\n", "")


@pytest.fixture
def clusters(world, monkeypatch):
    from hpc_hub.files import remote_fs
    world.up["wulver"].ssh, world.up["yale"].ssh = Cluster(), Cluster()
    monkeypatch.setattr(remote_fs, "home", lambda ssh: "/home/jdoe")
    monkeypatch.setattr(remote_fs, "expand", lambda ssh, p: "/home/jdoe" + p[1:] if p.startswith("~") else p)
    world.copied, world.routes = [], []
    world.route = ("laptop", "")

    def file_copy(*a, **kw):
        world.copied.append((a, kw))
        return {"id": "tr1", "how": kw["how"], "finished": True}

    def copy_route(*a):
        world.routes.append(a)
        return world.route
    world.ctx.file_copy, world.ctx.copy_route = file_copy, copy_route
    world.ctx.file_transfers = lambda tid: {"transfer": {"id": tid, "finished": True}} if tid else {"transfers": []}
    return world


def test_ls_lists_places_and_folder_without_asking(clusters, monkeypatch):
    from hpc_hub.files import remote_fs

    monkeypatch.setattr(remote_fs, "places", lambda ssh: [remote_fs.Place("Home", "/home/jdoe", "home"),
                                                          remote_fs.Place("Scratch", "/scratch/groupA/jdoe",
                                                                          "scratch")])
    monkeypatch.setattr(remote_fs, "list_dir", lambda ssh, p: [remote_fs.Entry("results", "d", 0, 0),
                                                               remote_fs.Entry(".ssh", "d", 0, 0),
                                                               remote_fs.Entry("a.txt", "f", 12, 0)])
    got = _ask(clusters, "ls", {"cluster": "yale"})
    assert got["ok"] and len(got["result"]["places"]) == 2 and clusters.asked == []
    got2 = _ask(clusters, "ls", {"cluster": "yale", "path": "/scratch/groupA/jdoe"})
    assert got2["ok"] and [i["name"] for i in got2["result"]["items"]] == ["results", "a.txt"]


def test_ls_blocks_find_words_hidden_and_system_paths(clusters, monkeypatch):
    from hpc_hub.files import remote_fs

    listed = []
    monkeypatch.setattr(remote_fs, "list_dir", lambda ssh, p: listed.append(p) or [])
    for bad in ("-delete", "-exec", "~/.ssh", "~/.claude", "/home/jdoe/.bashrc", "/etc", "/"):
        got = _ask(clusters, "ls", {"cluster": "yale", "path": bad})
        assert not got["ok"], f"ls should have blocked {bad!r}: {got}"
    assert listed == []


def test_a_link_into_ssh_keys_is_refused_by_where_it_goes(clusters, monkeypatch):
    from hpc_hub.files import remote_fs

    monkeypatch.setattr(remote_fs, "list_dir", lambda ssh, p: [])
    clusters.up["yale"].ssh.links = {"/home/jdoe/proj/keys": "/home/jdoe/.ssh"}
    got = _ask(clusters, "ls", {"cluster": "yale", "path": "/home/jdoe/proj/keys"})
    assert not got["ok"] and "/home/jdoe/.ssh is hidden" in got["error"]
    got = _ask(clusters, "copy", {"from": "yale", "path": "/home/jdoe/proj/keys/id_ed25519", "to": "wulver",
                                  "into": "/scratch/groupA/jdoe"})
    assert not got["ok"] and "/home/jdoe/.ssh/id_ed25519 is hidden" in got["error"]
    assert clusters.copied == [] and clusters.asked == []


def test_a_path_readlink_cant_resolve_is_refused_not_checked_by_its_name(clusters, monkeypatch):
    """No GNU readlink (BSD has no -m) or an error: the link above would pass a check of the name alone."""
    from hpc_hub.files import remote_fs

    monkeypatch.setattr(remote_fs, "list_dir", lambda ssh, p: [])
    clusters.up["yale"].ssh.gnu = False
    clusters.up["yale"].ssh.links = {"/home/jdoe/proj/keys": "/home/jdoe/.ssh"}
    got = _ask(clusters, "ls", {"cluster": "yale", "path": "/home/jdoe/proj/keys"})
    assert not got["ok"] and "couldn't check where" in got["error"]
    got = _ask(clusters, "copy", {"from": "yale", "path": "/home/jdoe/proj/keys/id_ed25519", "to": "wulver",
                                  "into": "/scratch/groupA/jdoe"})
    assert not got["ok"] and "couldn't check where" in got["error"]
    assert clusters.copied == [] and clusters.asked == []


def test_copy_asks_with_size_route_and_replacing_then_starts_it(clusters):
    clusters.up["wulver"].ssh.size = 12_300_000_000
    clusters.route = ("globus", "")
    got = _ask(clusters, "copy", {"path": "results", "to": "yale", "into": "/scratch/groupA/jdoe", "how": "auto"})
    assert got["ok"] and got["result"]["id"] == "tr1"
    text = clusters.asked[0][2]
    assert "Wulver:/home/jdoe/proj/results (12.3 GB) into Yale:/scratch/groupA/jdoe" in text
    assert "It goes with Globus. If Globus can't start it, it goes through this computer." in text
    assert "Files and folders there with the same names are replaced." in text
    assert clusters.routes == [("wulver", "/home/jdoe/proj/results", "yale", "/scratch/groupA/jdoe", "auto")]
    (args, kw), = clusters.copied
    assert args == ("wulver", "/home/jdoe/proj/results", "yale", "/scratch/groupA/jdoe")
    assert kw["how"] == "globus" and kw["fallback"] and kw["folder"] and kw["skip"] == []
    tr = _ask(clusters, "transfers", {"id": "tr1"})
    assert tr == {"ok": True, "result": {"transfer": {"id": "tr1", "finished": True}}}


def test_copy_through_this_computer_says_why_and_an_unknown_size(clusters):
    clusters.route = ("laptop", "Sign in to Globus first, on the Globus page")
    got = _ask(clusters, "copy", {"path": "results", "to": "yale", "into": "/scratch/groupA/jdoe"})
    assert got["ok"] and got["result"]["note"] == "Sign in to Globus first, on the Globus page"
    text = clusters.asked[0][2]
    assert "(unknown size)" in text and "It goes through this computer, as Globus can't be used (Sign in" in text
    assert clusters.copied[0][1]["fallback"] is False


def test_a_big_copy_through_this_computer_is_refused_before_asking(clusters):
    clusters.up["wulver"].ssh.size = 60_000_000_000
    got = _ask(clusters, "copy", {"path": "results", "to": "yale", "into": "/scratch/groupA/jdoe"})
    assert not got["ok"] and "60.0 GB is too much to copy through this computer" in got["error"]
    assert '"how": "globus"' in got["error"] and clusters.asked == [] and clusters.copied == []
    clusters.route = ("globus", "")  # with Globus it may go, but never falls back to this computer
    got = _ask(clusters, "copy", {"path": "results", "to": "yale", "into": "/scratch/groupA/jdoe"})
    assert got["ok"] and clusters.copied[0][1]["fallback"] is False
    assert "If Globus can't start it" not in clusters.asked[0][2]


def test_copy_waits_until_540_s_after_hpchub_wrote_the_request(clusters):
    """hpchub gives up 600 s after writing its request: a slow yes leaves the copy less time to wait, not more."""
    import time as clock

    since = clock.monotonic() - 300  # the person took 5 minutes to say yes
    req = Request("a1", "copy", {"path": "results", "to": "yale", "into": "/scratch/groupA/jdoe"},
                  "/home/jdoe/proj", 1700000000.0, home="/home/jdoe", since=since)
    assert handlers.handle(req, "wulver", clusters.ctx)["ok"]
    assert clusters.copied[0][1]["wait_until"] == since + handlers.COPY_WAIT
    _ask(clusters, "copy", {"path": "results", "to": "yale", "into": "/scratch/groupA/jdoe", "wait": False})
    assert clusters.copied[1][1]["wait_until"] == 0.0


def test_copy_blocks_ssh_keys_agent_credentials_home_and_bashrc_overwrite(clusters):
    """Agents can't pull SSH keys, agent sign-ins or the whole home folder, nor overwrite .bashrc or write into
    ~/.ssh, ~/.local/bin or ~/bin, also through links."""
    clusters.up["yale"].ssh.links = {"/home/jdoe/proj/sneaky_link": "/home/jdoe/.ssh/id_ed25519"}
    clusters.up["wulver"].ssh.kind = clusters.up["yale"].ssh.kind = "file"
    blocked = [
        {"from": "yale", "path": "~/.ssh/id_ed25519", "to": "wulver", "into": "/scratch/groupA/jdoe"},
        {"from": "yale", "path": "~/.claude", "to": "wulver", "into": "/scratch/groupA/jdoe"},
        {"from": "yale", "path": "~", "to": "wulver", "into": "/scratch/groupA/jdoe"},
        {"from": "yale", "path": "/home/jdoe", "to": "wulver", "into": "/scratch/groupA/jdoe"},
        {"from": "yale", "path": "/home/jdoe/proj/sneaky_link", "to": "wulver", "into": "/scratch/groupA/jdoe"},
        {"path": ".bashrc", "to": "yale", "into": "~"},
        {"path": "/home/jdoe/proj/.bashrc", "to": "yale", "into": "~"},
        {"path": "results", "to": "yale", "into": "~/.ssh"},
        {"path": "results", "to": "yale", "into": "~/.local/bin"},
        {"path": "/home/jdoe/bin", "to": "yale", "into": "~"},
        {"from": "yale", "path": "/etc/passwd", "to": "wulver", "into": "/scratch/groupA/jdoe"},
        {"path": "results", "to": "yale", "into": "/scratch/groupA/jdoe", "skip": ["../x"]},
    ]
    for args in blocked:
        got = _ask(clusters, "copy", args)
        assert not got["ok"], f"copy should have blocked {args!r}: {got}"
    assert clusters.copied == [] and clusters.asked == []


# -- yes/no values an agent sends ----------------------------------------------------------------------------

def test_an_agents_false_as_text_reads_as_no(world, clusters):
    _ask(world, "setup", {**SETUP, "copy_chats": "false"})
    (_, _, _, _, _, chats), = world.did("setup")
    assert chats is False and "Chats: not copied." in world.asked[0][2]
    _ask(clusters, "copy", {"path": "results", "to": "yale", "into": "/scratch/groupA/jdoe", "wait": "no"})
    assert clusters.copied[-1][1]["wait_until"] == 0.0
    assert run_files.normalized({**RUN, "apply_fixes_to_waiting": "false"})["apply_fixes_to_waiting"] is False
    assert run_files.normalized({**RUN, "apply_fixes_to_waiting": "1"})["apply_fixes_to_waiting"] is True


def test_a_yes_or_no_that_is_neither_is_refused_before_asking(world):
    got = _ask(world, "setup", {**SETUP, "copy_chats": "maybe"})
    assert not got["ok"] and "copy_chats" in got["error"] and world.asked == [] and world.did("setup") == []
    with pytest.raises(ValueError):
        run_files.normalized({**RUN, "apply_fixes_to_waiting": [1]})


# -- what an agent's hpchub may see and send on other clusters -------------------------------------------------

def test_the_submit_question_shows_each_jobs_command(world):
    world.runs[0] = {**RUN, "jobs": [{**RUN["jobs"][0], "script": "run.slurm", "args": "--n 7 'a b'"},
                                     {**RUN["jobs"][1], "script": "train.sh"}]}
    assert _ask(world, "submit", {"run": "r3fa91c"})["ok"]
    (_, _, text, _), = world.asked
    assert "g07: bash run.slurm --n 7 'a b'" in text and "g08: bash train.sh" in text


def test_a_run_changed_after_the_question_is_not_submitted(world):
    world.runs[0] = {**RUN, "jobs": [{**RUN["jobs"][0], "script": "run.slurm"}]}
    asked = world.ask

    def ask_then_change(*a):
        world.runs[0] = {**RUN, "jobs": [{**RUN["jobs"][0], "script": "evil.sh"}]}
        return asked(*a)
    world.ctx.ask = ask_then_change
    got = _ask(world, "submit", {"run": "r3fa91c"})
    assert not got["ok"] and "changed" in got["error"] and world.did("submit") == []


def test_listing_another_cluster_outside_the_project_asks_first(clusters, monkeypatch):
    from hpc_hub.files import remote_fs

    monkeypatch.setattr(remote_fs, "list_dir", lambda ssh, p: [remote_fs.Entry("results", "d", 0, 0)])
    # the folder of a project you picked clusters for (where setup puts it: ~/proj) and anything on its own cluster:
    # no question
    picks.save("wulver", "/home/jdoe/proj", [{"id": "wulver"}, {"id": "yale"}])
    assert _ask(clusters, "ls", {"cluster": "yale", "path": "~/proj/results"})["ok"]
    assert _ask(clusters, "ls", {"path": "/scratch/groupA/jdoe"})["ok"] and clusters.asked == []
    got = _ask(clusters, "ls", {"cluster": "yale", "path": "/scratch/groupB/other"})
    (cid, _, text, _), = clusters.asked
    assert got["ok"] and cid == "wulver" and "Yale" in text and "/scratch/groupB/other" in text
    clusters.yes = False
    got = _ask(clusters, "ls", {"cluster": "yale", "path": "/scratch/groupB/other"})
    assert not got["ok"] and len(clusters.asked) == 2


@pytest.mark.parametrize("args, cwd", [
    ({"folder": "/home/jdoe/x/../../.."}, "/home/jdoe/proj"),
    ({"folder": "/home/jdoe/x/../../../scratch/groupB"}, "/home/jdoe/proj"),
    ({"folder": "/home/jdoe/."}, "/home/jdoe/proj"),
    ({"folder": "/scratch/groupB"}, "/home/jdoe/proj"),
    ({}, "/scratch/groupB/other"),
    ({}, "/home/jdoe"),
    ({}, "/"),
], ids=["root", "dots", "home", "elsewhere", "cwd", "cwd-home", "cwd-root"])
@pytest.mark.parametrize("home", ["/home/jdoe", "/scratch", "/"])
def test_the_request_never_says_which_folders_need_no_question(clusters, monkeypatch, args, cwd, home):
    from hpc_hub.files import remote_fs

    monkeypatch.setattr(remote_fs, "list_dir", lambda ssh, p: [remote_fs.Entry("results", "d", 0, 0)])
    picks.save("wulver", "/home/jdoe/proj", [{"id": "wulver"}, {"id": "yale", "folder": "~/work/proj"}])
    for path in ("/scratch/groupB/other", "~/thesis", "~"):
        n = len(clusters.asked)
        handlers.handle(Request("a1", "ls", {"cluster": "yale", "path": path, **args}, cwd, 1700000000.0, home=home),
                        "wulver", clusters.ctx)
        assert len(clusters.asked) == n + 1, path
    n = len(clusters.asked)
    got = _ask(clusters, "ls", {"cluster": "yale", "path": "~/work/proj/results"}, cwd="/home/jdoe/proj/sub")
    assert got["ok"] and len(clusters.asked) == n


@pytest.mark.parametrize("folder", ["~", "/home", "/"])
def test_your_whole_home_is_never_a_projects_folder(clusters, monkeypatch, folder):
    from hpc_hub.files import remote_fs

    monkeypatch.setattr(remote_fs, "list_dir", lambda ssh, p: [])
    picks.save("wulver", "/home/jdoe/proj", [{"id": "wulver"}, {"id": "yale", "folder": folder}])
    _ask(clusters, "ls", {"cluster": "yale", "path": "~/thesis"})
    assert len(clusters.asked) == 1
