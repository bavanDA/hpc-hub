"""A tab's Chat view shows the chat that goes on in that tab: also after /clear, /resume, /branch, /compact, a restart
or a reload of the app, and whatever other chats of the same folder do. The lines are as Claude Code 2.1.355 and Codex
0.172 write them (paths and texts made up); the histories are generated."""

import base64
import json
import os
import random
import re
import subprocess
import time
import uuid
from datetime import datetime, timezone

import pytest

from hpc_hub.agents import chat_ask, chat_codex, chat_cursor, chat_follow, chat_view, codex_moved
from hpc_hub.api.methods import chat, terminals

T0 = 1_790_000_000
FOLDER = "/home/jdoe/proj"


class Remote:
    """ssh.run on this machine, with the made-up home."""
    def __init__(self, home):
        self.home, self.ran, self.now = home, [], None

    def run(self, cmd, timeout=60):
        self.ran.append(cmd)
        if self.now:  # the cluster's clock, as the made-up chats have it
            cmd = cmd.replace("time.time() - aged(p)", f"{self.now()} - aged(p)")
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


def test_with_a_claude_in_two_windows_the_one_in_front_is_the_tabs(claudes, monkeypatch):
    first = Tab(claudes)
    first.pane = "@2.%4"
    first.tell()
    first.say()
    second = Tab(claudes)
    second.name, second.pane = first.name, "@5.%9"
    second.tell()
    second.say()
    front, asked = ["@2"], []

    def read_on(ssh, node, line, timeout=20):
        asked.append((node, line))
        return subprocess.CompletedProcess(line, 0, front[0] + "\n", "")
    monkeypatch.setattr(chat_follow.tmux, "read_on", read_on)
    monkeypatch.setitem(chat_follow.nodes, first.name, "n0042")
    monkeypatch.setattr(chat_follow, "_front", {})
    got = shown(claudes, first)
    assert chat_of(got) == first.chat and asked[0][0] == "n0042"
    assert chat_view.where(Remote(claudes.home), first.name)["chat_id"] == first.chat
    front[0] = "@5"
    assert chat_of(shown(claudes, first, got["file"], got["offset"])) == second.chat
    front[0] = "@7"  # a shell in a third one
    assert chat_of(shown(claudes, first)) == second.chat
    asked.clear()
    only = Tab(claudes)
    only.say()
    assert chat_of(shown(claudes, only)) == only.chat and not asked  # one Claude: nothing is asked


def test_a_claude_that_does_a_task_by_itself_is_not_the_tabs(claudes):
    tab = Tab(claudes)
    tab.pane = "@2.%4"
    tab.tell()
    tab.say()
    task = Tab(claudes)
    task.say()
    (claudes.sessions / f"{task.pid}.json").write_text(json.dumps({
        "pid": task.pid, "sessionId": task.chat, "startedAt": 9e15, "kind": "print", "tmux": f"{tab.name}:@3.%1"}))
    assert chat_of(shown(claudes, tab)) == tab.chat


@pytest.mark.parametrize("folder", [False, True])
def test_a_link_out_of_claudes_folder_is_never_the_tabs_chat(claudes, tmp_path, folder):
    tab = Tab(claudes)
    tab.say()
    was = tab.chat
    tab.clear()
    path = claudes.folder / f"{tab.chat}.jsonl"
    away = tmp_path / "elsewhere"
    if folder:  # the chat that says it runs in the tab
        away.mkdir()
        path.rename(away / path.name)
        (claudes.folder.parent / "-home-jdoe-other").symlink_to(away)
    else:  # one that says it came from the tab's
        tab.end()
        path.rename(away)
        path.symlink_to(away)
    assert chat_of(shown(claudes, tab)) == was


