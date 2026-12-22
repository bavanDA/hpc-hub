"""The questions the Chat view answers, by their form on screens captured from the real programs (paths made up): the
whole lower part of the pane has to be that form, or the terminal answers."""

from pathlib import Path

import pytest

from hpc_hub.agents import chat_agy, chat_codex, chat_view

SCREENS = Path(__file__).with_name("screens")
FORMS = {
    "agy-permission": ["1", "2", "3", "4"], "agy-question": ["1", "2", "3"], "agy-trust": ["move:+0", "move:+1"],
    "claude-ask": None, "claude-command-cut": ["1", "2", "3", "4"], "claude-edit-cut": ["1", "2", "3"],
    "claude-model": ["1", "2"], "claude-pick-several": None, "claude-pick-several-next": None,
    "claude-plan-cut": ["1", "2", "3"], "claude-send-answers": ["1", "2"], "claude-theme": None,
    "claude-trust": ["move:+0", "move:+1"], "claude-write": ["1", "2", "3"], "claude-write-cut": ["1", "2", "3"],
    "claude-write-in": None, "codex-effort-menu": None, "codex-model-menu": None}


def options(name, rows):
    module = {"agy": chat_agy, "codex": chat_codex}.get(name.split("-")[0], chat_view)
    return (module.parse_screen("\n".join(rows))["ask"] or {}).get("options") or []


def captured(name):
    rows = (SCREENS / f"{name}.txt").read_text().split("\n")
    while not rows[-1].strip():
        rows.pop()
    return rows


@pytest.mark.parametrize("name", FORMS)
def test_a_captured_question_has_its_choices(name):
    keys = [o["key"] for o in options(name, captured(name))]
    assert len(keys) > 1 and (FORMS[name] is None or keys == FORMS[name])


@pytest.mark.parametrize("name", FORMS)
def test_a_question_ends_the_pane(name):
    assert options(name, [*captured(name), "Something else"]) == []
    if name == "claude-theme":
        return  # a sample of the style stands under its choices
    for row in ("   7. Another one", "", " Do you want to proceed?"):
        rows = captured(name)
        assert options(name, [*rows[:-1], row, "x", rows[-1]]) == []


@pytest.mark.parametrize("name", FORMS)
def test_a_question_that_is_not_all_there_has_no_choices(name):
    rows = captured(name)
    for end in range(1, len(rows)):
        got = options(name, rows[:end])
        assert got == [] or got == options(name, rows), end


@pytest.mark.parametrize("width", [36, 40, 60, 80, 120])
def test_the_folder_question_at_any_width(width):
    said = [" Quick safety check: Is this a", " project you created or one you", " trust? (Like your own code)."]
    rows = ["─" * width, " Accessing workspace:", "", " /home/jdoe/proj", "", *said, "", " Security guide", "",
            " ❯ No, exit", "   Yes, I trust this folder", "", " Enter to confirm · Esc to cancel"]
    ask = chat_view.parse_screen("\n".join(rows))["ask"]
    assert [o["label"] for o in ask["options"]] == ["No, exit", "Yes, I trust this folder"]
    assert ask["question"].startswith("Quick safety check: Is this a project you created or one you trust?")


def test_a_question_in_the_input_boxs_place_takes_no_message():
    rows = ["─" * 60, "❯ ", "─" * 60, " Would you like to proceed?", "", "   1. Yes", " ❯ 2. No"]
    got = chat_view.parse_screen("\n".join(rows))
    assert not got["box"] and got["ask"]["options"] == []
