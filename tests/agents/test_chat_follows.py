"""A tab's Chat view shows the chat that goes on in that tab: also after /clear, /resume, /branch, /compact, a restart
or a reload of the app, and whatever other chats of the same folder do. The lines are as Claude Code 2.1.355 and Codex
0.172 write them (paths and texts made up); the histories are generated."""

import base64
import json
import os
import random
import subprocess
import uuid
from datetime import datetime, timezone

import pytest

from hpc_hub.agents import chat_ask, chat_codex, chat_cursor, chat_view

T0 = 1_790_000_000
FOLDER = "/home/jdoe/proj"


class Remote:
    """ssh.run on this machine, with the made-up home."""
    def __init__(self, home):
        self.home, self.ran = home, []

    def run(self, cmd, timeout=60):
        self.ran.append(cmd)
        return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True,
                              env={**os.environ, "HOME": str(self.home), "TZ": "UTC"})


def stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Claudes:
    """Claude tabs in one folder, and what each writes: its chats and ~/.claude/sessions/<pid>.json."""
    def __init__(self, home, tells=True):
        self.home, self.now, self.tells, self.pids, self.said = home, T0, tells, 100, 0
        self.folder = home / ".claude" / "projects" / "-home-jdoe-proj"
        self.folder.mkdir(parents=True)
        self.sessions = home / ".claude" / "sessions"
        self.sessions.mkdir()

    def write(self, chat, *rows):
        self.now += 60
        path = self.folder / f"{chat}.jsonl"
        with open(path, "a") as f:
            f.write("".join(json.dumps({"sessionId": chat, **r}) + "\n" for r in rows))
        os.utime(path, (self.now, self.now))

    def row(self, text, **more):
        self.said += 1
        return {"type": "user", "uuid": f"u{self.said}", "timestamp": stamp(self.now + 60), "cwd": FOLDER,
                "message": {"role": "user", "content": text}, **more}


class Tab:
    def __init__(self, claudes, resumes=""):
        self.all, self.chat = claudes, resumes or str(uuid.UUID(int=random.getrandbits(128), version=4))
        self.name = f"hpchub-claude-{random.randrange(10**6, 10**7)}-{self.chat[:8]}"
        self.pane, self.pid = f"@{random.randrange(9)}.%{random.randrange(9)}", 0
        self.start()

    def start(self):
        self.all.pids += 1
        self.all.now += 5
        self.pid, self.began = self.all.pids, self.all.now
        self.tell()

    def tell(self):
        (self.all.sessions / f"{self.pid}.json").write_text(json.dumps({
            "pid": self.pid, "sessionId": self.chat, "startedAt": self.began * 1000, "kind": "interactive",
            **({"tmux": f"{self.name}:{self.pane}"} if self.all.tells else {})}))

    def say(self):
        self.all.write(self.chat, self.all.row(f"message {self.all.said}"))

    def compact(self):
        self.all.write(self.chat, {"type": "system", "subtype": "compact_boundary", "uuid": f"b{self.all.now}",
                                   "cwd": FOLDER})

    def clear(self):
        was, self.chat = self.chat, str(uuid.UUID(int=random.getrandbits(128), version=4))
        if (self.all.folder / f"{was}.jsonl").exists():
            self.all.write(was, {"type": "cost-state"})
        self.all.write(self.chat, {"type": "mode", "mode": "normal"},
                       {"type": "derived-from", "v": 1, "sessions": [
                           {"type": "claude_code_session", "id": was, "via": "clear"}]},
                       self.all.row("<command-name>/clear</command-name>"))
        self.tell()

    def branch(self):
        path = self.all.folder / f"{self.chat}.jsonl"
        if not path.exists():
            return
        rows = [json.loads(x) for x in path.read_text().splitlines()]
        self.chat = str(uuid.UUID(int=random.getrandbits(128), version=4))
        self.all.write(self.chat, *({**r, "sessionId": self.chat} for r in rows if r.get("uuid")))
        self.tell()

    def resume(self, chat):
        self.chat = chat
        self.all.write(chat, {"type": "mode", "mode": "normal"})
        self.tell()

    def end(self, killed=False):
        if not killed:
            (self.all.sessions / f"{self.pid}.json").unlink()


@pytest.fixture
def claudes(tmp_path):
    return Claudes(tmp_path)


def shown(claudes, tab, file="", offset=-1, ago=0.0) -> dict:
    return chat_view.read(Remote(claudes.home), tab.name, file, offset, ago)


