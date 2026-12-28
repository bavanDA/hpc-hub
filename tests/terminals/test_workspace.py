"""The tabs kept on the cluster in ~/.hpc-hub/workspace.json (2026-12-02, the owner's "Bring sessions back on a new
node"): written whole and atomically, read back, each tab looked at again (live, ended by itself, or gone with its
node), and which sessions Bring back offers. The file's writes run in a local bash on a made-up home."""

import json
import os
import subprocess

import pytest

from hpc_hub.terminals import workspace as ws
from tests.helpers import on_linux_cluster


class Home:
    """ssh on this machine with HOME set to a made-up home."""

    def __init__(self, home):
        self.home, self.ran = home, []

    def run(self, cmd, timeout=60, fast=None):
        self.ran.append(cmd)
        env = {**os.environ, "HOME": str(self.home)}
        return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout, env=env)
    on_login = run
    read = run


def tab(session, state="live", node="n0042", job="", folder="/home/jdoe/survey", title="", ended=0):
    return {"session": session, "kind": "tmux", "title": title or session, "color": "", "node": node,
            "job": job, "folder": folder, "state": state, "ended": ended}


CLAUDE = "hpchub-claude-812345-3f2a9c1e"
CODEX = "hpchub-codex-812345-ab12cd34"
SHELL = "hpchub-term-1202-101500"
PREP = "hpchub-term-1202-093000"


# writing and reading the file

@on_linux_cluster
def test_saved_tabs_read_back(tmp_path):
    home = Home(tmp_path)
    data = ws.change(ws.empty(), [tab(CLAUDE, title="Claude · survey"), tab(SHELL, title="bootstrap")], [], "ab12")
    ws.save(home, data)
    back = ws.load(home)
    assert [x["session"] for x in back["tabs"]] == [CLAUDE, SHELL]
    assert back["tabs"][0]["job"] == "812345"  # an agent's tab names its job
    assert back["by"] == "ab12" and back["updated"] > 0
    assert (tmp_path / ".hpc-hub" / "workspace.json").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / ".hpc-hub").stat().st_mode & 0o777 == 0o700


@on_linux_cluster
def test_the_write_is_atomic_a_new_file_takes_the_old_ones_place(tmp_path):
    home = Home(tmp_path)
    ws.save(home, ws.change(ws.empty(), [tab(SHELL)], [], ""))
    line = home.ran[-1]
    assert "mktemp ~/.hpc-hub/.workspace.json." in line and 'mv -f "$tmp" ~/.hpc-hub/workspace.json' in line
    assert [p.name for p in (tmp_path / ".hpc-hub").iterdir()] == ["workspace.json"]  # no leftover


@on_linux_cluster
def test_a_failed_write_leaves_the_old_file_and_no_leftover(tmp_path):
    home = Home(tmp_path)
    ws.save(home, ws.change(ws.empty(), [tab(SHELL)], [], ""))
    old = (tmp_path / ".hpc-hub" / "workspace.json").read_text()
    broken = ws.write_line(ws.empty()).replace("base64 -d", "false")
    assert home.run(broken).returncode != 0
    assert (tmp_path / ".hpc-hub" / "workspace.json").read_text() == old
    assert [p.name for p in (tmp_path / ".hpc-hub").iterdir()] == ["workspace.json"]


@on_linux_cluster
def test_no_file_yet_is_an_empty_workspace(tmp_path):
    assert ws.load(Home(tmp_path))["tabs"] == []


def test_a_foreign_file_is_an_empty_workspace_and_a_broken_one_is_said():
    with pytest.raises(ValueError):  # the caller keeps a copy before anything writes over it (2026-12-07)
        ws.parse('{"tabs": [{"session": "hpchub-term')
    assert ws.parse("[1, 2]")["tabs"] == []
    odd = ws.parse(json.dumps({"tabs": [{"session": ""}, {"session": "a\nb"}, "x", {"session": "ok", "state": "?"}]}))
    assert [(x["session"], x["state"]) for x in odd["tabs"]] == [("ok", "live")]


def test_nothing_but_names_folders_and_sizes_is_kept():
    data = ws.change(ws.empty(), [{**tab(SHELL), "password": "hunter2", "argv": ["ssh", "-tt"]}], [], "ab12")
    text = json.dumps(data)
    assert "hunter2" not in text and "argv" not in text
    assert set(data["tabs"][0]) == {*ws.FIELDS, "state", "ended"}


# what the app says changed

def test_closing_a_tab_takes_it_off_and_a_tab_that_came_back_takes_the_old_ones_place():
    data = ws.change(ws.empty(), [tab(CLAUDE), tab(SHELL), tab(PREP)], [], "")
    data["tabs"][0]["state"] = ws.GONE
    new = "hpchub-claude-812399-3f2a9c1e"
    data = ws.change(data, [{**tab(new, node="n0057"), "replaces": CLAUDE}], [CLAUDE, PREP], "")
    assert [(x["session"], x["state"]) for x in data["tabs"]] == [(new, "live"), (SHELL, "live")]


