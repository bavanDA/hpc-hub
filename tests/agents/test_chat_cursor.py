"""The Chat view of a Cursor tab (agents/chat_cursor.py): cursor-agent's transcript, a piece at a time, and what waits
on you from its screen. A made-up home, chat and screens in the shapes cursor-agent 2026.11.22 writes and draws; the
reader runs in bash as it would on the cluster."""

import json
import os
import subprocess
import sys

import pytest

from hpc_hub.agents import chat_agents, chat_cursor
from tests.agents.test_agent_usage import LocalHomeSsh

CID = "0ebb16f4-0000-4000-8000-000000000001"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the reader runs on the cluster's Linux")


def line(**d) -> str:
    return json.dumps(d) + "\n"


USER = line(role="user", message={"content": [{"type": "text", "text":
            "<timestamp>Sunday, Nov 29, 2027, 4:49 PM (UTC-5)</timestamp>\n<user_query>\nWhy did k=80 fail?\n"
            "</user_query>"}]})
TOOL = line(role="assistant", message={"content": [
    {"type": "text", "text": "I'll look at the log."},
    {"type": "tool_use", "name": "Shell", "input": {"command": "tail -5 logs/run.out",
                                                     "working_directory": "/home/jdoe/survey",
                                                     "description": "Read the end of the log"}}]})
ANSWER = line(role="assistant", message={"content": [{"type": "text", "text": "It ran out of memory."}]})
ENDED = line(type="turn_ended", status="success")


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / ".cursor" / "projects" / "home-jdoe-survey" / "agent-transcripts" / CID
    folder.mkdir(parents=True)
    return tmp_path, folder / f"{CID}.jsonl"


def run(home, env=None, **args) -> dict:
    cmd = chat_cursor.read_command(args.pop("tag", CID[:8]), **args)
    out = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True,
                         env={**os.environ, "HOME": str(home), "CURSOR_DATA_DIR": "", **(env or {})})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_the_tab_name_says_which_chat():
    assert chat_cursor.tag_of("hpchub-cursor-1606417-0ebb16f4") == "0ebb16f4"
    assert chat_cursor.tag_of("hpchub-cursor-0ebb16f4") == "0ebb16f4"
    assert chat_cursor.tag_of("hpchub-cursor-123-142233") == ""  # started before HPC Hub chose the id
    assert chat_cursor.tag_of("hpchub-claude-123-0ebb16f4") == ""


def test_it_waits_until_cursor_has_written_its_chat(home):
    h, _ = home
    assert run(h) == {"waiting": True}


def test_it_finds_the_chat_by_the_tab_and_reads_on_from_where_it_stopped(home):
    h, chat = home
    chat.write_text(USER + TOOL)
    first = run(h)
    assert first["file"] == f"~/.cursor/projects/home-jdoe-survey/agent-transcripts/{CID}/{CID}.jsonl"
    assert [d["_at"] for d in first["lines"]] == [0, len(USER)]  # where each line starts: the items' ids
    with open(chat, "a") as f:
        f.write(ANSWER[:20])  # Cursor is still writing this line
    assert run(h, file=first["file"], offset=first["offset"])["lines"] == []
    with open(chat, "a") as f:
        f.write(ANSWER[20:] + ENDED)
    more = run(h, file=first["file"], offset=first["offset"])
    assert [d.get("role") or d.get("type") for d in more["lines"]] == ["assistant", "turn_ended"]
    assert more["lines"][0]["_at"] == len(USER + TOOL) and more["offset"] == chat.stat().st_size


def test_what_you_and_cursor_say_is_never_cut_and_a_huge_output_is(home):
    h, chat = home
    long = "x" * (chat_cursor.STRING_MAX + 50)
    cut = long[:chat_cursor.STRING_MAX] + "\n[50 more characters]"
    said = {"role": "assistant", "message": {"content": [
        {"type": "text", "text": long}, {"type": "tool_use", "name": "Shell", "input": {"command": long}}]}}
    grok = {"sessionUpdate": "tool_call", "kind": "execute", "rawInput": {"command": long},
            "content": [{"type": "content", "content": {"type": "text", "text": long}}]}
    chat.write_text(line(**said) + line(update=grok))
    first, second = run(h)["lines"]
    assert first["message"]["content"][0]["text"] == long
    assert first["message"]["content"][1]["input"]["command"] == long
    assert second["update"]["rawInput"]["command"] == long
    assert second["update"]["content"][0]["content"]["text"] == cut


