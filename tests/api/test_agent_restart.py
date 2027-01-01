"""tools.agent_restart: Restart in an agent tab starts the agent again in the tab's own tmux session, on its node,
and goes on with the same chat through each agent's resume option. Only HPC Hub's agent sessions are touched."""

import shlex

import pytest

from hpc_hub.agents import catalog, chat_agy, chat_codex, chat_cursor, chat_view, codex_where
from hpc_hub.api.methods import chat as chat_methods
from hpc_hub.api.methods import tools
from hpc_hub.compute.slurm import Allocation
from tests.api.test_tools import FakeHub, FakeSession, FakeSsh

CHAT = "3f2a9c1e-1111-4222-8333-444455556666"
TABS = {
    "claude": ("hpchub-claude-123-3f2a9c1e", chat_view),
    "codex": ("hpchub-codex-123-143000", chat_codex),
    "cursor": ("hpchub-cursor-123-3f2a9c1e", chat_cursor),
    "agy": ("hpchub-agy-123-ab12cd34", chat_agy),
}
IDLE = {"busy": False, "ask": None, "ready": True, "box": True, "draft": ""}


@pytest.fixture
def env(monkeypatch):
    ssh = FakeSsh({"type -t": "@t=file\n@node=/usr/bin/node\n"})
    h = FakeHub(FakeSession(ssh, Allocation("123", "n0042")))
    h.logged = []
    h.log = lambda s, line: h.logged.append(line)
    monkeypatch.setattr(tools, "hub", lambda: h)
    h.ran, h.screen, h.where = [], dict(IDLE), {"chat_id": CHAT, "folder": "/home/jdoe/thesis"}
    monkeypatch.setattr(tools.tmux, "run", lambda ssh, line: h.ran.append(line))
    monkeypatch.setattr(tools.tmux, "folder_of", lambda ssh, session, node="": "/home/jdoe/survey")

    def where(cluster, session, title=""):
        if isinstance(h.where, Exception):
            raise h.where
        return h.where
    monkeypatch.setattr(chat_methods, "where", where)
    for _, module in TABS.values():
        monkeypatch.setattr(module, "screen", lambda ssh, session, node="": h.screen)
    return h


def inner(line: str) -> str:
    """The command respawn-pane runs, from the line sent to the node."""
    there = shlex.split(line)[-1]  # ssh ... n0042 '<line on the node>'
    return shlex.split(shlex.split(there)[-1])[-1]  # respawn-pane ... 'bash -ic <script>'


@pytest.mark.parametrize("agent,resume", [
    ("claude", f"--resume {CHAT}"),
    ("codex", f"resume --no-daemon {CHAT}"),
    ("cursor", f"--resume {CHAT}"),
    ("agy", f"--conversation {CHAT}"),
])
def test_restart_resumes_the_same_chat_in_the_same_session(env, agent, resume):
    session, _ = TABS[agent]
    chat_methods._held[session] = ("ask", 0.0)  # the mode you chose last, for the agent that ran before
    got = tools.agent_restart("wulver", session, node="n0042", title="Claude · thesis")
    assert got == {"restarted": True, "resumed": True}
    assert session not in chat_methods._held
    [line] = env.ran
    assert line.startswith("ssh") and " n0042 " in line  # on the tab's own node
    # the pane's program, hung or not (or the shell it left), replaced in the same session
    assert shlex.split(shlex.split(line)[-1])[:5] == ["tmux", "respawn-pane", "-k", "-t", f"={session}:"]
    cmd = inner(line)
    assert "cd /home/jdoe/thesis" in cmd and resume in cmd and cmd.endswith("exec bash -i")
    if agent == "agy":  # the same log the Chat view reads which chat it shows
        assert "--log-file" in cmd and ".hpc-hub/agy/ab12cd34.log" in cmd
    if agent == "claude":  # started as agent_start starts it: classic screen, the hub note
        assert "CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN=1" in cmd and "--session-id" not in cmd


