"""The app's side of Run on several clusters: the runs in your projects, a run's board, Stop all (asks first), and
the chat that starts a run (hpchub and its skill on the cluster first). Part A's ops are a stand-in."""

import os
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods import multirun as api
from hpc_hub.api.methods import tools
from hpc_hub.core.config import ClusterConfig
from hpc_hub.globus import api as globus_api
from hpc_hub.multirun import handlers
from hpc_hub.projects import store
from hpc_hub.projects.store import Project
from tests.helpers import LocalShell

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the local bash stands in for the cluster")

RUN = {"id": "r3fa91c", "project": "proj", "created": 1700000100,
       "clusters": [{"id": "wulver", "name": "Wulver", "rank": 1, "agent": "claude", "folder": "/home/jdoe/proj"},
                    {"id": "yale", "name": "Yale", "rank": 2, "agent": "codex", "folder": "/home/jdoe/proj"}],
       "jobs": [{"name": "g07"}, {"name": "g08"}]}


class Session:
    def __init__(self, cid, name, connected=True):
        self.cfg = ClusterConfig(cid, name)
        self.ssh, self.connected, self.limits = LocalShell(), connected, None
        self.said = []

    def _log(self, line):  # as ClusterSession's: the projects' background sharing says here why it couldn't share
        self.said.append(line)


class FakeHub:
    blocked = False

    def __init__(self, *sessions):
        self.sessions = {s.cfg.id: s for s in sessions}
        self.events, self.asked, self.lines, self.yes = [], [], [], True

    def emit(self, name, data):
        self.events.append((name, data))

    def session(self, cluster):
        return self.sessions[cluster]

    def connected(self, cluster):
        s = self.sessions[cluster]
        if not s.connected:
            raise RuntimeError(f"Connect to {s.cfg.name} first")
        return s

    def yes_no(self, title, text, yes="", cluster="", name=""):
        self.asked.append((title, text, yes, cluster, name))
        return self.yes

    def log(self, s, line):
        self.lines.append((s.cfg.id, line))


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(store, "PROJECTS_FILE", tmp_path / "projects.toml")
    h = FakeHub(Session("wulver", "Wulver"), Session("yale", "Yale"), Session("sdsc", "Expanse", False))
    monkeypatch.setattr(hub_mod, "_hub", h)
    monkeypatch.setattr(api, "_poller", None)
    calls = []

    class Ops:
        @staticmethod
        def runs(ssh, folder):
            calls.append(("runs", folder))
            if folder.endswith("broken"):
                raise RuntimeError("git is not installed")
            return [RUN] if folder.endswith("proj") else [{**RUN, "id": "r000001", "created": 1700000200}]

        @staticmethod
        def status(sessions, run_id, folders):
            calls.append(("status", sorted(sessions), run_id, folders))
            return {"jobs": [{"name": "g07", "cells": {"wulver": "running", "yale": "cancelled"}}], "watchers": {},
                    "notes": [], "events": []}

        @staticmethod
        def stop(sessions, run, say):
            calls.append(("stop", sorted(sessions), run["id"]))
            say("cancelled 3 jobs")
            return {"cancelled": 3}
    monkeypatch.setattr(handlers, "_a", lambda name: Ops)
    store.save([Project("proj", "wulver", "/home/jdoe/proj"), Project("proj", "yale", "/home/jdoe/proj"),
                Project("other", "wulver", "/home/jdoe/other"), Project("old", "sdsc", "/home/jdoe/old"),
                Project("bad", "yale", "/home/jdoe/broken")], store.PROJECTS_FILE)
    return SimpleNamespace(hub=h, calls=calls, home=tmp_path / "home")


def test_runs_lists_each_run_once_newest_first_from_connected_clusters(world):
    got = api.runs()
    assert [r["id"] for r in got["runs"]] == ["r000001", "r3fa91c"]
    r = got["runs"][1]
    assert r["project"] == "proj" and r["cluster"] == "wulver" and r["folder"] == "/home/jdoe/proj" and r["jobs"] == 2
    assert [(c["id"], c["name"], c["rank"], c["agent"]) for c in r["clusters"]] == [
        ("wulver", "Wulver", 1, "claude"), ("yale", "Yale", 2, "codex")]
    assert "/home/jdoe/old" not in [c[1] for c in world.calls]  # Expanse isn't connected
    assert got["errors"] == ["Could not read the runs in bad: git is not installed"]


