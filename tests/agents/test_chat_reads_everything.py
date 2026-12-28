"""Nothing said in a chat goes missing from the Chat view: odd characters, messages that look like tags, the same words
twice, shell lines, command output, pictures. Lines as Claude Code 2.1.355 writes them, read by the real script."""

import json
import os
import subprocess

import pytest

from hpc_hub.agents import agent_usage, chat_codex, chat_cursor, chat_view, chats
from tests.helpers import on_linux_cluster

SID = "3f2a9c1e-0000-4000-8000-000000000001"
HUMAN = {"kind": "human"}
SEPARATORS = "one\u2028two\u2029three\x85four\x0bfive\x0csix\x1cseven"  # PDFs, web pages and Word are full of these


def said(text, uid="u1", **more):
    return {"type": "user", "uuid": uid, "message": {"role": "user", "content": text}, **more}


def queued(text, uid, **more):
    return {"type": "attachment", "uuid": uid, "attachment": {"type": "queued_command", "prompt": text, **more}}


def result(content, tool="toolu_1"):
    return said([{"type": "tool_result", "tool_use_id": tool, "content": content}], "r1")


def shown(*lines):
    return [(e["kind"], e.get("text", e.get("name"))) for e in chat_view.events(list(lines))]


def bash(home, line):
    out = subprocess.run(["bash", "-c", line], capture_output=True, text=True, env={**os.environ, "HOME": str(home)})
    assert out.returncode == 0, out.stderr
    return out.stdout


def write(path, *lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines), encoding="utf-8")


@on_linux_cluster
def test_a_line_with_other_line_separators_is_one_line(tmp_path):
    write(tmp_path / f".claude/projects/-p/{SID}.jsonl", said(SEPARATORS), said("next", "u2"))
    got = json.loads(bash(tmp_path, chat_view.read_command(SID[:8])))
    assert [d["message"]["content"] for d in got["lines"]] == [SEPARATORS, "next"]


@on_linux_cluster
def test_the_list_of_chats_and_the_usage_read_them_too(tmp_path):
    write(tmp_path / f".claude/projects/-p/{SID}.jsonl", said(SEPARATORS, cwd="/p"))
    assert chats.parse(bash(tmp_path, chats.command("claude")))[0].first == SEPARATORS
    source = agent_usage.SCRIPT[agent_usage.SCRIPT.index("def tail_lines"):agent_usage.SCRIPT.index("def small_json")]
    space: dict = {"os": os}
    exec(source, space)
    path = tmp_path / f".claude/projects/-p/{SID}.jsonl"
    assert [json.loads(x)["cwd"] for x in space["tail_lines"](str(path)) if x] == ["/p"]


@pytest.mark.parametrize("text", ["<div> is not centred, why?", "<- this is wrong", "<p>one</p>\n<p>two</p>", "<3",
                                  "Caveat: the data is old"])
@pytest.mark.parametrize("origin", [{"origin": HUMAN}, {}], ids=["now", "older"])
def test_a_message_that_looks_like_a_tag_is_yours(text, origin):
    if text.startswith("Caveat:") and not origin:
        return  # older Claudes start their own note that way
    assert shown(said(text, **origin)) == [("user", text)]
    assert shown(queued(text, "q1", **origin)) == [("user", text)]


@pytest.mark.parametrize("line", [
    said("<task-notification>\n<task-id>b1</task-id>", origin={"kind": "task-notification"}),
    said("<some-new-tag>x", origin={"kind": "something-new"}),
    said("<task-notification>\n<task-id>b1</task-id>"),
    said("<agent-message from=\"a1\">\nreport"),
    said("<system-reminder>x</system-reminder>"),
    said("<local-command-caveat>x</local-command-caveat>", isMeta=True),
    said("<div>", isMeta=True, origin=HUMAN),
    queued("<task-notification>\n<task-id>b1</task-id>", "q", commandMode="task-notification"),
])
def test_what_claude_tells_itself_stays_out(line):
    assert shown(line) == []


