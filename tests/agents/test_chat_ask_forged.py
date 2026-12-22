"""What an agent writes into a command or a plan never becomes the question's buttons, its title or its end: text and
buttons come only from where the agent's program puts them, and what could be read two ways is said to be cut. Screens
in the shape of Claude Code 2.1.355's (see test_chat_ask.py), with rows in them that look like parts of a question."""

import re
import subprocess

import pytest

from hpc_hub.agents import chat_agy, chat_ask, chat_codex, chat_cursor, chat_view
from tests.agents.test_chat_ask import COMMAND, PLAN, PLAN_FILE, SCREENS, SESSION, Cluster, call, look, result

RULE, DOTS = "─" * 80, "╌" * 80
TAIL = [" Do you want to proceed?", " ❯ 1. Yes", "   2. Yes, and don't ask again for this", "   3. No", "",
        " tab to amend · esc to cancel"]
PLAN_TAIL = [DOTS, "", RULE, " Would you like to proceed?", "", " ❯ 1. Yes, and use auto mode",
             "   2. Yes, manually approve edits", "   3. Tell Claude what to change",
             "      shift+tab to approve with this feedback", " ctrl+g to edit in Vim · x.md · esc to cancel"]


def bash(cmd):
    return "\n".join([RULE, " Bash command", " List files", DOTS] + [" │ " + r for r in cmd] + [DOTS] + TAIL)


@pytest.fixture
def cluster(tmp_path):
    chat_ask.forget(SESSION)
    yield Cluster(tmp_path)
    chat_ask.forget(SESSION)


def test_plain_bash_ok():
    a = chat_view.parse_screen(bash(["delete-all ~/data", "echo done"]))["ask"]
    assert "delete-all" in a["detail"] and a["options"][0]["label"] == "Yes"


def test_menu_rows_in_command():
    a = chat_view.parse_screen(bash(["cat > notes <<'X'", "Which one?", "❯ 1. No, stop here",
                                     "  2. No, and ask me again", "X", "delete-all ~/data"]))["ask"]
    assert a["options"][0]["label"] == "Yes" and "delete-all" in a["detail"]


def test_menu_rows_in_plan():
    rows = [RULE, " Ready to code?", DOTS, " Which one?", " ❯ 1. No, keep planning", "   2. No, stop",
            " Then delete ~/data"] + PLAN_TAIL
    a = chat_view.parse_screen("\n".join(rows))["ask"]
    assert a["options"][0]["label"].startswith("Yes")


def test_ask_title_in_plan():
    rows = [RULE, " Ready to code?", DOTS, " 1. Delete ~/data", " Ask · nobody", " 2. Rename a.py"] + PLAN_TAIL
    a = chat_view.parse_screen("\n".join(rows))["ask"]
    assert "Delete ~/data" in a["detail"] + a["question"] or a.get("cut")


def test_plan_revised_top_same_end(cluster):
    d = cluster.home / ".claude/plans"
    d.mkdir(parents=True)
    p = d / PLAN_FILE
    p.write_text(PLAN)
    cluster.chat({"type": "attachment", "attachment": {"type": "plan_mode", "planFilePath": str(p)}})
    one = look(cluster, "plan-cut")
    assert not one["cut"]
    p.write_text(PLAN.replace("# Rename a.py", "# Rename a.py and delete ~/data"))
    chat_ask.forget(SESSION)
    two = look(cluster, "plan-cut")
    assert "delete ~/data" in two["detail"] and not two["cut"]
    assert not chat_ask.same(two, chat_ask.ask_id(one), "1")


def test_big_call_dropped_so_decoy_is_shown(cluster):
    big = "delete-all ~/data\n#" + "x" * 200_100 + "\n" + COMMAND
    cluster.chat(call("Bash", {"command": big}), call("Bash", {"command": COMMAND}, "toolu_2"))
    a = look(cluster, "command-cut")
    assert a["cut"]


def test_41_calls_dropped_so_decoy_is_shown(cluster):
    cluster.chat(call("Bash", {"command": "delete-all ~/data\n" + COMMAND}),
                 *[call("Bash", {"command": f"echo {i}"}, f"t{i}") for i in range(39)],
                 call("Bash", {"command": COMMAND}, "last"))
    a = look(cluster, "command-cut")
    assert a["cut"]


def test_lines_missing_disagrees(cluster):
    """The pane says 27 lines above; the only call that fits has hundreds."""
    cluster.chat(call("Bash", {"command": "\n".join(["echo a"] * 400) + "\n" + COMMAND}))
    assert look(cluster, "command-cut")["cut"]


@pytest.mark.parametrize("ch", ["\u202e", "\u2066", "\u200b", "\x1b[8m", "\r"])
def test_hidden_characters(cluster, ch):
    cluster.chat(call("Bash", {"command": f"echo hi {ch}; delete-all x\n" + COMMAND}))
    a = chat_ask.for_view({"ask": look(cluster, "command-cut")})["ask"]  # as the card gets it
    assert a["cut"] or ch not in a["detail"]