def test_a_long_chat_shows_its_end_first(home, monkeypatch):
    h, chat = home
    monkeypatch.setattr(chat_cursor, "READ_MAX", len(USER + TOOL + ANSWER) - 10)
    chat.write_text(USER + TOOL + ANSWER)
    got = run(h)
    assert got["trimmed"] and [d["_at"] for d in got["lines"]] == [len(USER), len(USER + TOOL)]


def test_only_cursors_own_transcripts(home, tmp_path):
    h, chat = home
    chat.write_text(USER)
    secret = tmp_path / "notes.jsonl"
    secret.write_text(USER)
    assert run(h, tag="", file=str(secret)) == {"waiting": True}
    assert run(h, tag="", file="~/.cursor/projects/../../notes.jsonl") == {"waiting": True}
    other = tmp_path / ".cursor" / "chats" / "ab12" / CID
    other.mkdir(parents=True)
    (other / "store.jsonl").write_text(USER)  # not a transcript
    assert run(h, tag="", file=f"~/.cursor/chats/ab12/{CID}/store.jsonl") == {"waiting": True}


def test_cursor_data_dir_moves_the_transcripts(tmp_path):
    folder = tmp_path / "data" / "projects" / "home-jdoe-survey" / "agent-transcripts" / CID
    folder.mkdir(parents=True)
    (folder / f"{CID}.jsonl").write_text(USER)
    got = run(tmp_path, env={"CURSOR_DATA_DIR": str(tmp_path / "data")})
    assert len(got["lines"]) == 1


def test_after_clear_it_follows_the_newer_chat_in_the_folder(home):
    h, chat = home
    chat.write_text(USER)
    first = run(h)
    newer = chat.parent.parent / "7a56f1b4-0000-4000-8000-000000000002"
    newer.mkdir()
    (newer / f"{newer.name}.jsonl").write_text(ANSWER)
    got = run(h, file=first["file"], offset=first["offset"], since=chat.stat().st_mtime - 1)
    assert got["file"].endswith(f"{newer.name}.jsonl") and got["lines"][0]["role"] == "assistant"


def test_the_view_gets_messages_and_tools_in_claudes_shape():
    lines = [json.loads(x) for x in (USER, TOOL, ANSWER, ENDED)]
    for at, d in zip((0, 100, 200, 300), lines):
        d["_at"] = at
    got = chat_cursor.events(lines)
    assert [(e["kind"], e["id"]) for e in got] == [("user", "0-0"), ("text", "100-0"), ("tool", "100-1"),
                                                   ("result", "100-1-r"), ("text", "200-0")]
    assert (got[3]["tool"], got[3]["text"], got[3]["error"]) == ("100-1", "", False)  # Cursor keeps none
    assert got[0]["text"] == "Why did k=80 fail?"  # without the time and tags Cursor adds
    assert got[2]["name"] == "Bash" and got[2]["input"]["command"] == "tail -5 logs/run.out"
    assert all(e["line"] == e["id"].split("-")[0] for e in got)


def test_cursors_tools_read_as_the_view_knows_them():
    def one(name, given):
        return chat_cursor.events([{"role": "assistant", "_at": 0, "message": {"content": [
            {"type": "tool_use", "name": name, "input": given}]}}])[0]
    read = one("Read", {"path": "/home/jdoe/survey/run.py", "limit": 40})
    assert (read["name"], read["input"]["file_path"]) == ("Read", "/home/jdoe/survey/run.py")
    edit = one("StrReplace", {"path": "run.py", "old_string": "k = 80", "new_string": "k = 40"})
    assert edit["name"] == "Edit" and edit["input"]["file_path"] == "run.py" and edit["input"]["new_string"] == "k = 40"
    wrote = one("Write", {"path": "notes.md", "contents": "draft-a"})
    assert (wrote["name"], wrote["input"]["content"]) == ("Write", "draft-a")
    glob = one("Glob", {"glob_pattern": "*.py", "target_directory": "/home/jdoe/survey"})
    assert (glob["name"], glob["input"]["pattern"], glob["input"]["path"]) == ("Glob", "*.py", "/home/jdoe/survey")
    assert one("WebSearch", {"search_term": "conf2027 deadline"})["input"]["query"] == "conf2027 deadline"
    todo = one("TodoWrite", {"merge": True, "todos": [{"id": "1", "status": "completed"},
                                                      {"id": "2", "content": "Rerun k=40", "status": "pending"}]})
    assert [t["content"] for t in todo["input"]["todos"]] == ["Rerun k=40"]  # a merge sends some without their text
    patch = one("ApplyPatch", "*** Begin Patch")  # a tool whose input is plain text
    assert patch["input"] == {"input": "*** Begin Patch"}


