"""What a question on Claude's screen says, whole (agents/chat_ask.py). Claude 2.1.355 draws only the end of a long
command, edit or plan, with "↑ 27 more lines" under its choices: the Chat view showed the last rows of it as if they
were all of it, so a command was approved whose first lines nobody saw. Screens captured from a real Claude Code, paths
made up."""

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from hpc_hub.agents import chat_agy, chat_ask, chat_codex, chat_cursor, chat_view

SCREENS = Path(__file__).parent / "screens"
SID = "3f2a9c1e-0000-4000-8000-000000000001"
SESSION = f"hpchub-claude-1700001-{SID[:8]}"
COMMAND = "\n".join(["cat > run.sh <<'EOF'", "#!/bin/bash", "echo ZZFIRST"] + [f"echo step {i}" for i in range(1, 32)]
                    + ["EOF", "chmod +x run.sh"])


def screen(name: str) -> dict:
    return chat_view.parse_screen((SCREENS / f"claude-{name}.txt").read_text())


class Cluster:
    """The cluster, played by this computer with a home of its own: real files, the real script."""

    def __init__(self, home):
        self.home, self.pane, self.ran = home, "", 0

    def run(self, line, timeout=60):
        self.ran += 1
        return subprocess.run(["sh", "-c", line], capture_output=True, text=True,
                              env={**os.environ, "HOME": str(self.home)}, timeout=30)

    def on_login(self, line, timeout=20):
        return subprocess.CompletedProcess(line, 0, self.pane, "")

    def chat(self, *lines, sid=SID, sub="") -> Path:
        folder = self.home / ".claude/projects/-home-jdoe-proj" / (f"{sid}/subagents" if sub else "")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{sub or sid}.jsonl"
        path.write_text("".join(json.dumps(x) + "\n" for x in lines))
        return path


@pytest.fixture
def cluster(tmp_path):
    chat_ask.forget(SESSION)
    yield Cluster(tmp_path)
    chat_ask.forget(SESSION)


def call(name, given, uid="toolu_1"):
    use = {"type": "tool_use", "id": uid, "name": name, "input": given}
    return {"type": "assistant", "message": {"content": [use]}}


def result(uid="toolu_1"):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": uid, "content": "ok"}]}}


def look(cluster, name):
    cluster.pane = (SCREENS / f"claude-{name}.txt").read_text()
    return chat_view.screen(cluster, SESSION)["ask"]


@pytest.mark.parametrize("name, lines", [("command-cut", 27), ("edit-cut", 68), ("write-cut", 20), ("plan-cut", 5)])
def test_a_question_whose_start_is_not_on_the_pane_says_how_many_lines_are_missing(name, lines):
    ask = screen(name)["ask"]
    assert ask["cut"] == lines and ask["permission"]


def test_a_question_that_is_whole_on_the_pane_is_not_cut():
    for name in ("write", "ask", "pick-several", "write-in", "send-answers", "trust", "theme", "model"):
        assert "cut" not in screen(name)["ask"], name


def test_the_whole_command_comes_from_claudes_file(cluster):
    cluster.chat(call("Bash", {"command": COMMAND, "description": "Write run.sh"}))
    ask = look(cluster, "command-cut")
    assert not ask["cut"] and COMMAND in ask["detail"] and "Write run.sh" in ask["detail"]


def test_the_whole_edit_file_and_plan_come_too(cluster):
    old = "\n".join(f"row {i}" for i in range(10, 46))
    new = "\n".join(f"row {i} NEW" for i in range(10, 46))
    cluster.chat(call("Edit", {"file_path": "/home/jdoe/proj/long.txt", "old_string": old, "new_string": new}))
    ask = look(cluster, "edit-cut")
    assert not ask["cut"] and "-row 10\n" in ask["detail"] and "+row 10 NEW" in ask["detail"]
    assert "/home/jdoe/proj/long.txt" in ask["detail"]
    chat_ask.forget(SESSION)
    content = "\n".join(f"line {i}" for i in range(1, 31)) + "\n"
    cluster.chat(call("Write", {"file_path": "/home/jdoe/proj/hello2.txt", "content": content}))
    ask = look(cluster, "write-cut")
    assert not ask["cut"] and "line 1\nline 2\n" in ask["detail"]


PLAN = """# Rename a.py

## Context
You asked to rename `a.py` to `b.py`. I have not explored the project, as you instructed.

## Plan
1. Rename `a.py` to `b.py` with `git mv` (plain `mv` if untracked), without overwriting an existing `b.py`.
2. Update imports and references from `a` to `b`.
3. Verify that `a.py` is gone, `b.py` exists and no old references remain.
"""
PLAN_FILE = "plan-of-3f2a9c1e-c1de-4d70-9bd1-bea42e673aa9-5d48-434f-997d-fa9eb63a3af0.md"


