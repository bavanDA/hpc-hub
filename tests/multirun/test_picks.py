"""The clusters picked for a project's runs in the chat's Turbo window (multirun/picks.py): kept per project in a
settings file of the test's own, the rows the window shows (never a course priority or group picked on its own),
and the one line the chat gets."""

import json
from types import SimpleNamespace

import pytest

from hpc_hub.compute.limits import Limits
from hpc_hub.core.config import ClusterConfig, ComputeProfile
from hpc_hub.multirun import picks

FOLDER = "/home/jdoe/proj"


@pytest.fixture
def file(tmp_path, monkeypatch):
    path = tmp_path / "cluster-picks.json"
    monkeypatch.setattr(picks, "PICKS_FILE", path)  # never the real ~/.config/hpc-hub
    return path


def a_pick(cid, rank, **kw):
    return {"id": cid, "rank": rank, "folder": "~/proj", "partition": "", "account": "", "qos": "", "agent": "", **kw}


def test_picks_are_kept_per_project_in_their_order(file):
    got = picks.save("wulver", FOLDER + "/", [a_pick("yale", 2, agent="codex"), a_pick("wulver", 1, folder="x"),
                                              a_pick("sdsc", 7, account="abc123", qos="normal")])
    assert [p["id"] for p in got] == ["wulver", "yale", "sdsc"] and [p["rank"] for p in got] == [1, 2, 3]
    assert got[0]["folder"] == FOLDER  # the project's own cluster keeps the project's folder
    assert picks.load("wulver", FOLDER) == got
    assert json.loads(file.read_text())["wulver:/home/jdoe/proj"] == got
    assert picks.load("yale", FOLDER) == [] and picks.load("wulver", "/home/jdoe/other") == []
    picks.save("wulver", "/home/jdoe/other", [a_pick("wulver", 1)])
    assert picks.load("wulver", FOLDER) == got  # another project's picks leave these alone
    picks.save("wulver", FOLDER, [])
    assert picks.load("wulver", FOLDER) == [] and picks.load("wulver", "/home/jdoe/other")


def test_hpchub_in_a_subfolder_gets_the_projects_picks(file):
    picks.save("wulver", FOLDER, [a_pick("wulver", 1)])
    assert [p["id"] for p in picks.load("wulver", FOLDER + "/src/deep")] == ["wulver"]
    assert picks.load("wulver", "/home/jdoe") == []


def test_a_broken_file_means_no_picks(file):
    file.write_text("{not json")
    assert picks.load("wulver", FOLDER) == []
    file.write_text(json.dumps({"wulver:/home/jdoe/proj": "nonsense"}))
    assert picks.load("wulver", FOLDER) == []


@pytest.mark.parametrize("bad", ["yale", [{"rank": 1}], [{"id": "a"}, {"id": "a"}], [{"id": "a", "agent": "agy"}]])
def test_wrong_picks_are_refused(file, bad):
    with pytest.raises(ValueError):
        picks.save("wulver", FOLDER, bad)
    assert not file.exists()


def test_the_chat_line_names_each_cluster_the_same_way_every_time():
    got = picks.cleaned([a_pick("sdsc", 1, account="abc123", partition="shared", qos="normal", folder="~/k-clique"),
                         a_pick("wulver", 2, agent="codex", folder="/home/jdoe/k-clique")])
    text = picks.message(got, {"sdsc": "SDSC Expanse", "wulver": "Wulver"})
    assert text == ("Use these clusters, in this order: "
                    "1. SDSC Expanse [sdsc] (account abc123; queue shared; priority normal; folder ~/k-clique). "
                    "2. Wulver [wulver] (account default; queue default; priority default; folder /home/jdoe/k-clique; "
                    "agent Codex). "
                    'HPC Hub keeps them: hpchub clusters lists them under "picked".')
    assert "\n" not in text and "—" not in text and "–" not in text


# -- the window's rows ---------------------------------------------------------------------------------------

def wulver_limits(**kw) -> Limits:
    """Like Wulver: low (free), standard and high for the group; a course group with only course; Delta's noalloc."""
    return Limits(**{
        "partitions": {"general": 4320, "debug": 480}, "default_partition": "general",
        "allowed_qos": ["low", "standard", "high", "course"], "default_qos": "",
        "account_qos": {"abc123": ["low", "standard", "high", "course"], "ab12": ["standard"],
                        "2025-fall-cs-100-jdoe": ["course"], "noalloc": ["standard"]},
        "default_account": "2025-fall-cs-100-jdoe", "cores": {"general": 128}, "memory_gb": {"general": 500},
        "usage_factor": {"low": 0.0, "standard": 1.0}, **kw})


def session(cid, name, lim=None, connected=True, **profile):
    return SimpleNamespace(cfg=ClusterConfig(cid, name, profile=ComputeProfile(**profile)), limits=lim,
                           connected=connected)


def sessions(**kw):
    return {"wulver": session("wulver", "Wulver", wulver_limits(**kw)),
            "yale": session("yale", "Yale", Limits(partitions={"day": 1440}, default_partition="day",
                                                   allowed_qos=["normal"], default_qos="normal",
                                                   account_qos={"pi_jdoe": ["normal"]},
                                                   default_account="pi_jdoe")),
            "sdsc": session("sdsc", "Expanse", None, connected=False)}


