"""The Chat view and the chat lists when the agents' files misbehave: a transcript written a few bytes at a time (cut
inside a character), rewritten shorter or emptied, a chat file that goes away while the list is read, damaged chat
files, and lines and screens of any shape. Made-up homes; the readers run in bash as they would on the cluster."""

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_hub.agents import chat_agy, chat_cache, chat_codex, chat_cursor, chat_view, chats

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the readers run on the cluster's Linux")
SID = "3f2a9c1e-0000-4000-8000-000000000001"
CODEX = "rollout-2027-03-02T14-30-00-01b0aa11-0000-7000-8000-000000000001.jsonl"
CODEX_SHOWN = f"~/.codex/sessions/2027/03/02/{CODEX}"
HERE = Path(__file__).parent


def bash(home: Path, command: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "HOME": str(home)})


def claude_read(home: Path, **args) -> dict:
    out = bash(home, chat_view.read_command(SID[:8], **args))
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def claude_chat(tmp_path: Path) -> Path:
    folder = tmp_path / ".claude" / "projects" / "-home-jdoe-proj"
    folder.mkdir(parents=True)
    return folder / f"{SID}.jsonl"


def message(i: int, rng: random.Random) -> bytes:
    words = "".join(rng.choice("ab \u00e9\u4e2d\U0001f642\\\"\n") for _ in range(rng.randint(0, 40)))
    return (json.dumps({"type": "user", "uuid": f"u{i}", "message": {"role": "user", "content": words}},
                       ensure_ascii=False) + "\n").encode()


def test_every_line_written_a_few_bytes_at_a_time_is_read_once_whole_and_in_order(tmp_path):
    """chat_view's reader stops after the last whole line ("a line still being written comes next time"), so the
    view gets each line exactly once however the agent's writes are cut, also inside a UTF-8 character (2026-11-22
    chat-answer-lost, chat-answer-slow-and-typed-twice)."""
    chat = claude_chat(tmp_path)
    rng = random.Random(31)
    for case in range(5):
        whole = b"".join(message(i, rng) for i in range(rng.randint(3, 6)))
        inside = [i for i in range(len(whole)) if whole[i] & 0xC0 == 0x80]  # in the middle of a character
        cuts = sorted({*rng.sample(range(1, len(whole)), 8), *rng.sample(inside, min(3, len(inside))), len(whole)})
        seen, offset = [], 0
        for at in cuts:
            chat.write_bytes(whole[:at])
            got = claude_read(tmp_path, file=f"~/.claude/projects/-home-jdoe-proj/{SID}.jsonl", offset=offset)
            assert not got["reset"] and got["offset"] <= at, (case, got)
            seen += got["lines"]
            offset = got["offset"]
        want = [json.loads(x) for x in whole.decode().splitlines()]
        assert offset == len(whole) and seen == want, case


@pytest.mark.parametrize("now", ["shorter", "empty"])
def test_a_transcript_rewritten_shorter_is_read_again_from_its_start_once(tmp_path, now):
    """offset past the file's end: "a different file now: from its start" (chat-reader-loop-on-shorter-file). The
    next read from the offset it gave has nothing new: no loop on the same lines."""
    chat = claude_chat(tmp_path)
    rng = random.Random(32)
    chat.write_bytes(b"".join(message(i, rng) for i in range(6)))
    shown = f"~/.claude/projects/-home-jdoe-proj/{SID}.jsonl"
    first = claude_read(tmp_path, file=shown, offset=0)
    new = message(99, rng) if now == "shorter" else b""
    chat.write_bytes(new)
    again = claude_read(tmp_path, file=shown, offset=first["offset"])
    assert again["reset"] and again["offset"] == len(new)
    assert [d["uuid"] for d in again["lines"]] == (["u99"] if new else [])
    later = claude_read(tmp_path, file=shown, offset=again["offset"])
    assert not later["reset"] and later["lines"] == []


def test_a_codex_rollout_rewritten_shorter_is_read_again_from_its_start(tmp_path):
    """chat_codex's reader, the same rule as Claude's."""
    day = tmp_path / ".codex" / "sessions" / "2027" / "03" / "02"
    day.mkdir(parents=True)
    whole = (HERE / "chats" / "codex-calls.jsonl").read_bytes()
    (day / CODEX).write_bytes(whole)
    first = json.loads(bash(tmp_path, chat_codex.read_command(CODEX_SHOWN, 0)).stdout)
    assert first["lines"] and first["offset"] == len(whole)
    head = whole[:whole.index(b"\n") + 1]  # the session_meta line
    (day / CODEX).write_bytes(head)
    again = json.loads(bash(tmp_path, chat_codex.read_command(CODEX_SHOWN, first["offset"])).stdout)
    assert again["reset"] and again["offset"] == len(head) and [d["type"] for d in again["lines"]] == ["session_meta"]


