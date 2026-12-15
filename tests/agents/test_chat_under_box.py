"""What Claude shows in and under its input box: its agents at work, and the message it suggests."""
import pytest

from hpc_hub.agents import chat_view

RULE = "─" * 110


def screen(box="❯\xa0", *under):
    return "\n".join(["● Two agents are reading the files.", "", RULE, box, RULE,
                      "  ⏵⏵ auto mode on (shift+tab to cycle) · ↓ to manage     ✓ Update installed · /restart to apply",
                      *under]) + "\n"


LIST = ("", "  ● main", "  ○ fork  Locating the last timings in runs.csv             1m 37s · ↓ 644.5k tokens",
        "  ○ fork  Reading the section on complexity               1h 2m 5s · ↓ 653.5k tokens")


def test_agents_at_work_are_read_from_under_the_box():
    """2026-12-11 owner: "in chats we don't show the agents that are working"."""
    got = chat_view.parse_screen(screen("❯\xa0", *LIST))
    assert got["agents"] == [
        {"kind": "fork", "task": "Locating the last timings in runs.csv", "time": "1m 37s",
         "tokens": "↓ 644.5k tokens"},
        {"kind": "fork", "task": "Reading the section on complexity", "time": "1h 2m 5s", "tokens": "↓ 653.5k tokens"}]
    assert got["box"] and got["mode"] == "auto" and not got["busy"] and got["ask"] is None


@pytest.mark.parametrize("main,row", [
    ("  ◯ main", "  ⏺ general-purpose  Fixing 3 tests   9s"),
    ("  \x1b[1m●\x1b[0m \x1b[1mmain\x1b[0m", "  \x1b[2m◯\x1b[0m general-purpose  Fixing 3 tests   9s")])
def test_other_round_signs_and_colours(main, row):
    got = chat_view.parse_screen(screen("❯\xa0", "", main, row))["agents"]
    assert got == [{"kind": "general-purpose", "task": "Fixing 3 tests", "time": "9s", "tokens": ""}]


@pytest.mark.parametrize("under", [(), ("", "  ● main"), ("", "  ○ fork  no main above it   3s"),
                                   ("", "  2 shells running", "  ctrl+t to hide tasks")])
def test_no_agents(under):
    assert chat_view.parse_screen(screen("❯\xa0", *under))["agents"] == []


def test_a_bulleted_answer_above_the_box_is_no_list_of_agents():
    text = "● main\n● fork  Reading the files   3s\n" + screen()
    assert chat_view.parse_screen(text)["agents"] == []


def test_a_message_claude_suggests_is_not_yours():
    """Captured from Claude Code 2.1.346: its cursor covers the first letter, so only the rest is dim."""
    suggested = "\x1b[39m❯\xa0\x1b[7mw\x1b[0;2mhen do agents finish?\x1b[0m"
    assert chat_view.parse_screen(screen(suggested, *LIST))["draft"] == ""


@pytest.mark.parametrize("row,draft", [
    ("❯\xa0\x1b[7mf\x1b[0mix the plot", "fix the plot"),  # yours, with the cursor put back on its first letter
    ("❯\xa0fix the plot\x1b[7m \x1b[0m", "fix the plot"),
    ("❯\xa0\x1b[7mf\x1b[0m", "f"),
    ("❯\xa0\x1b[7m \x1b[0m", ""),
])
def test_what_you_typed_still_is(row, draft):
    assert chat_view.parse_screen(screen(row))["draft"] == draft