@on_linux_cluster
def test_the_first_message_of_a_chat_in_the_list(tmp_path):
    write(tmp_path / ".claude/projects/-p/aaa.jsonl", said("<system-reminder>x</system-reminder>", cwd="/p"),
          said('<pasted_content id="b2">\n<div>long</div>\n</pasted_content id="b2">\nwhy?', "u2", origin=HUMAN))
    write(tmp_path / ".claude/projects/-p/bbb.jsonl", said("<div> is not centred", cwd="/p", origin="me"))
    first = {c.id: c.first for c in chats.parse(bash(tmp_path, chats.command("claude")))}
    assert first == {"aaa": "<div>long</div>\n\nwhy?", "bbb": "<div> is not centred"}


def test_the_same_words_twice_are_two_messages():
    tool = {"type": "assistant", "uuid": "a", "message": {"content": [{"type": "tool_use", "id": "toolu_1",
                                                                      "name": "Bash", "input": {}}]}}
    two = [queued("continue", "q1", origin=HUMAN), queued("continue", "q2", origin=HUMAN)]
    assert shown(tool, *two) == [("tool", "Bash"), ("user", "continue"), ("user", "continue")]
    assert shown(said("continue"), result("ok"), said("continue", "u2")) == [
        ("user", "continue"), ("result", "ok"), ("user", "continue")]


def test_a_queued_message_written_again_as_a_plain_one_is_one():
    assert shown(queued("go on", "q1"), result("ok"), said("go on", "u2")) == [("user", "go on"), ("result", "ok")]
    assert shown(queued("go on", "q1"), queued("go on", "q2"), said("go on", "u2"), said("go on", "u3")) == [
        ("user", "go on")] * 2


def test_a_shell_line_shows_as_a_command_with_its_output():
    got = chat_view.events([
        said("<bash-input>echo '<b> & \"x\"'; echo oops >&2</bash-input>", "u1"),
        said("<bash-stdout>&lt;b&gt; &amp; \"x\" &amp;lt;\n</bash-stdout><bash-stderr>oops\n</bash-stderr>", "u2",
             parentUuid="u1")])
    assert (got[0]["kind"], got[0]["name"], got[0]["input"]) == ("tool", "Bash", {
        "command": "echo '<b> & \"x\"'; echo oops >&2"})
    assert got[1]["kind"] == "result" and got[1]["tool"] == got[0]["id"]
    assert got[1]["text"] == "<b> & \"x\" &lt;\noops"
    quiet = said("<bash-stdout></bash-stdout><bash-stderr></bash-stderr>", "u2", parentUuid="u1")
    assert chat_view.events([quiet])[0]["text"] == ""  # it ran, with nothing to say: not "running" for ever


def test_a_command_claude_answers_itself_shows_with_its_answer():
    name = ("<command-name>/context</command-name>\n  <command-message>context</command-message>\n"
            "<command-args></command-args>")
    lines = [{"type": "system", "subtype": "local_command", "uuid": "s1", "content": name},
             {"type": "system", "subtype": "local_command", "uuid": "s2",
              "content": "<local-command-stdout> \x1b[1mContext usage\x1b[22m\n\x1b[37m33k/400k\x1b[39m"
                         "</local-command-stdout>"},
             {"type": "system", "subtype": "turn_duration", "uuid": "s3", "content": None}]
    assert shown(*lines) == [("command", "/context"), ("note", " Context usage\n33k/400k")]


@on_linux_cluster
@pytest.mark.parametrize("before, after", [
    ("<bash-stdout>", "</bash-stdout><bash-stderr></bash-stderr>"),
    ("<local-command-stdout>", "</local-command-stdout>"), ("<bash-input>", "</bash-input>")])
def test_a_very_long_answer_whose_end_is_cut_off_still_shows(tmp_path, before, after):
    """Long text is cut on the way, and its closing tag with it."""
    write(tmp_path / f".claude/projects/-p/{SID}.jsonl", said(before + "row\n" * 200_000 + after, parentUuid="u0"))
    got = chat_view.events(json.loads(bash(tmp_path, chat_view.read_command(SID[:8], offset=0)))["lines"])
    said_there = got[0].get("text") or got[0]["input"]["command"]
    assert said_there.startswith("row\nrow") and "more characters]" in said_there


