"""The questions the Chat view answers, by their form on screens captured from the real programs (paths made up): the
whole lower part of the pane has to be that form, or the terminal answers."""

from pathlib import Path

import pytest

from hpc_hub.agents import chat_agy, chat_codex, chat_view

SCREENS = Path(__file__).with_name("screens")
FORMS = {
    "agy-permission": ["1", "2", "3", "4"], "agy-question": ["1", "2", "3"], "agy-trust": ["move:+0", "move:+1"],
    "claude-ask": None, "claude-ask-narrow": ["1", "2", "3"], "claude-pick-several-narrow": None,
    "claude-command-cut": ["1", "2", "3", "4"], "claude-edit-cut": ["1", "2", "3"],
    "claude-model": ["1", "2"], "claude-pick-several": None, "claude-pick-several-next": None,
    "claude-plan-cut": ["1", "2", "3"], "claude-send-answers": ["1", "2"], "claude-theme": None,
    "claude-theme-76": None, "claude-theme-40": None, "claude-theme-32": None,
    "claude-pick-own-words-76": None, "claude-pick-own-words-56": None, "claude-pick-own-words-40": None,
    "claude-pick-submit-32": None,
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
    if name.startswith("claude-theme"):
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


def worded():
    """Claude 2.1.356's questions known by their words, and menus beside them, in panes of 28 to 160 columns, some of
    them low or over the whole pane (claude-worded.txt)."""
    text = (SCREENS / "claude-worded.txt").read_text(encoding="utf-8")
    return {p.split("\n", 1)[0]: p.split("\n", 1)[1].rstrip("\n").split("\n") for p in text.split("=== ")[1:]}


WORDED = worded()
CHOICES = {
    "mcp": ["Use this MCP server", "Use this and all future MCP servers in this project",
            "Continue without using this MCP server"],
    "imports": ["No, disable external imports", "Yes, allow external imports"],
    "add-dir": ["No, leave it out", "Yes, add it"],
    "add-dir yes": ["Yes, for this session", "Yes, and remember this directory", "No"]}
ASKED = {"mcp": "New MCP server found in this project: notes", "imports": "Allow external CLAUDE.md file imports?",
         "add-dir": "Adding a new directory:", "add-dir yes": "Add directory to workspace"}
TERMINAL = ("mcp two", "add-dir none", "resume")
EDGES = ("─" * 20, "▔" * 20)


def edge_of(rows):
    return max((i for i, ln in enumerate(rows) if ln.startswith(EDGES)), default=-1)


ANSWERED = [n for n in WORDED if not n.startswith(TERMINAL) and edge_of(WORDED[n]) >= 0]


def kind(name):
    return name.split(" w")[0].removesuffix(" two")


def test_the_screens_hold_every_question_and_menu():
    for what in (*CHOICES, *TERMINAL):
        for width in (28, 45, 60, 80, 100, 160):
            assert any(n.startswith(f"{what} w{width} ") for n in WORDED), (what, width)
    assert any("moved" in n for n in ANSWERED) and any("full" in n for n in ANSWERED)


@pytest.mark.parametrize("name", ANSWERED)
def test_a_question_known_by_its_words_shows_its_choices_and_all_it_says(name):
    rows = WORDED[name]
    got = chat_view.parse_screen("\n".join(rows))
    ask, labels = got["ask"], CHOICES[kind(name)]
    at = {"mcp": 2}.get(kind(name), 0)
    if "moved" in name:
        at = (at + int(name[-1])) % len(labels)
    numbered = "yes" in kind(name)  # its choices have numbers, and Claude takes them
    assert ask["options"] == [{"key": str(n + 1) if numbered else f"move:{n - at:+d}", "label": x}
                              for n, x in enumerate(labels)]
    assert ask["question"] == ASKED[kind(name)] and not ask["permission"] and not ask.get("menu") and not got["box"]
    first = next(i for i, ln in enumerate(rows) if ln.lstrip(" ❯1.").startswith(labels[0][:12]))
    assert flat(ask["question"] + ask["detail"]) == flat("".join(rows[edge_of(rows) + 1:first]))


@pytest.mark.parametrize("name", ANSWERED)
def test_such_a_question_in_other_words_is_for_the_terminal(name):
    rows = WORDED[name]
    label = CHOICES[kind(name)][0]
    first = next(i for i, ln in enumerate(rows) if ln.lstrip(" ❯1.").startswith(label[:12]))
    edge = edge_of(rows)
    top, under = rows[:first], rows[first:]
    lead = under[0][:len(under[0]) - len(under[0].lstrip(" ❯"))].replace("❯", " ")
    for end in range(1, len(rows)):
        assert options("claude", rows[:end]) == [], end
    says = {"mcp": "MCP servers may", "imports": "This project's", "add-dir": "This session",
            "add-dir yes": "Claude Code will"}[kind(name)]
    for changed in ([*rows, "Something else"], [*top, lead + "Yes, always", *under], [*top, *under[1:]],
                    [*top, *(ln.replace("❯", " ") for ln in under)],
                    [*top, *(ln.replace("confirm", "go on") for ln in under)],
                    [*top, under[0].replace("  ", " ❯", 1).replace(label[:12], "Always do so"), *under[1:]],
                    [*rows[:edge + 1], *rows[edge + 2:]], [*top[:-1], lead[:-2] + "❯ 1. Yes", *under],
                    rows[edge + 1:]):
        assert options("claude", changed) == []
        assert not chat_view.parse_screen("\n".join(changed))["box"]
    cut = next(i for i, ln in enumerate(rows) if says in ln)
    word = {"mcp": "approval", "imports": "trust", "add-dir": "execute", "add-dir yes": "read"}[kind(name)]
    assert any(word in ln for ln in top)
    assert options("claude", [*(ln.replace(word, "x") for ln in top), *under]) == []  # says something else further on
    if not name.startswith("add-dir"):  # what it says begins otherwise
        assert options("claude", [*rows[:cut], rows[cut].replace(says[:4], "Some"), *rows[cut + 1:]]) == []


@pytest.mark.parametrize("name", [n for n in WORDED if n not in ANSWERED])
def test_a_menu_that_the_terminal_answers_says_that_it_is_open(name):
    """Also where its hints go on in the next row: Chat said that Claude was still starting."""
    got = chat_view.parse_screen("\n".join(WORDED[name]))
    assert got["ask"] and got["ask"]["menu"] and got["ask"]["options"] == [] and not got["box"]