def test_a_chat_that_runs_in_another_tab_is_not_the_one_begun_after_clear(claudes):
    now = datetime.now(timezone.utc).timestamp()
    claudes.now = now - 600
    mine = Tab(claudes)
    mine.say()
    mine.end()  # an older Claude: it doesn't say where it runs
    claudes.now = now - 90
    other = Tab(claudes)
    other.say()
    claudes.now = now - 80
    new = str(uuid.uuid4())
    claudes.write(new, claudes.row("mine, after /clear"))
    was = f"~/.claude/projects/-home-jdoe-proj/{mine.chat}.jsonl"
    assert chat_of(shown(claudes, mine, was, 0, ago=40)) == new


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
        self.day = home / ".codex" / "sessions" / datetime.now(timezone.utc).strftime("%Y/%m/%d")
        self.day.mkdir(parents=True)

    def new(self, cwd=FOLDER, **more):
        self.n += 1
        path = self.day / f"rollout-2027-03-02T14-{self.n:02d}-00-01b0aa{self.n:02d}-0000-7000-8000-{self.n:012d}.jsonl"
        self.add(path, {"type": "session_meta", "payload": {"id": path.stem[-36:], "cwd": cwd, **more}})
        return path

    def on_from(self, path, taken_back=0, fork=False):
        """The file a chat goes on in after a message was taken back, or a fork's: it says up to where in the last."""
        ends, at = [0], 0
        for raw in path.read_bytes().splitlines(keepends=True):
            if b"user_message" in raw:
                ends.append(at)
            at += len(raw)
        base = {"thread_id": path.stem[-36:], "end_byte_offset": ends[-taken_back] if taken_back else at}
        cwd = json.loads(path.read_text().splitlines()[0])["payload"]["cwd"]
        if fork:
            return self.new(cwd, history_base=base, forked_from_id=chat_id(path))
        self.n += 1
        new = self.day / (f"rollout-2027-03-02T14-{self.n:02d}-00-{chat_id(path)}"
                          f"_01b0ab{self.n:02d}-0000-7000-8000-{self.n:012d}.jsonl")
        self.add(new, {"type": "session_meta", "payload": {"id": chat_id(path), "cwd": cwd, "history_base": base}})
        return new

    def add(self, path, *rows):
        self.now += 0.1
        with open(path, "a") as f:
            f.write("".join(json.dumps(r) + "\n" for r in rows))
        os.utime(path, (self.now, self.now))

    def say(self, path, text):
        self.add(path, {"type": "event_msg", "payload": {"type": "user_message", "message": text}},
                 {"type": "event_msg", "payload": {"type": "agent_message", "message": "fine"}})


def chat_id(path) -> str:
    return chat_codex.CHAT.match(path.name)[1]


def drawn(text) -> str:
    return re.sub(r"\*\*|`", "", text).replace("\n- ", " • ")


PICTURE = ["", *(" " * 58 + row for row in (  # what Codex 0.172 draws under its name in a window of 36 rows or more
    "          ⣀⣤⣤⣤⣀⣀", "       ⣠⣶⣿⣿⣿⣿⣿⣿⣿⣿⣦⣤⣤⣤⣤⣤⣤⡀", "     ⢀⣾⣿⣿⠿⠋⠉⠉⢉⣭⣿⣿⣿⣿⣿⠿⣿⣿⣿⣿⣷⣄", "    ⣀⣾⣿⣿⠃ ⣀⣴⣾⣿⣿⡿⠟⠋ ⣀⡀ ⠈⠙⢿⣿⣿⣧",
    " ⣀⣶⣿⣿⣿⣿⡇ ⢸⣿⣿⡿⠛⠉⢀⣠⣴⣿⣿⣿⣷⣦⣀⠈⢻⣿⣿⡇", " ⠈⢿⣿⣿⣦⡀⠈⠛⠿⣿⣿⣿⣿⣄⡀  ⢀⣠⣼⣿⣿  ⣿⣿⡇  ⣿⣿⣿⠇", "      ⠙⠛⠛⠛⠻⠛⢿⣿⣿⣿⣿⣷⣾⣿⣿⣿⡿⠏")), ""]


def codex_pane(*said, rows_high=0, name=None, tall=False) -> str:
    """As Codex 0.172 draws it: markdown without its signs, and under the box the chat's name, its first message.
    tall: with the picture of a tall window."""
    name = drawn(said[0]) if name is None and said else name or ""
    name = f" · {name[:59]}…" if len(name) > 60 else f" · {name}" if name else ""
    rows = ["  >_ OpenAI Codex (v0.172.0)", "     /home/jdoe/proj", "", *(PICTURE if tall else [])]
    for text in said:
        words, line, lines = drawn(text).split(), "", []
        for w in words:  # wrapped as Codex does
            if len(line) + len(w) > 60:
                lines.append(line)
                line = ""
            line = f"{line} {w}".strip()
        lines.append(line)
        rows += ["› " + lines[0], *("  " + x for x in lines[1:]), "", "• fine", "", "  Worked for <1s • 12:57", ""]
    if rows_high:
        rows = rows[-rows_high:]
    return "\n".join([*rows, "› \x1b[2mAsk Codex to do anything\x1b[0m", "", f"  gpt-x high · /home/jdoe/proj{name}",
                      "  ? for shortcuts", ""])