def test_status_reads_the_board_now_and_names_clusters_it_cant_read(world):
    world.hub.sessions["yale"].connected = False
    got = api.status("wulver", "/home/jdoe/proj", "r3fa91c")
    assert got["board"]["jobs"][0]["cells"]["wulver"] == "running" and got["missing"] == ["Yale"]
    assert world.calls[-1] == ("status", ["wulver"], "r3fa91c", {"wulver": "/home/jdoe/proj",
                                                                 "yale": "/home/jdoe/proj"})
    with pytest.raises(ValueError):
        api.status("wulver", "/home/jdoe/proj", "r999999")


def test_stop_all_asks_first(world):
    world.hub.yes = False
    assert api.stop("wulver", "/home/jdoe/proj", "r3fa91c") == {"stopped": False, "result": None}
    assert not [c for c in world.calls if c[0] == "stop"]
    title, text, yes, cluster, name = world.hub.asked[0]
    assert yes == "Stop" and "r3fa91c" in text and "Wulver, Yale" in text and (cluster, name) == ("wulver", "Wulver")
    world.hub.yes = True
    assert api.stop("wulver", "/home/jdoe/proj", "r3fa91c") == {"stopped": True, "result": {"cancelled": 3}}
    assert world.hub.lines == [("wulver", "cancelled 3 jobs")]


def test_start_puts_hpchub_and_the_skill_there_then_opens_the_chat(world, monkeypatch):
    started = []
    monkeypatch.setattr(tools, "agent_start", lambda *a, **k: started.append((a, k)) or {"name": "hpchub-claude-1"})
    got = api.start("wulver", "/home/jdoe/proj")
    assert got == {"name": "hpchub-claude-1"}
    assert os.access(world.home / ".local/bin/hpchub", os.X_OK)
    assert (world.home / ".claude/skills/hpchub/SKILL.md").exists()
    assert (world.home / ".codex/skills/hpchub/SKILL.md").exists()
    (args, kwargs), = started
    assert args == ("wulver", "claude", "/home/jdoe/proj") and "hpchub skill" in kwargs["task"]
    assert kwargs["label"] == "Several clusters"
    assert api._poller.every("wulver", __import__("time").monotonic()) == api.mailbox.FAST  # its first ask soon
    api._poller.stop.set()


def test_start_only_with_claude_or_codex_and_a_connected_cluster(world):
    with pytest.raises(ValueError):
        api.start("wulver", "/home/jdoe/proj", "agy")
    with pytest.raises(RuntimeError):
        api.start("sdsc", "/home/jdoe/old")


def test_the_mailbox_reads_only_connected_clusters_and_nothing_before_the_backend_starts(world, monkeypatch):
    assert sorted(api._up()) == ["wulver", "yale"]
    world.hub.blocked = True
    assert api._up() == {}
    monkeypatch.setattr(hub_mod, "_hub", None)
    assert api._up() == {}


def test_a_question_from_a_request_names_its_cluster(world):
    ctx = api.context()
    assert ctx.ask("yale", "Submit the run's jobs?", "text", "Submit")
    assert world.hub.asked == [("Submit the run's jobs?", "text", "Submit", "yale", "Yale")]


def test_chats_open_make_their_clusters_fast(world):
    api.chats(["yale", 3])
    p = api._poller
    assert p.every("yale", 0) == api.mailbox.FAST and p.every("wulver", 0) == api.mailbox.SLOW
    p.stop.set()


STEP = {"how": "globus", "from": "wulver", "to": ["yale"], "name": "proj", "into": {"yale": "~"},
        "same_name": {"yale": True}, "skip": [".git"], "chats": True}


@pytest.fixture
def copies(world, monkeypatch):
    """The Projects page's copy, recorded: the data a run's setup leaves to HPC Hub goes through it."""
    done = []

    def copy(id, to, into="~", how="laptop", skip=None, chats=None, size=0, exists=""):
        assert exists == "skip"  # the folder git made is there: only what it left out is added
        if to == "sdsc":
            raise RuntimeError("Globus needs a collection for Expanse")
        done.append((id, to, into, how, skip, chats))
        return {"id": f"project-{len(done)}", "chats": "project-c" if chats else ""}
    monkeypatch.setattr(api.projects_copy, "copy", copy)
    monkeypatch.setattr(api.projects_copy, "copy_plan", lambda id: {"chats": [{"id": "c1"}, {"id": "c2"}]})
    monkeypatch.setattr(api.projects_copy, "_running", {})
    monkeypatch.setattr(api, "_copies", {})
    return done


