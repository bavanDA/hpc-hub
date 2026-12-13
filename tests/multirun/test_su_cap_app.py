"""The SU cap on HPC Hub's side: the window keeps your cap per cluster, a new run takes it from your picks only (never
from the agent), run.json and the cluster files carry it, the board reads each cluster's SU used and cap, and the
Jobs page changes it. The cluster's own side is tests/multirun/test_su_cap.py."""

import json
import subprocess

import pytest

from hpc_hub.api.methods import multirun as api
from hpc_hub.core.config import AgentSettings, ComputeProfile
from hpc_hub.multirun import handlers, ops, picks, run_files, visits
from hpc_hub.multirun.plan import make_plan
from tests.multirun.test_handlers import SETUP, World, _ask
from tests.multirun.world import RUN, jobs

FOLDER = "/home/jdoe/proj"


@pytest.fixture
def file(tmp_path, monkeypatch):
    monkeypatch.setattr(picks, "PICKS_FILE", tmp_path / "cluster-picks.json")  # never the real settings


def a_pick(cid, rank, **kw):
    return {"id": cid, "rank": rank, "folder": "~/proj", "partition": "", "account": "", "qos": "", "agent": "", **kw}


# -- the window ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("given,cap", [(None, None), ("", None), ("  ", None), ("1,500", 1500), ("2000", 2000),
                                       (0, 0), (750, 750), (750.0, 750)])
def test_a_cap_is_whole_su_or_none(given, cap):
    assert picks.su_cap(given) == cap


@pytest.mark.parametrize("bad", ["1.5", "-5", "lots", "1 500", "1_000", "+5", -1, 2.5, True, [100]])
def test_anything_else_is_not_a_cap(bad):
    with pytest.raises(ValueError):
        picks.su_cap(bad)


def test_the_window_keeps_your_cap_for_each_cluster(file):
    got = picks.save("wulver", FOLDER, [a_pick("wulver", 1, su_cap="1,500"), a_pick("yale", 2)])
    assert [p["su_cap"] for p in got] == [1500, None]
    assert [p["su_cap"] for p in picks.load("wulver", FOLDER)] == [1500, None]


def test_a_cap_that_is_not_a_whole_number_is_never_kept(file, tmp_path):
    with pytest.raises(ValueError, match="whole number of SU"):
        picks.save("wulver", FOLDER, [a_pick("wulver", 1, su_cap="1.5")])
    assert picks.load("wulver", FOLDER) == []


def test_the_chat_line_tells_the_agent_the_cap():
    got = picks.cleaned([a_pick("wulver", 1, agent="claude", su_cap=1500), a_pick("yale", 2)])
    text = picks.message(got, {"wulver": "Wulver", "yale": "Yale"})
    assert "folder ~/proj; agent Claude; SU cap 1,500). 2. Yale [yale] (account default; queue default; " \
           "priority default; folder ~/proj)." in text


# -- a new run -------------------------------------------------------------------------------------------------

@pytest.fixture
def world(monkeypatch, tmp_path):
    w = World()
    monkeypatch.setattr(visits, "FILE", tmp_path / "turbo-runs.json")
    monkeypatch.setattr(handlers, "_a", lambda name: w.modules[name])
    monkeypatch.setattr(handlers, "still_waiting", lambda ssh, rid: True)
    monkeypatch.setattr(picks, "PICKS_FILE", tmp_path / "cluster-picks.json")
    return w


def test_a_new_run_takes_your_caps_and_each_clusters_su_rate(world):
    picks.save("wulver", FOLDER, [a_pick("wulver", 1, folder="", agent="claude", su_cap=1500), a_pick("yale", 2)])
    world.up["yale"].cfg.billing_per_su = 1000
    assert _ask(world, "setup", SETUP)["ok"]
    (_, _, run, *_), = world.did("setup")
    by = {c["id"]: c for c in run["clusters"]}
    assert by["wulver"]["su_cap"] == 1500 and "su_cap" not in by["yale"]
    assert by["wulver"]["su_per"] == 1 and by["yale"]["su_per"] == 1000