def test_a_renamed_tab_keeps_its_place_and_state():
    data = ws.change(ws.empty(), [tab(SHELL, title="bootstrap")], [], "")
    data = ws.change(data, [tab(SHELL, title="bootstrap 2", folder="")], [], "")
    assert data["tabs"][0]["title"] == "bootstrap 2" and data["tabs"][0]["folder"] == "/home/jdoe/survey"


# looking at each tab again: live, ended by itself, gone with its node

def workspace(*tabs):
    data = ws.empty()
    data["tabs"] = [dict(x) for x in tabs]
    return data


def test_a_running_session_is_live_and_its_folder_comes_up_to_date():
    data = workspace(tab(SHELL, node="n0042"))
    ws.classify(data, {SHELL: {"node": "n0042", "path": "/scratch/jdoe/proj"}}, ["", "n0042"], {"812345": "n0042"})
    assert data["tabs"][0] | {} == {**tab(SHELL, folder="/scratch/jdoe/proj", job="812345")}


def test_sessions_whose_job_ended_died_with_the_node():
    data = workspace(tab(CLAUDE, job="812345"), tab(SHELL, job="812345"))
    newly = ws.classify(data, {}, [""], {}, now=1000)
    assert [x["state"] for x in data["tabs"]] == ["gone", "gone"]
    assert newly == ["812345"] and data["tabs"][0]["ended"] == 1000


def test_a_session_that_finished_while_its_node_ran_ended_by_itself():
    data = workspace(tab(PREP, job="812345"))
    ws.classify(data, {}, ["", "n0042"], {"812345": "n0042"})
    assert data["tabs"][0]["state"] == "ended"


def test_an_ended_session_stays_ended_after_its_job_ends():
    data = workspace(tab(PREP, job="812345"))
    ws.classify(data, {}, ["", "n0042"], {"812345": "n0042"})
    ws.classify(data, {}, [""], {})
    assert data["tabs"][0]["state"] == "ended"


def test_a_login_node_session_that_is_not_listed_ended():
    data = workspace(tab(SHELL, node=""))
    ws.classify(data, {}, [""], {})
    assert data["tabs"][0]["state"] == "ended"


def test_a_login_node_that_did_not_answer_says_nothing():
    data = workspace(tab(SHELL, node=""))
    ws.classify(data, {}, [], None)
    assert data["tabs"][0]["state"] == "live"


def test_a_node_that_did_not_answer_while_its_job_runs_says_nothing():
    data = workspace(tab(SHELL, job="812345"))
    ws.classify(data, {}, [""], {"812345": "n0042"})
    assert data["tabs"][0]["state"] == "live"


def test_no_answer_from_squeue_says_nothing():
    data = workspace(tab(SHELL, job="812345"))
    ws.classify(data, {}, [""], None)
    assert data["tabs"][0]["state"] == "live"


def test_a_shell_without_a_job_is_matched_to_its_node():
    data = workspace(tab(SHELL, job=""))
    ws.classify(data, {}, ["", "n0042"], {"812345": "n0042"})
    assert data["tabs"][0]["state"] == "ended"
    data = workspace(tab(SHELL, job=""))
    ws.classify(data, {}, [""], {"812399": "n0057"})
    assert data["tabs"][0]["state"] == "gone"


def test_a_gone_session_that_runs_again_is_live():
    data = workspace(tab(SHELL, state="gone", ended=5))
    ws.classify(data, {SHELL: {"node": "n0057", "path": ""}}, ["", "n0057"], {"812399": "n0057"})
    assert data["tabs"][0]["state"] == "live" and data["tabs"][0]["node"] == "n0057"


# what Bring back offers

def test_bring_back_offers_what_died_with_the_last_node_not_what_ended_by_itself():
    data = workspace(tab(CLAUDE, "gone", job="812345", ended=1000), tab(CODEX, "gone", job="812345", ended=1000),
                     tab(SHELL, "gone", job="812345", ended=1000), tab(PREP, "ended", job="812345", ended=900),
                     tab("hpchub-term-1201-080000", "live", node="n0057", job="812399"))
    data["jobs"] = {"812345": {"end": 1000}}
    assert ws.offered(data) == [CLAUDE, CODEX, SHELL]
    assert ws.last_job(data) == "812345"


def test_an_older_dead_node_is_not_the_last_one():
    old = "hpchub-term-1130-080000"
    data = workspace(tab(old, "gone", job="700001", ended=1000), tab(SHELL, "gone", job="812345", ended=99000))
    data["jobs"] = {"700001": {"end": 1000}, "812345": {"end": 99000}}
    assert ws.offered(data) == [SHELL]


def test_agents_on_jobs_of_their_own_that_ended_together_are_all_offered():
    data = workspace(tab(CLAUDE, "gone", job="812345"), tab(SHELL, "gone", job="812346"))
    data["jobs"] = {"812345": {"end": 50000}, "812346": {"end": 50000 - 600}}
    assert ws.offered(data) == [CLAUDE, SHELL]