def test_setups_data_goes_with_the_projects_copy_and_submit_waits_for_it(world, copies):
    got = api._copy("wulver", RUN, STEP)
    assert copies == [("wulver:/home/jdoe/proj", "yale", "~", "globus", [".git"], ["c1", "c2"])]
    assert got == {"started": {"yale": {"id": "project-1", "chats": "project-c"}}, "skipped": []}
    api.projects_copy._running.update({"project-1": object(), "project-c": object(), "project-9": object()})
    assert api._copying("r3fa91c") == 2 and api._copying("r000001") == 0
    del api.projects_copy._running["project-c"]
    assert api.context().copying("r3fa91c") == 1


def test_a_copy_that_cant_go_says_why_and_the_others_still_go(world, copies):
    step = {**STEP, "chats": False, "to": ["sdsc", "yale"], "into": {"sdsc": "~", "yale": "~/work"},
            "same_name": {"sdsc": True, "yale": False}}
    got = api._copy("wulver", RUN, step)
    assert copies == [] and got["started"] == {}
    assert got["skipped"] == [{"id": "sdsc", "why": "Globus needs a collection for Expanse"},
                              {"id": "yale", "why": "The folder there is not named proj, so the copy would land in "
                                                    "another folder. Copy the data yourself."}]


def test_a_folder_not_on_the_projects_page_is_added_there_and_copied(world, copies, tmp_path):
    folder = tmp_path / "elsewhere"
    folder.mkdir()
    run = {**RUN, "clusters": [{**RUN["clusters"][0], "folder": str(folder)}, RUN["clusters"][1]]}
    got = api._copy("wulver", run, STEP)
    assert copies == [(f"wulver:{folder}", "yale", "~", "globus", [".git"], ["c1", "c2"])]
    assert got["skipped"] == [] and list(got["started"]) == ["yale"]
    listed = [p for p in store.load(store.PROJECTS_FILE) if p.cluster == "wulver" and p.path == str(folder)]
    assert [p.name for p in listed] == ["proj"]
    assert ("wulver", f"Added {folder} to the Projects page, to copy its data.") in world.hub.lines
    assert ("projects", {"cluster": "wulver"}) in world.hub.events


def test_a_folder_that_cant_be_added_says_why_and_nothing_is_copied(world, copies, tmp_path):
    run = {**RUN, "clusters": [{**RUN["clusters"][0], "folder": str(tmp_path / "gone")}, RUN["clusters"][1]]}
    got = api._copy("wulver", run, STEP)
    assert copies == [] and got["started"] == {}
    why = got["skipped"][0]["why"]
    assert why.startswith(f"HPC Hub could not add {tmp_path / 'gone'} to the Projects page") and "gone" in why
    assert not [p for p in store.load(store.PROJECTS_FILE) if p.path == str(tmp_path / "gone")]


def test_the_project_is_found_by_where_its_folder_really_is(world, copies, tmp_path):
    real = tmp_path / "mmfs1" / "proj"
    real.mkdir(parents=True)
    (tmp_path / "scratch").symlink_to(tmp_path / "mmfs1")
    store.save([Project("proj", "wulver", str(tmp_path / "scratch" / "proj"))], store.PROJECTS_FILE)
    run = {**RUN, "clusters": [{**RUN["clusters"][0], "folder": str(real)}, RUN["clusters"][1]]}
    api._copy("wulver", run, {**STEP, "chats": False})
    assert copies == [(f"wulver:{tmp_path / 'scratch' / 'proj'}", "yale", "~", "globus", [".git"], [])]


def test_status_says_why_a_connected_cluster_was_not_read(world, monkeypatch):
    ops = handlers._a("ops")
    board = {"jobs": [], "watchers": {}, "notes": [], "events": [],
             "clusters": {"wulver": {"answered": True, "error": ""},
                          "yale": {"answered": False, "error": "Yale didn't answer: connection reset"}}}
    monkeypatch.setattr(ops, "status", lambda sessions, run_id, folders: board)
    got = api.status("wulver", "/home/jdoe/proj", "r3fa91c")
    assert got["unread"] == ["Yale didn't answer: connection reset"] and got["missing"] == []


