"""The tags Claude puts in a message (a command, what it printed, a long paste) and a hook's refusal: found in a time
that grows with the text, also when an opening tag repeats without an end, and as the plain patterns find them."""

import random
import re

import pytest

from hpc_hub.agents import chat_view
from tests.helpers import cpu_seconds

COMMAND = re.compile(r"<command-name>(.*?)</command-name>", re.S)
ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
STDOUT = re.compile(r"<local-command-stdout>(.*?)</local-command-stdout>", re.S)
PASTED = re.compile(r'<pasted_content id="([^"]*)">\n?(.*?)\n?</pasted_content(?: id="\1")?>', re.S)
HOOK = re.compile(r"^(\w+) operation blocked by hook:\s*(.*?)\s*(?:\n\s*Original prompt:.*)?$", re.S)
BLOCKED = "UserPromptSubmit operation blocked by hook:"
LONG = chat_view.WORDS_MAX


def user(text: str) -> list[dict]:
    return [{"type": "user", "uuid": "u1", "message": {"role": "user", "content": text}}]


def texts(pieces: list[str], n: int, seed: int) -> list[str]:
    rnd = random.Random(seed)
    return ["".join(rnd.choices(pieces, k=rnd.randint(1, 9))) for _ in range(n)]


@pytest.mark.parametrize("piece", [
    "<command-name>", "<command-name>x</command-name><command-args>", "<local-command-stdout>",
    '<pasted_content id="b253">', '<pasted_content id="b253">\n</pasted_content id="', '<pasted_content id="',
    '<pasted_content id="1"></pasted_content id="2">', "</pasted_content>",
    '<pasted_content id="1">a</pasted_content>'])
def test_a_long_message_with_a_tag_again_and_again_is_read_at_once(piece):
    text = piece * (LONG // len(piece))
    start = cpu_seconds()
    chat_view.events(user(text))
    chat_view._unpasted("x" + text)
    assert cpu_seconds() - start < 10  # under 1 second here; a search from each tag took a minute


@pytest.mark.parametrize("piece", [" ", "\n", "\n ", "Original prompt:", "\nOriginal prompt", "a \n"])
def test_a_long_refusal_of_a_hook_is_read_at_once(piece):
    text = f"{BLOCKED} why{piece * (LONG // len(piece))}end"
    start = cpu_seconds()
    assert chat_view._blocked(text)
    assert cpu_seconds() - start < 10


def test_pastes_are_taken_out_as_the_plain_pattern_does():
    pieces = ['<pasted_content id="1">', '<pasted_content id="2">', '<pasted_content id="">', "</pasted_content>",
              '</pasted_content id="1">', '</pasted_content id="2">', '</pasted_content id="">', "\n", "a", " ", '"',
              ">", '<pasted_content id="', '</pasted_content id="', "</pasted_content"]
    for text in texts(pieces, 40_000, 1):
        assert chat_view._unpasted(text) == PASTED.sub(lambda m: m[2], text).strip(), repr(text)


def test_commands_and_what_they_printed_are_found_as_the_plain_patterns_do():
    tags = ("command-name", "command-args", "local-command-stdout")
    pieces = [x for tag in tags for x in (f"<{tag}>", f"</{tag}>", f"<{tag}>/a</{tag}>")] + ["\n", "a", " ", "<", ">"]
    for text in texts(pieces, 40_000, 2):
        for tag, plain in zip(tags, (COMMAND, ARGS, STDOUT), strict=True):
            m = plain.search(text)
            assert chat_view._tagged(text, tag) == (m[1] if m else None), repr(text)
        out = []
        chat_view._local({}, text, "u1", out)  # only what starts with one of them
        got = {e["kind"]: e["text"] for e in out}
        name, args, said = COMMAND.search(text), ARGS.search(text), STDOUT.search(text)
        if text.startswith("<command-") and name:
            assert got == {"command": " ".join(x for x in (name[1], args[1] if args else "") if x.strip()).strip()}
        elif text.startswith("<local-command-stdout"):  # its end may be missing: a very long text is cut on the way
            assert got.get("note", "").strip() == (said[1] if said else text.split("stdout>", 1)[1]).strip(), repr(text)
        else:
            assert got == {}, repr(text)


def test_a_hooks_reason_is_found_as_the_plain_pattern_does(monkeypatch):
    monkeypatch.setattr(chat_view, "t", lambda key, **kw: kw.get("why", "none"))
    pieces = ["Original prompt:", "\n", " ", "\t", "a", "b c", "Original", BLOCKED]
    for tail in texts(pieces, 40_000, 3):
        text = BLOCKED + tail
        assert chat_view._blocked(text) == (HOOK.match(text.strip())[2].strip() or "none"), repr(text)