def chat_of(got: dict) -> str:
    return "" if got.get("waiting") else os.path.basename(got["file"])[:-len(".jsonl")]


@pytest.mark.parametrize("seed", range(25))
def test_each_tab_shows_its_own_chat_whatever_the_others_do(tmp_path, seed):
    """Two to three tabs in one folder, 14 steps each time: what the view that stayed open shows, what one opened
    just now shows, what Restart resumes, and where a cut question's whole text is looked for."""
    random.seed(seed)
    c = Claudes(tmp_path)
    tabs = [Tab(c) for _ in range(random.randint(2, 3))]
    views = {t.name: ("", -1) for t in tabs}
    for _ in range(14):
        tab = random.choice(tabs)
        what = random.choice(("say", "say", "clear", "compact", "branch", "resume", "restart"))
        if what == "resume":
            saved = [p.stem for p in c.folder.glob("*.jsonl") if p.stem not in {t.chat for t in tabs}]
            if not saved:
                continue
            tab.resume(random.choice(saved))
        elif what == "restart":
            tab.end(killed=random.random() < 0.5)
            tab.start()
        else:
            getattr(tab, what)()
        for one in tabs:
            if not (c.folder / f"{one.chat}.jsonl").exists():
                continue
            got = shown(c, one, *views[one.name])
            assert chat_of(got) == one.chat, f"after {what}"
            views[one.name] = (got["file"], got["offset"])
            assert chat_of(shown(c, one)) == one.chat, f"opened again after {what}"
            assert chat_view.where(Remote(c.home), one.name) == {"chat_id": one.chat, "folder": FOLDER}


@pytest.mark.parametrize("tells", [True, False])  # False: a Claude that doesn't say which tab it runs in
@pytest.mark.parametrize("seed", range(6))
def test_an_ended_tab_goes_on_with_the_chat_it_had_after_clear(tmp_path, seed, tells):
    random.seed(seed)
    c = Claudes(tmp_path, tells)
    mine, other = Tab(c), Tab(c)
    for tab in (mine, other):
        tab.say()
    for _ in range(random.randint(1, 3)):
        mine.clear()
        other.say()
        if random.random() < 0.7:
            mine.say()
    other.clear()
    other.say()
    mine.end()
    assert chat_view.where(Remote(c.home), mine.name) == {"chat_id": mine.chat, "folder": FOLDER}
    assert chat_of(shown(c, mine)) == mine.chat


def test_a_chat_taken_up_again_after_clear_is_the_tabs_chat(claudes):
    tab = Tab(claudes)
    first = tab.chat
    tab.say()
    tab.clear()
    tab.say()
    tab.resume(first)
    tab.say()
    tab.end()
    assert chat_view.where(Remote(claudes.home), tab.name)["chat_id"] == first


def test_after_clear_the_new_chat_adds_to_the_view_and_a_resumed_one_takes_its_place(claudes):
    tab, first = Tab(claudes), None
    first = tab.chat
    tab.say()
    was = shown(claudes, tab)
    tab.clear()
    tab.say()
    got = shown(claudes, tab, was["file"], was["offset"])
    assert not got["reset"] and [e["text"] for e in got["events"] if e["kind"] == "user"] == ["message 2"]
    tab.resume(first)
    back = shown(claudes, tab, got["file"], got["offset"])
    assert back["reset"] and [e["text"] for e in back["events"] if e["kind"] == "user"] == ["message 0"]


def test_the_agents_of_a_claude_in_other_panes_are_not_the_tabs_chat(claudes):
    tab = Tab(claudes)
    tab.pane = "@2.%4"
    tab.tell()
    tab.say()
    helper = Tab(claudes)
    helper.name, helper.pane = tab.name, "@2.%7"
    helper.tell()
    helper.say()
    assert chat_of(shown(claudes, tab)) == tab.chat


def test_a_cut_questions_text_is_looked_for_in_the_chat_that_goes_on(claudes):
    tab = Tab(claudes)
    tab.say()
    tab.clear()
    call = {"type": "tool_use", "id": "toolu_9", "name": "Bash", "input": {"command": "make all"}}
    claudes.write(tab.chat, {"type": "assistant", "message": {"content": [call]}})
    out = Remote(claudes.home).run(chat_ask.calls_command(tab.name[-8:], tab.name))
    assert [x["id"] for x in json.loads(out.stdout)["calls"]] == ["toolu_9"]


