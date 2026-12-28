"""Stopping Claude and editing a message from the Chat view (2026-11-22 report: "when she wants to cancel and edit
her message she hits a bug and some of her messages don't show up in the chat").

Seen on a real Claude Code (2.1): Stop before Claude answers gives the message back into Claude's input box, unsent,
and so does going back to an earlier one (Esc Esc). The view typed the next message after it, so the two went to
Claude run together, and the view showed the stopped message as sent. The screens and the conversation file here
are from that run, with made-up paths."""

import json
from pathlib import Path

import pytest

from hpc_hub.agents import chat_ask, chat_view
from hpc_hub.api.methods import chat

HERE = Path(__file__).parent
ROOT = HERE.parents[1]
HANDED_BACK = (HERE / "screens" / "claude-handed-back.txt").read_text(encoding="utf-8")
HINT = (HERE / "screens" / "claude-hint.txt").read_text(encoding="utf-8")
ASKING = (HERE / "screens" / "claude-ask.txt").read_text(encoding="utf-8")
LINES = [json.loads(ln) for ln in (HERE / "chats" / "stop-and-rewind.jsonl").read_text().splitlines()]
RULE = "─" * 100
STATUS = "  ⏵⏵ auto mode on (shift+tab to cycle)"


def box(*rows: str) -> str:
    return "\n".join(["● Done.", RULE, *rows, RULE, STATUS])


# -- what is in Claude's input box -----------------------------------------------------------------------------

def test_a_message_claude_gave_back_is_read_from_its_box():
    got = chat_view.parse_screen(HANDED_BACK)
    assert got["box"] and got["draft"] == "Write a long poem about snow.\nMake every stanza rhyme."


def test_claudes_dim_hint_in_an_empty_box_is_not_a_draft():
    got = chat_view.parse_screen(HINT)
    assert got["box"] and got["draft"] == ""
    # the same words typed (no dim style) are yours
    typed = HINT.replace("\x1b[2mTry", "Try")
    assert chat_view.parse_screen(typed)["draft"] == 'Try "refactor <filepath>"'


@pytest.mark.parametrize("row, draft", [
    # as tmux gives them while Claude works: its prompt is dim too, so one code ahead of the prompt covers both
    ("\x1b[2m❯\u00a0Press up to edit queued messages\x1b[0m\x1b[39m\x1b[49m", ""),
    ("\x1b[2m❯\u00a0\x1b[37mPress up to edit queued messages\x1b[0m\x1b[39m\x1b[49m", ""),
    ("\x1b[2m❯\u00a0\x1b[0m\x1b[39m\x1b[49m", ""),
    # typed while Claude works: the dim ends with the prompt
    ("\x1b[2m❯\u00a0\x1b[0m\x1b[39m\x1b[49mfix the plot", "fix the plot"),
    ("\x1b[2m❯\u00a0\x1b[0m\x1b[39m\x1b[49mPress up to edit queued messages", "Press up to edit queued messages"),
])
def test_a_hint_under_a_dim_prompt_is_not_a_draft(row, draft):
    rule = "\x1b[37m" + "─" * 60
    screen = "\n".join(["● Working on it.", "", rule, row, rule,
                        "\x1b[39m  ⏵⏵ auto mode on \x1b[2m(shift+tab to cycle)\x1b[0m"])
    got = chat_view.parse_screen(screen)
    assert got["box"] and got["draft"] == draft


@pytest.mark.parametrize("rows, draft", [
    (["❯ "], ""),
    (["> "], ""),
    (['❯ Try "how does <filepath> work?"'], ""),  # a plain capture: the hint's words
    (["❯ Press up to edit queued messages"], ""),
    (["❯ fix the plot"], "fix the plot"),
    (["> fix the plot", "  and the axis labels"], "fix the plot\nand the axis labels"),
])
def test_drafts_in_a_plain_box(rows, draft):
    assert chat_view.parse_screen(box(*rows))["draft"] == draft


def test_a_long_line_claude_wrapped_reads_as_one_line():
    first = "❯ " + "word " * 19 + "end"  # as wide as the box, nearly
    got = chat_view.parse_screen(box(first, "  of the sentence"))["draft"]
    assert "\n" not in got and got.endswith("end of the sentence")


def test_no_box_while_a_question_or_menu_takes_its_place():
    got = chat_view.parse_screen(ASKING)
    assert got["ask"] and not got["box"] and got["draft"] == ""
    rewind = "\n".join(["  Rewind", "  Restore the code and/or conversation to the point before…", "    fix the plot",
                        "    No code changes", "  ❯ (current)", "  Enter to continue · Esc to cancel"])
    assert not chat_view.parse_screen(rewind)["box"]