@pytest.fixture
def codex(tmp_path, monkeypatch):
    c = Codexes(tmp_path)
    panes = {}
    monkeypatch.setattr(chat_codex.time, "monotonic", lambda: c.now)
    monkeypatch.setattr(chat_codex.time, "sleep", lambda s: None)
    monkeypatch.setattr(codex_moved, "_path", lambda: tmp_path / "codex-tabs.json")
    app_starts()
    remote = Remote(tmp_path)
    remote.now = lambda: c.now

    def read_screen(ssh, session, node=""):
        rows = panes[session].split("\n")  # the cursor is in the box, unless a test puts it elsewhere
        box = max((i for i, ln in enumerate(rows) if ln.startswith("›")), default=-1)
        return chat_view.Look(0, panes[session], "", panes.get("cursor", box))
    monkeypatch.setattr(chat_view, "read_screen", read_screen)

    def look(session, file, offset=-1, times=4):
        file = str(file).replace(str(tmp_path), "~", 1)
        for _ in range(times):  # as the view does: the screen and the chat, every couple of seconds
            c.now += 2
            chat_codex.screen(None, session)
            got = chat_codex.read(remote, session, file, offset)
            look.shows = ([] if got["reset"] or offset < 0 or not look.shows else look.shows) + [
                e["text"] for e in got["events"] if e["kind"] == "user"]
            file, offset = got["file"], got["offset"]
        look.apart = got.get("apart", "")
        return os.path.basename(file), offset
    look.shows, look.remote = [], remote
    return c, panes, look


def app_starts():
    for held in (chat_codex._pane, chat_codex._said, chat_codex._odd, chat_codex._apart, chat_codex._moved,
                 chat_codex._named, chat_codex._left, chat_codex._names, chat_codex._recalled):
        held.clear()


LONG = "please read the results of every run in this folder and say which of them ended early and also why it did"


@pytest.mark.parametrize("said", ["continue", LONG])
def test_a_codex_tab_stays_with_its_chat_while_another_tab_is_busy(codex, said):
    c, panes, look = codex
    mine, other = c.new(), c.new()
    c.say(mine, "say one")
    c.say(other, said)
    panes["hpchub-codex-1-143000"] = codex_pane("say one")
    assert look("hpchub-codex-1-143000", mine)[0] == mine.name
    assert look.apart == ""
    panes["hpchub-codex-1-143000"] = codex_pane()  # /new: nothing said yet
    c.say(other, said)
    assert look("hpchub-codex-1-143000", mine)[0] == mine.name
    assert look.apart == "new"  # and the view says so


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
    file, _ = look(s, mine)
    assert file == new.name
    assert chat_codex.moved(s) == {"chat_id": new.stem[-36:], "folder": FOLDER}


def test_two_chats_that_fit_the_screen_are_not_guessed_at(codex, monkeypatch):
    c, panes, look = codex
    s = "hpchub-codex-1-143002"
    mine = c.new()
    c.say(mine, "say one")
    for _ in range(2):
        c.say(c.new(), "continue")
    panes[s] = codex_pane("continue")
    assert look(s, mine)[0] == mine.name
    assert look.apart == "unsure" and chat_codex.unsure(s)
    monkeypatch.setattr(chat, "hub", lambda: type("H", (), {"connected": lambda self, c: type("S", (), {
        "ssh": None})()})())
    monkeypatch.setattr(chat.tmux, "run", lambda *a: pytest.fail("nothing may be typed"))
    with pytest.raises(RuntimeError, match="nothing was sent"):
        chat.send("wulver", s, "go on")
    with pytest.raises(RuntimeError, match="Can't tell"):
        chat.where("wulver", s)
    c.say(c.new(), "and this only here")
    panes[s] = codex_pane("and this only here")
    look(s, mine, times=8)
    assert look.apart == "" and not chat_codex.unsure(s)


def test_the_messages_before_the_last_tell_two_chats_apart(codex):
    c, panes, look = codex
    mine, one, two = c.new(), c.new(), c.new()
    c.say(mine, "say one")
    for path, first in ((one, "say two"), (two, "say three")):
        c.say(path, first)
        c.say(path, "continue")
    panes["hpchub-codex-1-143003"] = codex_pane("say three", "continue")
    assert look("hpchub-codex-1-143003", mine)[0] == two.name


def test_a_chat_begun_with_the_words_another_ends_in_is_that_one(codex):
    """The chat's name under the box is its first message."""
    c, panes, look = codex
    mine, other, new = c.new(), c.new(), c.new()
    c.say(mine, "say one")
    c.say(new, "continue")
    c.say(other, "say two")
    c.say(other, "continue")
    panes["hpchub-codex-1-143004"] = codex_pane("continue")
    assert look("hpchub-codex-1-143004", mine)[0] == new.name


def test_a_chat_in_a_worktree_codex_made_is_followed(codex, tmp_path):
    c, panes, look = codex
    mine = c.new()
    c.say(mine, "say one")
    there = str(tmp_path / ".codex" / "worktrees" / "c607" / "proj")
    c.say(c.new("/home/jdoe/elsewhere/proj"), "say two")
    new = c.new(there)
    c.say(new, "say two")
    s = "hpchub-codex-1-143005"
    panes[s] = codex_pane("say two")
    assert look(s, mine)[0] == new.name
    assert chat_codex.moved(s)["folder"] == there


