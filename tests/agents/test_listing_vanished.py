"""A chat file that is gone between glob and stat (deleted meanwhile, or a link to nothing, which glob lists) never
fails a whole listing or read on the cluster: the cluster-side scripts skip it and go on with the others.
The scripts run in a
local python3 with a made-up home."""

import json
import os
import shlex
import subprocess
import sys

import pytest

from hpc_hub.agents import agent_usage, chat_agy, chat_codex, chat_cursor, chat_view

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the cluster's python3 and links")
TAG = "abcd1234"
UUID = "abcd1234-0000-4000-8000-00000000000a"


def run(home, line: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX", "CURSOR", "GROK"))}
    env["HOME"] = str(home)
    return subprocess.run(["bash", "-c", line.replace("python3 -I -c", shlex.quote(sys.executable) + " -c", 1)],
                          env=env, capture_output=True, text=True, timeout=60)


def answer(home, line: str) -> dict:
    res = run(home, line)
    assert res.returncode == 0, res.stderr[-600:]
    return json.loads(res.stdout.strip().splitlines()[-1])


def dangling(where, name):
    os.symlink(where / "gone.jsonl", where / name)


def claude_chat(home):
    d = home / ".claude" / "projects" / "-home-jdoe-proj"
    d.mkdir(parents=True)
    (d / f"{TAG}-0000-good.jsonl").write_text(json.dumps({"type": "user", "cwd": "/home/jdoe/proj",
                                                          "message": {"content": "hi"}}) + "\n")
    return d


def test_claude_where_finds_the_chat_with_a_dangling_link_beside_it(tmp_path):
    """chat_view.WHERE."""
    d = claude_chat(tmp_path)
    line = f"python3 -I -c {shlex.quote(chat_view.WHERE)} {TAG} hpchub-claude-1-1"
    before = answer(tmp_path, line)
    assert before["folder"] == "/home/jdoe/proj"
    dangling(d, f"{TAG}-0001-old.jsonl")
    assert answer(tmp_path, line) == before


def test_the_claude_usage_card_stays_with_a_dangling_chat_link(tmp_path):
    """agent_usage.read_claude."""
    d = claude_chat(tmp_path)
    with open(d / f"{TAG}-0000-good.jsonl", "a") as f:  # what Claude logs of its limits: the card shows them
        f.write(json.dumps({"type": "system", "rate_limits": {"five_hour": {"utilization": 0.25}}}) + "\n")
    line = f"python3 -I -c {shlex.quote(agent_usage.SCRIPT)}"
    assert "claude" in [a["id"] for a in answer(tmp_path, line)["agents"]]
    dangling(d, "old.jsonl")
    assert "claude" in [a["id"] for a in answer(tmp_path, line)["agents"]]


def cursor_chat(home):
    d = home / ".cursor" / "projects" / "home-jdoe-proj" / "agent-transcripts"
    (d / f"{TAG}-good").mkdir(parents=True)
    (d / f"{TAG}-good" / f"{TAG}-good.jsonl").write_text(json.dumps({"role": "user", "message": {
        "content": [{"type": "text", "text": "hi"}]}}) + "\n")
    (d / f"{TAG}-old").mkdir()
    return d


def test_cursor_where_finds_the_chat_with_a_dangling_link_beside_it(tmp_path):
    """chat_cursor.WHERE."""
    d = cursor_chat(tmp_path)
    line = f"python3 -I -c {shlex.quote(chat_cursor.WHERE)} {TAG}"
    before = run(tmp_path, line)
    assert before.returncode == 0, before.stderr[-300:]
    dangling(d / f"{TAG}-old", f"{TAG}-old.jsonl")
    after = run(tmp_path, line)
    assert after.returncode == 0 and after.stdout == before.stdout, after.stderr[-300:]


def test_a_claude_chat_read_by_its_tag_with_a_dangling_link_beside_it(tmp_path):
    """chat_view.SCRIPT's tag lookup and its newer-file check (after /clear)."""
    d = claude_chat(tmp_path)
    dangling(d, f"{TAG}-0001-old.jsonl")
    got = answer(tmp_path, chat_view.read_command(TAG))
    assert got.get("lines") and "good" in got["file"], got
    dangling(d, "zz-after-clear.jsonl")
    again = answer(tmp_path, chat_view.read_command(TAG, file=got["file"], offset=0, ago=60,
                                                    session="hpchub-claude-1-1"))
    assert "good" in again["file"], again


def test_the_other_codex_chats_are_found_with_a_dangling_link_beside_them(tmp_path):
    """chat_codex.SCRIPT, and chat_codex.OTHERS (after /new)."""
    day = tmp_path / ".codex" / "sessions" / "2026" / "12" / "19"
    day.mkdir(parents=True)
    name = f"rollout-2026-12-19T10-00-00-{UUID}.jsonl"
    (day / name).write_text(json.dumps({"type": "session_meta", "payload": {"cwd": "/home/jdoe"}}) + "\n" + json.dumps(
        {"type": "event_msg", "payload": {"type": "user_message", "message": "fix the build"}}) + "\n")
    os.symlink(day / "rollout-gone.jsonl", day / name.replace("000a", "000b"))  # a link to a session file now gone
    got = answer(tmp_path, chat_codex.read_command(f"~/.codex/sessions/2026/12/19/{name}", offset=0))
    assert name in got["file"], got
    other = name.replace("000a", "000c")
    (day / other).write_text((day / name).read_text())
    others = answer(tmp_path, f"python3 -I -c {shlex.quote(chat_codex.OTHERS)} '~/.codex/sessions/2026/12/19/{name}'")
    assert [os.path.basename(o["file"]) for o in others] == [other], others


def test_a_cursor_chat_read_by_its_tag_with_a_dangling_link_beside_it(tmp_path):
    """chat_cursor.SCRIPT's tag lookup."""
    d = cursor_chat(tmp_path)
    dangling(d / f"{TAG}-old", f"{TAG}-old.jsonl")
    got = answer(tmp_path, chat_cursor.read_command(TAG))
    assert f"{TAG}-good.jsonl" in got["file"], got
    again = answer(tmp_path, chat_cursor.read_command(TAG, file=got["file"], offset=0, ago=60))
    assert f"{TAG}-good.jsonl" in again["file"], again


def agy_chats(home):
    conv = home / ".gemini" / "antigravity-cli" / "conversations"
    conv.mkdir(parents=True)
    import sqlite3
    con = sqlite3.connect(conv / f"{UUID}.db")  # as agy writes it (tests/agents/test_chat_agy.py store)
    con.execute("create table steps (idx integer primary key, step_type integer, status integer, step_payload blob)")
    con.execute("create table trajectory_metadata_blob (id text primary key, data blob)")
    con.commit()
    con.close()
    os.symlink(conv / "gone.db", conv / f"{UUID[:-1]}b.db")
    return conv


def test_an_agy_chat_found_by_its_tag_with_a_dangling_link_beside_it(tmp_path):
    """chat_agy.SCRIPT and chat_agy.WHERE (conversations/<tag>*.db)."""
    agy_chats(tmp_path)
    res = run(tmp_path, chat_agy.read_command(TAG))
    assert res.returncode == 0, res.stderr[-600:]
    where = answer(tmp_path, f"python3 -I -c {shlex.quote(chat_agy.WHERE)} {TAG}")
    assert where.get("chat_id", where.get("id", "")) == UUID, where


def test_the_agy_usage_card_stays_with_a_dangling_file_in_its_folder(tmp_path):
    """agent_usage.read_agy's cache files."""
    agy = tmp_path / ".gemini" / "antigravity-cli"
    (agy / "cache").mkdir(parents=True)
    (agy / "cache" / "quota.json").write_text(json.dumps({"buckets": [
        {"label": "Gemini", "remainingFraction": 0.5, "resetTime": "2026-12-20T00:00:00Z"}]}))
    line = f"python3 -I -c {shlex.quote(agent_usage.SCRIPT)}"
    assert "agy" in [a["id"] for a in answer(tmp_path, line)["agents"]]
    os.symlink(agy / "gone.json", agy / "cache" / "old.json")
    assert "agy" in [a["id"] for a in answer(tmp_path, line)["agents"]]