# --- the chat lists (agents/chats.py) ------------------------------------------------------------------------------

def listed(home: Path, agent: str) -> list[str]:
    out = bash(home, chats.command(agent))
    assert out.returncode == 0, out.stderr
    return [c.id for c in chats.parse(out.stdout)]


def good_claude(home: Path) -> None:
    path = home / ".claude" / "projects" / "-home-jdoe" / "good.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "user", "cwd": "/home/jdoe", "message": {"content": "fix the build"}}) + "\n")


def good_codex(home: Path) -> Path:
    day = home / ".codex" / "sessions" / "2027" / "03" / "02"
    day.mkdir(parents=True, exist_ok=True)
    path = day / CODEX
    path.write_text(json.dumps({"type": "session_meta", "payload": {"cwd": "/home/jdoe"}}) + "\n" + json.dumps(
        {"type": "event_msg", "payload": {"type": "user_message", "message": "fix the build"}}) + "\n")
    return day


@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.xfail(strict=True, reason="chats.SCRIPT runs os.path.getmtime and os.stat on every file glob found "
                   "outside its try, so one chat that goes away while the list is read (here: a name whose file is "
                   "gone, as between glob and stat) fails the whole script's net and the picker lists no chats")
def test_a_chat_that_goes_away_while_the_list_is_read_leaves_the_others_listed(tmp_path, agent):
    """The script's own words: "the chat went away while listed" is skipped (except OSError around open)."""
    if agent == "claude":
        good_claude(tmp_path)
        os.symlink(tmp_path / "removed.jsonl", tmp_path / ".claude" / "projects" / "-home-jdoe" / "old.jsonl")
        assert listed(tmp_path, "claude") == ["good"]
    else:
        day = good_codex(tmp_path)
        os.symlink(tmp_path / "removed.jsonl", day / CODEX.replace("01b0aa11", "01b0aa22"))
        assert listed(tmp_path, "codex") == [CODEX[-42:-6]]


@pytest.mark.parametrize("damage", [b"", b'{"type": "user", "cwd": "/x", "mess', b"\x00\xff\xfe junk\n" * 50,
                                    b'{"type":"user","message":{"content":"caf\xe9"}}\n', b"x" * 300_000,
                                    b'{"type": "last-prompt", "lastPrompt": null}\n'])
def test_a_damaged_chat_file_never_hides_the_other_chats(tmp_path, damage):
    """feature-test-plan A8: a transcript cut off, cleared, not UTF-8 or one long line; the others still list."""
    good_claude(tmp_path)
    (tmp_path / ".claude" / "projects" / "-home-jdoe" / "bad.jsonl").write_bytes(damage)
    assert "good" in listed(tmp_path, "claude")


@pytest.mark.parametrize("text", ["", '{"chats": [{"id": "c1", "cwd": "/h"', "[]", '{"chats": null}', '{"chats": {}}',
                                  '{"chats": [{"id": "c1", "cwd": "", "title": "", "first": "", "last": "", '
                                  '"mtime": 1, "size": 2, "dir": "", "pinned": true}]}'])
def test_a_damaged_kept_chat_list_gives_way_to_the_fresh_one(tmp_path, monkeypatch, text):
    """chat_cache.recall: "none kept yet (or damaged): the fresh list comes"; a list from a newer version too."""
    monkeypatch.setattr(chat_cache, "log_dir", lambda: tmp_path)
    chat_cache.remember("wulver\nclaude\n", [chats.Chat("c1", "/h", "t", "f", "l", 1, 2)])
    chat_cache._file("wulver\nclaude\n").write_text(text)
    got = chat_cache.recall("wulver\nclaude\n")
    assert got is None or got == ([], {})


# --- lines and screens of any shape --------------------------------------------------------------------------------

