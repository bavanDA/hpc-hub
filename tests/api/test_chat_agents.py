"""chat.*: which agent's module a tab's Chat view talks to, from its tmux name (agents/chat_agents.py)."""

import subprocess

import pytest

from hpc_hub.agents import chat_agents, chat_agy, chat_ask, chat_codex, chat_view
from hpc_hub.api.methods import chat

CLAUDE = "hpchub-claude-1700001-3f2a9c1e"
CODEX = "hpchub-codex-1700001-143000"


def test_the_tab_name_picks_the_agent():
    assert chat_agents.agent(CLAUDE).module is chat_view and chat_agents.agent(CLAUDE).modes
    assert chat_agents.agent(CODEX).module is chat_codex and chat_agents.agent(CODEX).name == "ChatGPT"
    assert not chat_agents.agent(CODEX).modes
    assert chat_agents.agent("hpchub-claude-123-142233").module is chat_view  # an old Claude tab: "unknown"
    assert chat_agents.agent("hpchub-term-1").module is chat_view  # anything else answers as it always has


def test_every_agent_has_what_the_chat_methods_call():
    for a in chat_agents.AGENTS:
        assert a.prefix.startswith("hpchub-") and a.prefix.endswith("-") and a.name
        for fn in ("read", "screen", "send_command", "clear_command", "key_command"):
            assert callable(getattr(a.module, fn)), (a.name, fn)


class Session:
    def __init__(self):
        self.ran, self.logged = [], []


@pytest.fixture
def hub(monkeypatch):
    s = Session()
    monkeypatch.setattr(chat.tmux, "run", lambda ssh, line: s.ran.append(line))
    monkeypatch.setattr(chat, "hub", lambda: type("H", (), {
        "connected": lambda self, c: type("S", (), {"ssh": "ssh"})(),
        "log": lambda self, sess, text: s.logged.append(text)})())
    return s


def test_reading_goes_to_the_tabs_agent(hub, monkeypatch):
    got = []
    monkeypatch.setattr(chat_codex, "read", lambda ssh, session, *a: got.append(("codex", session, a)) or {})
    monkeypatch.setattr(chat_view, "read", lambda ssh, session, *a: got.append(("claude", session, a)) or {})
    chat.read("wulver", CODEX, "~/.codex/sessions/x.jsonl", 10, 0)
    chat.read("wulver", CLAUDE)
    assert got == [("codex", CODEX, ("~/.codex/sessions/x.jsonl", 10, 0)), ("claude", CLAUDE, ("", -1, 0))]


@pytest.mark.parametrize("answer,folder", [("/home/jdoe/thesis\n", "/home/jdoe/thesis"), ("", ""), ("no server", "")])
def test_a_new_chat_tells_its_folder_before_its_file_is_there(hub, monkeypatch, answer, folder):
    """Claude writes its file from your first message on, and a PDF pasted into that message goes to the folder."""
    asked = []

    def read_on(ssh, node, line, timeout=20):
        asked.append((node, line))
        return subprocess.CompletedProcess(line, 0, answer, "")
    monkeypatch.setattr(chat.tmux, "read_on", read_on)
    monkeypatch.setattr(chat_view, "read", lambda *a: {"waiting": True})
    assert chat.read("wulver", CLAUDE, node="n0042") == {"waiting": True, "cwd": folder}
    assert asked[0][0] == "n0042" and f"={CLAUDE}:" in asked[0][1] and "pane_current_path" in asked[0][1]
    asked.clear()
    monkeypatch.setattr(chat_view, "read", lambda *a: {"file": "x", "cwd": "/home/jdoe", "events": []})
    assert chat.read("wulver", CLAUDE)["cwd"] == "/home/jdoe" and asked == []  # its file says it from then on
    monkeypatch.setattr(chat_view, "read", lambda *a: {"waiting": True, "unknown": True})
    chat.read("wulver", CLAUDE)
    assert asked == []