def test_vs_code_and_ask_all_are_not_offered_while_all_chat_agents_are():
    agy = "hpchub-agy-812345-ab12cd34"
    cursor = "hpchub-cursor-812345-de56fa78"
    data = workspace(tab("hpchub-vscode-812345-0900", "gone", job="812345", ended=9),
                     tab("hpchub-ask-812345-0900", "gone", job="812345", ended=9),
                     tab(agy, "gone", job="812345", ended=9),
                     tab(cursor, "gone", job="812345", ended=9))
    assert ws.offered(data) == [agy, cursor]


def test_nothing_gone_offers_nothing():
    assert ws.offered(workspace(tab(SHELL))) == [] and ws.last_job(workspace()) == ""


# how the job ended, and its size, from sacct

def test_sacct_gives_how_the_job_ended_and_its_size():
    line = "812345|TIMEOUT|1764700920|8|04:00:00|general|n0042|billing=8,cpu=8,mem=32G,node=1"
    assert ws.parse_sacct(line) == {"state": "TIMEOUT", "end": 1764700920, "cpus": 8, "mem_gb": 32,
                                    "time": "04:00:00", "partition": "general", "node": "n0042", "gpus": 0,
                                    "gpu_type": ""}


def test_sacct_gpus_and_memory_in_megabytes():
    line = "812345|CANCELLED by 1234|1764700920|4|1-00:00:00|gpu|n0101|cpu=4,gres/gpu:a100=2,gres/gpu=2,mem=16000M"
    got = ws.parse_sacct(line)
    assert (got["state"], got["gpus"], got["gpu_type"], got["mem_gb"], got["time"]) == \
        ("CANCELLED", 2, "a100", 16, "1-00:00:00")


def test_a_job_id_that_isnt_one_is_never_asked_about():
    class Never:
        def read(self, *a, **k):
            raise AssertionError("ran")
    assert ws.job_info(Never(), "1; rm -rf ~") == {}


@pytest.mark.parametrize("text, gb", [("32G", 32), ("4096M", 4), ("1T", 1024), ("", 0)])
def test_memory_in_gb(text, gb):
    assert ws._mem_gb(text) == gb


# one tab per chat: 2026-12-09 report, "there should be two different sessions, but duplicates show"

CLAUDE_AGAIN = "hpchub-claude-812399-3f2a9c1e"  # the same chat, resumed in a later job
CLAUDE_FIRST = "hpchub-claude-812300-3f2a9c1e"
OTHER_CHAT = "hpchub-claude-812345-77aa01bc"


def sessions(data):
    return [x["session"] for x in data["tabs"]]


def test_a_chat_resumed_in_another_job_takes_its_ended_tabs_place():
    data = {**ws.empty(), "tabs": [tab(CLAUDE, "ended", ended=100), tab(SHELL)]}
    out = ws.change(data, [tab(CLAUDE_AGAIN, folder="")], [])
    assert sessions(out) == [CLAUDE_AGAIN, SHELL]
    assert out["tabs"][0]["state"] == ws.LIVE and out["tabs"][0]["folder"] == "/home/jdoe/survey"


def test_every_ended_tab_of_a_chat_that_runs_again_goes():
    data = {**ws.empty(), "tabs": [tab(CLAUDE_FIRST, "gone", ended=50), tab(CLAUDE, "ended", ended=100)]}
    assert sessions(ws.change(data, [tab(CLAUDE_AGAIN)], [])) == [CLAUDE_AGAIN]


def test_duplicates_already_in_the_file_are_cleaned_at_the_next_look():
    data = {**ws.empty(), "tabs": [tab(CLAUDE_AGAIN, node="n0057"), tab(CLAUDE, "ended", ended=100),
                                   tab(CLAUDE_FIRST, "ended", ended=50), tab(OTHER_CHAT, "ended", ended=70)]}
    ws.classify(data, {CLAUDE_AGAIN: {"node": "n0057", "path": ""}}, ["n0057"], {"812399": "n0057"})
    assert sessions(data) == [CLAUDE_AGAIN, OTHER_CHAT]


def test_of_a_chats_ended_tabs_only_the_last_stays():
    assert sessions({"tabs": ws.one_per_chat([tab(CLAUDE_FIRST, "ended", ended=50), tab(CLAUDE, "gone", ended=100)])}
                    ) == [CLAUDE]


def test_two_chats_in_one_folder_and_two_running_sessions_all_stay():
    tabs = [tab(CLAUDE, title="Claude · survey"), tab(CLAUDE_AGAIN, title="Claude · survey"),
            tab(OTHER_CHAT, "ended", title="Claude · survey", ended=10), tab(SHELL, "ended", title="survey", ended=10),
            tab(PREP, "ended", title="survey", ended=20)]
    assert ws.one_per_chat(tabs) == tabs


@pytest.mark.parametrize("session, chat", [
    (CLAUDE, "claude/3f2a9c1e"), ("hpchub-claude-3f2a9c1e", "claude/3f2a9c1e"), (CODEX, "codex/ab12cd34"),
    ("hpchub-codex-812345-143015", ""), (SHELL, ""), ("work", ""), ("hpchub-term-3f2a9c1e", ""),
])
def test_the_chat_a_session_shows(session, chat):
    assert ws.chat_of(session) == chat
