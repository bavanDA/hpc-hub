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
    rows = (SCREENS / f"{name}.txt").read_text(encoding="utf-8").split("\n")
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


RULE = "─" * 60


@pytest.mark.parametrize("reader, rows", [
    (chat_view, [RULE, "❯ 1. Yes", "  2. No, press enter", RULE, "  ⏵⏵ accept edits on (shift+tab to cycle)",
                 "  ○ general-purpose  Explain esc to cancel in menus  12s"]),
    (chat_codex, ["• Two ways.", "", "› 1. Yes", "  2. No, press enter", "", "  GPT-6 medium · ~/survey"]),
    (chat_agy, [RULE, "> 1. Yes", "  2. No", RULE, "? for shortcuts"]),
])
def test_a_numbered_list_in_the_input_box_is_a_message(reader, rows):
    got = reader.parse_screen("\n".join(rows))
    assert got["box"] and not got["ask"] and "1. Yes" in got["at"]["box"]


def folders():
    """Claude 2.1.356's question about the folder, in panes of 28 to 160 columns (claude-trust-new.txt)."""
    text = (SCREENS / "claude-trust-new.txt").read_text(encoding="utf-8")
    return {p.split("\n", 1)[0]: p.split("\n", 1)[1].rstrip("\n").split("\n") for p in text.split("=== ")[1:]}


FOLDERS = folders()
YES = {"plain": "Yes, I trust this folder", "long": "Yes, I trust this folder", "home": "Yes, I trust this folder",
       "repo": "Yes, I trust this repository", "worktree": "Yes, I trust this repository",
       "home is the repo": "Yes, I trust this repository and my home folder"}


def flat(text):
    return "".join(text.replace("│", "").split())


@pytest.mark.parametrize("name", FOLDERS)
def test_the_new_folder_question_shows_its_folder_and_its_choices(name):
    rows = FOLDERS[name]
    ask = chat_view.parse_screen("\n".join(rows))["ask"]
    what = name.split(" w")[0]
    if "moved" in name:  # the mark is on Yes there
        assert ask["options"] == [{"key": "move:-1", "label": "No, exit"}, {"key": "move:+0", "label": YES[what]}]
    else:
        assert ask["options"] == [{"key": "move:+0", "label": "No, exit"}, {"key": "move:+1", "label": YES[what]}]
    asked = {"repo": "Trust this repository?", "worktree": "Trust this repository?",
             "home is the repo": "Trust this repository and your home folder?"}.get(what, "Trust this folder?")
    assert ask["question"] == asked and not ask["permission"] and not ask.get("menu")
    long = ("a folder/with a rather long name/that goes on and on/so that it does not fit/in a narrow terminal/"
            "survey-2026")
    folder = {"plain": "proj", "repo": "repo", "worktree": "repo", "long": long}.get(what, "home/jdoe")
    said = flat(ask["detail"])
    assert said.startswith(flat("/mnt/lustre/jdoe-dir/" + folder)) and "│" not in ask["detail"]
    assert flat("Files here can run code without asking.") in said
    assert (flat("Opened from") in said) == (what in ("worktree", "home is the repo"))
    assert (flat("so Yes lasts for this session only.") in said) == (what == "home")
    # nothing of the question is left out: every row above the choices is in what the view shows
    first = next(i for i, ln in enumerate(rows) if "No, exit" in ln)
    assert flat(ask["question"] + ask["detail"]) == flat("".join(rows[1:first]))


@pytest.mark.parametrize("name", FOLDERS)
def test_a_new_folder_question_in_other_words_is_for_the_terminal(name):
    """Only the very question, choices and hints: anything else is a menu that the terminal answers."""
    rows = FOLDERS[name]
    assert options("claude", rows)
    for end in range(1, len(rows)):
        assert options("claude", rows[:end]) == [], end
    first = next(i for i, ln in enumerate(rows) if "No, exit" in ln)
    for changed in ([*rows, "Something else"], [*rows[:first], "   Yes, always", *rows[first:]],
                    [*rows[:first], *(ln.replace("❯", " ") for ln in rows[first:])],
                    [*rows[:first], *(ln.replace("No, exit", "No, go on") for ln in rows[first:])],
                    [*rows[:first], *(ln.replace("trust this", "trust every") for ln in rows[first:])],
                    [ln.replace("run code", "do things") for ln in rows],
                    [ln.replace("Trust this", "Keep this") for ln in rows],
                    [*rows[:first - 1], " ❯ 1. Yes", *rows[first - 1:]], rows[1:]):
        assert options("claude", changed) == []
        assert not chat_view.parse_screen("\n".join(changed))["box"]