SCREEN = {"busy": False, "background": False, "mode": "ask", "ask": None, "ready": True, "box": True, "draft": "",
          "at": {"box": "›"}}


def test_a_message_to_chatgpt_reads_codexs_screen_and_types_into_codex(hub, monkeypatch):
    monkeypatch.setattr(chat_codex, "screen", lambda *a, **k: dict(SCREEN, draft="" if hub.ran else "half"))
    monkeypatch.setattr(chat_view, "screen", lambda *a, **k: pytest.fail("Claude's screen read for a Codex tab"))
    assert chat.send("wulver", CODEX, "What failed?", "n0042", over="half") == {"replaced": True}
    assert len(hub.ran) == 2 and "C-u" in hub.ran[0] and all(r.startswith("ssh") for r in hub.ran)
    assert "paste-buffer -p" in hub.ran[1]


def test_chatgpt_is_named_when_a_message_cant_go(hub, monkeypatch):
    ask = {"question": "Would you like to run the following command?", "detail": "", "options": [],
           "permission": True}
    monkeypatch.setattr(chat_codex, "screen", lambda *a, **k: dict(SCREEN, box=False, ask=ask))
    with pytest.raises(RuntimeError, match="^ChatGPT is asking something"):
        chat.send("wulver", CODEX, "hi")
    monkeypatch.setattr(chat_codex, "screen", lambda *a, **k: {"gone": True})
    with pytest.raises(RuntimeError, match="^ChatGPT has ended here, so nothing was sent. Press Continue") as e:
        chat.send("wulver", CODEX, "hi")
    assert e.value.kind == "agent-ended"  # the window offers no bug report for it
    assert hub.ran == []


def test_an_agent_that_left_only_its_shell_takes_nothing_and_continue_is_offered(hub, monkeypatch):
    monkeypatch.setattr(chat_view, "screen", lambda *a, **k: {"ended": True, "busy": False, "box": False, "ask": None})
    for act in (lambda: chat.send("wulver", CLAUDE, "hi"), lambda: chat.mode("wulver", CLAUDE, "plan")):
        with pytest.raises(RuntimeError, match="Claude has ended here, so nothing was sent. Press Continue"):
            act()
    assert chat.stop("wulver", CLAUDE) == {"stopped": False}
    assert chat.key("wulver", CLAUDE, "escape") == {"pressed": False} == chat.key("wulver", CLAUDE, "mode")
    assert hub.ran == []


def test_keys_go_only_to_a_box_that_shows(hub, monkeypatch):
    monkeypatch.setattr(chat.time, "sleep", lambda s: None)
    look = dict(SCREEN, busy=True, box=False)
    del look["at"]
    monkeypatch.setattr(chat_view, "screen", lambda *a, **k: look)
    with pytest.raises(RuntimeError, match="Nothing was sent. Look in the terminal"):
        chat.send("wulver", CLAUDE, "hi")
    with pytest.raises(RuntimeError, match="not stopped"):
        chat.stop("wulver", CLAUDE)
    assert chat.key("wulver", CLAUDE, "mode") == {"pressed": False} and hub.ran == []


def test_stop_and_keys_go_to_codex(hub, monkeypatch):
    question = {"question": "Run this?", "options": [{"key": "move:+1", "label": "Yes"}]}
    monkeypatch.setattr(chat_codex, "screen", lambda *a, **k: dict(SCREEN, busy=True, ask=question))
    # a key the question on screen doesn't have is not pressed: it would pick something nobody saw
    assert chat.key("wulver", CODEX, "move:+2", ask=chat_ask.ask_id(question)) == {"pressed": False, "changed": True}
    assert hub.ran == []
    with pytest.raises(ValueError):
        chat.key("wulver", CODEX, "mode")  # Shift+Tab is Claude's
    assert chat.background("wulver", CODEX) == {"moved": False}