def by_id(rows):
    return {r["id"]: r for r in rows}


def test_rows_never_pick_a_course_group_or_priority_but_offer_them(file):
    rows = by_id(picks.rows(sessions(), "wulver", FOLDER, "/home/jdoe", ""))
    w = rows["wulver"]
    assert w["account"] == "ab12"  # Slurm's default is the ended course group: never picked on its own
    assert w["qos"] == "standard" and w["free_qos"] == ["low"]
    assert w["partition"] == "general" and w["known"]
    assert w["queues"][0] == {"name": "general", "sizes": {q: [128, 500] for q in ("", "low", "standard", "high",
                                                                                   "course")}}
    accounts = {a["name"]: a for a in w["accounts"]}
    assert "noalloc" not in accounts  # can't run jobs
    assert accounts["abc123"]["qos"]["general"] == ["low", "standard", "high", "course"]  # you may pick course yourself
    assert accounts["2025-fall-cs-100-jdoe"]["ended"] == "fall 2025"
    assert accounts["2025-fall-cs-100-jdoe"]["default_qos"]["general"] == ""  # course is never named on its own
    assert accounts["ab12"]["qos"]["general"] == ["standard"]
    y = rows["yale"]
    assert y["account"] == "pi_jdoe" and y["qos"] == "normal"


def test_a_course_default_priority_is_not_the_runs(file):
    s = sessions(default_qos="course")
    s["wulver"] = session("wulver", "Wulver", wulver_limits(default_qos="course"), account="abc123")
    w = by_id(picks.rows(s, "wulver", FOLDER, "/home/jdoe", ""))["wulver"]
    assert w["account"] == "abc123" and w["qos"] == "standard"
    assert {a["name"]: a for a in w["accounts"]}["abc123"]["default_qos"]["general"] == "standard"


def test_a_course_priority_you_chose_in_the_settings_is_yours(file):
    s = sessions()
    s["wulver"] = session("wulver", "Wulver", wulver_limits(), account="abc123", qos="course")
    assert by_id(picks.rows(s, "wulver", FOLDER, "/home/jdoe", ""))["wulver"]["qos"] == "course"


def test_what_you_set_in_the_clusters_compute_settings_is_used(file):
    s = sessions()
    s["wulver"] = session("wulver", "Wulver", wulver_limits(), account="ab12", qos="standard")
    w = by_id(picks.rows(s, "wulver", FOLDER, "/home/jdoe", ""))["wulver"]
    assert w["account"] == "ab12" and w["qos"] == "standard"


def test_a_hidden_group_stays_out(file):
    w = by_id(picks.rows(sessions(), "wulver", FOLDER, "/home/jdoe", "wulver/ab12,yale/x"))["wulver"]
    assert "ab12" not in [a["name"] for a in w["accounts"]]


def test_nothing_is_guessed_where_slurm_was_never_read(file):
    s = by_id(picks.rows(sessions(), "wulver", FOLDER, "/home/jdoe", ""))["sdsc"]
    assert not s["known"] and not s["connected"] and s["account"] == "" and s["qos"] == "" and s["accounts"] == []
    assert s["partition"] == "" and s["queues"] == []


def test_folders_and_what_is_ticked_before_anything_was_picked(file):
    rows = picks.rows(sessions(), "yale", FOLDER, "/home/jdoe", "")
    assert [r["id"] for r in rows] == ["wulver", "yale", "sdsc"] and [r["rank"] for r in rows] == [1, 2, 3]
    r = by_id(rows)
    assert r["yale"]["here"] and r["yale"]["folder"] == FOLDER
    assert r["wulver"]["folder"] == "~/proj"
    assert r["wulver"]["use"] and r["yale"]["use"] and not r["sdsc"]["use"]  # the connected ones
    assert by_id(picks.rows(sessions(), "wulver", "/scratch/jdoe/proj", "/home/jdoe", ""))["yale"]["folder"] == "~/proj"


def test_saved_picks_come_back_first_in_their_order(file):
    picks.save("wulver", FOLDER, [a_pick("sdsc", 1, folder="/expanse/jdoe/proj", account="abc123", agent="codex"),
                                  a_pick("wulver", 2, account="abc123", qos="high")])
    rows = picks.rows(sessions(), "wulver", FOLDER, "/home/jdoe", "")
    assert [(r["id"], r["rank"], r["use"]) for r in rows] == [("sdsc", 1, True), ("wulver", 2, True),
                                                               ("yale", 3, False)]
    r = by_id(rows)
    assert r["sdsc"]["folder"] == "/expanse/jdoe/proj" and r["sdsc"]["agent"] == "codex"
    assert r["sdsc"]["account"] == "abc123"  # kept, though Slurm wasn't read there
    assert r["wulver"]["qos"] == "high"


def test_a_saved_priority_the_group_lost_falls_back(file):
    picks.save("wulver", FOLDER, [a_pick("wulver", 1, account="ab12", qos="high")])
    w = by_id(picks.rows(sessions(), "wulver", FOLDER, "/home/jdoe", ""))["wulver"]
    assert w["account"] == "ab12" and w["qos"] == "standard"


