"""Claude started with the API key that stays on this computer: what the start, Restart, Stop and Disconnect do."""

import time

import pytest

from hpc_hub.agents import key_links, key_proxy, key_relay
from hpc_hub.api import hub as hub_module
from hpc_hub.api.methods import agent_keys, terminals, tools
from hpc_hub.api.methods import chat as chat_methods
from hpc_hub.connect.state import State
from hpc_hub.core import reset
from tests.api.test_tools import env  # noqa: F401 - the fixture

HERE = {"here": True, "dollars": 3, "hours": 2}


@pytest.fixture
def keyed(env, monkeypatch):  # noqa: F811
    links = key_links.Links()
    env.opened = []
    monkeypatch.setattr(links, "open", lambda p, login: env.opened.append((p.cluster, p.node, login())))
    monkeypatch.setattr(agent_keys, "LINKS", links)
    monkeypatch.setattr(agent_keys, "hub", lambda: env)
    monkeypatch.setattr(key_links, "saved", lambda: "sk-ant-" + "k" * 40)
    env.log = lambda s, line: None
    env.links = links
    return env


def line(got) -> str:
    return got["argv"][-1]


def test_claude_starts_with_a_pass_and_no_key(keyed):
    got = tools.agent_start("wulver", "claude", "~/thesis", remote_control=True, key=HERE)
    [p] = keyed.links.live()
    assert (p.tab, p.cluster, p.node, p.dollars) == (got["name"], "wulver", "n0042", 3)
    assert 7100 < p.ends - time.time() < 7300
    assert keyed.opened == [("wulver", "n0042", keyed.s.ssh)]
    assert "ANTHROPIC_BASE_URL" in line(got) and "--remote-control" not in line(got)
    assert p.token not in line(got) and "sk-ant" not in line(got)  # on no command line
    assert len(line(got)) < 8000  # tmux takes no command over about 16 kB
    [(script, args, data)] = keyed.piped
    assert (script, args) == (key_relay.WRITE, [got["name"]]) and (
        data.decode().split()[:3] == [p.token, key_links.link_name("n0042"), "7200"])
    c = keyed.s.cfg.claude
    assert (c.key_here, c.key_dollars, c.key_hours) == (True, 3, 2) and c.remote  # your own choice stays
    assert tools.setup("wulver")["agents"][0]["settings"]["key_here"] is True


def test_without_it_claude_starts_as_ever(keyed):
    for agent, key in (("claude", None), ("claude", {**HERE, "here": False}), ("codex", HERE)):
        assert "ANTHROPIC_BASE_URL" not in line(tools.agent_start("wulver", agent, "~/x", key=key))
    assert keyed.opened == [] and not keyed.links.live()


def test_only_a_chat_that_had_it_goes_on_with_the_key(keyed):
    """The key is billed by use: no start takes it because the last one did."""
    chat = "3f2a9c1e-0000-4000-8000-000000000001"
    tools.agent_start("wulver", "claude", "~/x", key=HERE)
    keyed.links.stop()
    assert "ANTHROPIC_BASE_URL" not in line(tools.agent_start("wulver", "claude", "~/x"))  # a new one
    assert "ANTHROPIC_BASE_URL" not in line(tools.agent_start("wulver", "claude", "~/x", chat_id=chat))
    assert any("rm -f" in c and "*-3f2a9c1e" in c for c in keyed.s.ssh.ran)  # so that no later start finds it either
    keyed.s.ssh.answers["grep -q -- '-3f2a9c1e$'"] = "here\n"
    assert "ANTHROPIC_BASE_URL" in line(tools.agent_start("wulver", "claude", "~/x", chat_id=chat))


def test_a_chat_whose_tab_runs_keeps_its_pass(keyed, monkeypatch):
    chat = "3f2a9c1e-0000-4000-8000-000000000001"
    tools.agent_start("wulver", "claude", "~/x", chat_id=chat, key=HERE)
    [p] = keyed.links.live()
    monkeypatch.setattr(tools.tmux, "runs", lambda *a: True)
    tools.agent_start("wulver", "claude", "~/x", chat_id=chat, key=HERE)
    assert keyed.links.live() == [p] and not p.stopped


def test_no_key_saved_asks_for_no_node(keyed, monkeypatch):
    monkeypatch.setattr(key_links, "saved", lambda: "")
    with pytest.raises(RuntimeError, match="No Anthropic API key"):
        tools.agent_start("wulver", "claude", "~/x", key=HERE)
    assert keyed.s.asked == []