@pytest.mark.parametrize("tab, page", [
    (CLAUDE, " Use the url below to sign in (c to copy)\n\nhttps://claude.com/x\n\n Paste code here if prompted >"),
    (CODEX, "Follow these steps to sign in with ChatGPT using device code authorization:\n\n   3WOO-LO095"),
    ("hpchub-agy-1700001-143000", "Open the URL below in your browser:\nhttps://example.com/x\nauthorization code..."),
    ("hpchub-cursor-1700001-143000", "Authenticating with Cursor...\nWaiting for browser authentication...")])
def test_a_sign_in_page_can_be_closed(hub, monkeypatch, tab, page):
    module = chat_agents.agent(tab).module
    monkeypatch.setattr(module, "screen", lambda *a, **k: module.parse_screen(page))
    ask = module.parse_screen(page)["ask"]
    assert ask["signIn"] and ask["pane"] == chat_ask.rows_of(page.split("\n"))  # Esc goes to this page only
    assert chat.close_menu("wulver", tab) == {"closed": True}
    assert chat.key("wulver", tab, "escape") == {"pressed": True}
    assert len(hub.ran) == 2 and all(line.endswith("Escape") for line in hub.ran)


PANEL = {"question": "ChatGPT has a menu open", "detail": "", "options": [], "permission": False, "menu": True,
         "pane": "› \n esc close"}
WORKING, IDLE = dict(SCREEN, busy=True), dict(SCREEN)
BEHIND = dict(SCREEN, busy=True, box=False, ask=PANEL)  # it works on behind its side panel


def codex(monkeypatch, hub, react):
    """A Codex whose screen after n Escs is react(n); looks: how often it was looked at."""
    looks = []

    def look(ssh, session, node=""):
        looks.append(len(hub.ran))
        return react(len(hub.ran))
    monkeypatch.setattr(chat_codex, "look", look)
    monkeypatch.setattr(chat.time, "sleep", lambda s: None)
    return looks


def test_stop_sends_esc_again_when_the_side_panel_took_the_first(hub, monkeypatch):
    codex(monkeypatch, hub, lambda n: [BEHIND, WORKING, IDLE][n])
    assert chat.stop("wulver", CODEX) == {"stopped": True}
    assert len(hub.ran) == 2 and all(line.endswith("Escape") for line in hub.ran)


def test_stop_sends_no_second_esc_once_it_stopped(hub, monkeypatch):
    for after in (IDLE, dict(SCREEN, box=False, ask=PANEL)):  # with the panel gone, or still open
        hub.ran.clear()
        codex(monkeypatch, hub, lambda n: after if n else BEHIND)
        assert chat.stop("wulver", CODEX) == {"stopped": True} and len(hub.ran) == 1


def test_stop_presses_nothing_on_a_screen_that_keeps_changing(hub, monkeypatch):
    codex(monkeypatch, hub, lambda n: BEHIND)
    monkeypatch.setattr(chat_ask, "press", lambda ssh, line: False)
    with pytest.raises(RuntimeError, match="not stopped"):
        chat.stop("wulver", CODEX)


def test_stop_gives_up_after_a_few_escs_and_says_it_goes_on(hub, monkeypatch):
    codex(monkeypatch, hub, lambda n: BEHIND)
    assert chat.stop("wulver", CODEX) == {"stopped": False} and len(hub.ran) == chat.STOP_TRIES


def test_stop_waits_for_the_screen_to_show_it(hub, monkeypatch):
    looks = codex(monkeypatch, hub, lambda n: IDLE if len(looks) > 3 else WORKING)
    assert chat.stop("wulver", CODEX) == {"stopped": True} and len(hub.ran) == 1


def test_with_no_panel_esc_reached_the_agent_and_is_not_sent_again(hub, monkeypatch):
    looks = codex(monkeypatch, hub, lambda n: WORKING)
    assert chat.stop("wulver", CODEX) == {"stopped": False} and len(hub.ran) == 1
    assert len(looks) == 1 + chat.STOP_LOOKS