def test_sus_left_where_there_is_a_limit_and_sus_used_where_there_is_none():
    got = picks.su_left([{"account": "abc123", "quota": 300000, "used": 117600, "mine": 5, "period": ""},
                         {"account": "pi_jdoe", "quota": 0, "used": 900, "mine": 1, "period": "FY27"},
                         {"account": "ab12", "quota": 100, "used": 150, "mine": 0}])
    assert got == {"abc123": {"left": 182400, "cap": 300000, "used": 117600, "period": ""},
                   "pi_jdoe": {"left": 0, "cap": 0, "used": 900, "period": "FY27"},
                   "ab12": {"left": 0, "cap": 100, "used": 150, "period": ""}}


# -- the one agent, and the queue ------------------------------------------------------------------------------

def agents(got):
    return {p["id"]: p["agent"] for p in got}


def test_one_cluster_has_the_agent(file):
    assert agents(picks.cleaned([a_pick("sdsc", 1), a_pick("wulver", 2, agent="codex")])) == {"sdsc": "",
                                                                                              "wulver": "codex"}
    assert agents(picks.cleaned([a_pick("sdsc", 1), a_pick("wulver", 2)])) == {"sdsc": "claude", "wulver": ""}
    # kept by an older HPC Hub, with a watcher on each
    old = [a_pick("sdsc", 1, agent="claude"), a_pick("wulver", 2, agent="codex")]
    assert agents(picks.cleaned(old)) == {"sdsc": "claude", "wulver": ""}
    assert picks.cleaned([]) == []


def test_the_window_puts_the_agent_where_the_chat_is_until_you_pick(file):
    assert agents(picks.rows(sessions(), "yale", FOLDER, "/home/jdoe", "")) == {"wulver": "", "yale": "claude",
                                                                                "sdsc": ""}
    picks.save("yale", FOLDER, [a_pick("yale", 1), a_pick("wulver", 2, agent="codex")])
    assert agents(picks.rows(sessions(), "yale", FOLDER, "/home/jdoe", "")) == {"yale": "", "wulver": "codex",
                                                                                "sdsc": ""}


def small_queue(**kw) -> Limits:
    """Like Yale: agent is for small sessions (the interactive priority caps it at 1 core and 8 GB)."""
    return Limits(**{"partitions": {"day": 1440, "agent": 480, "gpu": 2880}, "default_partition": "day",
                     "allowed_qos": ["normal", "interactive"], "default_qos": "normal", "gpu_only": ["gpu"],
                     "account_qos": {"pi_jdoe": ["normal", "interactive"]}, "default_account": "pi_jdoe",
                     "cores": {"day": 64, "agent": 64, "gpu": 48}, "memory_gb": {"day": 990, "agent": 990, "gpu": 900},
                     "qos_caps": {"interactive": {"cpu": 1, "mem": 8}},
                     "rules": {"day": {"AllowQos": "normal"}, "agent": {"AllowQos": "interactive"}}, **kw})


def test_the_queue_for_getting_a_node_is_not_the_jobs_when_it_is_for_small_ones(file):
    s = sessions()
    s["yale"] = session("yale", "Yale", small_queue(), partition="agent", qos="interactive")
    y = by_id(picks.rows(s, "yale", FOLDER, "/home/jdoe", ""))["yale"]
    assert (y["partition"], y["qos"]) == ("day", "normal")
    q = {x["name"]: x["sizes"] for x in y["queues"]}
    assert q["day"]["normal"] == [64, 990] and q["agent"]["interactive"] == [1, 8]
    assert "gpu" not in q  # a run's jobs ask for no GPU
    assert y["accounts"][0]["qos"] == {"day": ["normal"], "agent": ["interactive"]}


def test_a_queue_you_set_for_real_work_stays(file):
    """Expanse: shared has 127 cores and compute 128, but compute bills the whole node."""
    s = sessions()
    lim = Limits(partitions={"compute": 2880, "shared": 2880}, default_partition="compute",
                 cores={"compute": 128, "shared": 127}, memory_gb={"compute": 249, "shared": 243})
    s["yale"] = session("yale", "Yale", lim, partition="shared", qos="shared-normal")
    assert by_id(picks.rows(s, "yale", FOLDER, "/home/jdoe", ""))["yale"]["partition"] == "shared"


def test_a_picked_queue_comes_back_unless_it_is_gone(file):
    s = sessions()
    s["yale"] = session("yale", "Yale", small_queue())
    picks.save("yale", FOLDER, [a_pick("yale", 1, partition="agent", qos="interactive")])
    y = by_id(picks.rows(s, "yale", FOLDER, "/home/jdoe", ""))["yale"]
    assert (y["partition"], y["qos"]) == ("agent", "interactive")
    picks.save("yale", FOLDER, [a_pick("yale", 1, partition="old", qos="interactive")])
    y = by_id(picks.rows(s, "yale", FOLDER, "/home/jdoe", ""))["yale"]
    assert (y["partition"], y["qos"]) == ("day", "normal")
