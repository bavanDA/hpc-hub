"""An answer to a menu worked with the arrows, pressed until the agent takes it. 2026-12-11 report: "when I start new
chat, it stucks": Claude drops the keys that come in the first moment of its menu, so "Yes, I trust this folder" was
lost, and the chat waited on a question already answered. Measured with Claude Code 2.1.346: both keys are lost, or the
arrow alone, and then Enter takes the marked "No, exit" and Claude ends."""
import re

import pytest

from hpc_hub.agents import chat_agents, chat_ask, chat_codex, chat_cursor, chat_view
from hpc_hub.api.methods import chat

CLAUDE, CODEX = "hpchub-claude-1-ab12cd34", "hpchub-codex-1-143000"
TRUST = ["No, exit", "Yes, I trust this folder"]


class Menu:
    """An agent's menu in a terminal: drops the first keys, then moves its mark and takes Enter."""

    def __init__(self, labels, mark=0, drops=0, after=None, slow=0):
        self.labels, self.mark, self.drops, self.after, self.slow = labels, mark, drops, after, slow
        self.chose, self.sent = None, []

    def screen(self, ssh, session, node=""):
        if self.chose is not None and self.slow > 0:
            self.slow -= 1  # the screen shows the old menu for a moment after Enter
        elif self.chose is not None:
            return {"ask": self.after}
        return {"ask": {"question": "Do you trust this folder?", "detail": "ls", "pane": "ls", "options": [
            {"key": f"move:{i - self.mark:+d}", "label": x} for i, x in enumerate(self.labels)]}}

    def press(self, ssh, line):
        line = re.sub(r"\( mark\(\) .*?sleep 0\.03; done \)", "", line)  # not run here: Claude's process is seen
        keys = re.findall(r"\b(Down|Up|Enter)\b", line)
        self.sent.append(keys)
        for k in keys:
            if self.drops > 0:
                self.drops -= 1
            elif self.chose is None:
                if k == "Enter":
                    self.chose = self.labels[self.mark]
                else:
                    self.mark = (self.mark + (1 if k == "Down" else -1)) % len(self.labels)


def press(menu, session, key, node=""):
    """Press an answer of the question that shows now, as the view does: with its id."""
    return chat.key("wulver", session, key, node, ask=chat_ask.ask_id(menu.screen("ssh", session)["ask"]))


@pytest.fixture
def show(monkeypatch):
    def use(menu, session=CLAUDE):
        monkeypatch.setattr(chat_agents.agent(session).module, "screen", menu.screen)
        monkeypatch.setattr(chat.tmux, "run", menu.press)
        monkeypatch.setattr(chat.time, "sleep", lambda s: None)
        monkeypatch.setattr(chat, "hub", lambda: type("H", (), {
            "connected": lambda self, c: type("S", (), {"ssh": "ssh"})()})())
        return menu
    return use


@pytest.mark.parametrize("drops", range(4))
def test_yes_is_taken_however_many_keys_claude_drops_and_no_never_is(show, drops):
    menu = show(Menu(TRUST, drops=drops))
    assert press(menu, CLAUDE, "move:+1") == {"pressed": True}
    assert menu.chose == "Yes, I trust this folder"


def test_enter_goes_only_once_the_mark_is_on_the_choice(show):
    menu = show(Menu(TRUST, drops=1))
    press(menu, CLAUDE, "move:+1")
    assert menu.sent == [["Down"], ["Down"], ["Enter"]]


def test_the_marked_choice_and_those_above_it(show):
    menu = show(Menu(["a", "b", "c", "d"], mark=3, drops=1))
    press(menu, CLAUDE, "move:-2")
    assert menu.chose == "b"
    menu = show(Menu(TRUST))
    press(menu, CLAUDE, "move:+0")
    assert menu.chose == "No, exit" and menu.sent == [["Enter"]]


def test_a_slow_screen_never_gets_a_second_enter(show):
    """It would answer whatever comes next."""
    menu = show(Menu(TRUST, slow=4))
    press(menu, CLAUDE, "move:+1")
    assert menu.sent == [["Down"], ["Enter"]]


def test_the_next_question_is_left_alone(show):
    for after in ({"question": "Another one?", "detail": "", "options": [{"key": "move:+0", "label": "Yes"}]},
                  {"question": "Do you trust this folder?", "detail": "rm x", "options": [
                      {"key": "move:+0", "label": "No, exit"},
                      {"key": "move:+1", "label": "Yes, I trust this folder"}]}):
        menu = show(Menu(TRUST, after=after))
        press(menu, CLAUDE, "move:+1")
        assert menu.chose == "Yes, I trust this folder" and menu.sent == [["Down"], ["Enter"]]


def test_an_agent_that_takes_nothing_is_said(show):
    menu = show(Menu(TRUST, drops=99))
    with pytest.raises(RuntimeError, match="Claude did not take the answer"):
        press(menu, CLAUDE, "move:+1")
    assert menu.chose is None and all(k == ["Down"] for k in menu.sent)


def test_chatgpts_menus_are_answered_the_same_way(show):
    menu = show(Menu(["Yes, proceed", "Yes, and don't ask again", "No"], drops=2), CODEX)
    press(menu, CODEX, "move:+2", "n0042")
    assert menu.chose == "No"


def test_the_arrows_alone_for_every_agent():
    assert chat_view.key_command(CLAUDE, "go:+2").endswith("Down Down")
    assert chat_codex.key_command(CODEX, "go:-1").endswith(" Up")
    line = chat_cursor.key_command("hpchub-cursor-1-0ebb16f4", "go:+1")
    assert line.endswith(" Down") and "Enter" not in line
    for bad in ("go:", "go:+12", "go:+1; ls"):
        with pytest.raises(ValueError):
            chat_view.key_command(CLAUDE, bad)
