"""workspace.read, workspace.change and workspace.bring_back on a fake cluster: the tabs looked at again and saved,
and a session brought back the way Continue on an ended tab does it (chat.where, then tools.agent_start resuming the
chat in its folder, here with "continue"), a shell opened again in its folder."""

import json
from types import SimpleNamespace

import pytest

from hpc_hub.agents import catalog, chat_view, notes
from hpc_hub.api.methods import workspace as methods
from hpc_hub.compute.slurm import Allocation
from hpc_hub.core.cluster_settings import AgentSettings
from hpc_hub.terminals import tmux
from hpc_hub.terminals import workspace as ws
from tests.agents.test_hub_note import _args, _home, _sh
from tests.helpers import on_linux_cluster
from tests.terminals.test_workspace import Home

CHAT = "3f2a9c1e-1111-4222-8333-444455556666"
CLAUDE = "hpchub-claude-812345-3f2a9c1e"
CODEX = "hpchub-codex-812345-101500"
SHELL = "hpchub-term-1202-101500"


class Session:
    def __init__(self, allocation=None):
        self.ssh, self.allocation = object(), allocation


class Hub:
    def __init__(self, s):
        self.s = s

    def connected(self, cluster):
        assert cluster == "wulver"
        return self.s


@pytest.fixture
def cluster(monkeypatch):
    """A cluster whose file holds three tabs from job 812345 on n0042; saves are kept in .saved."""
    state = {"file": ws.change(ws.empty(), [
        {"session": CLAUDE, "title": "Claude · survey", "node": "n0042", "folder": "/home/jdoe/survey"},
        {"session": CODEX, "title": "ChatGPT · thesis", "node": "n0042", "job": "812345",
         "folder": "/home/jdoe/thesis"},
        {"session": SHELL, "title": "bootstrap", "node": "n0042", "job": "812345", "folder": "/scratch/jdoe/proj"},
    ], [], "ab12"), "saved": [], "calls": []}
    s = Session(Allocation("812399", "n0057"))
    monkeypatch.setattr(methods, "hub", lambda: Hub(s))
    monkeypatch.setattr(ws, "load", lambda ssh: ws.normal(state["file"]))
    monkeypatch.setattr(ws, "save", lambda ssh, data: state["saved"].append(ws.normal(data)))
    return state


def test_read_finds_the_sessions_that_died_with_the_node_and_saves_that(cluster, monkeypatch):
    listing = tmux.Listing("login01", True, [], nodes={"812399": "n0057"}, read=["", "n0057"])
    monkeypatch.setattr(tmux, "list_sessions", lambda ssh, *also: listing)
    monkeypatch.setattr(ws, "job_info", lambda ssh, job: {"state": "TIMEOUT", "end": 1764700920, "cpus": 8,
                                                          "mem_gb": 32, "time": "04:00:00"})
    got = methods.read("wulver")
    assert [x["state"] for x in got["tabs"]] == ["gone", "gone", "gone"]
    assert got["offered"] == [CLAUDE, CODEX, SHELL] and got["last"] == "812345"
    assert got["jobs"]["812345"]["state"] == "TIMEOUT"
    assert cluster["saved"] and cluster["saved"][-1]["tabs"][0]["state"] == "gone"


def test_read_saves_nothing_when_nothing_changed(cluster, monkeypatch):
    listing = tmux.Listing("login01", True, [tmux.Session(x, node="n0042") for x in (CLAUDE, CODEX, SHELL)],
                           nodes={"812345": "n0042"}, read=["", "n0042"])
    monkeypatch.setattr(tmux, "list_sessions", lambda ssh, *also: listing)
    for x in cluster["file"]["tabs"]:
        x["job"] = "812345"
    assert methods.read("wulver")["offered"] == [] and cluster["saved"] == []


def test_change_saves_what_this_computer_opened_and_closed(cluster):
    got = methods.change("wulver", add=[{"session": "hpchub-term-1202-120000", "title": "latex", "node": "n0057"}],
                         remove=[CODEX], by="cd34")
    assert [x["session"] for x in got["tabs"]] == [CLAUDE, SHELL, "hpchub-term-1202-120000"]
    assert cluster["saved"][-1]["by"] == "cd34"


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(methods.chat_methods, "where", lambda cluster, session, title="": (
        calls.append(("where", session, title)) or {"chat_id": CHAT, "folder": "/home/jdoe/survey"}))
    monkeypatch.setattr(methods.tool_methods, "agent_start", lambda cluster, agent, **kw: (
        calls.append(("agent_start", agent, kw))
        or {"argv": ["ssh"], "name": f"hpchub-{agent}-812399-x", "node": "n0057"}))
    monkeypatch.setattr(methods.terminal_methods, "command", lambda cluster, **kw: (
        calls.append(("command", kw)) or {"argv": ["ssh"], "name": "hpchub-term-1202-130000", "node": "n0057"}))
    return calls