@pytest.mark.parametrize("bad", [{"here": 1}, {"dollars": 0}, {"dollars": 501}, {"hours": 73}, {"hours": 1.5},
                                 {"dollars": True}, {"dollars": "5"}])
def test_limits_are_checked(keyed, bad):
    with pytest.raises(ValueError):
        tools.agent_start("wulver", "claude", "~/x", key={**HERE, **bad})


def test_no_link_no_claude(keyed, monkeypatch):
    def no(*args):
        raise RuntimeError("no link")
    monkeypatch.setattr(keyed.links, "open", no)
    with pytest.raises(RuntimeError, match="no link"):
        tools.agent_start("wulver", "claude", "~/x", key=HERE)
    assert not keyed.links.live() and keyed.piped == []


@pytest.mark.parametrize("there", [True, False])
def test_restart_gives_a_new_pass_only_to_a_tab_that_had_one(keyed, monkeypatch, there):
    tab = "hpchub-claude-123-3f2a9c1e"
    ran = []
    keyed.s.ssh.answers["test -f"] = "here\n" if there else ""
    monkeypatch.setattr(tools.tmux, "run", lambda ssh, line: ran.append(line))
    monkeypatch.setattr(chat_methods, "where", lambda *a: {"chat_id": "3f2a9c1e-1", "folder": "/home/jdoe/t"})
    monkeypatch.setattr(tools.chat_agents.agent(tab).module, "screen", lambda *a, **k: {"busy": False})
    old = key_proxy.Pass("wulver", tab, "t", 1, time.time() + 99, "n0042")
    if there:
        keyed.links.add(old)
    tools.agent_restart("wulver", tab, node="n0042", title="Claude · t")
    assert ("ANTHROPIC_BASE_URL" in ran[0]) is there and "--resume 3f2a9c1e-1" in ran[0]
    if there:
        [new] = keyed.links.live()
        assert old.stopped and new.token != old.token and new.title == "Claude · t"


def test_the_tabs_end_takes_its_pass(keyed, monkeypatch):
    monkeypatch.setattr(terminals, "hub", lambda: keyed)
    monkeypatch.setattr(terminals.tmux, "stop", lambda *a: "")
    name = tools.agent_start("wulver", "claude", "~/x", key=HERE)["name"]
    terminals.stop("wulver", name, node="n0042")
    assert not keyed.links.live() and any("rm -f" in c and name in c for c in keyed.s.ssh.ran)


def test_state_and_stop(keyed):
    name = tools.agent_start("wulver", "claude", "~/x", key=HERE)["name"]
    got = agent_keys.state()
    assert got["saved"] and [x["tab"] for x in got["tabs"]] == [name] and "sk-ant" not in str(got)
    assert keyed.links.live()[0].token not in str(got)
    assert agent_keys.stop("wulver", name)["tabs"] == []
    assert keyed.piped[-1][2].decode().split() == ["-", key_relay.STOPPED, "0"]


def test_forget_ends_every_tab(keyed, monkeypatch):
    gone = []
    monkeypatch.setattr(agent_keys.credentials, "clear", lambda *key: gone.append(key))
    tools.agent_start("wulver", "claude", "~/x", key=HERE)
    agent_keys.forget()
    assert gone == [key_links.KEY] and not keyed.links.live()


def test_disconnect_takes_the_passes_and_a_dropped_connection_does_not(monkeypatch):
    told = []
    monkeypatch.setattr(hub_module, "DISCONNECTED", [told.append])
    monkeypatch.setattr(hub_module, "session_json", lambda s: {})
    h = hub_module.Hub.__new__(hub_module.Hub)
    h.emit, h._up = lambda *a: None, {}

    class S:
        connected = False

        class cfg:
            id = "wulver"
    for state in (State.ERROR, State.DISCONNECTING, State.DISCONNECTED):
        S.state = state
        h.state_changed(S)
    assert told == ["wulver"]


def test_the_real_hook_is_there(monkeypatch):
    links = key_links.Links()
    monkeypatch.setattr(agent_keys, "LINKS", links)
    links.add(key_proxy.Pass("wulver", "t", "t", 1, time.time() + 9))
    links.add(key_proxy.Pass("other", "t", "t", 1, time.time() + 9))
    for hook in hub_module.DISCONNECTED:
        hook("wulver")
    assert [p.cluster for p in links.live()] == ["other"]


def test_reset_forgets_the_key(monkeypatch):
    gone = []
    monkeypatch.setattr(reset, "TEST_APP", False)
    monkeypatch.setattr(reset.credentials, "clear", lambda *key: gone.append(key))
    reset.forget_logins([])
    assert key_links.KEY in gone
