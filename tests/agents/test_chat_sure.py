"""When is an input box on the pane the agent's own? Nothing of the agent's stands at the pane's edge under it, and the
cursor is in it. On screens captured from the real programs (test_chat_boxes.py)."""

import itertools
import re
import subprocess

import pytest

from hpc_hub.agents import chat_codex, chat_forms, chat_view
from hpc_hub.api.methods import chat
from hpc_hub.core.text import t
from tests.agents.test_chat_boxes import SCREENS, expected

BOXES = [n for n in SCREENS if expected(n) == "box"]
CLAUDES = [n for n in BOXES if n.startswith("claude")]


def look(monkeypatch, name, text, cursor=None, shown=1):
    """The tab's screen as the app gets it, cursor: its row."""
    out = text + (f"hpchub-cursor {cursor} {shown}\n" if cursor is not None else "")
    monkeypatch.setattr(chat_view.tmux, "read_on", lambda *a, **k: subprocess.CompletedProcess([], 0, out, ""))
    agent = name.split()[0]
    return (chat_codex if agent == "codex" else chat_view).screen(None, f"hpchub-{agent}-1-ab12cd34")


@pytest.mark.parametrize("prompt", ["$", "me@n0042:~/survey>", "(env) %", "❯", "➜  survey", "─ survey ─"])
def test_a_shells_prompt_under_the_box(prompt):
    for name in CLAUDES:
        got = chat_view.parse_screen(SCREENS[name].rstrip("\n") + f"\n\n{prompt}\n")
        assert not got["box"] and not got["busy"] and not got.get("at") and got["lost"], name


@pytest.mark.parametrize("name", BOXES)
def test_the_cursor_is_in_the_agents_box(monkeypatch, name):
    rows = SCREENS[name].rstrip("\n").split("\n")
    at = max(i for i, ln in enumerate(rows) if re.match(r"^[❯›]", ln))
    text = "\n".join(rows) + "\n\n  % \n\n"
    if name.startswith("codex"):
        text = "\n".join(rows) + "\n"
    assert look(monkeypatch, name, text)["box"]  # a tmux that doesn't tell
    first, last = look(monkeypatch, name, text, at)["at"]["rows"]
    inside = range(first, last) if name.startswith("codex") else range(first + 1, last)
    assert at in inside
    for row, shown in itertools.product(inside, (0, 1)):  # Claude hides its cursor all the time
        assert look(monkeypatch, name, text, row, shown)["box"], row
    # Claude's two lines are around the box, and under ChatGPT's is an empty row of its own: a prompt can be there
    edges = [last] if name.startswith("codex") else [first, last]
    for row, shown in itertools.product([*edges, len(rows), len(rows) + 1], (0, 1)):
        got = look(monkeypatch, name, text, row, shown)
        assert not got["box"] and not got["ready"] and not got["busy"] and not got.get("at") and got["lost"]


@pytest.mark.parametrize("draft", [["fix the plot"], ["fix the plot", "  and its title"]])
def test_the_cursor_on_the_last_row_of_a_box_right_over_its_footer(monkeypatch, draft):
    """No empty row of its own under it there, so a cursor under your text is on the footer."""
    under = ["  GPT-6-Astra medium · ~/survey", "  ← for agents · ? for shortcuts"]
    rows = ["• done", "", "› " + draft[0], *draft[1:], *under]
    text, end = "\n".join(rows) + "\n", len(rows) - len(under)
    for row in range(len(rows) + 2):
        assert look(monkeypatch, "codex", text, row)["box"] == (2 <= row < end), row


def test_a_row_with_a_break_of_its_own_moves_no_cursor(monkeypatch):
    name = CLAUDES[0]
    rows = ["● one\u2028two\u2028three", *SCREENS[name].rstrip("\n").split("\n")]
    at = max(i for i, ln in enumerate(rows) if ln.startswith("❯"))
    assert look(monkeypatch, name, "\n".join(rows) + "\n", at)["box"]


ASK = ["─" * 80, "  Ask · Order", "", "  Which one?", "", "  ❯ 1. Yes", "    2. {}", "    3. No", "",
       "  ↑/↓ to navigate · enter to select · esc to cancel"]


@pytest.mark.parametrize("said,buttons", [
    ("Later", 3), ("Version 2. Then 3 more", 3), ("Later      3. No", 0), ("Later → 3. Maybe", 0), ("Now   4. No", 3)])
def test_a_choice_whose_text_holds_the_next_number_gets_no_buttons(said, buttons):
    form = chat_forms.claude([ln.format(said) for ln in ASK])
    assert len(form.choices if form else []) == buttons


@pytest.mark.parametrize("first", ["  GPT-6-Astra medium", "  GPT-6-Astra high"])
def test_chatgpts_box_on_a_very_narrow_pane(first):
    under = [first, "  · ~/survey · fix", "  the plots"]
    got = chat_codex.parse_screen("\n".join(["• fine", "", "› next message", "", *under]))
    assert got["box"] and got["draft"] == "next message"
    assert not chat_codex.parse_screen("\n".join(["• fine", "", "› next message", "", first, "  and so on"]))["box"]


def test_chatgpts_box_with_text_in_it_over_a_notice():
    """With text in the box the row of keys goes, and the notice stands alone at the right."""
    rows = ["• fine", "", "› next message", "", "  GPT-6-Astra high · ~/survey · say one",
            " " * 55 + "⚠ {} · f2 to view"]
    for notice in ("1 warning", "2 warnings"):
        got = chat_codex.parse_screen("\n".join(rows).format(notice))
        assert got["box"] and got["draft"] == "next message"
    assert not chat_codex.parse_screen("\n".join(rows).format("1 warning") + "\n$ ")["box"]


@pytest.fixture
def held(monkeypatch):
    monkeypatch.setattr(chat, "_held", {"hpchub-claude-1-ab12cd34": ("ask", chat.time.monotonic())})
    monkeypatch.setattr(chat, "hub", lambda: type("H", (), {"connected": lambda self, c: type("S", (), {
        "ssh": None})()})())
    return chat._held


@pytest.mark.parametrize("shows,waits", [("ask", True), ("", True), ("edits", False)])
def test_the_wait_after_a_press_ends_when_another_mode_shows(held, monkeypatch, shows, waits):
    monkeypatch.setattr(chat.chat_view, "screen", lambda *a, **k: {"mode": shows, "ask": None, "box": True})
    chat.screen("wulver", "hpchub-claude-1-ab12cd34")
    assert bool(held) is waits


def test_the_words_after_a_press_name_the_terminal_and_the_wait():
    said = str(t("backend.chat.modeSlow", agent="Claude"))
    assert "terminal" in said and "2 minutes" in said and chat.MODE_HELD == 120