def test_a_claude_chat_resumes_in_its_folder_without_a_message(cluster, started):
    methods.bring_back("wulver", CLAUDE)
    assert started[0] == ("where", CLAUDE, "Claude · survey")
    assert started[1] == ("agent_start", "claude", {"folder": "/home/jdoe/survey", "chat_id": CHAT, "label": "survey",
                                                     "task": "", "session_node": True})


def test_a_chatgpt_chat_resumes_with_the_message_you_wrote(cluster, started):
    methods.bring_back("wulver", CODEX, "  pick up\nwhere you stopped ")
    assert started[0] == ("where", CODEX, "ChatGPT · thesis")
    assert started[1][1] == "codex" and started[1][2]["task"] == "pick up where you stopped"
    assert started[1][2]["label"] == "thesis"


@pytest.mark.parametrize("session, agent", [(CLAUDE, "claude"), (CODEX, "codex"),
                                            ("hpchub-agy-812345-3f2a9c1e", "agy"),
                                            ("hpchub-cursor-812345-3f2a9c1e", "cursor")])
def test_a_tab_whose_chat_was_never_saved_gets_a_new_one_there(cluster, started, monkeypatch, session, agent):
    """2026-12-31 report: a tab nothing was said in stayed on its ended node, and each try only failed again."""
    def where(cluster, session, title=""):
        raise chat_view.NotSaved("never saved")

    monkeypatch.setattr(methods.chat_methods, "where", where)
    folder = "/home/jdoe/there"
    cluster["file"]["tabs"][0].update(session=session, folder=folder)
    cluster["file"]["tabs"] = cluster["file"]["tabs"][:1]
    got = methods.bring_back("wulver", session, "go on")
    assert got["new_chat"] == folder and got["node"] == "n0057"
    (_, name, how), = started
    assert name == agent and how["folder"] == folder
    assert how["chat_id"] == "" and how["task"] == "" and how["session_node"]  # "go on" means nothing to a new chat


def test_a_new_chat_in_the_home_folder_is_said_to_be_there(cluster, started, monkeypatch):
    def where(cluster, session, title=""):
        raise chat_view.NotSaved("never saved")

    monkeypatch.setattr(methods.chat_methods, "where", where)
    cluster["file"]["tabs"][0]["folder"] = ""  # its node ended before the tab was looked at
    assert methods.bring_back("wulver", CLAUDE)["new_chat"] == "~"


@pytest.mark.parametrize("error", [RuntimeError, chat_view.NotSure])
def test_any_other_failure_to_find_the_chat_is_said(cluster, started, monkeypatch, error):
    def where(cluster, session, title=""):
        raise error("no route to host")

    monkeypatch.setattr(methods.chat_methods, "where", where)
    with pytest.raises(RuntimeError, match="no route"):
        methods.bring_back("wulver", CLAUDE)
    assert started == []


def test_open_again_without_a_message_sends_none(cluster, started):
    methods.bring_back("wulver", CLAUDE, "")
    assert started[1][2]["task"] == ""


def test_a_shell_opens_again_in_its_folder_on_a_node(cluster, started):
    methods.bring_back("wulver", SHELL)
    assert started == [("command", {"new": {"name": "bootstrap", "color": "", "folder": "/scratch/jdoe/proj",
                                            "node": True}})]


def test_a_tab_the_cluster_does_not_keep_is_refused(cluster, started):
    with pytest.raises(RuntimeError, match="no tab"):
        methods.bring_back("wulver", "hpchub-term-1111-000000")
    assert started == []


# the resume commands tools.agent_start builds for each agent, with the first message

# Run as the cluster would, with stand-in agents that note each argument (tests/agents/test_hub_note.py): what they
# get, not the shape of the line, which HPC Hub's note to the agents changes (it sits between the chat and the task)

@on_linux_cluster
@pytest.mark.parametrize("with_note", [False, True])
def test_claude_resumes_the_chat_and_is_told_to_continue(tmp_path, with_note):
    home, env = _home(tmp_path)
    if with_note:
        _sh(notes.launch_command(), env)
    _sh(catalog.command(catalog.CLAUDE, AgentSettings(command="claude"), CHAT, TASK), env)
    args = _args(home)
    assert args[args.index("--resume") + 1] == CHAT and args[-1] == told(home) and "--session-id" not in args
    assert ("--append-system-prompt" in args) == with_note


@on_linux_cluster
@pytest.mark.parametrize("with_note", [False, True])
def test_chatgpt_resumes_the_chat_and_is_told_to_continue(tmp_path, with_note):
    home, env = _home(tmp_path)
    if with_note:
        _sh(notes.launch_command(), env)
    _sh(catalog.command(catalog.CODEX, AgentSettings(command="codex"), "019a2b3c-4d5e-7f00-8111-222233334444",
                        TASK), env)
    args = _args(home)
    assert args[:3] == ["resume", "--no-daemon", "019a2b3c-4d5e-7f00-8111-222233334444"] and args[-1] == told(home)