def test_only_what_you_wrote_and_errors_as_notes():
    lines = [
        {"_at": 0, "role": "user", "message": {"content": [{"type": "text", "text":
         "<dynamic_tool_catalog>\n...\n</dynamic_tool_catalog>"}]}},  # Cursor's own, not yours
        {"_at": 50, "role": "user", "message": {"content": [{"type": "text", "text": "plain words"}]}},
        {"_at": 90, "type": "turn_ended", "status": "error", "error": "You've hit your usage limit"},
        {"_at": 140, "type": "turn_ended", "status": "success"},
        {"_at": 190, "type": "turn_ended", "status": "aborted", "error": "User aborted/interrupted manually."},
    ]
    got = chat_cursor.events(lines)
    assert [(e["kind"], e["text"]) for e in got] == [("user", "plain words"),
                                                     ("note", "Cursor stopped: You've hit your usage limit"),
                                                     ("note", "Stopped")]


def test_the_folder_comes_from_its_shell_commands():
    lines = [json.loads(TOOL)]
    assert chat_cursor._cwd(lines) == "/home/jdoe/survey"
    assert chat_cursor._cwd([json.loads(USER)]) == ""


# -- the screen ------------------------------------------------------------------------------------------

W = 60
TOP, BOTTOM = " " + "▄" * W, " " + "▀" * W
FOOTER = ["  Composer 2.5 · 6%", "  /home/jdoe/survey"]
DIM, OFF, REV = "\x1b[2m", "\x1b[0m", "\x1b[7m"


def screen(*rows: str) -> str:
    return "\n".join(["  Cursor Agent", "  v2026.11.22", "", *rows, "", ""]) + "\n"


def box(row: str, *more: str, under: tuple[str, ...] = ()) -> list[str]:
    return [TOP, row, *more, BOTTOM, *under, *FOOTER]


def test_an_empty_box_is_ready_with_nothing_in_it():
    for hint in ("Plan, search, build anything", "Add a follow-up"):
        got = chat_cursor.parse_screen(screen("  DONE", *box(f"  → {hint}")))
        assert (got["ready"], got["box"], got["busy"], got["draft"], got["ask"]) == (True, True, False, "", None)
        # with its styles: the hint is dim, the cursor on its first letter reversed
        styled = f" {DIM}→ {OFF}{REV}{hint[0]}{OFF}{DIM}{hint[1:]}{OFF}"
        assert chat_cursor.parse_screen(screen(*box(styled)))["draft"] == ""


def test_working_reads_from_the_box():
    got = chat_cursor.parse_screen(screen("  $ sleep 15 2.9s", " ⠘⠤ Running  87 tokens",
                                          *box("  → Add a follow-up" + " " * 20 + "ctrl+c to stop",
                                               under=("  1 task",))))
    assert got["busy"] and got["box"] and got["draft"] == ""


def test_text_left_in_the_box_is_its_draft():
    styled = f" {DIM}→ {OFF}rerun with k=40{REV} {OFF}"
    assert chat_cursor.parse_screen(screen(*box(styled)))["draft"] == "rerun with k=40"
    lines = box("  → first line", "    second line")
    assert chat_cursor.parse_screen(screen(*lines))["draft"] == "first line\nsecond line"
    # rows an old frame left behind above the real one: only the last row with the arrow on
    assert chat_cursor.parse_screen(screen(*box("  → old words", "  → Add a follow-up")))["draft"] == ""


def test_still_starting_is_not_ready():
    got = chat_cursor.parse_screen("  Cursor Agent\n  Loading...\n")
    assert (got["ready"], got["box"], got["ask"]) == (False, False, None)


def test_a_command_waiting_for_approval_with_cursors_keys():
    text = screen("  Run the tests, then say DONE.", "  $ pytest -q Waiting for approval...", "─" * W,
                  " $  pytest -q in .", " Run this command?", " Shell allowlist is empty",
                  "  → Run (once) (y)", "    Add Shell(pytest) to allowlist? (tab)", "    Run Everything (shift+tab)",
                  "    Skip & tell the agent what to do instead (esc or n)")
    got = chat_cursor.parse_screen(text)
    assert got["ask"] == {"question": "Run this command?", "detail": "$  pytest -q in .\nShell allowlist is empty",
                          "options": [{"key": "y", "label": "Run (once)"},
                                      {"key": "tab", "label": "Add Shell(pytest) to allowlist?"},
                                      {"key": "btab", "label": "Run Everything"},
                                      {"key": "n", "label": "Skip & tell the agent what to do instead"}],
                          "permission": True}
    assert got["ready"] and not got["box"] and not got["busy"]