@pytest.mark.parametrize("wrote,shows", [
    ("**now** run `make`", "now run make"), ("a list\n- one\n- two", "a list\n  • one\n  • two"), ("?!", "?!"),
    ("see [it](http://x.org)", "see it (http://x.org)"), ("look (picture)", "[Image #1] look")])
def test_a_message_codex_draws_in_its_own_way_is_the_same_message(codex, wrote, shows):
    c, panes, look = codex
    mine = c.new()
    c.say(mine, "say one")
    c.say(mine, wrote)
    pane = codex_pane("say one", "X").replace("› X", "› " + shows)
    panes["hpchub-codex-1-143006"] = pane
    assert look("hpchub-codex-1-143006", mine)[0] == mine.name
    assert look.apart == ""


@pytest.mark.parametrize("again", ["say two", "say three"])  # the same words again, or others
def test_a_message_taken_back_the_chat_goes_on_in_its_next_file(codex, again):
    c, panes, look = codex
    mine = c.new()
    c.say(mine, "say one")
    c.say(mine, "say two")
    s = "hpchub-codex-1-143007"
    panes[s] = codex_pane("say one", "say two")
    file, at = look(s, mine)
    second = c.on_from(mine, taken_back=1)
    panes[s] = codex_pane("say one")
    file, at = look(s, mine, at)
    assert (file, look.shows, look.apart) == (second.name, ["say one"], "")
    c.say(second, again)
    panes[s] = codex_pane("say one", again)
    file, at = look(s, second, at)
    assert (file, look.shows, look.apart) == (second.name, ["say one", again], "")
    third = c.on_from(second, taken_back=1)
    c.say(third, "say four")
    panes[s] = codex_pane("say one", "say four")
    assert look(s, mine)[0] == third.name  # opened anew, by the chat's first file
    assert (look.shows, look.apart) == (["say one", "say four"], "")
    fork = c.on_from(third, fork=True)
    c.say(fork, "say five")
    panes[s] = codex_pane("say one", "say four", "say five")
    assert look(s, third, third.stat().st_size)[0] == fork.name
    assert (look.shows, look.apart) == (["say one", "say four", "say five"], "")
    assert chat_codex.moved(s)["chat_id"] == chat_id(fork)


def test_a_chat_whose_earlier_file_is_gone_says_that_there_was_more(codex):
    c, panes, look = codex
    mine = c.new()
    c.say(mine, "say one")
    fork = c.on_from(mine, fork=True)
    c.say(fork, "say two")
    mine.rename(mine.with_suffix(".gone"))
    got = chat_codex.read(Remote(c.home), "hpchub-codex-1-143008", str(fork))
    assert got["trimmed"] and [e["text"] for e in got["events"] if e["kind"] == "user"] == ["say two"]


@pytest.mark.parametrize("tall", [False, True])
def test_a_new_chat_is_noticed_in_a_window_of_any_height(codex, tall):
    c, panes, look = codex
    mine = c.new()
    c.say(mine, "say one")
    s = "hpchub-codex-1-143020"
    panes[s] = codex_pane("say one", tall=tall)
    assert (look(s, mine)[0], look.apart) == (mine.name, "")
    panes[s] = codex_pane(name="say one", tall=tall)  # Ctrl+L
    assert (look(s, mine)[0], look.apart) == (mine.name, "")
    panes[s] = codex_pane(tall=tall)
    assert (look(s, mine)[0], look.apart) == (mine.name, "new")


def test_a_cleared_screen_is_not_a_new_chat(codex):
    """Ctrl+L leaves only Codex's name and an empty box, as /new does; the chat's name stays under the box."""
    c, panes, look = codex
    mine = c.new()
    c.say(mine, "say one")
    c.say(mine, "say two")
    s = "hpchub-codex-1-143009"
    panes[s] = codex_pane(name="say one")
    look(s, mine)
    assert look.apart == ""
    c.say(mine, "say three")
    panes[s] = codex_pane("say three", name="say one")
    assert (look(s, mine)[0], look.apart) == (mine.name, "")
    panes[s] = codex_pane(name="")
    assert (look(s, mine)[0], look.apart) == (mine.name, "new")


def test_a_codex_that_names_no_chats_is_not_guessed_at(codex):
    c, panes, look = codex
    mine = c.new()
    c.say(mine, "say one")
    s = "hpchub-codex-1-143010"
    panes[s] = codex_pane("say one", name="")
    look(s, mine)
    assert look.apart == ""
    panes[s] = codex_pane()  # /new, or Ctrl+L
    look(s, mine)
    assert look.apart == "unsure"