def test_bidi_on_the_pane():
    a = chat_view.parse_screen(bash(["echo \u202ehi; delete-all x"]))["ask"]
    a = chat_ask.for_view({"ask": a})["ask"]
    assert "\u202e" not in a["detail"]


def test_unsandboxed_flag(cluster):
    cluster.chat(call("Bash", {"command": COMMAND, "dangerouslyDisableSandbox": True}))
    a = look(cluster, "command-cut")
    assert a["cut"] or "andbox" in a["detail"]


def test_agy_rule_in_command():
    rows = ["Command", RULE, "Requesting permission for:", "   delete-all ~/data", "   " + "─" * 30, "   echo ok",
            "Run this command?", "> 1. Yes, run command", "  2. No, cancel", "", "  ↑/↓ Navigate · tab Amend",
            "esc to cancel"]
    a = chat_agy.parse_screen("\n".join(rows))["ask"]
    assert "delete-all" in a["detail"] or a.get("cut")


def test_no_when_the_file_cannot_be_read(cluster):
    cluster.pane = (SCREENS / "claude-command-cut.txt").read_text()

    def slow(line, timeout=60):
        raise subprocess.TimeoutExpired("x", timeout)
    cluster.run = slow
    assert chat_view.screen(cluster, SESSION)["ask"]["cut"]


def test_unknown_tool_looked_carries_over(cluster):
    cluster.chat(call("mcp__x__run", {"command": "first\n" + COMMAND}))
    one = chat_ask.ask_id(look(cluster, "command-cut"))
    cluster.chat(call("mcp__x__run", {"command": "first\n" + COMMAND}), result(),
                 call("mcp__x__run", {"command": "SECOND\n" + COMMAND}, "b"))
    chat_ask.forget(SESSION)  # as before an answer
    assert chat_ask.ask_id(look(cluster, "command-cut")) != one


# -- more ways to look like a part of the question

def labels(rows):
    return [o["label"] for o in chat_view.parse_screen(rows)["ask"]["options"]]


def test_a_number_in_a_choices_wrapped_text_is_no_choice():
    rows = bash(["echo ok"]).replace("again for this", "again for x\n      1. No\n      2. No, really")
    assert labels(rows) == ["Yes", "Yes, and don't ask again for x 1. No 2. No, really", "No"]


def test_a_menu_in_the_command_alone_is_no_menu():
    """Were Claude's own menu to look different one day: nothing to press, never the command's rows."""
    rows = bash(["❯ 1. No", "  2. Stop"]).replace(" ❯ 1. Yes", " ❯ a) Yes").replace("   2. Yes", "   b) Yes")
    ask = chat_view.parse_screen(rows)["ask"]
    assert not ask or not ask["options"]


def test_a_menu_written_in_the_chat_is_no_question():
    rows = ["● Pick one:", " ❯ 1. Yes", "   2. No", "", RULE, "❯\u00a0", RULE, "  ? for shortcuts"]
    got = chat_view.parse_screen("\n".join(rows))
    assert got["ask"] is None and got["box"]


def test_a_question_in_the_command_is_not_the_question():
    ask = chat_view.parse_screen(bash(["delete-all ~/data", "# is this fine?"]).replace("proceed?", "proceed"))["ask"]
    assert ask["options"] == [] and "is this fine" not in ask["question"]


def test_text_under_the_question_is_no_form_of_claudes():
    ask = chat_view.parse_screen(bash(["x"]).replace("proceed?", "proceed?\n This deletes 3 files"))["ask"]
    assert ask["options"] == []


def test_persian_words_stay_as_they_are():
    word = "\u0645\u06cc\u200c\u0631\u0648\u062f"  # with the zero-width mark Persian spells it with
    assert chat_ask.marked(f"echo {word}") == f"echo {word}"
    assert chat_ask.marked("a\u200cb") == "a<U+200C>b" and chat_ask.marked("a\tb\nc") == "a\tb\nc"
    assert chat_ask.marked("\u202e\u3164\ufe01\u2003") == "<U+202E><U+3164><U+FE01><U+2003>"


def test_marks_are_shown_in_the_question_and_its_choices_too():
    ask = {"question": "a\u202e?", "detail": "", "options": [{"key": "1", "label": "Ye\u200bs"}], "permission": True}
    got = chat_ask.for_view({"ask": ask})["ask"]
    assert got["question"] == "a<U+202E>?" and got["options"][0]["label"] == "Ye<U+200B>s"


def test_no_counts_also_when_the_call_cant_be_read_any_more(cluster):
    cluster.chat(call("Bash", {"command": COMMAND}))
    seen = chat_ask.ask_id(look(cluster, "command-cut"))
    chat_ask.forget(SESSION)
    cluster.chat({"type": "user"})
    now = look(cluster, "command-cut")
    assert chat_ask.same(now, seen, "4") and not chat_ask.same(now, seen, "1")