def test_the_screen_is_read_with_its_colours():
    assert "capture-pane -p -e" in chat_view.screen_line("hpchub-claude-1-ab12cd34")


# -- sending over a draft --------------------------------------------------------------------------------------

def test_clearing_never_presses_escape_or_ctrl_c():
    keys = chat_view.clear_keys("a\nb\nc")
    assert len(keys) <= chat_view.WHOLE_MAX
    keys = " ".join(keys).split()
    assert "Escape" not in keys and "C-c" not in keys
    # both ways from wherever the cursor is: the lines below it, then those above
    assert keys.count("Delete") == keys.count("BSpace") >= 4
    assert keys.index("Delete") < keys.index("BSpace")
    assert " ".join(chat_view.clear_keys("x\n" * 500)).count("Delete") == chat_view.CLEAR_MAX  # a bounded command


def test_a_draft_is_cleared_before_the_message_is_pasted():
    cmd = chat_view.send_command("hpchub-claude-1-ab12cd34", "What is 3+3?", draft="Also: what is 2+2?")
    assert cmd.index("C-u") < cmd.index("paste-buffer") < cmd.index("Enter")
    plain = chat_view.send_command("hpchub-claude-1-ab12cd34", "What is 3+3?")
    assert "C-u" not in plain and "paste-buffer" in plain
    on_node = chat_view.send_command("hpchub-claude-1-ab12cd34", "hi", draft="x", node="n0042")
    assert on_node.startswith("ssh") and "n0042" in on_node and "C-u" in on_node


def test_a_draft_goes_whole_in_one_press_or_not_at_all():
    assert chat_view.clear_whole("hpchub-claude-1-ab12cd34", "a\nb\nc").count("send-keys -t") == 1
    assert chat_view.clear_whole("hpchub-claude-1-ab12cd34", "x\n" * 12) == ""  # Claude takes no more keys at once
    assert chat_view.clear_command("hpchub-claude-1-ab12cd34", "x\n" * 12).count("send-keys -t") > 5


class Fake:
    """A session whose screen is set by the test; records the commands sent to it."""

    def __init__(self, screen: str):
        self.screen, self.ran, self.logged = screen, [], []

    def on_login(self, line, timeout=20):
        return type("R", (), {"returncode": 0, "stdout": self.screen, "stderr": ""})()


@pytest.fixture
def session(monkeypatch):
    fake = Fake(HANDED_BACK)
    hub = type("H", (), {"connected": lambda self, c: type("S", (), {"ssh": fake})(),
                         "log": lambda self, s, line: fake.logged.append(line)})()
    monkeypatch.setattr(chat, "hub", lambda: hub)

    def ran(ssh, line):
        fake.ran.append(line)
        if "C-u" in line:
            fake.screen = HINT  # it is empty then
    monkeypatch.setattr(chat.tmux, "run", ran)
    return fake


def test_chat_send_replaces_what_claude_gave_back(session):
    over = chat.screen("demo", "hpchub-claude-1-ab12cd34")["draft"]
    assert chat.send("demo", "hpchub-claude-1-ab12cd34", "Just say OK.", over=over) == {"replaced": True}
    clear, line = session.ran
    assert "C-u" in clear and "paste-buffer" not in clear and "C-u" not in line and "paste-buffer" in line


def test_chat_send_leaves_what_it_did_not_give_you_to_edit(session):
    with pytest.raises(RuntimeError, match="text you haven't sent"):
        chat.send("demo", "hpchub-claude-1-ab12cd34", "Just say OK.")
    assert session.ran == []


def test_chat_send_types_straight_into_an_empty_box(session):
    session.screen = HINT
    assert chat.send("demo", "hpchub-claude-1-ab12cd34", "hi") == {"replaced": False}
    assert "C-u" not in session.ran[0]


def test_chat_send_refuses_when_no_box_is_there_and_types_nothing(session):
    session.screen = ASKING
    with pytest.raises(RuntimeError, match="answer it first"):
        chat.send("demo", "hpchub-claude-1-ab12cd34", "hi")
    session.screen = "  Rewind\n    fix the plot\n  ❯ (current)\n  Enter to continue · Esc to cancel"
    with pytest.raises(RuntimeError, match="menu"):
        chat.send("demo", "hpchub-claude-1-ab12cd34", "hi")
    session.screen = MENU
    with pytest.raises(RuntimeError, match=r"has a menu open \(Teach auto mode about your environment\?\)"):
        chat.send("demo", "hpchub-claude-1-ab12cd34", "hi")
    assert session.ran == []