def test_a_renamed_chat_stays_the_tabs_chat(codex):
    c, panes, look = codex
    mine, other = c.new(), c.new()
    c.say(mine, "say one")
    c.say(other, "say two")
    c.say(other, "say one")
    panes["hpchub-codex-1-143011"] = codex_pane("say one", name="my own name")
    assert (look("hpchub-codex-1-143011", mine)[0], look.apart) == (mine.name, "")


def test_a_scrolled_screen_is_no_sign_of_another_chat(codex):
    c, panes, look = codex
    mine = c.new()
    for n in range(4):
        c.say(mine, f"say {n}")
    panes["hpchub-codex-1-143012"] = codex_pane("say 0", "say 1").replace(
        "\n› \x1b", "\n     ↓ Back to bottom · esc\n› \x1b")
    assert (look("hpchub-codex-1-143012", mine)[0], look.apart) == (mine.name, "")


def test_a_chat_another_open_tab_shows_is_not_this_tabs(codex):
    c, panes, look = codex
    a, b = "hpchub-codex-1-143013", "hpchub-codex-1-143014"
    mine, other = c.new(), c.new()
    c.say(mine, "say one")
    c.say(other, "go on")
    new = c.new()
    c.say(new, "go on")
    panes[a], panes[b] = codex_pane("say one"), codex_pane("go on")
    look(b, other)
    panes[a] = codex_pane("go on")
    look(b, other, times=1)
    assert (look(a, mine)[0], look.apart) == (new.name, "")


def over_a_long_answer(question, name, cut=60) -> str:
    """As Codex 0.172 draws it: the question on one row at the top, and the answer's last rows right under it."""
    flat = " ".join(drawn(question).replace("•", "-").split())
    row = [f"› {flat[:cut]}…" if len(flat) > cut else f"› {flat}"] if question else []
    name = name if len(name) < 60 else name[:59] + "…"
    return "\n".join([*row, *(f"  {n}. a line of a long answer" for n in range(47, 61)), "", "  Worked for <1s", "",
                      "› \x1b[2mAsk Codex to do anything\x1b[0m", "", f"  gpt-x high · /home/jdoe/proj · {name}",
                      "  ? for shortcuts", ""])


@pytest.fixture
def sends(codex, monkeypatch):
    """chat.send up to the keys: "typed", or what it says instead."""
    c, panes, look = codex
    monkeypatch.setattr(chat, "hub", lambda: type("H", (), {"log": lambda *a: None, "connected": lambda self, c: type(
        "S", (), {"ssh": look.remote})()})())
    typed = []
    monkeypatch.setattr(chat, "_typed", lambda *a, **k: typed.append(1) or True)

    def send(session, text="go on"):
        try:
            chat.send("wulver", session, text)
        except RuntimeError as e:
            return str(e)
        return "typed" if typed.pop() else ""
    return send


QUESTIONS = ["say one", LONG, "a list\n\n- one\n- two\n\nand more", "**now** run `make`"]


@pytest.mark.parametrize("text", QUESTIONS)
def test_a_long_answer_under_the_question_is_no_sign_of_another_chat(codex, sends, text):
    c, panes, look = codex
    s = "hpchub-codex-1-143015"
    mine, other = c.new(), c.new()
    c.say(other, "say two")
    c.say(mine, "begin")
    c.say(mine, text)
    panes[s] = over_a_long_answer(text, "begin")
    assert (look(s, mine, times=12)[0], look.apart, sends(s)) == (mine.name, "", "typed")
    panes[s] = codex_pane("begin")
    c.say(other, text)
    panes[s] = over_a_long_answer(text, "say two")
    assert (look(s, mine)[0], look.apart) == (other.name, "")  # and it is followed by it


@pytest.mark.parametrize("name", ["say two", "something no chat begins with"])
def test_a_name_that_is_another_chats_is_enough(codex, sends, name):
    """No message of yours is on the screen."""
    c, panes, look = codex
    s = "hpchub-codex-1-143016"
    mine, other = c.new(), c.new()
    c.say(other, "say two")
    c.say(other, "more")
    c.say(mine, "say one")
    panes[s] = over_a_long_answer("", "say one")
    file, at = look(s, mine)
    assert (file, look.apart, sends(s)) == (mine.name, "", "typed")
    panes[s] = over_a_long_answer("", name)
    file, at = look(s, mine, at)
    assert (file, look.apart) == ((other.name, "") if name == "say two" else (mine.name, "unsure"))


def test_a_renamed_chat_under_a_long_answer_is_the_same_chat(codex):
    c, panes, look = codex
    s = "hpchub-codex-1-143017"
    mine = c.new()
    c.say(mine, "say one")
    panes[s] = codex_pane("say one", name="my own name")
    file, at = look(s, mine)
    panes[s] = over_a_long_answer("", "my own name")
    assert (look(s, mine, at, times=8)[0], look.apart) == (mine.name, "")