# -- the chat's Turbo window -----------------------------------------------------------------------------------

@pytest.fixture
def turbo(world, tmp_path, monkeypatch):
    from hpc_hub.compute.limits import Limits
    from hpc_hub.core import config
    from hpc_hub.multirun import picks
    monkeypatch.setattr(picks, "PICKS_FILE", tmp_path / "cluster-picks.json")
    monkeypatch.setattr(config, "APP_FILE", tmp_path / "app.toml")
    (tmp_path / "home").mkdir(exist_ok=True)
    world.hub.sessions["yale"].limits = Limits(
        partitions={"day": 1440}, default_partition="day", allowed_qos=["low", "normal", "high"],
        default_qos="normal", account_qos={"abc123": ["low", "normal", "high"]}, default_account="abc123",
        cores={"day": 64}, memory_gb={"day": 248}, usage_factor={"low": 0.0})
    return picks


def test_the_window_lists_every_cluster_for_the_chats_project(world, turbo):
    got = api.picker("wulver", "%s/thesis/" % world.home)
    assert got["project"] == "thesis"
    rows = {r["id"]: r for r in got["rows"]}
    assert [r["id"] for r in got["rows"]] == ["wulver", "yale", "sdsc"]
    assert rows["wulver"]["here"] and rows["wulver"]["folder"] == f"{world.home}/thesis"
    assert rows["yale"]["folder"] == "~/thesis"  # the same place under its home folder
    assert not rows["sdsc"]["connected"] and not rows["sdsc"]["use"] and not rows["sdsc"]["known"]
    y = rows["yale"]
    assert (y["account"], y["partition"], y["qos"], y["free_qos"]) == ("abc123", "day", "normal", ["low"])
    assert y["queues"][0]["name"] == "day" and y["queues"][0]["sizes"]["normal"] == [64, 248]
    assert y["accounts"] == [{"name": "abc123", "qos": {"day": ["low", "normal", "high"]},
                              "default_qos": {"day": "normal"}, "ended": ""}]
    assert [r["agent"] for r in got["rows"]] == ["claude", "", ""]  # one agent, where the chat is


def test_use_these_keeps_the_picks_and_gives_the_chat_its_line(world, turbo):
    got = api.save_picks("wulver", "/home/jdoe/proj", [
        {"id": "yale", "rank": 1, "folder": "~/proj", "partition": "day", "account": "abc123", "qos": "high",
         "agent": "codex"},
        {"id": "wulver", "rank": 2, "folder": "/elsewhere", "account": "", "qos": "", "agent": ""}])
    assert got["message"] == (
        "Use these clusters, in this order: "
        "1. Yale [yale] (account abc123; queue day; priority high; folder ~/proj; agent Codex). "
        "2. Wulver [wulver] (account default; queue default; priority default; folder /home/jdoe/proj). "
        'HPC Hub keeps them: hpchub clusters lists them under "picked".')
    assert turbo.load("wulver", "/home/jdoe/proj") == got["picked"]
    rows = api.picker("wulver", "/home/jdoe/proj")["rows"]
    assert [(r["id"], r["use"]) for r in rows] == [("yale", True), ("wulver", True), ("sdsc", False)]
    assert rows[0]["qos"] == "high" and rows[0]["agent"] == "codex"
    with pytest.raises(ValueError):
        api.save_picks("wulver", "/home/jdoe/proj", [{"id": "yale", "agent": "cursor"}])


def test_use_these_puts_hpchub_and_the_skill_on_the_chat_cluster(world, turbo):
    """Turbo is in every Claude and Codex chat: a chat not started by Run on several clusters has no hpchub yet."""
    assert not (world.home / ".local/bin/hpchub").exists()
    api.save_picks("wulver", "/home/jdoe/proj", [{"id": "wulver", "rank": 1, "agent": "claude"}])
    assert os.access(world.home / ".local/bin/hpchub", os.X_OK)
    assert (world.home / ".claude/skills/hpchub/SKILL.md").exists()
    assert (world.home / ".codex/skills/hpchub/SKILL.md").exists()
    assert api._poller.every("wulver", __import__("time").monotonic()) == api.mailbox.FAST
    api._poller.stop.set()


def test_use_these_needs_the_chat_cluster_connected(world, turbo):
    with pytest.raises(RuntimeError):
        api.save_picks("sdsc", "/home/jdoe/old", [{"id": "sdsc", "rank": 1, "agent": "claude"}])