# 2026-11-30 report: /auto-mode-setup was open; the chat said only "still starting or has a menu open"
MENU = "\n".join([
    "  - Review criteria (https://example.org/review/)",
    "* Waiting for 1 background agent to finish",
    "❯ /auto-mode-setup",
    "─" * 70,
    "  Teach auto mode about your environment?",
    "",
    "  Claude Code reads this project, your recent Claude sessions, and optionally your shell history.",
    "",
    "    How you use Claude here     Mixed",
    "  ❯ Also scan shell history     off",
    "    Also scan your other repos  off",
    "",
    "    Continue",
    "",
    "  ↑/↓ to navigate · Space to toggle · Esc to cancel",
    ""])


def test_a_menu_of_claudes_own_is_named_and_left_to_the_terminal():
    got = chat_view.parse_screen(MENU)
    assert got["ask"].pop("pane").endswith("Esc to cancel")
    assert got["ask"] == {"question": "Teach auto mode about your environment?", "detail": "", "options": [],
                          "permission": False, "menu": True}
    assert not got["box"] and not got["busy"]


def test_a_working_claude_or_an_open_box_is_no_menu():
    working = HANDED_BACK.replace("(shift+tab to cycle)", "(shift+tab to cycle) · esc to interrupt")
    assert working != HANDED_BACK and chat_view.parse_screen(working)["ask"] is None
    assert not chat_view.parse_screen(HANDED_BACK)["ask"]


def test_close_menu_presses_esc_only_while_the_menu_shows(session):
    session.screen = MENU
    assert chat.close_menu("demo", "hpchub-claude-1-ab12cd34") == {"closed": True}
    assert session.ran[-1].endswith("Escape")
    session.ran.clear()
    session.screen = HANDED_BACK  # it closed already: a second Esc on an idle Claude would open rewind
    assert chat.close_menu("demo", "hpchub-claude-1-ab12cd34") == {"closed": False} and session.ran == []


def test_an_answer_is_pressed_only_while_its_question_shows(session):
    session.screen = ASKING
    seen = chat_ask.ask_id(chat_view.parse_screen(ASKING)["ask"])
    assert chat.key("demo", "hpchub-claude-1-ab12cd34", "1", ask=seen) == {"pressed": True}
    assert session.ran[-1].endswith(" 1")
    session.ran.clear()
    gone = {"pressed": False, "changed": True}
    session.screen = HANDED_BACK  # answered already: a second press would type "1" into Claude's box
    assert chat.key("demo", "hpchub-claude-1-ab12cd34", "1", ask=seen) == gone and session.ran == []
    assert chat.key("demo", "hpchub-claude-1-ab12cd34", "move:+2", ask=seen) == gone and session.ran == []
    assert chat.key("demo", "hpchub-claude-1-ab12cd34", "mode") == {"pressed": True}  # not an answer: as before


def test_stop_presses_escape_only_while_claude_works(session, monkeypatch):
    session.screen = HANDED_BACK  # idle: a second Esc would open the rewind menu
    assert chat.stop("demo", "hpchub-claude-1-ab12cd34") == {"stopped": False} and session.ran == []
    session.screen = box("❯ ").replace(STATUS, STATUS + " · esc to interrupt")
    monkeypatch.setattr(chat.time, "sleep", lambda s: setattr(session, "screen", HANDED_BACK))  # it stops a bit later
    assert chat.stop("demo", "hpchub-claude-1-ab12cd34") == {"stopped": True}
    assert len(session.ran) == 1 and session.ran[0].endswith("Escape")


def test_stop_never_says_stopped_while_claude_goes_on(session, monkeypatch):
    session.screen = box("❯ ").replace(STATUS, STATUS + " · esc to interrupt")
    monkeypatch.setattr(chat.time, "sleep", lambda s: None)
    assert chat.stop("demo", "hpchub-claude-1-ab12cd34") == {"stopped": False}
    assert len(session.ran) == 1  # one Esc: a second one could open the rewind menu


def test_the_chat_view_sends_and_stops_through_these():
    hook = (ROOT / "app" / "src" / "components" / "chat" / "useChat.ts").read_text()
    view = (ROOT / "app" / "src" / "components" / "chat" / "ChatView.tsx").read_text()
    assert "call('chat.send'" in hook and "terminals.send" not in hook and "call('chat.stop'" in hook
    assert "stop().catch(fail)" in view and "key('escape')" not in view


# -- the conversation as it stands -----------------------------------------------------------------------------

def test_claudes_interrupted_line_is_a_note_not_your_message():
    for said in ("[Request interrupted by user]", "[Request interrupted by user for tool use]"):
        line = {"type": "user", "uuid": "u1", "message": {"content": [{"type": "text", "text": said}]}}
        got = chat_view.events([line])
        assert got == [{"kind": "note", "id": "u1", "text": "Stopped", "line": "u1"}]