def test_the_workspace_trust_question():
    rows = ["  ╭" + "─" * W + "╮", "  │  ⚠ Workspace Trust Required" + " " * 20 + "│",
            "  │  Do you trust the contents of this directory?   │", "  │    /home/jdoe/survey   │",
            "  │  ▶ [a] Trust this workspace   │", "  │    [q] Quit   │",
            "  │  Use arrow keys to navigate, Enter to select   │", "  ╰" + "─" * W + "╯"]
    got = chat_cursor.parse_screen(screen(*rows))
    assert got["ask"]["question"] == "Do you trust the contents of this directory?"
    assert got["ask"]["options"] == [{"key": "a", "label": "Trust this workspace"}, {"key": "q", "label": "Quit"}]
    assert not got["ask"]["permission"]


def test_a_numbered_list_in_an_answer_is_no_question():
    got = chat_cursor.parse_screen(screen("  Two ways (pick one):", "  1. Lower k (fast)", "  2. More memory (slow)",
                                          *box("  → Add a follow-up")))
    assert got["ask"] is None and got["box"]


def test_plan_mode_from_under_the_box():
    assert chat_cursor.parse_screen(screen(*box("  → Add a follow-up",
                                                under=("  Plan (shift+tab to cycle)",))))["mode"] == "plan"
    assert chat_cursor.parse_screen(screen(*box("  → Add a follow-up")))["mode"] == "ask"


def test_keys_go_one_at_a_time_and_only_known_ones():
    line = chat_cursor.key_command("hpchub-cursor-1-0ebb16f4", "move:+2")
    assert line.count("tmux send-keys -t") == 3 and line.count("sleep 0.15") == 2
    assert line.endswith("send-keys -t hpchub-cursor-1-0ebb16f4: Enter")
    assert chat_cursor.key_command("s", "btab").endswith("send-keys -t s: BTab")
    assert chat_cursor.key_command("s", "y").endswith("send-keys -t s: y")
    assert chat_cursor.key_command("s", "escape").endswith("send-keys -t s: Escape")  # chat.stop, while it works
    for bad in ("C-c", "Enter; rm -rf ~", "yy", "move:+12"):
        with pytest.raises(ValueError):
            chat_cursor.key_command("s", bad)


def test_sending_pastes_then_presses_enter_and_clears_a_draft_first():
    plain = chat_cursor.send_command("s", "rerun with k=40")
    assert "paste-buffer -p" in plain and plain.endswith("send-keys -t s: Enter") and "C-u" not in plain
    cleared = chat_cursor.send_command("s", "rerun", draft="old\nwords")
    assert cleared.index("C-u") < cleared.index("paste-buffer") and cleared.count("C-u") >= 2


def test_cursor_tabs_get_this_reader():
    a = chat_agents.agent("hpchub-cursor-1700001-0ebb16f4")
    assert a.module is chat_cursor and a.name == "Cursor" and not a.modes
    assert chat_agents.agent("hpchub-claude-1700001-0ebb16f4").module is not chat_cursor


def test_cursor_sign_in_triggers_terminal_handoff():
    for raw in (
        "Cursor Agent\nv2026.11.22\nPress any key to log in...\n",
        "Signing in\nIf your browser didn't open, click this link to log in:\n"
        "https://cursor.com/loginDeepControl?challenge=abc\n"
        "Press q to show a QR code to log in from another device\n",
        "Starting login process...\nAuthenticating with Cursor...\n"
        "Waiting for browser authentication...\n"
        "Open a browser and navigate to this link: https://cursor.com/loginDeepControl?challenge=abc",
    ):
        s = chat_cursor.parse_screen(raw)
        assert s["ask"] and s["ask"]["signIn"] is True


# -- Grok Build, which Cursor's CLI moved itself to (2026-12-16) --------------------------------------------------
# ~/.grok/sessions/<folder, URL-encoded>/<session id>/updates.jsonl: one JSON-RPC line per ACP session update, in the
# shape Grok Build's docs and its readers describe (made-up chat)

def update(**u) -> str:
    return line(jsonrpc="2.0", method="session/update", params={"sessionId": CID, "update": u})


def piece(kind: str, text: str) -> str:
    return update(sessionUpdate=kind, content={"type": "text", "text": text})