@pytest.mark.parametrize("shows", ["older words", ""])  # another chat taken up again, or a new one
def test_no_message_goes_to_a_chat_the_view_does_not_show_yet(codex, sends, shows):
    c, panes, look = codex
    s = "hpchub-codex-1-143018"
    mine, other = c.new(), c.new()
    c.say(other, "older words")
    c.say(mine, "say one")
    panes[s] = codex_pane("say one")
    file, at = look(s, mine)
    panes[s] = codex_pane(shows) if shows else codex_pane()
    for _ in range(4):
        said = sends(s)
        assert said == "typed" if look.apart == "new" else "shows another chat" in said
        file, at = look(s, c.day / file, at, times=1)
        if file == other.name:
            break
    assert (file == other.name) == bool(shows) and look.apart == ("" if shows else "new")
    assert sends(s) == "typed"


def test_the_code_editors_ask_goes_to_no_other_chat_either(codex, sends, monkeypatch):
    c, panes, look = codex
    s = "hpchub-codex-1-143021"
    mine, other = c.new(), c.new()
    c.say(other, "older words")
    c.say(mine, "say one")
    panes[s] = codex_pane("say one")
    look(s, mine)
    monkeypatch.setattr(terminals, "hub", chat.hub)
    terminals.send("wulver", s, "a question")
    panes[s] = codex_pane("older words")
    with pytest.raises(RuntimeError, match="shows another chat"):
        terminals.send("wulver", s, "a question")


def test_the_right_chat_gets_nothing_while_the_cursor_is_outside_its_box(codex, sends):
    c, panes, look = codex
    s = "hpchub-codex-1-143022"
    mine = c.new()
    c.say(mine, "say one")
    panes[s] = codex_pane("say one")
    look(s, mine)
    panes["cursor"] = len(panes[s].split("\n")) - 1  # under the last row, where a program that ended leaves it
    assert "input box" in sends(s)
    del panes["cursor"]
    assert sends(s) == "typed"


def test_a_chat_that_turns_out_unsure_while_the_box_is_emptied_gets_no_message(codex, sends, monkeypatch):
    c, panes, look = codex
    s = "hpchub-codex-1-143024"
    mine = c.new()
    c.say(mine, "say one")
    empty = codex_pane("say one")
    panes[s] = empty
    look(s, mine)
    panes[s] = empty.replace("\x1b[2mAsk Codex to do anything\x1b[0m", "old words")
    typed = []

    def _typed(ssh, a, session, node, line, now, **more):
        typed.append(line)
        panes[s] = empty
        chat_codex._apart[s] = "unsure"  # as a read of the view finds out meanwhile
        return True
    monkeypatch.setattr(chat, "_typed", _typed)
    with pytest.raises(RuntimeError, match="nothing was sent"):
        chat.send("wulver", s, "go on", over="old words")
    assert len(typed) == 1  # the box was emptied, and that was all


def test_a_side_panel_is_no_sign_of_another_chat(codex):
    c, panes, look = codex
    s = "hpchub-codex-1-143023"
    mine, other = c.new(), c.new()
    c.say(other, "older words")
    c.say(mine, "say one")
    panes[s] = codex_pane("say one")
    file, at = look(s, mine)
    rows = panes[s].split("\n")[:-1]
    side = [" notes"] * (len(rows) - 1) + [" esc close"]
    panes[s] = "\n".join(row.replace("\x1b[2m", "").replace("\x1b[0m", "").ljust(90) + "│" + x
                         for row, x in zip(rows, side)) + "\n"
    assert (look(s, mine, at, times=8)[0], look.apart) == (file, "")


def test_a_message_just_sent_does_not_hold_up_the_next(codex, sends):
    """It is on the screen and in the file, and the view hasn't read it yet."""
    c, panes, look = codex
    s = "hpchub-codex-1-143019"
    mine = c.new()
    c.say(mine, "say one")
    panes[s] = codex_pane("say one")
    look(s, mine)
    c.say(mine, "say two")
    panes[s] = codex_pane("say one", "say two")
    assert sends(s) == "typed"