KEYS = ["type", "uuid", "parentUuid", "message", "content", "role", "text", "tool_use_id", "id", "name", "input",
        "payload", "item", "is_error", "isMeta", "attachment", "prompt", "subtype", "cwd", "call_id", "arguments",
        "output", "status", "command", "changes", "path", "results", "url", "update", "sessionUpdate", "kind"]
VALUES = ["user", "assistant", "tool_use", "tool_result", "text", "event_msg", "response_item", "function_call",
          "function_call_output", "item_completed", "UserMessage", "AgentMessage", "CommandExecution", "FileChange",
          "user_message", "agent_message", "system", "queued_command", "compact_boundary", "session_meta",
          "tool_call", "tool_call_update", "agent_message_chunk", "", None, True, 0, -1, 1.5, 10 ** 20, "x" * 50,
          "\ufffd", "<x>", "[Request interrupted by user]"]
KINDS = {"user", "text", "tool", "result", "note", "command", "thinking", "patch", "plan", "image", "search", "edit",
         "file", "error"}


def value(rng: random.Random, depth: int = 0):
    r = rng.random()
    if depth > 3 or r < 0.3:
        return rng.choice(VALUES)
    if r < 0.6:
        return {rng.choice(KEYS): value(rng, depth + 1) for _ in range(rng.randint(0, 6))}
    return [value(rng, depth + 1) for _ in range(rng.randint(0, 4))]


@pytest.mark.parametrize("read", [chat_view.events, chat_codex.events, chat_cursor.events, chat_cursor.grok_events,
                                  chat_agy.events], ids=["claude", "codex", "cursor", "grok", "agy"])
def test_conversation_lines_of_any_shape_give_items_and_no_traceback(read):
    """An agent's new version can write any shape (feature-test-plan A8: the CLIs change weekly); the view gets
    items it knows, each with an id, and never a traceback in place of the chat."""
    rng = random.Random(read.__module__ + read.__name__)
    for case in range(200):
        lines = [value(rng) if rng.random() < 0.3 else {rng.choice(KEYS): value(rng) for _ in range(rng.randint(1, 8))}
                 for _ in range(rng.randint(0, 8))]
        for item in read(lines):
            assert isinstance(item, dict) and isinstance(item.get("kind"), str) and "id" in item, (case, item)
        json.dumps(read(lines))  # what the app gets can be sent


ROWS = ["\u276f ", "\u203a ", "> ", "\u2502", "\u256d", "\u256e", "\u2570", "\u256f", "\u2500" * 30, "1. Yes", "2. No",
        "\u276f 1. Yes", "\u2714 ", "\u23fa ", "\u25cf ", "\x1b[38;5;244m", "\x1b[0m", "\x1b[2m", "\x1b[7m",
        "\x1b]8;;http://x\x07", "esc to interrupt", "shift+tab to cycle", "accept edits on", "plan mode on",
        "Do you want to proceed?", "Press Enter to continue", "esc to cancel", "\u26a0 ",
        "Heads up, you have less than 5% of your 5h limit left", "Paste code here if prompted", "  ", "\t", "Choose",
        "(y/n)", "\u00a0", "\U0001f600", "\ufffd", "\x00", "Working (3s \u2022 esc to interrupt)", "Enter to select",
        "3."]


@pytest.mark.parametrize("parse", [chat_view.parse_screen, chat_codex.parse_screen, chat_cursor.parse_screen,
                                   chat_agy.parse_screen], ids=["claude", "codex", "cursor", "agy"])
def test_a_screen_of_any_text_reads_as_a_state_the_view_can_show(parse):
    """What waits on you comes from the pane: a screen of junk (a new CLI version, a full-screen program) gives flags
    that are flags, a draft without terminal codes, and choices each with a key to press."""
    rng = random.Random(parse.__module__)
    for case in range(300):
        text = "\n".join("".join(rng.choice(ROWS) for _ in range(rng.randint(0, 6))) for _ in range(rng.randint(0, 40)))
        got = parse(text)
        assert all(isinstance(got[k], bool) for k in ("busy", "ready", "box")), (case, text)
        assert isinstance(got["draft"], str) and "\x1b" not in got["draft"], (case, text)
        ask = got["ask"]
        assert ask is None or (isinstance(ask["question"], str) and all(o["key"] for o in ask["options"])), case
        if parse is chat_view.parse_screen and ask:
            for o in ask["options"]:
                chat_view.key_command("hpchub-claude-1-3f2a9c1e", o["key"])  # each can be pressed
