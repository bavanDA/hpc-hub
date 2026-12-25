"""Is the agent's input box on its screen? On screens captured from the real programs, at 30 to 120 columns, with long
folders and names in other scripts, idle and at work, with nothing to more than a paneful of text in the box."""

import re
from pathlib import Path

import pytest

from hpc_hub.agents import chat_codex, chat_view

PARTS = re.split(r"\n### (\w+ \S+)\n", (Path(__file__).with_name("screens") / "boxes.txt").read_text(encoding="utf-8"))
SCREENS = dict(zip(PARTS[1::2], PARTS[2::2]))


def expected(name: str) -> str:
    if "Tall" in name:
        return "lost"  # the box begins above the pane: no row says that this text is in it
    return "lost" if name == "claude bang2" else "box"  # its shell mode runs what is typed


def seen(name: str, rows: str = "") -> dict:
    return (chat_codex if name.startswith("codex") else chat_view).parse_screen(rows or SCREENS[name])


@pytest.mark.parametrize("name", SCREENS)
def test_a_real_box_is_a_box_and_never_a_question(name):
    got = seen(name)
    assert got["ask"] is None
    assert ("box" if got["box"] else "lost" if got.get("lost") else "starting") == expected(name)


@pytest.mark.parametrize("name", [n for n in SCREENS if re.search(r"(idle|work)1$", n)])
def test_what_is_in_a_real_box_is_its_draft(name):
    assert seen(name)["draft"] == "next message"


@pytest.mark.parametrize("name", [n for n in SCREENS if n.startswith("codex") and re.search(r"-work|queued", n)])
def test_chatgpt_at_work_is_busy_whatever_is_in_its_box(name):
    assert seen(name)["busy"]


@pytest.mark.parametrize("name", [n for n in SCREENS if expected(n) == "box"])
def test_a_box_that_is_not_all_there_takes_nothing(name):
    """Drawn as far as any row but the last ones: no box, or the very one the whole pane has."""
    rows = SCREENS[name].rstrip("\n").split("\n")
    whole = seen(name)["at"]["box"]
    for end in range(1, len(rows)):
        got = seen(name, "\n".join(rows[:end]) + "\n")
        assert not got["box"] or whole.startswith(got["at"]["box"]), end


QUESTION = ["  Would you like to run the following command?", "", "  $ make medium · all", "", "› 1. Yes, proceed (y)",
            "  2. No, and tell Codex what to do differently (esc)", "", "  Press enter to confirm or esc to cancel"]


@pytest.mark.parametrize("name", [n for n in SCREENS if n.startswith("codex") and expected(n) == "box"])
def test_a_question_under_a_real_chat_is_not_a_box(name):
    rows = SCREENS[name].rstrip("\n").split("\n")
    top = max(i for i, ln in enumerate(rows) if ln.startswith("› "))
    for end in range(1, len(QUESTION) + 1):
        got = seen(name, "\n".join([*rows[:top], "› do it", "", *QUESTION[:end]]) + "\n")
        assert not got["box"], end
    assert got["ask"]


@pytest.mark.parametrize("name", ["claude-theme", "claude-theme-76", "claude-theme-40"])
def test_a_box_drawn_in_claudes_themes_is_not_its_box(name):
    rows = (Path(__file__).with_name("screens") / f"{name}.txt").read_text(encoding="utf-8").rstrip().split("\n")
    hints = ("  Syntax theme: ", " enter to ", " \u2191/\u2193 to ")
    last = max(i for i, ln in enumerate(rows) if ln.startswith(hints))
    box = ["\u2500" * 80, "\u276f next", "\u2500" * 80, "  \u23f8 plan mode on (shift+tab to cycle)"]
    got = chat_view.parse_screen("\n".join([*rows[:last], *box, *rows[last:]]) + "\n")
    assert not got["box"] and not got.get("at") and not got["busy"]