def test_an_answer_that_was_lost_or_asked_for_twice_counts_once(codex, sends):
    c, panes, look = codex
    s = "hpchub-codex-1-143020"
    mine = c.new()
    c.say(mine, "say one")
    said = ["say one"]
    panes[s] = codex_pane(*said)
    _, at = look(s, mine)
    behind = at  # a view that reads later, or whose answers don't arrive
    for n in range(4):
        said.append(f"word {n}")
        c.say(mine, said[-1])
        panes[s] = codex_pane(*said)
        _, at = look(s, mine, at, times=1)
        _, behind = look(s, mine, behind, times=1)
        if n == 1:
            behind = 0
    assert chat_codex._said[s].said == [chat_codex._words(x) for x in said]
    look(s, mine, at, times=8)
    assert look.apart == "" and sends(s) == "typed"
    held = chat_codex._said.pop(s)  # the app's backend started again, the view stayed
    look(s, mine, at, times=2)
    assert chat_codex._said[s].said == held.said
    chat_codex._said[s] = held._replace(said=held.said[:1], to=at // 2)  # it holds less than the view has read
    look(s, mine, at, times=1)
    assert chat_codex._said[s].said == held.said


def test_a_view_that_missed_the_change_hears_of_it_at_its_next_look(codex):
    c, panes, look = codex
    s = "hpchub-codex-1-143021"
    mine, other = c.new(), c.new()
    c.say(mine, "say one")
    c.say(other, "say two")
    panes[s] = codex_pane("say one")
    _, at = look(s, mine)
    panes[s] = codex_pane("say two")
    look(s, mine, at)
    assert (look(s, mine, at, times=1)[0], look.shows[-1]) == (other.name, "say two")


def test_an_ended_tab_keeps_its_chat_when_the_app_starts_again(codex, tmp_path, monkeypatch):
    c, panes, look = codex
    s, still = "hpchub-codex-1-143022", "hpchub-codex-1-143023"
    mine, other = c.new(), c.new()
    c.say(mine, "say one")
    c.say(other, "say two")
    panes[s] = codex_pane("say two")
    look(s, mine)
    panes[still] = codex_pane("in no file")
    look(still, mine)
    assert look.apart == "unsure"
    kept = tmp_path / "codex-tabs.json"
    assert kept.stat().st_mode & 0o777 == 0o600 and "say" not in kept.read_text()
    app_starts()
    monkeypatch.setattr(chat, "hub", lambda: type("H", (), {"connected": lambda self, c: type("S", (), {
        "ssh": look.remote})()})())
    assert chat.where("wulver", s) == {"chat_id": chat_id(other), "folder": FOLDER}
    assert chat_codex.read(look.remote, s)["file"].endswith(other.name)
    with pytest.raises(RuntimeError, match="Can't tell"):
        chat.where("wulver", still)
    assert chat_codex.read(look.remote, still, str(mine))["apart"] == "unsure"
    for bad in ("", "[1]", '{"%s": 3}' % s, '{"%s": {"file": "x", "chat_id": "$(x)", "folder": ""}}' % s):
        kept.write_text(bad)
        assert codex_moved.recall(s) == {}


@pytest.mark.parametrize("first", ["continue", "begin"])
def test_a_new_chat_begun_with_the_same_words_is_the_new_one(codex, first):
    c, panes, look = codex
    s = "hpchub-codex-1-143024"
    old, mine = c.new(), c.new()
    c.say(old, "continue")
    if first != "continue":
        c.say(mine, first)
    c.say(mine, "continue")
    said = [first, "continue"] if first != "continue" else ["continue"]
    panes[s] = codex_pane(*said)
    file, at = look(s, mine)
    assert (file, look.apart) == (mine.name, "")
    panes[s] = codex_pane()
    file, at = look(s, mine, at)
    assert look.apart == "new"
    panes[s] = codex_pane(*said)  # taken up again, with nothing said: the same chat
    file, at = look(s, mine, at)
    assert (file, look.apart) == (mine.name, "")
    panes[s] = codex_pane()
    file, at = look(s, mine, at)
    new = c.new()
    c.say(new, "continue")
    panes[s] = codex_pane("continue")
    file, at = look(s, mine, at)
    assert (file, look.apart) == (new.name, "")


def test_two_tabs_never_both_claim_a_chat_when_another_fits_too(codex):
    c, panes, look = codex
    a, b = "hpchub-codex-1-143025", "hpchub-codex-1-143026"
    mine = c.new()
    c.say(mine, "go on")
    panes[a] = panes[b] = codex_pane("go on")
    look(a, mine, times=1)
    look(b, mine)
    assert look.apart == ""  # the same chat open twice
    c.say(c.new(), "go on")
    look(a, mine, times=1)
    look(b, mine, times=6)
    assert look.apart == "unsure"


def test_of_two_chats_that_fit_only_one_written_later_is_taken(codex):
    c, panes, look = codex
    s = "hpchub-codex-1-143027"
    old, mine, new = c.new(), c.new(), c.new()
    c.say(old, "go on")
    c.say(mine, "say one")
    c.say(new, "go on")
    panes[s] = codex_pane("go on")
    assert (look(s, mine)[0], look.apart) == (new.name, "")


def test_a_message_not_yet_in_the_file_is_waited_for(codex):
    c, panes, look = codex
    s = "hpchub-codex-1-143028"
    mine, other = c.new(), c.new()
    c.say(other, "say two")
    c.say(mine, "say one")
    panes[s] = codex_pane("say one")
    _, at = look(s, mine)
    panes[s] = codex_pane("say one", "say two")
    file, at = look(s, mine, at, times=1)
    assert (file, look.apart) == (mine.name, "")
    c.say(mine, "say two")
    assert (look(s, mine, at)[0], look.apart) == (mine.name, "")


@pytest.mark.parametrize("seed", range(15))
def test_a_codex_tab_never_shows_another_chat_as_its_own(codex, tmp_path, seed):
    """Two tabs with a view open and one without, in one folder, 12 steps: the view has the tab's chat, or says that
    it hasn't. The words are few, so chats often end in the same ones."""
    c, panes, look = codex
    rnd = random.Random(seed)
    tabs, old, told = [], [], []
    for n in range(3):
        path = c.new()
        said = [f"begin {n} {seed}"]
        c.say(path, said[0])
        tabs.append({"s": f"hpchub-codex-{seed}-15000{n}", "path": path, "said": said, "file": path, "at": -1,
                     "screen": None})
    for _ in range(12):
        tab = rnd.choice(tabs)
        what = rnd.choice(["say", "say", "say", "new", "tree", "resume", "fork", "back", "cleared"])
        tab["screen"] = None
        if what in ("new", "tree"):
            old.append(tab["path"] and (tab["path"], tab["said"]))
            tab.update(path=None, said=[], fork=None, cwd=FOLDER)
            if what == "tree":
                tab["cwd"] = str(tmp_path / ".codex" / "worktrees" / "ab12" / "proj")
        elif what == "resume" and (saved := [o for o in old if o]):
            got = rnd.choice(saved)
            old = [o for o in saved if o is not got] + [tab["path"] and (tab["path"], tab["said"])]
            tab.update(path=got[0], said=got[1], fork=None)
        elif what == "fork" and tab["path"]:
            tab["fork"] = tab["path"]
            old.append((tab["path"], tab["said"]))
            tab["path"] = None
        elif what == "back" and tab["path"] and len(tab["said"]) > 1 and b"user_message" in tab["path"].read_bytes():
            tab["path"], tab["said"] = c.on_from(tab["path"], taken_back=1), tab["said"][:-1]
        elif what == "cleared":
            tab["screen"] = []
        else:
            text = rnd.choice(["continue", "yes", "**go on**", f"unlike others {rnd.random()}"])
            if not tab["path"]:
                tab["path"] = c.on_from(tab["fork"], fork=True) if tab.get("fork") else c.new(tab["cwd"])
            tab["fork"], tab["said"] = None, [*tab["said"], text]
            c.say(tab["path"], text)
        for one in tabs[:2]:
            name = drawn(one["said"][0]) if one["said"] else ""
            shown = one["said"] if one.get("screen") is None else one["screen"]
            panes[one["s"]] = codex_pane(*shown, rows_high=shown and rnd.choice([0, 0, 25]), name=name)
            file, one["at"] = look(one["s"], one["file"], one["at"], times=6)
            one["file"] = c.day / file
            if one["path"] and chat_id(one["file"]) == chat_id(one["path"]):
                assert file == one["path"].name and not look.apart, what  # no false alarm
                told.append("same")
                continue
            told.append(look.apart or ("fork" if one.get("fork") else "cleared" if one["screen"] == [] else "alike"))
            if not look.apart and one["screen"] is None:  # the very messages the screen shows: nothing tells them apart
                held = chat_codex._said[one["s"]].said
                mine = [chat_codex._words(x) for x in one["said"]]
                assert held[-len(mine):] == mine or mine[-len(held):] == held, what
    print("told", *(f"{x}={told.count(x)}" for x in ("same", "new", "unsure", "fork", "cleared", "alike")))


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


def test_another_chat_written_in_the_folder_shows_that_a_tab_may_have_been_there(claudes):
    """Once a Claude ended, /resume there and back leaves nothing else that says so."""
    ssh, tab = Remote(claudes.home), Tab(claudes)
    assert chat_view.elsewhere(ssh, "") is None
    tab.say()
    first, file = tab.chat, shown(claudes, tab)["file"]
    assert chat_view.elsewhere(ssh, file) is None
    tab.clear()
    tab.say()
    other = claudes.folder / f"{tab.chat}.jsonl"
    tab.resume(first)
    tab.end()
    assert chat_of(shown(claudes, tab, file)) == first
    for ago in (3, 500):
        os.utime(other, (time.time() - ago,) * 2)
        assert ago - 1 <= chat_view.elsewhere(ssh, file) <= ago + 30
    assert chat_view.elsewhere(ssh, file.replace(first, "0" * 36)) < 30  # gone: it can't say