def test_an_older_claude_is_followed_to_the_first_chat_begun_after_clear(tmp_path):
    """It says neither its tab nor what a chat came from: the time of /clear tells, by the cluster's clock."""
    c = Claudes(tmp_path, tells=False)
    now = datetime.now(timezone.utc).timestamp()
    c.now = now - 600
    mine, other = Tab(c), Tab(c)
    mine.say()
    other.say()
    c.now = now - 30 - 60
    new = str(uuid.uuid4())
    c.write(new, c.row("mine, after /clear"))
    was = f"~/.claude/projects/-home-jdoe-proj/{mine.chat}.jsonl"
    c.now = now - 60
    other.say()  # the busy tab: written last, begun long before
    got = shown(c, mine, was, 0, ago=40)
    assert chat_of(got) == new
    assert chat_of(shown(c, mine, got["file"], got["offset"], ago=45)) == new
    assert chat_of(shown(c, mine, was, 0)) == mine.chat


# -- ChatGPT (Codex) ---------------------------------------------------------------------------------------------

class Codexes:
    """Codex's chats of one folder, written as its shared daemon does, and each tab's pane."""
    def __init__(self, home):
        self.home, self.n, self.now = home, 0, datetime.now(timezone.utc).timestamp() - 3000
        self.day = home / ".codex" / "sessions" / "2027" / "03" / "02"
        self.day.mkdir(parents=True)

    def new(self, cwd=FOLDER):
        self.n += 1
        self.now += 60
        path = self.day / f"rollout-2027-03-02T14-{self.n:02d}-00-01b0aa{self.n:02d}-0000-7000-8000-{self.n:012d}.jsonl"
        self.add(path, {"type": "session_meta", "payload": {"id": path.stem[-36:], "cwd": cwd}})
        return path

    def add(self, path, *rows):
        self.now += 5
        with open(path, "a") as f:
            f.write("".join(json.dumps(r) + "\n" for r in rows))
        os.utime(path, (self.now, self.now))

    def say(self, path, text):
        self.add(path, {"type": "event_msg", "payload": {"type": "user_message", "message": text}},
                 {"type": "event_msg", "payload": {"type": "agent_message", "message": "fine"}})


def codex_pane(*said) -> str:
    rows = ["  >_ OpenAI Codex (v0.172.0)", "     /home/jdoe/proj", ""]
    for text in said:
        words, line, lines = text.split(), "", []
        for w in words:  # wrapped as Codex does
            if len(line) + len(w) > 60:
                lines.append(line)
                line = ""
            line = f"{line} {w}".strip()
        lines.append(line)
        rows += ["› " + lines[0], *("  " + x for x in lines[1:]), "", "• fine", "", "  Worked for <1s • 12:57", ""]
    return "\n".join([*rows, "› \x1b[2mAsk Codex to do anything\x1b[0m", "", "  gpt-x high · /home/jdoe/proj",
                      "  ? for shortcuts", ""])


@pytest.fixture
def codex(tmp_path, monkeypatch):
    c = Codexes(tmp_path)
    panes = {}
    clock = [1000.0]
    monkeypatch.setattr(chat_codex.time, "monotonic", lambda: clock[0])

    class Said:
        returncode, stderr = 0, ""

    def read_screen(ssh, session, node=""):
        got = Said()
        got.stdout = panes[session]
        return got
    monkeypatch.setattr(chat_view, "read_screen", read_screen)

    def look(session, file, offset=-1, times=4):
        for _ in range(times):  # as the view does: the screen and the chat, every couple of seconds
            clock[0] += 2
            chat_codex.screen(None, session)
            got = chat_codex.read(Remote(tmp_path), session, file, offset)
            file, offset = got["file"], got["offset"]
        return os.path.basename(file), offset
    return c, panes, look


LONG = "please read the results of every run in this folder and say which of them ended early and also why it did"


@pytest.mark.parametrize("said", ["continue", LONG])
def test_a_codex_tab_stays_with_its_chat_while_another_tab_is_busy(codex, said):
    c, panes, look = codex
    mine, other = c.new(), c.new()
    c.say(mine, "say one")
    c.say(other, said)
    panes["hpchub-codex-1-143000"] = codex_pane("say one")
    assert look("hpchub-codex-1-143000", f"~/.codex/sessions/2027/03/02/{mine.name}")[0] == mine.name
    panes["hpchub-codex-1-143000"] = codex_pane()  # /new: nothing said yet
    c.say(other, said)
    assert look("hpchub-codex-1-143000", f"~/.codex/sessions/2027/03/02/{mine.name}")[0] == mine.name


