"""Long texts from a chat, a program's answer or a settings file are read in a time that grows with their length, also
when they repeat what is looked for without its end. Each took a minute or more when read from every such place anew;
now all are well under a second, so the limit holds on a busy computer too."""

import json
import time

import pytest

from hpc_hub.agents import agent_usage, chat_agy, chat_ask, chat_cursor, chat_view, newest, research
from hpc_hub.agents.guard_files import headless
from tests.agents.test_agent_usage import LocalHomeSsh
from tests.agents.test_chats import _run, _write
from tests.helpers import on_linux_cluster

LONG = 200_000
LIMIT = 10  # seconds


def long(piece: str) -> str:
    return piece * (LONG // len(piece))


def toml_texts(text):
    from hpc_hub.agents.guard_files import own_folder  # here: it runs on the cluster, and Windows has no grp and pwd
    found = own_folder.toml_texts(text)
    return found, own_folder.TOML_TEXT


def cursor_said(text):
    return chat_cursor.events([{"role": "user", "message": {"content": [{"type": "text", "text": text}]}}])


@pytest.mark.parametrize("read, text", [
    pytest.param(cursor_said, f"<user_query>a{long(' ')}b", id="cursor: spaces"),
    pytest.param(cursor_said, f"<user_query>a{long(chr(10))}b</user_query>", id="cursor: empty rows"),
    pytest.param(cursor_said, long("<user_query>"), id="cursor: opening tags"),
    pytest.param(chat_cursor.parse_models, f"some-model - A{long(' ')}b", id="cursor's models"),
    pytest.param(chat_cursor.parse_models, f"some-model-high - A{long(' ')}b", id="cursor's models with a level"),
    pytest.param(chat_agy.parse_models, f"some-model\tA{long(' ')}b", id="antigravity's models"),
    pytest.param(chat_ask.trimmed, long("+1 lines "), id="left out"),
    pytest.param(lambda text: chat_view.limit_warning([text] * 30), f"⚠ a{' ' * 2000}b", id="a warning's row"),
    pytest.param(lambda text: newest.newer("1.2", text), long("1"), id="a version"),
    pytest.param(research._version, long("1"), id="a tool's version"),
    pytest.param(headless.CODEX_PROVIDER.search, long("\n"), id="codex settings: empty rows"),
    pytest.param(lambda text: headless.CODEX_TABLE.split(text, maxsplit=1), long("\n"), id="codex settings: tables"),
    pytest.param(toml_texts, '"' + long('\\"'), id="a text without an end", marks=on_linux_cluster),
])
def test_a_long_text_is_read_at_once(read, text):
    start = time.monotonic()
    read(text)
    assert time.monotonic() - start < LIMIT


@on_linux_cluster
def test_a_chat_that_starts_with_many_open_paste_tags_is_listed_at_once(tmp_path):
    for i in range(30):
        _write(tmp_path / ".claude/projects/-p" / f"c{i}.jsonl",
               [{"type": "user", "cwd": "/p", "message": {"content": "fix it " + long("<pasted_content ")}}], 1000 + i)
    start = time.monotonic()
    found = _run(tmp_path, "claude")
    assert time.monotonic() - start < LIMIT
    assert len(found) == 30 and all(c.first.startswith("fix it <pasted_content") for c in found)


def usage(home, said):
    folder = home / ".claude/projects/demo"
    folder.mkdir(parents=True)
    text = f"<local-command-stdout>{said}</local-command-stdout>"
    (folder / "a.jsonl").write_text(json.dumps({"type": "user", "message": {"content": text}}) + "\n", encoding="utf-8")
    got = {a["id"]: a for a in agent_usage.read(LocalHomeSsh(home))["agents"]}
    return [(w["label"], w["left"]) for w in got["claude"]["windows"]]


@pytest.mark.parametrize("piece", ["Current week ", "Current week (", "Current session "])
def test_usage_words_again_and_again_are_read_at_once(tmp_path, piece):
    start = time.monotonic()
    assert usage(tmp_path, f"Current session: 5% used\n{long(piece)}") == [("5-hour", 95)]
    assert time.monotonic() - start < LIMIT


def test_usage_is_read_as_claude_prints_it(tmp_path):
    said = "Current session: 5% used · resets 3pm\nCurrent week (all models): 60% left\nCurrent week (Opus) 7% used"
    assert usage(tmp_path, said) == [("5-hour", 95), ("Weekly · all models", 60), ("Weekly · Opus", 93)]


@on_linux_cluster
def test_open_paste_tags_and_whole_ones_in_a_chats_first_words(tmp_path):
    says = ['<pasted_content id="1">a</pasted_content> b', "a <pasted_content b", "a > <pasted_content"]
    for i, said in enumerate(says):
        _write(tmp_path / ".claude/projects/-p" / f"c{i}.jsonl",
               [{"type": "user", "cwd": "/p", "message": {"content": said}}], 1000 - i)
    assert [c.first for c in _run(tmp_path, "claude")] == ["a b", "a <pasted_content b", "a > <pasted_content"]


@on_linux_cluster
@pytest.mark.parametrize("text", [
    'a = "x y"\nb = \'z\'', 'a = """x\n"y" """', "a = '''x\n'y' '''", 'a = "no end \\" b\nc = "d"',
    '"a \\" \'b\' \\" c', '# it\'s "so"\na = "x"', '"a\\\nb"', '"a\\', "", '"""a', '\\"a\\" "b"'])
def test_the_texts_in_a_toml_file_are_those_the_pattern_finds(text):
    found, pattern = toml_texts(text)
    assert found == pattern.findall(text)


@pytest.mark.parametrize("detail, cut", [
    ("a …", True), ("a …  \nb", True), ("… +12", True), ("+12 lines (ctrl+o to expand)", True), ("3 more rows …", True),
    ("+12 lines", False), ("12 lines\nexpand", False), ("expand 12 lines", False), ("a … b", False),
    ("1 lines, 2 rows hidden", True)])
def test_what_says_that_some_is_left_out(detail, cut):
    assert chat_ask.trimmed(detail) is cut


def test_codexs_own_settings_before_its_first_table():
    conf = 'model = "a"\n\n\n  [table]\nmodel = "b"\n[other]\n'
    assert headless.CODEX_TABLE.split(conf, maxsplit=1)[0] == 'model = "a"\n\n\n'
    assert headless.CODEX_PROVIDER.search("\n\n  profile = 'x'")[1] == "profile"
    assert not headless.CODEX_PROVIDER.search("a.profile = 1")


@pytest.mark.parametrize("row, warning", [
    ("⚠ Usage limit near", "Usage limit near"), ("│ ⚠\ufe0f  Usage limit near   │  ", "Usage limit near"),
    ("| ⚠Usage limit near|", "Usage limit near"), ("⚠ Usage limit near │ │", "Usage limit near │"),
    ("a ⚠ Usage limit near", ""), ("⚠", ""), ("⚠  │", "")])
def test_a_warnings_row_without_its_boxs_edges(row, warning):
    assert chat_view.limit_warning([row]) == warning