def test_a_chat_with_no_folder_saved_restarts_where_its_pane_is(env):
    env.where = {"chat_id": CHAT, "folder": ""}  # Cursor's store doesn't say the folder
    tools.agent_restart("wulver", TABS["cursor"][0], node="n0042")
    assert "cd /home/jdoe/survey" in inner(env.ran[0])


def test_a_chat_with_nothing_saved_starts_as_it_first_did(env):
    """No message went to it: nothing to resume, so the pane's first command runs again (the same new chat id)."""
    env.where = chat_view.NotSaved("never saved")
    chat_methods._keys[TABS["claude"][0]] = "a question", 0.0, "answer"  # a key the old one never took
    got = tools.agent_restart("wulver", TABS["claude"][0], node="n0042")
    assert got == {"restarted": True, "resumed": False} and TABS["claude"][0] not in chat_methods._keys
    there = shlex.split(shlex.split(env.ran[0])[-1])
    assert there == ["tmux", "respawn-pane", "-k", "-t", "=hpchub-claude-123-3f2a9c1e:"]


@pytest.mark.parametrize("where", [chat_view.where, chat_cursor.where, chat_agy.where])
def test_every_agents_where_says_nothing_saved_the_same_way(where):
    """So Restart tells "nothing to resume" from a failed look; callers that caught RuntimeError still do."""
    ssh = FakeSsh({"python3 -I -c": '{"chat_id": "", "folder": ""}\n'})
    session = {chat_view.where: TABS["claude"][0], chat_cursor.where: TABS["cursor"][0],
               chat_agy.where: TABS["agy"][0]}[where]
    with pytest.raises(chat_view.NotSaved):
        where(ssh, session)
    assert issubclass(chat_view.NotSaved, RuntimeError)


def test_chatgpts_where_says_nothing_saved_the_same_way(monkeypatch):
    monkeypatch.setattr(codex_where, "look", lambda *a, **k: (None, True))
    with pytest.raises(chat_view.NotSaved):
        codex_where.where(FakeSsh(), TABS["codex"][0])


def test_a_busy_agent_is_asked_about_first(env):
    env.screen = dict(IDLE, busy=True)
    assert tools.agent_restart("wulver", TABS["claude"][0], node="n0042") == {"restarted": False, "busy": True}
    assert env.ran == []  # nothing stopped
    assert tools.agent_restart("wulver", TABS["claude"][0], node="n0042", force=True)["restarted"]
    assert len(env.ran) == 1


def test_an_ended_session_is_not_restarted(env):
    env.screen = {"gone": True}
    with pytest.raises(RuntimeError, match="ended"):
        tools.agent_restart("wulver", TABS["codex"][0], node="n0042")
    assert env.ran == []


@pytest.mark.parametrize("session", ["hpchub-term-123-143000", "hpchub-vscode-123", "mysession", "hpchub-claude-x",
                                     "hpchub-claude-123-3f2a9c1e; scancel 123", "hpchub-ask-123-143000"])
def test_only_hpc_hubs_agent_tabs_are_restarted(env, session):
    with pytest.raises(ValueError):
        tools.agent_restart("wulver", session, node="n0042")
    assert env.ran == []


def test_a_server_without_slurm_restarts_right_there(env):
    tools.agent_restart("wulver", "hpchub-claude-host-3f2a9c1e")
    parts = shlex.split(env.ran[0])
    assert parts[:5] == ["tmux", "respawn-pane", "-k", "-t", "=hpchub-claude-host-3f2a9c1e:"] and "--resume" in parts[5]


def test_the_restart_line_never_names_a_job():
    line = tools.restart_line(catalog.CODEX, FakeSession(None).cfg.codex, "hpchub-codex-123-143000", "n0042", CHAT,
                              "/home/jdoe/x")
    assert "scancel" not in line and "srun" not in line and "kill-session" not in line