def test_a_plan_is_read_from_its_file_as_claude_writes_its_call_only_once_answered(cluster):
    (cluster.home / ".claude/plans").mkdir(parents=True)
    path = cluster.home / ".claude/plans" / PLAN_FILE
    path.write_text(PLAN)
    cluster.chat({"type": "attachment", "attachment": {"type": "plan_mode", "planFilePath": str(path)}})
    ask = look(cluster, "plan-cut")
    assert not ask["cut"] and "# Rename a.py" in ask["detail"] and "3. Verify that" in ask["detail"]
    path.write_text(PLAN + "4. Delete everything else.\n")  # not the plan on the screen (any more)
    chat_ask.forget(SESSION)
    assert look(cluster, "plan-cut")["cut"] == 5


def test_a_plan_file_outside_claudes_plans_is_not_read(cluster):
    path = cluster.home / PLAN_FILE
    path.write_text(PLAN)
    cluster.chat({"type": "attachment", "attachment": {"type": "plan_mode", "planFilePath": str(path)}})
    assert look(cluster, "plan-cut")["cut"] == 5


def test_a_helpers_command_is_found_in_its_own_file(cluster):
    cluster.chat({"type": "user", "message": {"content": "go"}})
    cluster.chat(call("Bash", {"command": COMMAND}), sub="agent-a1")
    assert COMMAND in look(cluster, "command-cut")["detail"]


OTHER = COMMAND.replace("ZZFIRST", "another start")


@pytest.mark.parametrize("lines", [
    [],  # nothing waits
    [call("Bash", {"command": COMMAND}), result()],  # it ran already: another one is asked about
    [call("Bash", {"command": COMMAND}), {"type": "call-started", "toolUseId": "toolu_1"}],  # allowed, and running
    [call("Bash", {"command": COMMAND + "\necho more"})],  # its end is not what the pane shows
    [call("Bash", {"command": COMMAND}), call("Bash", {"command": OTHER}, "toolu_2")],  # both end that way: which one?
    [call("mcp__x__run", {"command": COMMAND})],  # a tool whose box isn't known
], ids=["none", "answered", "running", "other-end", "two", "unknown-tool"])
def test_text_that_may_not_be_what_is_asked_is_never_shown_as_it(cluster, lines):
    cluster.chat({"type": "user"}, *lines)
    ask = look(cluster, "command-cut")
    assert ask["cut"] == 27 and "ZZFIRST" not in ask["detail"] and "echo step 31" in ask["detail"]


def test_the_file_is_read_again_only_now_and_then_and_before_an_answer(cluster):
    cluster.chat(call("Bash", {"command": COMMAND}))
    look(cluster, "command-cut")
    look(cluster, "command-cut")
    assert cluster.ran == 1
    cluster.chat(call("Bash", {"command": OTHER}, "toolu_2"))  # the next one ends the same way
    first = chat_ask.ask_id(look(cluster, "command-cut"))
    chat_ask.forget(SESSION)
    again = look(cluster, "command-cut")
    assert "another start" in again["detail"] and chat_ask.ask_id(again) != first


def test_the_details_are_the_questions_own_not_the_chat_above_it():
    assert screen("write-in")["ask"]["detail"] == ""
    assert screen("write-in")["ask"]["question"] == "Which city?"
    detail = screen("ask")["ask"]["detail"]
    assert detail.startswith("Bash command") and "⎿" not in detail


def test_a_line_drawn_in_a_command_does_not_hide_what_is_above_it():
    rows = (SCREENS / "claude-write.txt").read_text()
    plain = chat_view.TERMINAL_CODES.sub("", rows).replace("  1 a", "  1 first\n" + " " + "─" * 80 + "\n  1 a")
    assert "first" in chat_view.parse_screen(plain)["ask"]["detail"]


# -- questions where several may be picked, and answers in your own words

def test_several_may_be_picked_and_submit_is_a_choice_of_its_own():
    ask = screen("pick-several")["ask"]
    assert [(o["label"].split()[0], o.get("checked")) for o in ask["options"]] == [
        ("Apple", True), ("Pear", False), ("Plum", False), ("Type", False), ("Submit", None)]
    assert ask["options"][4]["key"] == "move:+4" and ask["options"][3]["type"]
    ask = screen("pick-several-next")["ask"]
    assert ask["question"] == "Which fruits?" and ask["options"][-1] == {
        "key": "move:+5", "label": "Next", "done": True}
    assert ask["options"][4]["label"] == "Type something else"  # Next is not part of it


def test_the_page_that_sends_the_answers_shows_them():
    ask = screen("send-answers")["ask"]
    assert ask["question"] == "Send these answers?" and ask["detail"] == "Colour:  Green\nFruits:  Apple, Plum"
    assert [o["label"] for o in ask["options"]] == ["Submit answers", "Cancel"]