def test_sus_come_from_the_usage_totals(world, turbo, monkeypatch):
    from hpc_hub.api.methods import jobs
    from hpc_hub.compute.usage.accounts import AccountUsage
    asked = []
    monkeypatch.setattr(jobs, "_usage", {})
    monkeypatch.setattr(jobs, "account_usage", lambda ssh: asked.append(ssh) or [
        AccountUsage("abc123", 300000, 117600, 10), AccountUsage("pi_jdoe", 0, 900, 1, "FY27")])
    assert api.su("yale") == {"accounts": {"abc123": {"left": 182400, "cap": 300000, "used": 117600, "period": ""},
                                           "pi_jdoe": {"left": 0, "cap": 0, "used": 900, "period": "FY27"}}}
    api.su("yale")
    assert len(asked) == 1  # kept a while, as on the Jobs page
    with pytest.raises(RuntimeError):
        api.su("sdsc")  # not connected


# -- hpchub copy and transfers: the route, the start, the wait and what an agent sees ------------------------------

class FakeGlobus:
    def __init__(self):
        self.bad, self.asked = set(), []

    def path_for(self, collection, path):
        self.asked.append((collection, path))
        if collection in self.bad:
            raise globus_api.GlobusError("the collection is offline")
        return path


@pytest.fixture
def agent_copy(world, monkeypatch):
    from hpc_hub.api.methods import files_copy
    from hpc_hub.api.methods import globus as globus_methods
    for cid in ("wulver", "yale"):
        world.hub.sessions[cid].cfg.globus.collection_id = f"coll-{cid}"
    client = FakeGlobus()
    monkeypatch.setattr(files_copy, "_signed_in_globus", lambda: client)
    monkeypatch.setattr(files_copy, "_transfers", {})
    monkeypatch.setattr(api, "_agent_copies", set())
    monkeypatch.setattr(globus_methods, "start_personal",
                        lambda *a, **k: pytest.fail("hpchub copy never starts Globus Connect Personal"))
    started = []

    def fake_copy(**kw):
        started.append(kw)
        if kw["how"] in world.broken_routes:
            raise RuntimeError("Globus said no")
        assert kw["exists"] == "replace"  # what the question says
        return {"id": files_copy.start("copy", kw["how"], world.work).id, "name": kw["src_path"].split("/")[-1]}
    world.broken_routes, world.work = set(), lambda t: None
    monkeypatch.setattr(files_copy, "copy", fake_copy)
    return SimpleNamespace(world=world, client=client, started=started, files_copy=files_copy)


def test_auto_takes_globus_when_both_ends_answer_else_this_computer(agent_copy):
    assert api._copy_route("wulver", "/home/jdoe/proj/results", "yale", "/scratch/groupA/jdoe", "auto") == (
        "globus", "")
    assert agent_copy.client.asked == [("coll-wulver", "/home/jdoe/proj/results"),
                                   ("coll-yale", "/scratch/groupA/jdoe/results")]
    agent_copy.client.bad.add("coll-yale")
    assert api._copy_route("wulver", "/home/jdoe/proj/results", "yale", "/scratch/groupA/jdoe", "auto") == (
        "laptop", "Globus on Yale: the collection is offline")
    with pytest.raises(RuntimeError, match="Globus on Yale: the collection is offline"):
        api._copy_route("wulver", "/home/jdoe/proj/results", "yale", "/scratch/groupA/jdoe", "globus")
    assert api._copy_route("wulver", "/home/jdoe/a", "wulver", "/scratch/groupA/jdoe", "auto") == ("cluster", "")
    assert api._copy_route("wulver", "/home/jdoe/a", "yale", "/scratch/groupA/jdoe", "laptop") == ("laptop", "")


def test_auto_whose_globus_start_breaks_goes_through_this_computer(agent_copy):
    agent_copy.world.broken_routes = {"globus"}
    got = api._file_copy("wulver", "/home/jdoe/proj/results", "yale", "/scratch/groupA/jdoe", skip=[], how="globus",
                         folder=True, wait_until=0.0, fallback=True)
    assert [k["how"] for k in agent_copy.started] == ["globus", "laptop"] and got["how"] == "laptop"
    assert got["note"] == "Globus couldn't start it (Globus said no), so it goes through this computer."
    with pytest.raises(RuntimeError, match="Globus said no"):  # "globus" asked for, or too big: no fallback
        api._file_copy("wulver", "/home/jdoe/proj/results", "yale", "/scratch/groupA/jdoe", skip=[], how="globus",
                       folder=True, wait_until=0.0, fallback=False)


