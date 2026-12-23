"""The Chat view's reading (agents/chat_view.py): Claude's conversation file, a piece at a time, and what waits on
you from the screen. A made-up home and chat; the reader runs in bash as it would on the cluster."""

import base64
import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from hpc_hub.agents import chat_ask, chat_view
from hpc_hub.core.text import t

SID = "3f2a9c1e-0000-4000-8000-000000000001"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the reader runs on the cluster's Linux")


def line(**d) -> str:
    return json.dumps(d) + "\n"


USER = line(type="user", uuid="u1", cwd="/home/jdoe/proj", message={"role": "user", "content": "Why did k=80 fail?"})
TOOL = line(type="assistant", uuid="a1", message={"role": "assistant", "content": [
    {"type": "text", "text": "I'll look at the log."},
    {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"file_path": "/home/jdoe/proj/logs/run.out"}}]})
RESULT = line(type="user", uuid="u2", message={"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "toolu_1", "content": "slurmstepd: error: oom_kill"}]})


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / ".claude" / "projects" / "-home-jdoe-proj"
    folder.mkdir(parents=True)
    return tmp_path, folder


def run(home, **args) -> dict:
    cmd = chat_view.read_command(args.pop("tag", SID[:8]), **args)
    out = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, env={**os.environ, "HOME": str(home)})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_the_tab_name_says_which_chat():
    assert chat_view.tag_of("hpchub-claude-1606417-3f2a9c1e") == "3f2a9c1e"
    assert chat_view.tag_of("hpchub-claude-3f2a9c1e") == "3f2a9c1e"
    assert chat_view.tag_of("hpchub-claude-123-142233") == ""  # started before HPC Hub chose the id
    assert chat_view.tag_of("hpchub-codex-123-3f2a9c1e") == ""


def test_it_reads_on_from_where_it_stopped_and_waits_for_a_whole_line(home):
    h, folder = home
    chat = folder / f"{SID}.jsonl"
    chat.write_text(USER + TOOL)
    first = run(h)
    assert first["file"] == f"~/.claude/projects/-home-jdoe-proj/{SID}.jsonl" and not first["trimmed"]
    assert [d["uuid"] for d in first["lines"]] == ["u1", "a1"]
    with open(chat, "a") as f:
        f.write(RESULT[:30])  # Claude is still writing this line
    assert run(h, file=first["file"], offset=first["offset"])["lines"] == []
    with open(chat, "a") as f:
        f.write(RESULT[30:])
    nxt = run(h, file=first["file"], offset=first["offset"])
    assert [d["uuid"] for d in nxt["lines"]] == ["u2"] and nxt["offset"] == chat.stat().st_size


def test_a_long_chat_shows_its_end_first(home, monkeypatch):
    h, folder = home
    monkeypatch.setattr(chat_view, "READ_MAX", 2000)
    (folder / f"{SID}.jsonl").write_text("".join(line(type="user", uuid=f"u{i}", message={"content": "x" * 60})
                                                 for i in range(100)))
    got = run(h)
    assert got["trimmed"] and got["lines"][-1]["uuid"] == "u99" and len(got["lines"]) < 100
    assert all(d["uuid"].startswith("u") for d in got["lines"])  # whole lines only


def test_huge_strings_are_cut(home, monkeypatch):
    h, folder = home
    monkeypatch.setattr(chat_view, "STRING_MAX", 50)
    (folder / f"{SID}.jsonl").write_text(line(type="user", uuid="u1", message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": [{"type": "text", "text": "y" * 500}]}]},
        toolUseResult={"text": "y" * 500, "command": "y" * 500}))
    got = run(h)["lines"][0]
    for text in (got["message"]["content"][0]["content"][0]["text"], got["toolUseResult"]["text"],
                 got["toolUseResult"]["command"]):
        assert text == "y" * 50 + "\n[450 more characters]"


def test_what_you_and_claude_say_is_never_cut(home):
    """2026-12-22: a long answer ended in "[N more characters]", so did what Copy gave, and a long message of yours
    stood there twice: cut, and whole as "Sending…"."""
    h, folder = home
    long = "".join(f"line {i} of a pasted log\n" for i in range(4000)) + "the end"
    assert len(long) > 5 * chat_view.STRING_MAX
    call = {"command": f"cat > a.txt <<E\n{long}", "description": "Write it"}
    (folder / f"{SID}.jsonl").write_text(
        line(type="user", uuid="u1", message={"role": "user", "content": long})
        + line(type="user", uuid="u2", message={"role": "user", "content": [{"type": "text", "text": long + " 2"}]})
        + line(type="user", uuid="u3", message={"role": "user", "content":
               f'<pasted_content id="b253">\n{long} 3\n</pasted_content id="b253">'})
        + line(type="attachment", uuid="u4", attachment={"type": "queued_command", "prompt": long + "!"})
        + line(type="assistant", uuid="a1", message={"role": "assistant", "content": [
            {"type": "text", "text": long}, {"type": "tool_use", "id": "t1", "name": "Bash", "input": call},
            {"type": "tool_use", "id": "t2", "name": "ExitPlanMode", "input": {"plan": long}}]}))
    got = chat_view.events(run(h)["lines"])
    assert [e["text"] for e in got if e["kind"] in ("user", "text")] == [
        long, long + " 2", long + " 3", long + "!", long]
    assert [e["input"] for e in got if e["kind"] == "tool"] == [call, {"plan": long}]


PICTURE = line(type="user", uuid="u2", message={"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "toolu_1", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 1000}}]}]})
LATER = line(type="assistant", uuid="a2", message={"role": "assistant", "content": [{"type": "text", "text": "Done."}]})


def read_all(h, chat: Path) -> list[str]:
    """Every line, as the view reads them look after look from the start, until it reaches the end."""
    got, ids = run(h, offset=0), []
    while True:
        ids += [d["uuid"] for d in got["lines"]]
        if got["offset"] >= chat.stat().st_size:
            return ids
        got = run(h, file=got["file"], offset=got["offset"])


def test_a_line_longer_than_one_read_is_read_on_to_its_end(home, monkeypatch):
    # 2026-12-15: the chat stood still for an hour at "Read motivation_7.png": the picture's line was longer than
    # READ_MAX, so no read ended after it, and the offset never moved
    h, folder = home
    monkeypatch.setattr(chat_view, "READ_MAX", 300)
    monkeypatch.setattr(chat_view, "STRING_MAX", 50)
    chat = folder / f"{SID}.jsonl"
    chat.write_text(USER + TOOL + PICTURE + LATER)
    assert read_all(h, chat) == ["u1", "a1", "u2", "a2"]


def test_a_first_read_takes_as_much_of_the_end_as_read_asks(home, monkeypatch):
    h, folder = home
    monkeypatch.setattr(chat_view, "READ_MAX", 300)
    monkeypatch.setattr(chat_view, "STRING_MAX", 50)
    chat = folder / f"{SID}.jsonl"
    chat.write_text(USER + TOOL + PICTURE + LATER)
    got = run(h)
    assert [d["uuid"] for d in got["lines"]] == ["a2"] and got["trimmed"]
    got = run(h, first=len(TOOL + PICTURE + LATER) + 10)  # begins inside USER's line: from TOOL's on
    assert [d["uuid"] for d in got["lines"]] == ["a1", "u2", "a2"] and got["trimmed"]
    got = run(h, first=len(PICTURE + LATER) + 10)  # begins inside TOOL's line: from the picture's on
    assert [d["uuid"] for d in got["lines"]] == ["u2", "a2"] and got["trimmed"]
    got = run(h, first=5000)
    assert [d["uuid"] for d in got["lines"]] == ["u1", "a1", "u2", "a2"] and not got["trimmed"]


def test_the_piece_before_a_byte_ends_where_the_view_begins(home, monkeypatch):
    h, folder = home
    monkeypatch.setattr(chat_view, "READ_MAX", 300)
    monkeypatch.setattr(chat_view, "STRING_MAX", 50)
    chat = folder / f"{SID}.jsonl"
    chat.write_text(USER + TOOL + PICTURE + LATER)
    f = f"~/.claude/projects/-home-jdoe-proj/{SID}.jsonl"
    at = len(USER + TOOL + PICTURE)  # where LATER, the view's earliest line, begins
    got = run(h, file=f, before=at)  # 300 bytes back is inside the picture: no whole line, and no further
    assert got["lines"] == [] and got["start"] == at and got["trimmed"]
    got = run(h, file=f, before=at, first=len(TOOL + PICTURE) + 10)
    assert [d["uuid"] for d in got["lines"]] == ["a1", "u2"] and got["start"] == len(USER) and got["trimmed"]
    got = run(h, file=f, before=at, first=5000)
    assert [d["uuid"] for d in got["lines"]] == ["u1", "a1", "u2"] and got["start"] == 0 and not got["trimmed"]


def test_a_line_longer_than_line_max_is_left_out_whole(home, monkeypatch):
    h, folder = home
    monkeypatch.setattr(chat_view, "READ_MAX", 300)
    monkeypatch.setattr(chat_view, "LINE_MAX", 600)
    chat = folder / f"{SID}.jsonl"
    chat.write_text(USER + TOOL + PICTURE + LATER)
    assert read_all(h, chat) == ["u1", "a1", "a2"]
    chat.write_text(USER + TOOL + PICTURE[:-1])  # the long line is still being written: wait for its end
    got = run(h, offset=0)
    while got["lines"]:
        got = run(h, file=got["file"], offset=got["offset"])
    assert got["offset"] == len(USER + TOOL)


def run_shorter(home, more: int, **args) -> subprocess.CompletedProcess:
    """The reader, with the file holding `more` bytes less than its size said (it shrank, or was written anew, between
    the two): a read that comes back empty must end the reading, not spin on the login node."""
    python, _, _, script, *argv = shlex.split(chat_view.read_command(SID[:8], **args))
    lie = f"import os, sys; g = os.path.getsize; os.path.getsize = lambda p: g(p) + {more}; exec(sys.argv.pop(1))"
    return subprocess.run([python, "-c", lie, script, *argv], capture_output=True, text=True, timeout=10,
                          env={**os.environ, "HOME": str(home)})


@pytest.mark.parametrize("line_max", [3000, 600])  # read on to a line's end; and left out, as longer than LINE_MAX
def test_a_file_shorter_than_its_size_ends_the_read(home, monkeypatch, line_max):
    h, folder = home
    monkeypatch.setattr(chat_view, "READ_MAX", 300)
    monkeypatch.setattr(chat_view, "LINE_MAX", line_max)
    chat = folder / f"{SID}.jsonl"
    chat.write_text(USER + TOOL + PICTURE[:-1])  # the long line, not ended
    f = f"~/.claude/projects/-home-jdoe-proj/{SID}.jsonl"
    out = run_shorter(h, 5000, file=f, offset=len(USER + TOOL))
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["lines"] == [] and got["offset"] == len(USER + TOOL)  # it waits for the line's end, as before


def test_after_clear_it_follows_the_newer_chat_in_the_folder(home):
    h, folder = home
    (folder / f"{SID}.jsonl").write_text(USER)
    other = folder / "9b9b9b9b-0000-4000-8000-000000000002.jsonl"
    begun = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    other.write_text(json.dumps({**json.loads(TOOL), "timestamp": begun}) + "\n")
    got = run(h, file=f"~/.claude/projects/-home-jdoe-proj/{SID}.jsonl", offset=10, ago=30)
    assert got["file"].endswith(other.name) and [d["uuid"] for d in got["lines"]] == ["a1"]


def test_only_claudes_own_chat_files(home):
    h, _ = home
    (h / "secret.jsonl").write_text(USER)
    assert run(h, file="~/secret.jsonl", tag="") == {"waiting": True}
    assert run(h, file="~/.claude/projects/../../secret.jsonl", tag="") == {"waiting": True}
    assert run(h, tag="deadbeef") == {"waiting": True}  # Claude hasn't written it yet


def test_the_view_gets_messages_tools_and_results():
    lines = [json.loads(x) for x in (USER, TOOL, RESULT)] + [
        {"type": "user", "uuid": "m", "isMeta": True, "message": {"content": "<system-reminder>x</system-reminder>"}},
        {"type": "user", "uuid": "c", "message": {"content": "<command-name>/model</command-name>\n"
                                                             "<command-args>opus</command-args>"}},
        {"type": "user", "uuid": "o", "message": {"content": "<local-command-stdout>Set model to \x1b[1mOpus\x1b[22m"
                                                             "</local-command-stdout>"}},
        {"type": "assistant", "uuid": "t", "message": {"content": [{"type": "thinking", "thinking": "hmm"}]}},
        {"type": "system", "uuid": "s", "subtype": "compact_boundary"},
    ]
    got = chat_view.events(lines)
    assert [(e["kind"], e.get("text", e.get("name"))) for e in got] == [
        ("user", "Why did k=80 fail?"), ("text", "I'll look at the log."), ("tool", "Read"),
        ("result", "slurmstepd: error: oom_kill"), ("command", "/model opus"), ("note", "Set model to Opus"),
        ("note", "The conversation was compacted")]
    tool = got[2]
    assert tool["id"] == "toolu_1" and got[3]["tool"] == "toolu_1" and not got[3]["error"]


PERMISSION = "\n".join([
    "● Bash(sbatch job.sh)", "  ⎿  Running…", "", "─" * 60, " Bash command", " Submit the resized job", "╌" * 60,
    " │ sbatch job.sh", "╌" * 60, " Do you want to proceed?", " ❯ 1. Yes",
    "   2. Yes, and don't ask again for sbatch commands in", "      /home/jdoe/proj",
    "   3. No, and tell Claude what to do differently (esc)", "", " Esc to cancel · Tab to amend", ""])


def test_claudes_own_sign_in_error_is_marked_never_a_reply_with_its_words():
    def said(text, **more):
        return {"type": "assistant", "uuid": "a1", **more, "message": {"content": [{"type": "text", "text": text}]}}
    words = "Login expired · Please run /login"
    failed = {"isApiErrorMessage": True, "error": "authentication_failed"}
    assert chat_view.events([said(words, **failed)]) == [
        {"kind": "text", "id": "a1-0", "text": words, "signIn": True, "line": "a1"}]
    for more in ({}, {"isApiErrorMessage": True, "error": "rate_limit"}, {"isApiErrorMessage": True},
                 {"error": "authentication_failed"}):
        assert chat_view.events([said(words, **more)]) == [
            {"kind": "text", "id": "a1-0", "text": words, "line": "a1"}], more


def test_a_permission_question_is_read_with_its_own_choices():
    got = chat_view.parse_screen(PERMISSION)
    ask = got["ask"]
    assert ask["question"] == "Do you want to proceed?" and ask["permission"]
    assert [o["key"] for o in ask["options"]] == ["1", "2", "3"]
    assert ask["options"][0]["label"] == "Yes" and ask["options"][2]["label"].startswith("No, and tell Claude")
    assert ask["options"][1]["label"] == "Yes, and don't ask again for sbatch commands in /home/jdoe/proj"
    assert "sbatch job.sh" in ask["detail"]
    assert not got["busy"]


def test_working_and_the_mode_come_from_the_footer():
    line = "─" * 60
    working = f"● Reading files…\n\n{line}\n> \n{line}\n  ⏵⏵ accept edits on (shift+tab to cycle) · esc to interrupt\n"
    got = chat_view.parse_screen(working)
    at = got.pop("at")
    assert set(at) == {"box", "foot", "busy", "rows", "high"} and at["high"] == 1
    assert got == {"busy": True, "background": False, "mode": "edits", "ask": None, "ready": True, "box": True,
                   "draft": "", "agents": []}
    assert chat_view.parse_screen("> \n  ⏸ plan mode on (shift+tab to cycle)\n")["mode"] == "plan"
    assert chat_view.parse_screen("> \n  ? for shortcuts\n")["mode"] == "ask"
    # a numbered list in Claude's answer is not a menu: nothing is marked as picked
    assert chat_view.parse_screen("Steps:\n1. Build\n2. Test\n\n> \n")["ask"] is None


@pytest.mark.parametrize("wide", [32, 100])
def test_the_box_shows_while_claude_goes_through_what_you_sent(wide):
    """Up in an empty box brings back an earlier message; the edge over it says which."""
    at, line = "─── History 4/6 ", "─" * wide
    got = chat_view.parse_screen(f"● Done.\n\n{at.ljust(wide, '─')}\n❯\u00a0run it again\n{line}\n  ? for shortcuts\n")
    assert got["box"] and got["ready"] and got["draft"] == "run it again"
    # not as wide as the lower edge, or in other words: something Claude wrote
    for top in (at.ljust(wide - 1, "─"), "─── History ".ljust(wide, "─"), "─── Results 4/6 ".ljust(wide, "─")):
        assert not chat_view.parse_screen(f"● Done.\n\n{top}\n❯\u00a0run it again\n{line}\n  ? for shortcuts\n")["box"]


def test_only_known_keys_are_sent():
    assert chat_view.key_command("hpchub-claude-1-3f2a9c1e", "2", "n0042").endswith(
        "&& tmux send-keys -t hpchub-claude-1-3f2a9c1e: 2'")
    assert "BTab" in chat_view.key_command("s", "mode")
    with pytest.raises(ValueError):
        chat_view.key_command("s", "C-c")


# -- screens captured from a real Claude Code (v2.1), paths made up ----------------------------------------

SCREENS = Path(__file__).parent / "screens"


def test_a_real_permission_question_with_its_four_choices():
    r = chat_view.parse_screen((SCREENS / "claude-ask.txt").read_text())
    ask = r["ask"]
    assert ask["question"] == "Do you want to proceed?" and ask["permission"]
    assert [o["key"] for o in ask["options"]] == ["1", "2", "3", "4"]
    assert ask["options"][0]["label"] == "Yes" and ask["options"][3]["label"] == "No"
    assert ask["options"][1]["label"].endswith("from this project")  # a choice that wraps stays one choice
    assert "printf 'hi" in ask["detail"] and "╌" not in ask["detail"]  # the command, not the dividers
    assert r["mode"] == "" and not r["busy"]  # a question hides the row that names the mode


def test_a_real_auto_mode_footer():
    r = chat_view.parse_screen((SCREENS / "claude-auto.txt").read_text())
    assert r["mode"] == "auto" and r["ask"] is None  # your own message echoed with ❯ is no menu


def test_a_real_menu_without_numbers_is_answered_with_arrows():
    r = chat_view.parse_screen((SCREENS / "claude-trust.txt").read_text())
    ask = r["ask"]
    assert ask is not None and "trust" in ask["question"]
    assert ask["options"] == [{"key": "move:+0", "label": "No, exit"},
                              {"key": "move:+1", "label": "Yes, I trust this folder"}]
    assert chat_view.key_command("hpchub-claude-1-3f2a9c1e", "move:+1").endswith("Down Enter")
    assert chat_view.key_command("hpchub-claude-1-3f2a9c1e", "move:+0").endswith(" Enter")
    with pytest.raises(ValueError):
        chat_view.key_command("hpchub-claude-1-3f2a9c1e", "move:+12; rm")


def test_a_real_model_switch_asks_first():
    ask = chat_view.parse_screen((SCREENS / "claude-model.txt").read_text())["ask"]
    assert ask["question"] == "Switch model?" and not ask["permission"]
    assert [o["label"] for o in ask["options"]] == ["Yes, switch to Sonnet 5.5", "No, go back"]


# 2026-11-19 reports (Windows, Wulver): switching to auto or another mode always failed with "Claude didn't offer
# that mode". The pane had empty rows under Claude's footer (a Claude that draws from the top, a short
# conversation), so the mode was read from blank rows and was always "ask".
def drawn_from_top(name: str, blank_rows: int, blank: str = "") -> str:
    rows = [ln for ln in (SCREENS / name).read_text().splitlines() if ln.strip()]
    return "\n".join(rows + [blank] * blank_rows) + "\n"


@pytest.mark.parametrize("blank_rows", [1, 6, 25, 60])
def test_the_footer_above_empty_rows_still_gives_the_mode(blank_rows):
    assert chat_view.parse_screen(drawn_from_top("claude-auto.txt", blank_rows))["mode"] == "auto"


def test_rows_of_spaces_under_the_footer_are_empty_too():
    assert chat_view.parse_screen(drawn_from_top("claude-auto.txt", 30, " " * 150))["mode"] == "auto"


@pytest.mark.parametrize("footer, mode", [
    ("  ⏵⏵ accept edits on (shift+tab to cycle)", "edits"),
    ("  ⏸ plan mode on (shift+tab to cycle)", "plan"),
    ("  ⏸ manual mode on · ? for shortcuts", "ask"),
    ("  ? for shortcuts", "ask"),
])
def test_each_mode_reads_with_empty_rows_below(footer, mode):
    screen = "\n".join(["╭───╮", "│ > hello │", "╰───╯", "─" * 80, "❯ ", "─" * 80, footer] + [""] * 30)
    assert chat_view.parse_screen(screen)["mode"] == mode


def test_a_menu_above_empty_rows_is_still_found():
    r = chat_view.parse_screen(drawn_from_top("claude-ask.txt", 40))
    assert r["ask"] is not None and len(r["ask"]["options"]) == 4



# 2026-11-20 report: the mode is read only from the status line under the input box; the answer above may name a
# mode ("switch to plan mode first") without being it.
def test_an_answer_that_names_a_mode_does_not_change_it():
    rows = [ln for ln in (SCREENS / "claude-auto.txt").read_text().splitlines()]
    edges = [i for i, ln in enumerate(rows) if chat_view.EDGE.match(ln)]
    rows.insert(edges[-2], "Tip: use plan mode or accept edits on for this.")  # just above the input box
    assert chat_view.parse_screen("\n".join(rows))["mode"] == "auto"


def test_a_real_screen_with_its_input_box_is_ready():
    r = chat_view.parse_screen((SCREENS / "claude-auto.txt").read_text())
    assert r["ready"] is True


def test_claude_still_starting_is_not_ready():
    starting = "\n".join(["╭──────────────────────────────╮", "│ ✻ Welcome to Claude Code!     │",
                          "╰──────────────────────────────╯", "", "  Loading…"] + [""] * 20)
    assert chat_view.parse_screen(starting)["ready"] is False


def test_an_older_claude_with_a_rounded_input_box_reads_its_mode():
    box = ["╭" + "─" * 60 + "╮", "│ >" + " " * 58 + "│", "╰" + "─" * 60 + "╯"]
    screen = "\n".join(["answer text", *box, "  ⏸ plan mode on (shift+tab to cycle)"])
    r = chat_view.parse_screen(screen)
    assert (r["mode"], r["ready"]) == ("plan", True)


# 2026-11-30 report: a hook (an authenticator lock) refused a message three times; the chat showed only the text in
# Claude's box, because Claude writes the refusal only as a system line
HOOK_LINE = {"type": "system", "subtype": "informational", "level": "warning", "uuid": "s1",
             "content": "UserPromptSubmit operation blocked by hook:\nLocked. Start your message with the code from "
                        "your authenticator app.\n\nOriginal prompt: write the proposal"}


def test_a_hook_that_refused_your_message_says_why():
    got = chat_view.events([HOOK_LINE])
    assert got == [{"kind": "note", "id": "s1", "line": "s1", "hook": "message", "text": t(chat_view.BLOCKED) +
                    "\nLocked. Start your message with the code from your authenticator app."}]
    assert "write the proposal" not in got[0]["text"]  # your message is back in the box, not repeated here
    # the app knows it by "hook", in any language, and says it in its own: the key, with Claude's words as a value
    assert got[0]["text"].wire()["$t"] == "backend.chat.hookWhy"
    assert got[0]["text"].values["head"].key == chat_view.BLOCKED


def test_a_hook_that_refused_something_else_names_it_and_other_system_lines_stay_out():
    tool = dict(HOOK_LINE, uuid="s2", content="Stop operation blocked by hook:\nTests must pass first.")
    other = dict(HOOK_LINE, uuid="s3", content="Remote Control disconnected")
    got = chat_view.events([tool, other])
    assert [e["text"] for e in got] == ["A hook in your Claude setup blocked Stop.\nTests must pass first."]
    assert got[0]["hook"] == "other"


# 2026-12-01 report: Claude's first start asked for a text style with no numbers and no "Enter to confirm" under it,
# so the Chat view showed nothing to pick.

def test_claudes_first_start_text_style_is_a_question_with_its_choices():
    r = chat_view.parse_screen((SCREENS / "claude-theme.txt").read_text())
    ask = r["ask"]
    assert ask is not None and ask["question"] == "Choose the text style that looks best with your terminal"
    assert ask["detail"] == "To change this later, run /theme"  # not the welcome art above it
    assert [o["label"] for o in ask["options"]][:3] == ["Auto (match terminal)", "Dark mode", "Light mode"]
    assert len(ask["options"]) == 7 and ask["options"][0]["key"] == "move:+0" and ask["options"][1]["key"] == "move:+1"
    assert not r["box"]


@pytest.mark.parametrize("wide", [76, 40, 32])
def test_the_text_styles_are_read_with_the_hints_of_a_newer_claude(wide):
    """A narrow pane wraps the question and cuts the choices: all of it is there again."""
    screen = (SCREENS / f"claude-theme-{wide}.txt").read_text(encoding="utf-8")
    old = chat_view.parse_screen((SCREENS / "claude-theme.txt").read_text(encoding="utf-8"))["ask"]
    r = chat_view.parse_screen(screen)
    assert not r["box"] and (r["ask"]["question"], r["ask"]["options"]) == (old["question"], old["options"])
    assert " ".join(r["ask"]["detail"].split()) == old["detail"]
    for what, other in (("enter to continue", "enter to erase all"), ("text style", "text colour"),
                        ("     Light mode\n", "     Lights off\n")):
        assert not (chat_view.parse_screen(screen.replace(what, other, 1))["ask"] or {}).get("options"), what


def test_picking_a_text_style_moves_to_it_and_presses_enter():
    assert chat_view.key_command("hpchub-claude-1-ab12cd34", "move:+1").endswith(" Down Enter")
    assert chat_view.key_command("hpchub-claude-1-ab12cd34", "move:+0").endswith(" Enter")


def test_a_checked_choice_the_cursor_isnt_on_still_lines_up():
    screen = (SCREENS / "claude-theme.txt").read_text()
    screen = screen.replace(" ❯ ✔ Auto (match terminal)", "   ✔ Auto (match terminal)").replace(
        "     Light mode\n", " ❯   Light mode\n", 1)
    ask = chat_view.parse_screen(screen)["ask"]
    assert ask and [o["key"] for o in ask["options"]][:3] == ["move:-2", "move:-1", "move:+0"]
    assert ask["options"][0]["label"] == "Auto (match terminal)"


def test_an_echoed_message_with_the_box_up_is_still_no_menu():
    # your own message in the history ("❯ choose a better name") under a Choose line, while Claude's box is up
    rule = "─" * 100
    screen = "\n".join(["Choose one of these:", "❯ choose a better name", "  for the plot", "", rule, "❯ ", rule,
                        "  ⏵⏵ auto mode on (shift+tab to cycle)"])
    assert chat_view.parse_screen(screen)["ask"] is None


def test_a_press_enter_page_is_left_to_the_terminal():
    screen = "\n".join([" Security notes:", "", " 1. Claude can make mistakes", "    Review its answers.", "",
                        " 2. Due to prompt injection risks, only use it with code you trust", "",
                        " Press Enter to continue…"])
    ask = chat_view.parse_screen(screen)["ask"]
    assert ask["menu"] and ask["options"] == [] and ask["question"] == "Claude has a menu open"


# 2026-12-04 owner: "when user want to login, it won't switch from chat to terminal": the view said Claude was starting

def test_claudes_sign_in_page_is_a_sign_in_the_view_sends_to_the_terminal():
    screen = "\n".join([" Welcome to Claude Code v2.1.220", "",
                        " Browser didn't open? Use the url below to sign in (c to copy)", "",
                        "https://claude.com/cai/oauth/authorize?code=true&client_id=abc&state=xyz", "",
                        " Paste code here if prompted >"])
    s = chat_view.parse_screen(screen)
    assert s["ask"] == {"question": "Claude needs you to sign in", "detail": "", "options": [], "permission": False,
                        "menu": True, "signIn": True, "pane": chat_ask.rows_of(screen.split("\n"))}
    assert not s["box"] and not s["busy"]


def test_the_login_method_menu_says_sign_in():
    screen = "\n".join([" Claude Code can be used with your Claude subscription or billed based on API usage", "",
                        " Select login method:", "",
                        " ❯ 1. Claude account with subscription · Pro, Max, Team, or Enterprise", "",
                        "   2. Anthropic Console account · API usage billing", "",
                        "   3. 3rd-party platform · Amazon Bedrock, Microsoft Foundry, or Vertex AI"])
    ask = chat_view.parse_screen(screen)["ask"]
    assert ask["signIn"] and ask["menu"] and ask["options"] == []


def test_talk_about_signing_in_above_the_input_box_is_no_sign_in():
    screen = "\n".join([" ⏺ To sign in again, run /login: the page says Paste code here if prompted", "",
                        "╭────────────────────────╮", "│ >                      │", "╰────────────────────────╯",
                        "  ? for shortcuts"])
    s = chat_view.parse_screen(screen)
    assert s["ask"] is None and s["box"]


# 2026-12-01: the Chat view's menus said "Effort: As started" and had no Fable; Claude's answers carry both

def test_the_latest_answer_says_which_model_and_effort_claude_uses():
    lines = [{"type": "assistant", "effort": "high", "message": {"model": "claude-opus-5-5", "content": []}},
             {"type": "user", "message": {"content": "use fable"}},
             {"type": "assistant", "effort": "max", "message": {"model": "fable", "content": []}},
             {"type": "assistant", "message": {"model": "<synthetic>", "content": []}}]
    assert chat_view.using(lines) == {"model": "fable", "effort": "max"}
    assert chat_view.using(lines[:1]) == {"model": "claude-opus-5-5", "effort": "high"}
    assert chat_view.using([{"type": "user"}]) == {}


@pytest.mark.parametrize("newer", [False, True])
def test_what_a_command_printed_keeps_its_columns(newer):
    def line(uid, text):
        return ({"type": "system", "subtype": "local_command", "content": text, "uuid": uid} if newer
                else {"type": "user", "uuid": uid, "message": {"role": "user", "content": text}})

    got = chat_view.events([
        line("a", "<command-name>/context</command-name>\n<command-args></command-args>"),
        line("b", "<local-command-stdout>\n   \x1b[1mContext\x1b[22m   40k\n   Messages  12k  \n"
                  "</local-command-stdout>"),
        line("c", "<local-command-stdout>  Set model to opus </local-command-stdout>")])
    assert [(e["kind"], e["text"]) for e in got] == [
        ("command", "/context"), ("note", "   Context   40k\n   Messages  12k"), ("note", "Set model to opus")]


def test_read_commands_carry_one_line_of_plain_arguments():
    line = chat_view.read_command("3f2a9c1e", session="hpchub-claude-1-3f2a9c1e", ago=3.5)
    a = json.loads(base64.b64decode(line.rsplit("' ", 1)[1].split()[0]))
    assert (a["session"], a["ago"]) == ("hpchub-claude-1-3f2a9c1e", 3.5)