@on_linux_cluster
def test_a_message_waits_in_its_file_and_is_never_run(tmp_path):
    """The message (bring_back's) is in a private file (tools.TASK_WRITE): the agent's one argument names
    it, and nothing of the message is on a command line or run by the shell."""
    import subprocess

    from hpc_hub.api.methods import tools
    home, env = _home(tmp_path)
    _sh(notes.launch_command(), env)
    said = "don't stop; touch ~/pwned"
    wrote = subprocess.run(["bash", "-c", tools.TASK_WRITE, "_", "t1.md"], input=said, env=env, text=True)
    assert wrote.returncode == 0
    _sh(catalog.command(catalog.CLAUDE, AgentSettings(command="claude"), CHAT, TASK), env)
    assert _args(home)[-1] == told(home) and not (home / "pwned").exists()
    assert (home / ".hpc-hub/agent-tasks/t1.md").read_text() == said


TASK = '"$HOME"/.hpc-hub/agent-tasks/t1.md'


def told(home) -> str:
    return f"Your task is in the file {home}/.hpc-hub/agent-tasks/t1.md. Read that file and do what it asks."


# saved tabs that can't be read are kept as a copy before the next change writes over them (2026-12-07: a torn file
# became an empty workspace, and the next tab opened was saved alone: every other tab was lost)

def _torn(tmp_path, monkeypatch):
    lines: list[str] = []
    s = SimpleNamespace(ssh=Home(tmp_path), cfg=SimpleNamespace(id="wulver", name="Wulver (NJIT)"), allocation=None,
                        _log=lines.append)
    monkeypatch.setattr(methods, "hub", lambda: Hub(s))
    f = tmp_path / ".hpc-hub" / "workspace.json"
    f.parent.mkdir()
    f.write_text('{"version": 1, "tabs": [{"session": "hpchub-term-1202-0930')
    return f, lines


@on_linux_cluster
def test_saved_tabs_that_cant_be_read_are_kept_before_a_change(tmp_path, monkeypatch):
    f, lines = _torn(tmp_path, monkeypatch)
    torn = f.read_text()
    got = methods.change("wulver", add=[{"session": SHELL, "title": "bootstrap", "folder": "/scratch/jdoe/proj"}])
    assert [x["session"] for x in got["tabs"]] == [SHELL]
    kept = f.with_name("workspace.json.bad")
    assert kept.read_text() == torn
    assert [x["session"] for x in json.loads(f.read_text())["tabs"]] == [SHELL]
    assert f"Couldn't read your saved tabs on Wulver (NJIT); kept a copy at {kept}." in lines
    methods.change("wulver", remove=[SHELL])  # readable again: no more copies
    assert sorted(p.name for p in f.parent.iterdir()) == ["workspace.json", "workspace.json.bad"]


@on_linux_cluster
def test_saved_tabs_that_cant_be_copied_are_left_as_they_are(tmp_path, monkeypatch):
    f, _ = _torn(tmp_path, monkeypatch)
    torn = f.read_text()

    def full(ssh, path):
        raise methods.remote_fs.FsError("Disk quota exceeded")
    monkeypatch.setattr(methods.remote_fs, "keep_bad_copy", full)
    with pytest.raises(RuntimeError, match="or keep a copy of them, so they are left as they are: Disk quota"):
        methods.change("wulver", add=[{"session": SHELL, "title": "bootstrap"}])
    assert f.read_text() == torn


# 2026-12-16: a chat whose agent is set to start on a new node of its own came back by asking Slurm for yet another
# node, after Get node had just given one for it. That one waited in the queue, so the banner stayed at "0 of 1".

def test_a_chat_set_to_its_own_node_comes_back_on_the_node_you_got(monkeypatch):
    from hpc_hub.api.methods import tools
    from tests.api.test_tools import FakeHub, FakeSession, FakeSsh

    s = FakeSession(FakeSsh({"type -t": "@t=file\n"}), Allocation("812399", "n0057"))
    s.cfg.codex.new_node = True
    h = FakeHub(s)
    monkeypatch.setattr(tools, "hub", lambda: h)
    monkeypatch.setattr(methods, "hub", lambda: h)
    monkeypatch.setattr(ws, "load", lambda ssh: ws.normal(ws.change(ws.empty(), [
        {"session": CODEX, "title": "ChatGPT · thesis", "node": "n0042", "job": "812345",
         "folder": "/home/jdoe/thesis"}], [], "ab12")))
    monkeypatch.setattr(methods.chat_methods, "where", lambda cluster, session, title="": (
        {"chat_id": "019a2b3c-4d5e-7f00-8111-222233334444", "folder": "/home/jdoe/thesis"}))
    got = methods.bring_back("wulver", CODEX)
    assert got["node"] == "n0057" and s.asked == [("main", None)]
    assert s.cfg.codex.new_node  # the agent's own choice stays as it was, for the chats you start

    def where(cluster, session, title=""):
        raise chat_view.NotSaved("never saved")

    s.cfg.codex.workdir = "~/chosen"
    monkeypatch.setattr(methods.chat_methods, "where", where)
    assert methods.bring_back("wulver", CODEX)["new_chat"] == "/home/jdoe/thesis"
    assert s.cfg.codex.workdir == "~/chosen"  # nor the folder new chats start in