def test_the_agent_can_never_set_or_raise_a_cap(world):
    picks.save("wulver", FOLDER, [a_pick("wulver", 1, folder="", agent="claude", su_cap=100), a_pick("yale", 2)])
    raised = {**SETUP, "clusters": [{"id": "wulver", "rank": 1, "su_cap": 999999, "su_per": 1000000},
                                    {"id": "yale", "rank": 2, "su_cap": 5}]}
    assert _ask(world, "setup", raised)["ok"]
    (_, _, run, *_), = world.did("setup")
    by = {c["id"]: c for c in run["clusters"]}
    assert by["wulver"]["su_cap"] == 100 and by["wulver"]["su_per"] == 1 and "su_cap" not in by["yale"]


def test_run_json_and_the_cluster_files_carry_the_cap():
    run = {"id": RUN, "project": "genes", "created": 1790000000, "jobs": jobs(2),
           "clusters": [{"id": "wulver", "name": "Wulver", "rank": 1, "agent": "claude", "folder": "~/genes",
                         "su_cap": 1500},
                        {"id": "delta", "name": "Delta", "rank": 2, "agent": "", "folder": "~/genes", "su_per": 1000}]}
    norm = {c["id"]: c for c in run_files.normalized(run)["clusters"]}
    assert norm["wulver"]["su_cap"] == 1500 and "su_per" not in norm["wulver"]
    assert "su_cap" not in norm["delta"] and norm["delta"]["su_per"] == 1000
    plan = make_plan(run["jobs"], run["clusters"], {})
    files = run_files.repo_files(run, plan)
    assert files[f".hpchub/runs/{RUN}/caps/wulver"] == "1500\n" and f".hpchub/runs/{RUN}/caps/delta" not in files
    assert f".hpchub/runs/{RUN}/bin/cap.sh" in files
    conf = run_files.cluster_files(run, plan, "delta", ComputeProfile(), AgentSettings(command="claude"),
                                   "none")["conf"]
    assert "SU_PER=1000" in conf.splitlines()


# -- the board -------------------------------------------------------------------------------------------------

RUN_JSON = json.dumps({"id": RUN, "clusters": [{"id": "wulver"}, {"id": "yale"}],
                       "jobs": [{"name": "g00"}, {"name": "g01"}, {"name": "g02"}]})


def answer(su: str = "", caps: str = "", queue: str = "") -> str:
    return (f"@@LOOK\n\n@@WATCHER\n\n@@QUEUE\n{queue}{su}@@RUN\n{RUN_JSON}\n"
            "@@FILE claims/g00\nyale 1000 0\n@@FILE order/wulver\ng00 0\ng01 1\ng02 2\n"
            "@@FILE order/yale\ng00 0\ng01 1\ng02 2\n"
            f"{caps}@@EVENTS\n1000 wulver submitted g02 job 7\n1001 wulver cancelled g02 job 7: the SU cap on wulver "
            "is reached\n@@NOTES\n\n@@END\n")


def board(monkeypatch, said: dict) -> dict:
    sessions = {c: type("S", (), {"cfg": type("C", (), {"id": c, "name": c.capitalize()})()})() for c in said}
    monkeypatch.setattr(ops, "_run", lambda s, cmd, timeout=60: subprocess.CompletedProcess(cmd, 0, said[s.cfg.id], ""))
    return ops.status(sessions, RUN, {"wulver": "~/proj", "yale": "~/proj"})


def test_the_board_shows_each_clusters_su_and_what_the_cap_held_back(monkeypatch):
    got = board(monkeypatch, {"wulver": answer("@@SU\ncap=1500\nspent=1512\n",
                                               queue=f"5|hpc-hub-run-{RUN}-g01|RUNNING\n"),
                              "yale": answer("@@SU\ncap=\nspent=640\n")})
    assert got["su"] == {"wulver": {"cap": 1500, "spent": 1512}, "yale": {"cap": None, "spent": 640}}
    cells = {j["name"]: j["cells"] for j in got["jobs"]}
    assert cells["g02"]["wulver"] == "capped"  # its waiting copy was cancelled at the cap
    assert cells["g01"]["wulver"] == "running"  # running ones go on
    assert cells["g00"]["wulver"] != "capped"  # yale has it: nothing was held back
    assert cells["g02"]["yale"] == "waiting"  # no cap there


