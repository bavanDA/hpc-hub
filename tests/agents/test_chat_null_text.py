"""A text block without its text (null in the agent's file) is an empty one: the rest of the chat is read."""

import pytest

from hpc_hub.agents import chat_codex, chat_cursor, chat_view, chats

BLOCKS = [{"type": "text", "text": None}, {"type": "text", "text": "Hello"}]


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_claude(role):
    got = chat_view.events([{"type": role, "uuid": "u1", "message": {"role": role, "content": BLOCKS}}])
    assert [e["text"].strip() for e in got] == ["Hello"]


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_cursor(role):
    got = chat_cursor.events([{"role": role, "_at": 0, "message": {"content": BLOCKS}}])
    assert [e["text"].strip() for e in got] == ["Hello"]


def test_chatgpts_thinking():
    out = []
    chat_codex._item({"type": "Reasoning", "summary": BLOCKS}, "u1", out)
    assert out[0]["input"] == {"text": "Hello"}


def test_the_list_of_chats():
    given = {}
    exec(chats.SCRIPT[chats.SCRIPT.index("def text(c):"):chats.SCRIPT.index("def claude(")], given)
    assert given["text"](BLOCKS) == "Hello"


def test_cursors_live_text():
    assert chat_cursor._texts(BLOCKS) == "Hello"