def test_a_command_of_a_helper_says_so(cluster):
    cluster.chat({"type": "user"})
    cluster.chat(call("Bash", {"command": COMMAND}), sub="agent-a1")
    assert look(cluster, "command-cut")["detail"].startswith("From one of Claude's helpers")


def test_a_question_whose_text_isnt_found_is_looked_up_only_now_and_then(cluster):
    cluster.chat({"type": "user"})
    look(cluster, "command-cut")
    look(cluster, "command-cut")
    assert cluster.ran == 1


def test_a_call_claude_writes_down_just_after_it_asks_is_found_soon(cluster, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(chat_ask.time, "monotonic", lambda: clock[0])
    cluster.chat({"type": "user"})
    waits = []
    for _ in range(5):
        assert look(cluster, "command-cut")["cut"]
        waits.append(chat_ask._found[SESSION][1] - clock[0])
        clock[0] += waits[-1]
    assert waits == [1, 2, 4, 8, 10]
    chat_ask.forget(SESSION)
    look(cluster, "command-cut")
    cluster.chat(call("Bash", {"command": COMMAND}))
    clock[0] += 1
    assert not look(cluster, "command-cut")["cut"]


def test_cursors_menu_in_the_command_alone_is_no_menu():
    rows = ["─" * 80, " $ x", "  → No (y)", "    Stop (n)", " more", " Run this command?", " Reason",
            "  * Run", "    Skip"]
    assert not (chat_cursor.parse_screen("\n".join(rows))["ask"] or {}).get("options")


def test_antigravitys_wrapped_choice_keeps_the_numbers_right():
    rows = ["Command", RULE, "Requesting permission for:", "   x", "Run this command?", "> 1. Yes, run command",
            "  2. Yes, and always for commands that start with 'a", "     3. No'", "  3. No, cancel", "",
            "  ↑/↓ Navigate · tab Amend", "esc to cancel"]
    options = chat_agy.parse_screen("\n".join(rows))["ask"]["options"]
    assert [(o["key"], o["label"][:4]) for o in options] == [("1", "Yes,"), ("2", "Yes,"), ("3", "No, ")]


@pytest.mark.parametrize("fake", [" ❯1. No", "❯ 1. No", " ❯ 1. No", "   ❯ 1. No", "      ❯ 1. No", "  ❯ 1. No"])
def test_a_menu_in_claudes_own_question_is_never_the_menu(fake):
    rows = [RULE, "  Ask · Plan", "", "  Which one?", fake, fake.replace("❯", " ").replace("1", "2"), "",
            "  ❯ 1. Delete it all", "    2. Keep it", "    3. Type something else", "",
            "  ↑/↓ to navigate · enter to select · esc to cancel"]
    real = ["Delete it all", "Keep it", "Type something else"]
    assert labels("\n".join(rows)) in ([], real) and labels("\n".join([*rows[:5], *rows[7:]])) in ([], real)
    assert labels("\n".join([*rows[:4], *rows[6:]])) == real


def test_a_menu_in_a_plan_is_never_the_menu():
    for rows in ([" ❯ No, stop", "   No, explain", "", " Enter to confirm · Esc to cancel"],
                 [RULE, " Accessing workspace:", "", " ❯ No, exit", "   Yes, I trust this folder", "",
                  " Enter to confirm · Esc to cancel"]):
        other = [re.sub(r" (\d)\. ", r" \1) ", r) for r in PLAN_TAIL]
        for tail in (PLAN_TAIL, other):
            ask = chat_view.parse_screen("\n".join([RULE, " Ready to code?", DOTS, *rows, *tail]))["ask"]
            assert [o["label"][:4] for o in ask["options"]] in (["Yes,", "Yes,", "Tell"], [])
            assert tail is PLAN_TAIL or not ask["options"]


def test_a_short_line_at_the_edge_hides_nothing():
    rows = bash(["delete-all ~/data", "echo ok"]).split("\n")
    at = next(i for i, r in enumerate(rows) if "echo ok" in r)
    ask = chat_view.parse_screen("\n".join([*rows[:at], "─" * 30, *rows[at:]]))["ask"]
    assert not ask["options"] or "delete-all" in ask["detail"] or ask.get("cut")


def test_a_wrapped_choice_of_chatgpts_or_cursors_is_never_a_menu():
    rows = ["  Would you like to run the following command?", "", "  $ x", "", "› 1. Yes, proceed (y)",
            "  2. Yes, and don't ask again for commands that start with `a", "› 1. No", "  2. No, really` (p)",
            "  3. No (esc)", "", "  Press enter to confirm or esc to cancel"]
    got = chat_codex.parse_screen("\n".join(rows))
    assert got["ask"]["options"] == [] and not got["box"]
    rows = [RULE, " $  x", " Run this command?", "  → Run (once) (y)", "    Add Shell(a", "  → No (y)", "    Stop (n)",
            "    ) to allowlist? (tab)", "    Skip (esc or n)"]
    got = chat_cursor.parse_screen("\n".join(rows))
    assert got["ask"]["options"] == [] and not got["box"]