def test_a_copy_waits_no_longer_than_its_deadline(agent_copy):
    import threading
    import time
    go = threading.Event()
    agent_copy.world.work = lambda t: go.wait(120)
    began = time.monotonic()
    got = api._file_copy("wulver", "/home/jdoe/proj/results", "yale", "/scratch/groupA/jdoe", skip=[], how="laptop",
                         folder=True, wait_until=began - 1, fallback=False)
    assert time.monotonic() - began < 40 and got["finished"] is False
    go.set()


def _done_then(after):
    """A copy's work that is done at once, with more to say about it later."""
    def work(t):
        t.status, t.after = "Done · 4 files", after
    return work


def _agent_copies_over_globus(seconds):
    import time
    return api._file_copy("wulver", "/home/jdoe/proj/results", "yale", "/scratch/groupA/jdoe", skip=[], how="globus",
                          folder=True, wait_until=time.monotonic() + seconds if seconds else 0.0, fallback=False)


def test_a_copy_answers_with_what_globus_left_out(agent_copy):
    import time

    def look():
        time.sleep(1.2)
        return "Copied results, but Globus leaves links out: now"
    agent_copy.world.work = _done_then(look)
    got = _agent_copies_over_globus(30)
    assert got["status"] == "Copied results, but Globus leaves links out: now" and got["finished"] is True


def test_a_copy_with_nothing_more_to_say_answers_as_done(agent_copy):
    agent_copy.world.work = _done_then(lambda: "")
    assert _agent_copies_over_globus(30)["status"] == "Done · 4 files"


def test_a_copy_does_not_wait_forever_for_what_globus_left_out(agent_copy, monkeypatch):
    import threading
    import time

    from hpc_hub.api.methods import globus as globus_methods
    monkeypatch.setattr(globus_methods, "NOTE_SECONDS", 0.2)
    hold = threading.Event()
    agent_copy.world.work = _done_then(lambda: hold.wait(120) and "")
    began = time.monotonic()
    got = _agent_copies_over_globus(120)
    hold.set()
    assert time.monotonic() - began < 40
    assert got["status"] == "Done · 4 files" and got["finished"] is True


def test_a_copy_not_waited_for_answers_before_what_globus_left_out(agent_copy, monkeypatch):
    import threading
    import time

    from hpc_hub.api.methods import globus as globus_methods
    monkeypatch.setattr(globus_methods, "NOTE_SECONDS", 120)
    hold = threading.Event()
    agent_copy.world.work = _done_then(lambda: hold.wait(120) and "")
    began = time.monotonic()
    _agent_copies_over_globus(0)
    hold.set()
    assert time.monotonic() - began < 40


def test_a_copy_cleared_in_the_app_meanwhile_still_answers_as_done(agent_copy):
    import time

    def work(t):  # done, and cleared, between two looks of hpchub copy
        end = time.monotonic() + 30
        while not api._agent_copies and time.monotonic() < end:
            time.sleep(0.01)
        time.sleep(0.1)
        _done_then(look)(t)

    def look():
        for tid in list(agent_copy.files_copy._transfers):
            agent_copy.files_copy.cancel_transfer(tid)  # Clear on the Files page
        return "Copied results, but Globus leaves links out: now"
    agent_copy.world.work = work
    got = _agent_copies_over_globus(30)
    assert got["status"] == "Done · 4 files" and got["finished"] is True


def test_hpchub_transfers_shows_only_the_copies_hpchub_started(agent_copy):
    mine = api._file_copy("wulver", "/home/jdoe/proj/results", "yale", "/scratch/groupA/jdoe", skip=[],
                          how="laptop", folder=True, wait_until=0.0, fallback=False)["id"]
    theirs = agent_copy.files_copy.start("thesis to Yale", "laptop", lambda t: None).id  # from the Files page
    assert [x["id"] for x in api._file_transfers("")["transfers"]] == [mine]
    assert api._file_transfers(mine)["transfer"]["id"] == mine
    with pytest.raises(ValueError, match="hpchub copy started no copy"):
        api._file_transfers(theirs)
