"""A chat's first read (agents/chat_view.read): the end of the chat, and further back when that end is pictures.
The reader on the cluster is faked, answering by how much of the end it was asked for."""

import base64
import json
from types import SimpleNamespace

import pytest

from hpc_hub.agents import chat_view

PICTURE = {"type": "user", "uuid": "u2", "message": {"role": "user", "content": [
    {"type": "tool_result", "tool_use_id": "toolu_1", "content": [{"type": "image", "source": {"data": "A" * 40}}]}]}}
USER = {"type": "user", "uuid": "u1", "message": {"role": "user", "content": "Delete the caption."}}
TOOL = {"type": "assistant", "uuid": "a1", "message": {"role": "assistant", "content": [
    {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"file_path": "/home/jdoe/proj/shot.png"}}]}}
LATER = {"type": "assistant", "uuid": "a2", "message": {"role": "assistant", "content": [
    {"type": "text", "text": "Done."}]}}
SESSION = "hpchub-claude-1-3f2a9c1e"


class Reader:
    """What the reader on the cluster would answer: the chat's last lines, by how much of its end is asked for;
    or, asked for the piece before a byte, that piece's lines and where it begins (before: size -> (start, lines))."""

    def __init__(self, tail: dict[int, list[dict]], size: int, before: dict[int, tuple[int, list[dict]]] | None = None):
        self.tail, self.size, self.before, self.asked = tail, size, before or {}, []

    def run(self, cmd: str, timeout: int = 0):
        args = json.loads(base64.b64decode(cmd.rsplit(" ", 5)[1]).decode())  # ... <args> READ STRING LINE WORDS
        first = args["first"] or chat_view.READ_MAX
        self.asked.append(first)
        if args["before"]:
            start, lines = self.before[max(k for k in self.before if k <= first)]
            out = {"file": FILE, "offset": args["before"], "start": start, "size": self.size, "trimmed": start > 0,
                   "lines": lines}
            return SimpleNamespace(stdout=json.dumps(out) + "\n", stderr="", returncode=0)
        at = max(k for k in self.tail if k <= first)
        lines = self.tail[at] if args["offset"] < 0 else self.tail[max(self.tail)]
        out = {"file": FILE, "offset": self.size, "start": self.size - first if first < self.size else 0,
               "size": self.size, "trimmed": first < self.size, "lines": lines}
        return SimpleNamespace(stdout=json.dumps(out) + "\n", stderr="", returncode=0)


FILE = "~/.claude/projects/-home-jdoe-proj/3f2a9c1e.jsonl"


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(chat_view, "READ_MAX", 100)
    monkeypatch.setattr(chat_view, "LINE_MAX", 800)
    monkeypatch.setattr(chat_view, "FIRST_LINES", 2)


def test_a_first_read_goes_back_until_it_holds_a_message_of_yours(small):
    # 2026-12-15: a chat with screenshots in it opened at Claude's last answer alone, "for what prompt?"
    ssh = Reader({100: [LATER], 200: [PICTURE, LATER], 400: [TOOL, PICTURE, LATER], 800: [USER, TOOL, PICTURE, LATER]},
                 size=1000)
    got = chat_view.read(ssh, SESSION)
    assert ssh.asked == [100, 200, 400, 800]
    assert [e["kind"] for e in got["events"]][:1] == ["user"] and got["trimmed"]


def test_a_first_read_stops_at_line_max(small):
    ssh = Reader({100: [LATER], 800: [TOOL, PICTURE, LATER]}, size=5000)  # no message of yours within LINE_MAX
    got = chat_view.read(ssh, SESSION)
    assert ssh.asked == [100, 200, 400, 800] and [e["kind"] for e in got["events"]] == ["tool", "result", "text"]


def test_a_short_chat_and_a_later_read_are_read_once(small):
    ssh = Reader({100: [USER, TOOL, LATER]}, size=90)
    assert chat_view.read(ssh, SESSION)["trimmed"] is False and ssh.asked == [100]
    ssh = Reader({100: [LATER]}, size=1000)
    chat_view.read(ssh, SESSION, file="~/.claude/projects/-home-jdoe-proj/3f2a9c1e.jsonl", offset=900)
    assert ssh.asked == [100]


def test_a_read_says_where_its_earliest_line_begins(small):
    ssh = Reader({100: [USER, TOOL, PICTURE, LATER]}, size=1000)
    assert chat_view.read(ssh, SESSION)["start"] == 900


def test_a_scroll_to_the_top_reads_the_piece_before_asking_bigger_past_a_picture(small):
    # 2026-12-15: "if the user scrolls up, it should fetch the previous chats"
    ssh = Reader({}, size=1000, before={100: (900, []), 200: (800, []), 400: (500, [USER, TOOL, PICTURE])})
    got = chat_view.read_before(ssh, SESSION, FILE, before=900)
    assert ssh.asked == [100, 200, 400]  # a READ_MAX piece inside the picture holds no line: bigger
    assert [e["kind"] for e in got["events"]] == ["user", "tool", "result"]
    assert got["start"] == 500 and got["trimmed"] is True
    ssh = Reader({}, size=1000, before={100: (0, [USER])})
    got = chat_view.read_before(ssh, SESSION, FILE, before=100)
    assert got["start"] == 0 and got["trimmed"] is False and ssh.asked == [100]  # the file's start: no more


def test_a_read_back_stops_at_line_max(small):
    ssh = Reader({}, size=9000, before={100: (8900, [])})  # a line longer than LINE_MAX before: nothing, no further
    got = chat_view.read_before(ssh, SESSION, FILE, before=9000)
    assert ssh.asked == [100, 200, 400, 800] and got["events"] == [] and got["start"] == 8900


def test_many_lines_are_enough_without_a_message_of_yours():
    assert chat_view.enough([TOOL] * (10 * chat_view.FIRST_LINES))
    assert not chat_view.enough([TOOL] * chat_view.FIRST_LINES)
    assert chat_view.enough([USER] + [TOOL] * chat_view.FIRST_LINES)