def test_a_question_that_came_up_gets_no_esc_and_is_not_called_stopped(hub, monkeypatch):
    ask = dict(SCREEN, ask={"question": "Run this?", "options": [{"key": "move:+0", "label": "Yes"}]})
    codex(monkeypatch, hub, lambda n: ask if n else BEHIND)
    assert chat.stop("wulver", CODEX) == {"stopped": False} and len(hub.ran) == 1


def test_stop_does_nothing_to_an_idle_codex(hub, monkeypatch):
    codex(monkeypatch, hub, lambda n: IDLE)
    assert chat.stop("wulver", CODEX) == {"stopped": False} and hub.ran == []


def test_chatgpt_has_no_modes_to_switch(hub):
    with pytest.raises(ValueError, match="ChatGPT has no permission modes"):
        chat.mode("wulver", CODEX, "plan")
    assert hub.ran == []


AGY = "hpchub-agy-1700001-5e6f7a8b"


def test_antigravity_tabs_read_agys_store_on_their_node(hub, monkeypatch):
    assert chat_agents.agent(AGY).module is chat_agy and chat_agents.agent(AGY).name == "Antigravity"
    got = []
    monkeypatch.setattr(chat_agy, "read", lambda ssh, session, *a, **k: got.append((session, a, k)) or {})
    monkeypatch.setattr(chat_codex, "read", lambda ssh, session, *a: got.append(("codex", a)) or {})
    chat.read("wulver", AGY, "~/.gemini/antigravity-cli/conversations/x.db", 7, 0, "n0042")
    chat.read("wulver", CODEX, "", -1, 0, "n0042")  # the others read where they always have
    assert got == [(AGY, ("~/.gemini/antigravity-cli/conversations/x.db", 7, 0), {"node": "n0042"}),
                   ("codex", ("", -1, 0))]


def test_antigravity_modes_switch_on_its_own_screen(hub, monkeypatch):
    seen = iter([dict(SCREEN, mode="ask"), dict(SCREEN, mode="edits")])
    monkeypatch.setattr(chat_agy, "screen", lambda *a, **k: next(seen))
    monkeypatch.setattr(chat_view, "screen", lambda *a, **k: pytest.fail("Claude's screen read for an agy tab"))
    monkeypatch.setattr(chat.time, "sleep", lambda s: None)
    assert chat.mode("wulver", AGY, "edits", "n0042")["mode"] == "edits"
    assert len(hub.ran) == 1 and hub.ran[0].endswith("BTab'")


def test_an_agy_question_is_answered_with_its_number(hub, monkeypatch):
    question = {"question": "Allow?", "options": [{"key": "1", "label": "Yes"}, {"key": "2", "label": "No"}],
                "pane": "Allow?"}
    monkeypatch.setattr(chat_agy, "screen", lambda *a, **k: {"ask": question})
    chat.key("wulver", AGY, "2", "n0042", ask=chat_ask.ask_id(question))
    assert hub.ran[-1].startswith("ssh") and hub.ran[-1].endswith(" 2'")


def test_a_yes_to_a_question_whose_whole_text_was_found_since_asks_to_read_it_first(hub, monkeypatch):
    part = {"question": "Do you want to proceed?", "rows": "Do you want to proceed?\n1. Yes\n2. No", "permission": True,
            "options": [{"key": "1", "label": "Yes"}, {"key": "2", "label": "No"}]}
    whole = {**part, "call": "echo first\necho last"}
    monkeypatch.setattr(chat_agy, "screen", lambda *a, **k: {"ask": whole})
    with pytest.raises(RuntimeError, match="More of this question shows now"):
        chat.key("wulver", AGY, "1", ask=chat_ask.ask_id(part))
    assert hub.ran == []
    other = {**part, "rows": "Do you want to go on?\n1. Yes\n2. No"}
    assert chat.key("wulver", AGY, "1", ask=chat_ask.ask_id(other)) == {"pressed": False, "changed": True}
    assert chat.key("wulver", AGY, "2", ask=chat_ask.ask_id(part)) == {"pressed": True}