def test_a_very_long_message_to_cursor_shows():
    cut = "<timestamp>x</timestamp>\n<user_query>\nfix this" + "x" * 9 + "\n[5 more characters]"
    assert chat_cursor._said(cut) == "fix thisxxxxxxxxx\n[5 more characters]"
    assert chat_cursor._said("<user_query>\nhi\n</user_query>") == "hi"
    assert chat_cursor._said("<system_reminder>x") == ""


IMAGE = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}


def test_a_picture_is_said_to_be_one():
    assert shown(result([IMAGE])) == [("result", "(picture)")]
    assert shown(result([{"type": "text", "text": "Page 1"}, IMAGE])) == [("result", "Page 1\n(picture)")]
    assert shown(result([{"type": "tool_reference", "tool_name": "ExitPlanMode"}])) == [("result", "ExitPlanMode")]
    assert shown(said([IMAGE], origin=HUMAN)) == [("user", "(picture)")]
    assert shown(said([IMAGE, {"type": "text", "text": "what is this?"}], origin=HUMAN)) == [("user", "what is this?")]


# -- a ChatGPT chat with a line longer than one read

ROLLOUT = "~/.codex/sessions/2027/03/02/rollout-2027-03-02T14-30-00-01b0aa11-0000-7000-8000-000000000001.jsonl"


def agent(text):
    return {"type": "event_msg", "payload": {"type": "agent_message", "message": text}}


def codex(home, **args):
    return json.loads(bash(home, chat_codex.read_command(ROLLOUT, **args)))


@on_linux_cluster
@pytest.mark.parametrize("size", [5_000, 50_000], ids=["read-whole", "left-out"])
def test_a_chatgpt_chat_goes_on_past_a_very_long_line(tmp_path, monkeypatch, size):
    monkeypatch.setattr(chat_codex, "READ_MAX", 1_000)
    monkeypatch.setattr(chat_codex, "LINE_MAX", 16_000)
    monkeypatch.setattr(chat_codex, "STRING_MAX", 100)
    path = tmp_path / ROLLOUT[2:]
    write(path, agent("before"), agent("x" * size), agent("after"))
    seen, offset = [], 0
    for _ in range(80):
        got = codex(tmp_path, offset=offset)
        seen += [d["payload"]["message"][:6] for d in got["lines"]]
        offset = got["offset"]
        if offset == path.stat().st_size:
            break
    assert seen == ["before"] + (["xxxxxx"] if size < 16_000 else []) + ["after"]


@on_linux_cluster
def test_a_long_line_still_being_written_is_waited_for(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_codex, "READ_MAX", 1_000)
    path = tmp_path / ROLLOUT[2:]
    write(path, agent("before"))
    start = path.stat().st_size
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(agent("x" * 5_000))[:4_000])
    assert (codex(tmp_path, offset=start)["offset"], codex(tmp_path, offset=start)["lines"]) == (start, [])


@on_linux_cluster
def test_a_chatgpt_chat_that_ends_in_a_very_long_line_opens_with_what_came_before(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_codex, "READ_MAX", 1_000)
    write(tmp_path / ROLLOUT[2:], *[agent(f"m{i}" + "y" * 90) for i in range(30)],
          {"type": "response_item", "payload": {"type": "message", "content": "x" * 5_000}})
    monkeypatch.setattr(chat_codex.codex_where, "find", lambda *a: type("F", (), {"path": ROLLOUT})())
    ssh = type("S", (), {"run": lambda _, line, timeout=60: subprocess.run(
        ["bash", "-c", line], capture_output=True, text=True, env={**os.environ, "HOME": str(tmp_path)})})()
    got = chat_codex.read(ssh, "hpchub-codex-1700001-ab12cd34")
    assert any(e["text"].startswith("m29") for e in got["events"])