def test_the_choice_for_your_own_words_is_told_apart():
    ask = screen("write-in")["ask"]
    assert [bool(o.get("type")) for o in ask["options"]] == [False, False, True] and ask["marked"] == 2
    plan = screen("plan-cut")["ask"]["options"]
    assert plan[2] == {"key": "3", "label": "Tell Claude what to change", "type": True}


# -- the mode

@pytest.mark.parametrize("name", ["write", "ask", "command-cut", "plan-cut"])
def test_a_question_is_not_read_as_a_mode(name):
    """"Yes, and switch to accept edits" showed as Edits while Claude asked for each edit."""
    assert screen(name)["mode"] == ""


def test_a_notice_in_the_modes_place_gives_no_mode():
    assert screen("notice")["mode"] == "" and screen("notice")["box"]  # that Claude was in Auto


def test_claudes_transcript_over_the_chat_is_left_to_the_terminal():
    got = screen("transcript")
    assert got["ask"]["menu"] and got["ask"]["options"] == [] and not got["box"]


# -- which question it is

def test_an_id_stays_while_the_mark_moves_and_changes_with_anything_asked():
    raw = (SCREENS / "claude-write.txt").read_text()
    one = chat_ask.ask_id(chat_view.parse_screen(raw)["ask"])
    plain = chat_view.TERMINAL_CODES.sub("", raw)
    moved = plain.replace("❯ 1. Yes", "  1. Yes").replace("   3. No", " ❯ 3. No")
    assert chat_ask.ask_id(chat_view.parse_screen(moved)["ask"]) == one
    assert chat_ask.ask_id(chat_view.parse_screen(plain.replace("  2 b", "  2 x"))["ask"]) != one


def test_checking_a_box_is_the_same_question_but_submit_is_for_what_was_seen():
    ask = screen("pick-several")["ask"]
    none = {**ask, "options": [{**o, **({"checked": False} if "checked" in o else {})} for o in ask["options"]]}
    seen = chat_ask.ask_id(none)
    assert chat_ask.same(ask, seen, "2") and not chat_ask.same(ask, seen, "move:+4")
    assert chat_ask.same(ask, chat_ask.ask_id(ask), "move:+4")


def test_the_app_gets_the_id_and_not_the_rows():
    got = chat_ask.for_view(screen("command-cut"))
    assert got["ask"]["id"] and got["ask"]["cut"] == 27 and "at" not in got
    assert [bool(o.get("look")) for o in got["ask"]["options"]] == [True, True, True, False]  # No never waits
    assert not {"rows", "body", "under", "planFile", "marked", "call"} & set(got["ask"])


# -- the other agents: the same fixed windows

LONG = [f"echo step {i}" for i in range(1, 31)]


def test_chatgpts_long_command_is_shown_whole_or_said_to_be_cut():
    end = ["", "› 1. Yes, proceed (y)", "  2. No (esc)", "", "  Press enter to confirm or esc to cancel"]
    rows = ["  Would you like to run the following command?", "", "  $ echo first"] + ["    " + x for x in LONG] + end
    ask = chat_codex.parse_screen("\n".join(["• I'll write it.", ""] + rows))["ask"]
    assert ask["question"] == "Would you like to run the following command?" and ask["permission"]
    assert "$ echo first" in ask["detail"] and "echo step 30" in ask["detail"] and "cut" not in ask
    ask = chat_codex.parse_screen("\n".join(rows[3:]))["ask"]  # it starts above the pane
    assert ask["cut"] == -1 and ask["permission"]


def test_cursors_long_command_is_shown_whole_or_said_to_be_cut():
    end = [" Run this command?", "  → Run (once) (y)", "    Skip (esc or n)"]
    rows = ["─" * 80, " $  echo first"] + ["    " + x for x in LONG] + end
    ask = chat_cursor.parse_screen("\n".join(rows))["ask"]
    assert "echo first" in ask["detail"] and "echo step 30" in ask["detail"] and "cut" not in ask
    assert chat_cursor.parse_screen("\n".join(rows[2:]))["ask"]["cut"] == -1


def test_antigravitys_long_command_is_shown_whole_or_said_to_be_cut():
    end = ["Run this command?", "> 1. Yes, run command", "  2. No, cancel", "", "  ↑/↓ Navigate · tab Amend",
           "esc to cancel"]
    rows = ["─" * 80, "Requesting permission for:", "   echo first"] + ["   " + x for x in LONG]
    ask = chat_agy.parse_screen("\n".join(rows + end))["ask"]
    assert "echo first" in ask["detail"] and "echo step 30" in ask["detail"] and "cut" not in ask
    assert chat_agy.parse_screen("\n".join(rows[2:] + end))["ask"]["cut"] == -1
    assert chat_agy.parse_screen("\n".join(rows[:3] + ["   … +30 lines"] + end))["ask"]["cut"] == -1


def test_the_script_for_the_cluster_takes_no_code_from_the_folder_it_runs_in():
    assert shlex.split(chat_ask.calls_command("3f2a9c1e"))[:3] == ["python3", "-I", "-c"]