def test_below_the_cap_nothing_shows_as_held_back(monkeypatch):
    got = board(monkeypatch, {"wulver": answer("@@SU\ncap=1500\nspent=10\n"), "yale": answer()})
    assert "capped" not in {c for j in got["jobs"] for c in j["cells"].values()}


def test_a_cluster_not_answering_shows_its_cap_from_github(monkeypatch):
    got = board(monkeypatch, {"wulver": answer(caps="@@FILE caps/yale\n300\n")})
    assert got["su"] == {"yale": {"spent": None, "cap": 300}}


def test_a_run_of_an_older_hpc_hub_shows_no_su_lines(monkeypatch):
    got = board(monkeypatch, {"wulver": answer(), "yale": answer()})
    assert got["su"] == {}


def test_the_status_script_asks_cap_sh_only_where_the_run_has_it():
    script = ops.status_script(RUN, "~/proj", "wulver")
    assert f'bin/cap.sh" ]; then echo "@@SU"; sh "$S/.hpchub/runs/{RUN}/bin/cap.sh" {RUN} wulver' in script
    assert "@@SU" not in ops.status_script(RUN, "~/proj")


# -- Change cap on the Jobs page -------------------------------------------------------------------------------

class Cluster:
    def __init__(self, out: str, rc: int = 0, err: str = ""):
        self.cfg = type("C", (), {"id": "wulver", "name": "Wulver"})()
        self.out, self.rc, self.err, self.sent = out, rc, err, []


@pytest.fixture
def on_cluster(monkeypatch):
    tidied = []
    def run(s, cmd, timeout=60):
        s.sent.append(cmd)
        return subprocess.CompletedProcess(cmd, s.rc, s.out, s.err)
    monkeypatch.setattr(ops, "_run", run)
    monkeypatch.setattr(ops, "tidy", lambda s, rid, cid: tidied.append(cid) or "open")
    return tidied


RUN_DICT = {"id": RUN, "clusters": [{"id": "wulver", "name": "Wulver"}, {"id": "yale", "name": "Yale"}]}


def test_a_new_cap_is_set_on_that_cluster_and_acted_on_at_once(on_cluster):
    s = Cluster("cap=500\nspent=120\n")
    assert handlers.set_cap(RUN_DICT, {"wulver": s}, "wulver", 500) == {"cap": 500, "spent": 120}
    assert s.sent == [f'sh "$HOME"/.hpc-hub/runs/{RUN}/sync/.hpchub/runs/{RUN}/bin/cap.sh {RUN} wulver 500 </dev/null']
    assert on_cluster == ["wulver"]
    handlers.set_cap(RUN_DICT, {"wulver": s}, "wulver", None)
    assert s.sent[-1].endswith(" wulver none </dev/null")


def test_a_run_of_an_older_hpc_hub_has_no_cap_to_change(on_cluster):
    s = Cluster("", 127, "sh: 0: cannot open cap.sh: No such file")
    with pytest.raises(RuntimeError, match="older HPC Hub"):
        handlers.set_cap(RUN_DICT, {"wulver": s}, "wulver", 500)
    assert on_cluster == []


def test_a_cap_goes_only_on_a_connected_cluster_of_the_run(on_cluster):
    with pytest.raises(ValueError):
        handlers.set_cap(RUN_DICT, {"wulver": Cluster("")}, "delta", 500)
    with pytest.raises(RuntimeError):
        handlers.set_cap(RUN_DICT, {"wulver": Cluster("")}, "yale", 500)


def test_the_app_refuses_a_cap_that_is_not_whole_su_before_asking_the_cluster(monkeypatch):
    monkeypatch.setattr(api, "_run", lambda *a: pytest.fail("asked the cluster"))
    with pytest.raises(ValueError, match="whole number of SU"):
        api.cap("wulver", FOLDER, RUN, "wulver", "1.5")