GROK = (piece("user_message_chunk", "Why did k=80 ") + piece("user_message_chunk", "fail?")
        + piece("agent_thought_chunk", "Look at the log first.")
        + update(sessionUpdate="tool_call", toolCallId="call_1", title="tail -5 logs/run.out", kind="execute",
                 status="pending", rawInput={"command": "tail -5 logs/run.out"})
        + update(sessionUpdate="tool_call_update", toolCallId="call_1", status="completed",
                 content=[{"type": "content", "content": {"type": "text", "text": "Killed: out of memory"}}])
        + update(sessionUpdate="plan", entries=[{"content": "Raise --mem", "priority": "high", "status": "pending"}])
        + piece("agent_message_chunk", "It ran out ") + piece("agent_message_chunk", "of memory."))


@pytest.fixture
def grok(tmp_path):
    folder = tmp_path / ".grok" / "sessions" / "%2Fhome%2Fjdoe%2Fsurvey" / CID
    folder.mkdir(parents=True)
    (folder / "chat_history.jsonl").write_text(USER)  # Grok's other files in the folder: never read
    return tmp_path, folder / "updates.jsonl"


def written_a_while_ago(path):
    os.utime(path, (path.stat().st_mtime - 60, path.stat().st_mtime - 60))


def test_a_grok_build_chat_is_found_by_the_tab_and_shown_whole(grok):
    h, chat = grok
    chat.write_text(GROK)
    written_a_while_ago(chat)
    got = run(h, env={"GROK_HOME": ""})
    assert got["file"] == f"~/.grok/sessions/%2Fhome%2Fjdoe%2Fsurvey/{CID}/updates.jsonl"
    items = chat_cursor.events(got["lines"])
    shown = [(e["kind"], e.get("text") or e.get("name")) for e in items if e["kind"] != "result"]
    assert shown == [("user", "Why did k=80 fail?"), ("tool", "Thinking"), ("tool", "Bash"), ("tool", "TodoWrite"),
                     ("text", "It ran out of memory.")]
    bash = next(e for e in items if e.get("name") == "Bash")
    assert bash["input"]["command"] == "tail -5 logs/run.out"
    assert {"kind": "result", "tool": bash["id"], "text": "Killed: out of memory", "error": False}.items() <= next(
        e for e in items if e["kind"] == "result" and e["tool"] == bash["id"]).items()
    todo = next(e for e in items if e.get("name") == "TodoWrite")
    assert todo["input"]["todos"] == [{"content": "Raise --mem", "status": "pending"}]


def test_a_grok_build_message_still_being_written_waits_for_the_next_read(grok):
    """Its pieces come one line each: shown at once they'd be one item per piece, and the next read's pieces a second
    message. The last pieces of a file written just now wait; the read goes on from the first of them."""
    h, chat = grok
    chat.write_text(GROK)
    now = run(h, env={"GROK_HOME": ""})
    held = GROK.rfind(piece("agent_message_chunk", "It ran out "))
    assert now["offset"] == held and all(chat_cursor._update(d)["sessionUpdate"] != "agent_message_chunk"
                                         for d in now["lines"])
    written_a_while_ago(chat)
    later = run(h, env={"GROK_HOME": ""}, file=now["file"], offset=now["offset"])
    assert [e["text"] for e in chat_cursor.events(later["lines"])] == ["It ran out of memory."]
    assert later["offset"] == len(GROK)


def test_only_grok_builds_own_session_file(grok):
    h, chat = grok
    chat.write_text(GROK)
    other = f"~/.grok/sessions/%2Fhome%2Fjdoe%2Fsurvey/{CID}/chat_history.jsonl"
    assert run(h, tag="", file=other, env={"GROK_HOME": ""}) == {"waiting": True}
    assert run(h, tag="", file="~/.grok/sessions/../notes/updates.jsonl", env={"GROK_HOME": ""}) == {"waiting": True}


def test_a_grok_build_chat_is_continued_in_its_folder(grok):
    h, chat = grok
    chat.write_text(GROK)
    assert chat_cursor.where(LocalHomeSsh(h), f"hpchub-cursor-812345-{CID[:8]}") == {"chat_id": CID,
                                                                                    "folder": "/home/jdoe/survey"}


def test_grok_builds_sign_in_screen_says_to_sign_in():
    """Cursor's CLI moved to Grok Build asks to sign in again, on a screen of its own."""
    screen = "\n".join(["", "Grok Build", "v2.0.21", "", "Choose a sign-in method", "",
                        "▶ Sign in with Cursor", "  For Cursor and unified accounts", "", "  Sign in with Grok",
                        "  For Grok and unified accounts", "", "Select ↑/↓ | Continue Enter | Quit Ctrl+q"])
    got = chat_cursor.parse_screen(screen)
    assert got["ask"] and got["ask"]["signIn"] and not got["box"]