@pytest.mark.parametrize("said", ["continue", LONG])
def test_a_codex_tab_goes_on_with_the_chat_its_screen_shows(codex, said):
    c, panes, look = codex
    s = "hpchub-codex-1-143001"
    mine, other = c.new(), c.new()
    c.say(mine, "say one")
    c.say(other, "say two")
    new = c.new()
    c.say(new, said)
    c.say(other, "say three")
    panes[s] = codex_pane(said)
    file, _ = look(s, f"~/.codex/sessions/2027/03/02/{mine.name}")
    assert file == new.name
    assert chat_codex.moved(s) == {"chat_id": new.stem[-36:], "folder": FOLDER}


def test_two_codex_chats_that_fit_the_screen_change_nothing(codex):
    c, panes, look = codex
    mine = c.new()
    c.say(mine, "say one")
    for _ in range(2):
        c.say(c.new(), "continue")
    panes["hpchub-codex-1-143002"] = codex_pane("continue")
    assert look("hpchub-codex-1-143002", f"~/.codex/sessions/2027/03/02/{mine.name}")[0] == mine.name


# -- Cursor ------------------------------------------------------------------------------------------------------

def cursor_line(text):
    return json.dumps({"role": "user", "message": {"content": [
        {"type": "text", "text": f"<user_query>\n{text}\n</user_query>"}]}}) + "\n"


@pytest.fixture
def cursor(tmp_path):
    group = tmp_path / ".cursor" / "projects" / "home-jdoe-proj" / "agent-transcripts"
    now = datetime.now(timezone.utc).timestamp()

    def chat(cid, begun, wrote, text):
        folder = group / cid
        folder.mkdir(parents=True)
        path = folder / f"{cid}.jsonl"
        path.write_text(cursor_line(text))
        os.utime(path, (now - wrote, now - wrote))
        os.utime(folder, (now - begun, now - begun))
        return path
    return tmp_path, chat


MINE, BUSY, NEW, LATER = (f"{x * 8}-0000-4000-8000-000000000001" for x in "abcd")


def test_after_clear_a_cursor_tab_takes_the_chat_begun_then_not_a_busy_one(cursor):
    home, chat = cursor
    chat(MINE, 900, 100, "say one")
    chat(BUSY, 800, 1, "say two")
    s, was = f"hpchub-cursor-1-{MINE[:8]}", f"~/.cursor/projects/home-jdoe-proj/agent-transcripts/{MINE}/{MINE}.jsonl"
    assert MINE in chat_cursor.read(Remote(home), s, was, 0, 30)["file"]
    chat(NEW, 20, 5, "say three")
    chat(LATER, 4, 2, "say four")
    got = chat_cursor.read(Remote(home), s, was, 0, 30)
    assert NEW in got["file"]
    assert NEW in chat_cursor.read(Remote(home), s, got["file"], got["offset"], 32)["file"]


def test_the_first_message_after_clear_has_an_id_of_its_own(cursor):
    home, chat = cursor
    chat(MINE, 900, 100, "say one")
    chat(NEW, 20, 5, "say two")
    s = f"hpchub-cursor-1-{MINE[:8]}"
    first = chat_cursor.read(Remote(home), s)
    then = chat_cursor.read(Remote(home), s, first["file"], first["offset"], 30)
    assert [e["text"] for e in then["events"]] == ["say two"]
    assert not {e["id"] for e in first["events"]} & {e["id"] for e in then["events"]}


def test_long_after_clear_a_cursor_tab_takes_only_a_chat_its_screen_shows(cursor):
    home, chat = cursor
    chat(MINE, 900, 700, "say one")
    chat(LATER, 200, 2, "some other tab's words")
    chat(NEW, 20, 5, "say what the runs did")
    s = f"hpchub-cursor-1-{MINE[:8]}"
    was = f"~/.cursor/projects/home-jdoe-proj/agent-transcripts/{MINE}/{MINE}.jsonl"
    assert MINE in chat_cursor.read(Remote(home), s, was, 0, 600)["file"]
    chat_cursor.seen(s, "  say what the\n  runs did\n")
    assert NEW in chat_cursor.read(Remote(home), s, was, 0, 600)["file"]


def test_read_commands_carry_one_line_of_plain_arguments():
    line = chat_view.read_command("3f2a9c1e", session="hpchub-claude-1-3f2a9c1e", ago=3.5)
    a = json.loads(base64.b64decode(line.rsplit("' ", 1)[1].split()[0]))
    assert (a["session"], a["ago"]) == ("hpchub-claude-1-3f2a9c1e", 3.5)