def test_every_item_names_its_line_and_every_line_its_parent():
    events, links = chat_view.events(LINES), dict(chat_view.links(LINES))
    assert all(e["line"] in links for e in events)
    # the rewind: the edited message hangs from the same earlier line as the one it went back on
    first = next(e for e in events if e.get("text") == "Also: what is 2+2?")
    edited = next(e for e in events if e.get("text") == "Also: what is 2+2?What is 3+3?")
    assert links[first["line"]] == links[edited["line"]]


def test_links_are_each_lines_parent_only():
    got = chat_view.links([{"type": "system", "uuid": "c1", "parentUuid": None, "logicalParentUuid": "u9"},
                           {"type": "user", "uuid": "u10", "parentUuid": "c1"}, {"type": "summary"}])
    assert got == [["c1", ""], ["u10", "c1"]]


# -- a message sent while Claude works (2026-11-22: "she missed one chat message") -----------------------------

def queued(uid: str, prompt, parent: str = "a1") -> dict:
    return {"type": "attachment", "uuid": uid, "parentUuid": parent, "attachment": {"type": "queued_command",
                                                                                   "prompt": prompt}}


def test_a_message_given_to_claude_between_two_steps_shows():
    """Claude writes a message you send while it works only as a queued_command attachment: it never showed."""
    tool = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest"}}
    lines = [{"type": "user", "uuid": "u1", "message": {"content": "run the tests"}},
             {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "message": {"content": [tool]}},
             queued("q1", "also check the plots"),
             queued("q2", [{"type": "text", "text": "[Image #2] and this one"}, {"type": "image", "source": {}}], "q1")]
    got = [(e["kind"], e.get("text")) for e in chat_view.events(lines) if e["kind"] == "user"]
    assert got == [("user", "run the tests"), ("user", "also check the plots"), ("user", "[Image #2] and this one")]


def test_other_attachments_and_claudes_own_reminders_stay_out():
    lines = [queued("q1", "<system-reminder>x</system-reminder>"), queued("q2", ""),
             {"type": "attachment", "uuid": "e1", "attachment": {"type": "environment", "text": "hi"}}]
    assert chat_view.events(lines) == []


def test_a_queued_message_written_again_as_a_message_shows_once():
    lines = [queued("q1", "also check the plots"),
             {"type": "user", "uuid": "u2", "parentUuid": "q1", "message": {"content": "also check the plots"}}]
    assert [e["text"] for e in chat_view.events(lines)] == ["also check the plots"]
    # the same words sent again after Claude answered are two messages
    lines.insert(1, {"type": "assistant", "uuid": "a2", "message": {"content": [{"type": "text", "text": "Done."}]}})
    assert [e["text"] for e in chat_view.events(lines)] == ["also check the plots", "Done.", "also check the plots"]


def test_the_views_fixture_is_this_files_reading():
    """app/src/components/chat/fixtures/stop-and-rewind.json: what the view's tests take as chat.read's answer."""
    fixture = json.loads((ROOT / "app/src/components/chat/fixtures/stop-and-rewind.json").read_text())
    assert fixture == {"events": chat_view.events(LINES), "links": chat_view.links(LINES)}


# -- a long message (2026-12-05: "when she sends long text, it gets stuck") ----------------------------------------

def pasted(text: str, tag: str = "b253") -> str:
    """How Claude Code 2.1.337 writes a long paste into your message (seen on a real one, with a made-up text)."""
    return f'\n\n<pasted_content id="{tag}">\n{text}\n</pasted_content id="{tag}">\n'


LONG = "So if you are only using the priority formula to pick a program, " * 14


def test_a_long_message_sent_as_one_paste_shows_as_you_wrote_it():
    """The view sends a message as one paste; Claude wraps a long one in tags. It started with "<", like Claude's own
    notes, so it never showed, and its dimmed "Sending…" copy stayed (pending.ts waits for the same text)."""
    lines = [{"type": "user", "uuid": "u1", "message": {"content": pasted(LONG)}},
             queued("q1", pasted(LONG + "again", "c7"), "u1"),
             {"type": "user", "uuid": "u2", "message": {"content": [{"type": "text", "text": pasted("x\ny", "d1")}]}}]
    got = [e["text"] for e in chat_view.events(lines) if e["kind"] == "user"]
    assert got == [LONG.strip(), (LONG + "again").strip(), "x\ny"]


def test_a_paste_inside_your_own_words_keeps_both_and_claudes_notes_stay_out():
    lines = [{"type": "user", "uuid": "u1", "message": {"content": "Look at this log:" + pasted("line 1\nline 2")}},
             {"type": "user", "uuid": "u2", "message": {"content": "<system-reminder>a note</system-reminder>"}}]
    got = [e["text"] for e in chat_view.events(lines) if e["kind"] == "user"]
    assert got == ["Look at this log:\n\nline 1\nline 2"]
