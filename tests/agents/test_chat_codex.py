"""The Chat view of a ChatGPT tab (agents/chat_codex.py): Codex's rollout file read a piece at a time, in both shapes
Codex writes, as the items Claude's chat has; and what waits on you from Codex's screen. Made-up home, chats and
screens; the reader runs in bash as it would on the cluster."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_hub.agents import chat_ask, chat_codex, codex_where

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the reader runs on the cluster's Linux")
HERE = Path(__file__).parent
ITEMS = HERE / "chats" / "codex-items.jsonl"  # Codex 0.15x on: item_completed events
CALLS = HERE / "chats" / "codex-calls.jsonl"  # older Codex: function_call and user_message / agent_message
NAME = "rollout-2027-03-02T14-30-00-01b0aa11-0000-7000-8000-000000000001.jsonl"
SHOWN = f"~/.codex/sessions/2027/03/02/{NAME}"


@pytest.fixture
def home(tmp_path):
    day = tmp_path / ".codex" / "sessions" / "2027" / "03" / "02"
    day.mkdir(parents=True)
    return tmp_path, day


def run(home, **args) -> dict:
    out = subprocess.run(["bash", "-c", chat_codex.read_command(**args)], capture_output=True, text=True,
                         env={**os.environ, "HOME": str(home)})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def lines_of(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines()]


# -- reading the file --------------------------------------------------------------------------------------------

def test_it_keeps_only_what_the_view_shows_and_reads_on_from_where_it_stopped(home):
    h, day = home
    f = day / NAME
    whole = ITEMS.read_text()
    cut = whole.index('"type": "Extension"')
    cut = whole.rindex("\n", 0, cut) + 1
    f.write_text(whole[:cut] + whole[cut:cut + 40])  # Codex is still writing a line
    first = run(h, file=SHOWN)
    assert first["file"] == SHOWN and not first["trimmed"] and first["offset"] == cut
    kinds = {(d["type"], (d.get("payload") or {}).get("type")) for d in first["lines"]}
    assert ("response_item", "message") not in kinds and ("response_item", "reasoning") not in kinds
    assert ("event_msg", "token_count") not in kinds
    assert all("base_instructions" not in json.dumps(d) for d in first["lines"])  # instructions never travel
    assert "tools.exec_command" not in json.dumps(first)  # Codex's JavaScript cells and their output: left out
    assert json.dumps(first).count("slurmstepd: error: oom_kill") == 1  # a command's output travels once
    with open(f, "w") as out:
        out.write(whole)
    nxt = run(h, file=SHOWN, offset=first["offset"])
    assert nxt["offset"] == f.stat().st_size
    assert [d["payload"]["item"]["type"] for d in nxt["lines"] if d["type"] == "event_msg"] == \
        ["Extension", "ImageView", "ContextCompaction", "AgentMessage"]
    assert {"type": "compacted", "at": whole.index('{"timestamp": "2027-03-02T14:30:19')} in nxt["lines"]
    assert all(d["at"] >= first["offset"] for d in nxt["lines"])


def test_a_long_chat_shows_its_end_first_and_a_huge_string_is_cut(home, monkeypatch):
    h, day = home
    monkeypatch.setattr(chat_codex, "READ_MAX", 3000)
    monkeypatch.setattr(chat_codex, "STRING_MAX", 40)
    msg = {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c", "output": "z" * 200}}
    (day / NAME).write_text("".join(json.dumps(msg) + "\n" for _ in range(100)))
    got = run(h, file=SHOWN)
    assert got["trimmed"] and 0 < len(got["lines"]) < 100
    assert got["lines"][0]["payload"]["output"] == "z" * 40 + "\n[160 more characters]"
    said = [{"type": "event_msg", "payload": {"type": "agent_message", "message": "z" * 200}},
            {"type": "event_msg", "payload": {"type": "item_completed", "item": {
                "type": "AgentMessage", "id": "m1", "content": [{"type": "text", "text": "y" * 200}]}}}]
    (day / NAME).write_text("".join(json.dumps(d) + "\n" for d in said))  # what you and ChatGPT say: whole
    assert [e["text"] for e in chat_codex.events(run(h, file=SHOWN)["lines"])] == ["z" * 200, "y" * 200]


def test_the_latest_turns_model_and_level_come_with_the_chat(home):
    h, day = home
    turn = lambda **p: json.dumps({"type": "turn_context", "payload": {"cwd": "/home/jdoe", **p}}) + "\n"  # noqa: E731
    (day / NAME).write_text(turn(model="gpt-a", effort="low") + turn(model="gpt-b", effort="high") + turn(model=None))
    lines = run(h, file=SHOWN)["lines"]
    assert chat_codex.used(lines) == {"model": "gpt-b", "effort": "high"}
    assert chat_codex.used([]) == {}


def test_only_codex_rollouts_are_read(home):
    h, day = home
    (h / "notes.jsonl").write_text('{"type": "event_msg"}\n')
    assert run(h, file="~/notes.jsonl") == {"waiting": True}
    assert run(h, file="~/.codex/sessions/2027/03/02/../../../../notes.jsonl") == {"waiting": True}
    assert run(h, file="") == {"waiting": True}


def test_the_chats_of_the_same_folder_and_which_were_written_later(home):
    h, day = home
    shutil.copy(ITEMS, day / NAME)
    os.utime(day / NAME, (1804000000, 1804000000))
    meta = lambda cwd: json.dumps({"type": "session_meta", "payload": {"cwd": cwd}}) + "\n"  # noqa: E731
    said = json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "hello"}}) + "\n"
    for n, cwd, at in ((2, "/home/jdoe/survey", 1804001000), (3, "/home/jdoe/conf2027", 1804002000),
                       (4, "/home/jdoe/survey", 1803000000)):
        f = day / f"rollout-2027-03-02T15-0{n}-00-01b0aa33-0000-7000-8000-00000000000{n}.jsonl"
        f.write_text(meta(cwd) + said)
        os.utime(f, (at, at))
    link = h / "home-link"  # a home that is a link (as on some clusters)
    link.symlink_to(h)
    for at in (h, link):
        out = subprocess.run(["python3", "-c", chat_codex.OTHERS, SHOWN], capture_output=True, text=True,
                             env={**os.environ, "HOME": str(at)})
        got = [(o["file"][-14:], o["later"]) for o in json.loads(out.stdout)]
        assert got == [("00000002.jsonl", True), ("00000004.jsonl", False)]  # an older one: taken up with /resume


# -- the items ---------------------------------------------------------------------------------------------------

@pytest.fixture
def view(home):
    """A rollout as the script on the cluster keeps it, then as the view's events."""
    h, day = home

    def read(path: Path) -> list[dict]:
        shutil.copy(path, day / NAME)
        return chat_codex.events(run(h, file=SHOWN)["lines"])
    return read


def test_new_codex_items_become_the_views_items(view):
    got = view(ITEMS)
    said = [(e["kind"], e.get("text")) for e in got if e["kind"] in ("user", "text", "note")]
    assert said == [("user", "Why did the k=80 run fail?"), ("text", "I'll read the log."),
                    ("note", "The conversation was compacted"),
                    ("text", "It ran out of memory. I raised --mem to 32G.")]  # each once, no instructions
    tools = {e["id"]: e for e in got if e["kind"] == "tool"}
    results = {e["tool"]: e for e in got if e["kind"] == "result"}
    assert tools["rs-1"] == {"kind": "tool", "id": "rs-1", "name": "Thinking",
                             "input": {"text": "Looking at the job log first."}}
    assert tools["exec-1"]["name"] == "Bash" and tools["exec-1"]["input"] == {"command": "tail -n 3 logs/run.out"}
    assert results["exec-1"]["text"].endswith("oom_kill\n") and not results["exec-1"]["error"]
    assert results["exec-2"]["error"] and results["exec-2"]["text"] == "sacct: error: no such job"  # colours gone
    sbatch, notes = tools["exec-3-0"]["input"], tools["exec-3-1"]["input"]
    assert sbatch["file_path"] == "/home/jdoe/survey/run.sbatch" and sbatch["change"] == "update"
    assert "+#SBATCH --mem=32G" in sbatch["diff"]
    assert notes == {"file_path": "/home/jdoe/survey/NOTES.md", "change": "add",
                     "content": "# Notes\nk=80 needs 32G.\n"}
    assert tools["exec-4"] == {"kind": "tool", "id": "exec-4", "name": "WebSearch",
                               "input": {"query": "slurm oom_kill memory"}}
    assert "https://slurm.example.org/faq" in results["exec-4"]["text"]
    assert tools["exec-5"]["input"] == {"file_path": "/home/jdoe/survey/plots/mem.png"}
    assert all(t in results for t in tools)  # every finished step has its result: none shows as running
    assert len({e["id"] for e in got}) == len(got)


def test_older_codex_calls_become_the_views_items(view):
    got = view(CALLS)
    said = [(e["kind"], e.get("text")) for e in got if e["kind"] in ("user", "text", "note")]
    assert said == [("user", "Fix the typo in draft-a.tex"), ("text", "Fixed it."), ("note", "Stopped")]
    tools = {e["id"]: e for e in got if e["kind"] == "tool"}
    results = {e["tool"]: e for e in got if e["kind"] == "result"}
    assert [t["name"] for t in tools.values()] == ["Thinking", "Bash", "Patch", "Patch", "Bash", "TodoWrite"]
    assert tools["call_a"]["input"] == {"command": "grep -n teh draft-a.tex"}
    assert results["call_a"]["text"] == "12:in teh end\n" and not results["call_a"]["error"]
    assert tools["call_b"]["input"] == {"file_path": "draft-a.tex", "change": "update",
                                        "diff": "@@\n-in teh end\n+in the end"}
    assert tools["call_b-1"]["input"] == {"file_path": "CHANGES.md", "change": "add", "content": "typo fixed"}
    assert results["call_b"]["text"].startswith("Success.") and "call_b-1" in results
    assert tools["call_c"]["input"] == {"command": "make pdf"} and results["call_c"]["error"]  # exited with code 2
    assert tools["call_d"]["input"]["todos"] == [{"content": "Fix typo", "status": "completed"},
                                                 {"content": "Build PDF", "status": "in_progress"}]


def test_the_same_lines_read_again_give_the_same_items(view):
    assert view(ITEMS) == view(ITEMS) and view(CALLS) == view(CALLS)


def test_a_command_reads_as_typed():
    assert chat_codex.command_line(["/usr/bin/bash", "-lc", "make -j4"]) == "make -j4"
    assert chat_codex.command_line(["python3", "run.py", "--k", "80 90"]) == "python3 run.py --k '80 90'"
    assert chat_codex.command_line("ls -la") == "ls -la"
    assert chat_codex.command_line(None) == ""


def test_a_patch_is_split_by_file():
    got = chat_codex.patch_files("*** Begin Patch\n*** Update File: a.py\n*** Move to: b.py\n@@\n-x\n+y\n"
                                 "*** Delete File: c.py\n*** End Patch")
    assert got == [{"path": "a.py", "change": "update", "diff": "@@\n-x\n+y", "move": "b.py"},
                   {"path": "c.py", "change": "delete", "diff": ""}]


# -- finding the tab's file --------------------------------------------------------------------------------------

class Remote:
    """ssh.run on this machine, with the made-up home."""
    def __init__(self, home):
        self.home, self.ran = home, []

    def run(self, cmd, timeout=60):
        self.ran.append(cmd)
        return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True,
                              env={**os.environ, "HOME": str(self.home), "TZ": "UTC"})


def test_the_tabs_file_is_found_once_then_read_on(home, monkeypatch):
    h, day = home
    shutil.copy(ITEMS, day / NAME)
    found = codex_where.Rollout("01b0aa11-0000-7000-8000-000000000001", 0, 0, "/home/jdoe/survey", SHOWN)
    looks = []
    monkeypatch.setattr(codex_where, "find", lambda ssh, session, title="": looks.append(session) or found)
    got = chat_codex.read(Remote(h), "hpchub-codex-1700001-143000")
    assert looks == ["hpchub-codex-1700001-143000"]
    assert got["file"] == SHOWN and got["cwd"] == "/home/jdoe/survey" and got["links"] == []
    assert got["events"][0] == {"kind": "user", "id": "um-1", "text": "Why did the k=80 run fail?"}
    again = chat_codex.read(Remote(h), "hpchub-codex-1700001-143000", got["file"], got["offset"])
    assert again["events"] == [] and looks == ["hpchub-codex-1700001-143000"]  # read on: no second look


def test_the_lookup_names_the_file_as_the_reader_takes_it(home):
    h, day = home
    shutil.copy(ITEMS, day / NAME)
    link = h / "home-link"
    link.symlink_to(h)
    for where in (h, link):  # a resumed chat's tab: its name ends in the chat id's start
        found = codex_where.find(Remote(where), "hpchub-codex-01b0aa11")
        assert found.path == SHOWN and found.cwd == "/home/jdoe/survey"
        assert run(where, file=found.path)["file"] == SHOWN


@pytest.fixture(autouse=True)
def _fresh_tabs(monkeypatch):
    """Each test starts with no tab looked for or read yet, even when the tests run again in the same process."""
    monkeypatch.setattr(chat_codex, "_looked", {})
    monkeypatch.setattr(chat_codex, "_turn", {})


def test_a_look_that_fails_is_not_tried_again_at_once(monkeypatch):
    looks = []

    def find(ssh, session, title=""):
        looks.append(session)
        raise RuntimeError("Permission denied")

    monkeypatch.setattr(codex_where, "find", find)
    with pytest.raises(RuntimeError, match="Permission"):
        chat_codex.read(None, "hpchub-codex-1700001-143000")
    assert chat_codex.read(None, "hpchub-codex-1700001-143000") == {"waiting": True}
    assert len(looks) == 1


def test_until_codex_writes_it_waits_and_looks_only_now_and_then(monkeypatch):
    monkeypatch.setattr(chat_codex, "_looked", {})  # a fresh tab, whatever ran before in this process
    looks = []
    monkeypatch.setattr(codex_where, "find", lambda ssh, session, title="": looks.append(session))
    monkeypatch.setattr(chat_codex, "_looked", {})  # fresh, even when pytest runs twice in one process (mutmut)
    clock = [1000.0]
    monkeypatch.setattr(chat_codex.time, "monotonic", lambda: clock[0])
    session = "hpchub-codex-1700001-143001"
    assert chat_codex.read(None, session) == {"waiting": True}
    assert chat_codex.read(None, session) == {"waiting": True} and len(looks) == 1  # sacct not every poll
    clock[0] += chat_codex.LOOK_EVERY
    assert chat_codex.read(None, session) == {"waiting": True} and len(looks) == 2
    assert chat_codex.read(None, "hpchub-codex-oops") == {"waiting": True, "unknown": True}


def test_the_waiting_test_runs_again_in_the_same_process():
    for _ in range(2):
        with pytest.MonkeyPatch.context() as mp:
            test_until_codex_writes_it_waits_and_looks_only_now_and_then(mp)


# -- what waits on you ---------------------------------------------------------------------------------------------

IDLE = "\n".join([
    "  >_ OpenAI Codex (v0.172.0)",
    "     /home/jdoe/survey",
    "",
    "› Why did the k=80 run fail?",
    "",
    "• It ran out of memory.",
    "",
    "  Worked for 1m 02s",
    "",
    "",
    "› \x1b[2mAsk Codex to do anything\x1b[0m",
    "",
    "  gpt-x high · /home/jdoe/survey",
    "  ? for shortcuts",
    "", ""])

WORKING = IDLE.replace("  Worked for 1m 02s", "• Working (12s • esc to interrupt)")

TYPED = IDLE.replace("› \x1b[2mAsk Codex to do anything\x1b[0m",
                     "\x1b[1m›\x1b[0m line one of the draft\n"
                     "  line two of it, which is long enough to wrap around the pane at its own edge\n"
                     "  for sure")

APPROVAL = "\n".join([
    "• I'll check the queue.",
    "",
    "  Would you like to run the following command?",
    "",
    "  Reason: see which jobs are waiting",
    "",
    "  $ squeue -u jdoe",
    "",
    "› 1. Yes, proceed (y)",
    "  2. Yes, and don't ask again for commands that start with `squeue` (p)",
    "  3. No, and tell Codex what to do differently (esc)",
    "",
    "  Press enter to confirm or esc to cancel",
    ""])

TRUST = "\n".join([
    "  You are in /home/jdoe/survey",
    "",
    "  Do you trust the contents of this directory? Working with untrusted contents comes with higher risk.",
    "",
    "  1. Yes, continue",
    "› 2. No, quit",
    "",
    "  Press enter to continue",
    ""])


def test_codexs_idle_box_is_ready_and_empty():
    got = chat_codex.parse_screen(IDLE)
    at = got.pop("at")
    top, end = at.pop("rows")
    assert "› " in IDLE.splitlines()[top] and end == top + 1
    assert at == {"high": 2,  # its one row and the empty one under it
        "box": "› Ask Codex to do anything\n  gpt-x high · /home/jdoe/survey\n  ? for shortcuts"}
    assert got == {"busy": False, "background": False, "mode": "ask", "ask": None, "ready": True, "box": True,
                   "draft": "", "using": {"model": "gpt-x", "effort": "high"}}  # the footer's model and level


def test_while_codex_works_it_is_busy_and_the_box_still_takes_messages():
    got = chat_codex.parse_screen(WORKING)
    assert got["busy"] and got["box"] and not got["ask"]


def test_what_sits_in_the_box_is_its_draft_a_wrapped_line_joined():
    assert chat_codex.parse_screen(TYPED)["draft"] == (
        "line one of the draft\nline two of it, which is long enough to wrap around the pane at its own edge for sure")


def test_a_message_of_yours_in_the_history_is_not_the_box():
    got = chat_codex.parse_screen("› fix the plot\n\n• Working (3s • esc to interrupt)\n")
    assert not got["box"] and got["busy"]


@pytest.mark.parametrize("screen", ["APPROVAL", "TRUST"])
def test_a_question_without_a_captured_screen_is_left_to_the_terminal(screen):
    got = chat_codex.parse_screen(globals()[screen])
    assert got["ask"].pop("pane")
    assert got["ask"] == {"question": "ChatGPT is waiting for you in the terminal", "detail": "", "options": [],
                          "permission": False, "menu": True}
    assert not got["box"] and not got["busy"]


def test_a_numbered_list_in_an_answer_is_not_a_question():
    screen = IDLE.replace("• It ran out of memory.", "• Steps:\n  1. Build\n› 2. Test")
    assert chat_codex.parse_screen(screen)["ask"] is None


def test_a_screen_only_the_terminal_can_answer_says_so():
    got = chat_codex.parse_screen("  Select a model\n\n  gpt-x    gpt-y\n\n"
                                  "  Press enter to confirm or esc to go back\n")
    assert got["ask"]["options"] == [] and got["ask"]["question"] == "ChatGPT is waiting for you in the terminal"
    assert got["ready"] and not got["box"]
    assert got["ask"]["menu"] and got["ask"]["pane"]  # Close goes to these rows only, and the card says it means no


def test_starting_codex_is_not_ready():
    got = chat_codex.parse_screen("Starting Codex...\n")
    assert not got["ready"] and not got["box"] and not got["ask"]


def test_the_keys_it_sends():
    assert chat_codex.key_command("hpchub-codex-1-143000", "move:+2", "n0042").endswith("Down Down Enter'")
    assert chat_codex.key_command("hpchub-codex-1-143000", "move:-1").endswith("Up Enter")
    assert chat_codex.key_command("hpchub-codex-1-143000", "escape").endswith("Escape")
    for bad in ("mode", "background", "1", "C-c"):
        with pytest.raises(ValueError):
            chat_codex.key_command("hpchub-codex-1-143000", bad)
    line = chat_codex.send_command("hpchub-codex-1-143000", "hi", draft="old text")
    assert "C-a C-k Delete" in line and "paste-buffer -p" in line and line.endswith("Enter")


# -- whether Codex is working, from its file (Codex 0.172 no longer prints "esc to interrupt") ---------------------

def turn_file(day, *kinds) -> Path:
    """A chat whose last events are these (task_started, task_complete, turn_aborted)."""
    f = day / NAME
    lines = ITEMS.read_text().splitlines()
    lines = [ln for ln in lines if '"task_' not in ln]
    for k in kinds:
        lines.append(json.dumps({"timestamp": "2027-03-02T14:31:00.000Z", "type": "event_msg",
                                 "payload": {"type": k, "turn_id": "t2", "last_agent_message": "task_started"}}))
    f.write_text("\n".join(lines) + "\n")
    return f


def test_a_turn_codex_started_and_has_not_ended_is_working(home):
    h, day = home
    turn_file(day, "task_complete", "task_started")
    assert run(h, file=SHOWN)["working"] is True
    turn_file(day, "task_started", "task_complete")  # its last message even says task_started: still over
    assert run(h, file=SHOWN)["working"] is False
    turn_file(day, "task_started", "turn_aborted")  # stopped with Esc
    assert run(h, file=SHOWN)["working"] is False
    turn_file(day)  # the end of the file doesn't say
    assert run(h, file=SHOWN)["working"] is None


def test_a_turn_that_never_ended_and_went_quiet_long_ago_is_over(home):
    h, day = home
    f = turn_file(day, "task_started")
    old = f.stat().st_mtime - chat_codex.TURN_STALE - 60
    os.utime(f, (old, old))
    assert run(h, file=SHOWN)["working"] is False  # Codex quit mid-turn


def test_reading_on_from_the_end_still_says_whether_it_works(home):
    h, day = home
    f = turn_file(day, "task_started")
    got = run(h, file=SHOWN, offset=f.stat().st_size)
    assert got["lines"] == [] and got["working"] is True


def test_the_screen_is_busy_while_the_file_says_codex_works(home, monkeypatch):
    h, day = home
    turn_file(day, "task_started")
    found = codex_where.Rollout("01b0aa11-0000-7000-8000-000000000001", 0, 0, "/home/jdoe/survey", SHOWN)
    monkeypatch.setattr(codex_where, "find", lambda ssh, session, title="": found)
    session = "hpchub-codex-1700001-143002"
    chat_codex.read(Remote(h), session)

    class Pane:
        def on_login(self, cmd, timeout=20):
            return subprocess.CompletedProcess(cmd, 0, IDLE, "")
    got = chat_codex.screen(Pane(), session)
    assert got["busy"] and got["box"] and not got["ask"]  # the pane shows an idle box, as Codex 0.172's does
    clock = [chat_codex.time.monotonic() + chat_codex.TURN_FRESH + 1]
    monkeypatch.setattr(chat_codex.time, "monotonic", lambda: clock[0])
    assert not chat_codex.screen(Pane(), session)["busy"]  # an old read says nothing now
    turn_file(day, "task_started", "task_complete")
    chat_codex.read(Remote(h), session)
    assert not chat_codex.screen(Pane(), session)["busy"]


def test_a_look_reads_the_file_again_so_a_turn_that_ended_is_seen(home):
    h, day = home
    session = "hpchub-codex-1700001-143003"

    class Tab(Remote):
        def on_login(self, cmd, timeout=20):
            return subprocess.CompletedProcess(cmd, 0, IDLE, "")
    tab = Tab(h)
    assert not chat_codex.look(tab, session)["busy"] and tab.ran == []  # no file known yet: the pane alone
    turn_file(day, "task_started")
    chat_codex.read(tab, session, SHOWN)
    turn_file(day, "task_started", "turn_aborted")
    assert chat_codex.screen(tab, session)["busy"]  # as the last read said
    assert not chat_codex.look(tab, session)["busy"]
    turn_file(day, "task_complete", "task_started")
    assert chat_codex.look(tab, session)["busy"]


@pytest.mark.parametrize("text", ["esc to interrupt", "press esc to interrupt", "(3s • esc to interrupt)",
                                  "• Working (12s • esc to interrupt)"])
def test_words_about_interrupting_are_not_a_working_codex(text):
    footer = "\n\n  GPT-6-Astra medium · ~/survey\n  ? for shortcuts"
    for screen in (f"› {text}{footer}", f"› fix the docs\n  {text}{footer}",
                   f"› fix the docs\n  {text}\n  then rest{footer}",
                   f"› fix the docs\n  {text}\n  GPT-6-Astra medium · ~/survey"):
        assert not chat_codex.parse_screen(screen)["busy"], screen
        assert chat_codex.parse_screen(f"• Working (1m 02s • esc to interrupt)\n\n{screen}")["busy"], screen
    # only the row over the box says so: not your message further up, nor a piece of an answer
    for said in (f"› fix the docs\n  {text}\n\n• Done.", f"• It says {text}\n\n• Done.", "ng (3s • esc to interrupt)`"):
        screen = f"{said}\n\n› \x1b[2mAsk Codex\x1b[0m{footer}"
        assert not chat_codex.parse_screen(screen)["busy"], screen


def test_a_question_is_not_hidden_by_working():
    got = chat_codex.parse_screen(APPROVAL, working=True)
    assert got["ask"] and not got["busy"]
    assert chat_codex.parse_screen(IDLE, working=True)["busy"]


# 2026-12-01: "I can't see the models" on ChatGPT's tab. Codex's /model is a two-step picker (a model, then a
# reasoning level) whose hints say "enter select · esc back", with a ↓ when the list scrolls; and the footer under
# its box names the model and level in use.

def _screen(name):
    return (HERE / "screens" / name).read_text(encoding="utf-8")


def test_codex_model_picker_is_a_question_with_its_models():
    r = chat_codex.parse_screen(_screen("codex-model-menu.txt"))
    ask = r["ask"]
    assert ask["question"] == "Select Model and Effort" and not r["box"]
    assert [o["key"] for o in ask["options"]][:5] == ["move:-4", "move:-3", "move:-2", "move:-1", "move:+0"]
    label = ask["options"][1]["label"]
    assert label == "GPT-6.2-Astra · Our most capable model for complex coding and professional work."
    assert len(ask["options"]) == 8


def test_codex_reasoning_level_is_the_next_question():
    ask = chat_codex.parse_screen(_screen("codex-effort-menu.txt"))["ask"]
    assert ask["question"] == "Select Reasoning Level for GPT-6.2-Astra"
    assert [o["label"].split(" · ")[0] for o in ask["options"]] == [
        "Low (default)", "Medium", "High", "Extra high", "More reasoning…"]


def test_codex_footer_says_the_model_and_level_in_use():
    r = chat_codex.parse_screen(_screen("codex-idle-model.txt"))
    assert r["box"] and r["ask"] is None
    assert r["using"] == {"model": "GPT-6-Astra", "effort": "medium"}


@pytest.mark.parametrize("name, draft, model, effort", [
    ("persistent-draft", "fix the plot", "GPT-6.3 Astra", "persistent"),
    ("persistent-narrow", "", "GPT-6.3 Astra", "persistent"),
    ("draft", "first line of a draft\nsecond line\n\n" + " ".join(["word"] * 40), "GPT-6.3 Astra", "medium"),
    ("working", "", "GPT-6 Luna", "low"),
    ("tiny", "", "GPT-6.3 Astra", "medium"),
])
def test_the_box_between_two_rules_is_found(name, draft, model, effort):
    text = _screen(f"codex-180-{name}.txt")
    r = chat_codex.parse_screen(text)
    assert r["box"] and r["ready"] and r["ask"] is None
    assert r["draft"] == draft
    assert r["using"] == {"model": model, "effort": effort}
    assert r["busy"] == (name == "working")
    top, end = r["at"]["rows"]  # the cursor is in the box on its text's rows, and nowhere under them
    rows = [chat_codex.TERMINAL_CODES.sub("", ln) for ln in text.splitlines()]
    assert rows[top].startswith("›") and rows[end].startswith("─" * 20) and rows[top - 1] == rows[end]


def test_a_question_between_two_rules_is_not_a_draft():
    rule = "─" * 80
    screen = "\n".join(["• I want to run a command.", "", rule, "› 1. Yes, proceed (y)", "  2. No (esc)", rule,
                        "  gpt-6.3-astra medium · ~/work"])
    r = chat_codex.parse_screen(screen)
    assert r["ask"] and not r["box"] and not r["draft"]


def test_a_draft_longer_than_the_box_is_not_taken_for_the_whole_draft():
    r = chat_codex.parse_screen(_screen("codex-180-long-draft.txt"))
    assert not r["box"] and not r["ready"] and r["lost"]


def test_a_menus_hints_are_no_model():
    r = chat_codex.parse_screen(_screen("codex-180-effort.txt"))
    assert r["using"] == {}
    assert [o["label"].split(" · ")[0] for o in r["ask"]["options"]][-2:] == ["Persistent", "More reasoning…"]


# The Model and Effort menus (2026-12-01, the owner: "why is ChatGPT not like this", Claude's two menus): the list
# comes from Codex's own ~/.codex/models_cache.json, and one /model line changes both, no menu opens.
CACHE = {"fetched_at": "2026-12-01T10:00:00Z", "models": [
    {"slug": "gpt-y", "display_name": "GPT-Y", "description": "Fast.", "default_reasoning_level": "medium",
     "visibility": "list", "priority": 2,
     "supported_reasoning_levels": [{"effort": "low", "description": "Lighter"},
                                    {"effort": "high", "description": "Deeper"}]},
    {"slug": "gpt-hidden", "display_name": "Hidden", "visibility": "hide", "priority": 0,
     "supported_reasoning_levels": []},
    {"slug": "gpt-x", "display_name": "GPT-X", "description": "Most capable.", "default_reasoning_level": "low",
     "visibility": "list", "priority": 1,
     "supported_reasoning_levels": [{"effort": "low", "description": "Lighter"},
                                    {"effort": "xhigh", "description": "Extra"}]},
]}


def test_models_come_from_codexs_own_list_in_its_order_without_hidden_ones():
    import json
    got = chat_codex.models_from(json.dumps(CACHE))
    assert [m["slug"] for m in got] == ["gpt-x", "gpt-y"]
    assert got[0] == {"slug": "gpt-x", "name": "GPT-X", "note": "Most capable.", "default": "low",
                      "efforts": [{"value": "low", "note": "Lighter"}, {"value": "xhigh", "note": "Extra"}]}
    assert chat_codex.models_from("") == chat_codex.models_from("[1]") == chat_codex.models_from("{}") == []


def test_models_are_read_from_codex_home_on_the_cluster():
    import json

    class Ssh:
        def run(self, cmd, timeout=0):
            self.cmd = cmd
            return type("R", (), {"stdout": json.dumps(CACHE), "stderr": ""})()
    ssh = Ssh()
    assert len(chat_codex.models(ssh)) == 2
    assert "${CODEX_HOME:-$HOME/.codex}/models_cache.json" in ssh.cmd


def test_one_model_line_changes_the_model_and_the_level():
    assert chat_codex.model_command("gpt-6-luna", "high") == "/model gpt-6-luna --reasoning=high"
    assert chat_codex.model_command(effort="low") == "/model --reasoning=low"
    assert chat_codex.model_command("gpt-x") == "/model gpt-x"
    for bad in [("gpt x; rm", ""), ("", "HIGH;"), ("", "")]:
        with pytest.raises(ValueError):
            chat_codex.model_command(*bad)


def test_codex_device_sign_in_triggers_terminal_handoff():
    raw = "\n".join([
        "Follow these steps to sign in with ChatGPT using device code authorization:",
        "1. Open this link in your browser and sign in to your account",
        "   https://auth.openai.com/codex/device",
        "2. Enter this one-time code (expires in 15 minutes)",
        "   3WOO-LO095",
    ])
    s = chat_codex.parse_screen(raw)
    assert s["ask"] and s["ask"]["signIn"] is True


def _split_screen(prompt: str, right_hint: str = "") -> str:
    col = 78

    def row(left: str, right: str = "") -> str:
        vis = chat_codex.TERMINAL_CODES.sub("", left)
        return left + " " * max(0, col - len(vis)) + "│" + right

    return "\n".join([
        row("  >_ OpenAI Codex (v0.172.0)"),
        row(""),
        row(prompt),
        row(""),
        row("  GPT-6.3-Astra default · /mmfs1/project/mygroup/jdoe/surveyAnalysis · Run the"),
        row("  HTML presentation"),
        row("", right_hint),
    ])


def test_codex_interactive_side_panel_reports_menu_and_clears_draft():
    raw = _split_screen("›", " esc close · c copy path · p show path")
    got = chat_codex.parse_screen(raw)
    assert got["draft"] == "" and got["box"] is False and got["ready"] is True
    assert got["ask"] == {
        "question": "ChatGPT has a menu open",
        "detail": "",
        "options": [],
        "permission": False,
        "menu": True,
        "pane": chat_ask.rows_of(raw.splitlines()[2:]),  # Close goes to these rows only, the panel's among them
    }
    assert "at" not in got  # nothing is typed while the panel has the keys
    busy = chat_codex.parse_screen(raw, working=True)
    assert busy["ask"] and busy["ask"]["menu"] is True and busy["box"] is False and busy["draft"] == ""
    assert busy["busy"] is True and got["busy"] is False  # it works on behind its panel: Stop stays


def test_a_question_beside_a_side_panel_is_answered_in_the_terminal():
    rows = [ln + " " * (78 - len(ln)) + "│" for ln in APPROVAL.rstrip().splitlines()]
    got = chat_codex.parse_screen("\n".join([*rows, " " * 78 + "│ esc close"]), working=True)
    assert got["ask"] == {"question": "ChatGPT is waiting for you in the terminal", "detail": "", "options": [],
                          "permission": False, "menu": True, "pane": got["ask"]["pane"]} and not got["busy"]


def test_a_message_beside_a_side_panel_is_checked_against_the_whole_pane():
    raw = _split_screen("› check the plot", " Preview")
    got = chat_codex.parse_screen(raw)
    assert got["box"] and got["at"]["box"] == chat_ask.rows_of(raw.splitlines()[2:])


def test_codex_side_panel_border_and_footer_do_not_leak_into_draft():
    empty = chat_codex.parse_screen(_split_screen("›", " Preview"))
    assert empty["box"] is True and empty["draft"] == "" and empty["ask"] is None

    typed = chat_codex.parse_screen(_split_screen("› check the plot", " Preview"))
    assert typed["box"] is True and typed["draft"] == "check the plot" and typed["ask"] is None

    dim = chat_codex.parse_screen(_split_screen("› \x1b[2mAsk Codex to do anything\x1b[0m", " Preview"))
    assert dim["box"] is True and dim["draft"] == "" and dim["ask"] is None


def test_codex_draft_stops_before_compact_footer_without_blank_line():
    raw = "› fix the plot\n  GPT-6-Astra medium · ~/survey\n  ← for agents · ? for shortcuts\n"
    got = chat_codex.parse_screen(raw)
    assert got["draft"] == "fix the plot"
    assert got["using"] == {"model": "GPT-6-Astra", "effort": "medium"}


@pytest.mark.parametrize("draft", [
    ["fix the docs", "then write the notes for agents", "and send me the diff"],
    ["fix the docs", "press esc to interrupt", "and send me the diff"],
    ["fix the docs", "effort max · then low", "and send me the diff"],
    ["fix the docs", "effort max · then low"],
    ["fix the docs", "write the notes for agents"],
    ["what does it say:", "? for shortcuts"],
    ["fix the docs", "gpt-x high · ~/old", "and send me the diff"],
])
@pytest.mark.parametrize("footer", [
    ["", "  GPT-6-Astra medium · ~/survey", "  ? for shortcuts"],
    ["", "  GPT-6-Astra default · /home/jdoe/survey"],
    ["  GPT-6-Astra medium · ~/survey", "  ← for agents · ? for shortcuts"],
    ["  GPT-6-Astra extra high · ~/survey", "  ? for shortcuts            98% context left"],
])
def test_a_draft_that_mentions_codexs_footer_words_is_read_whole(draft, footer):
    wide = "  " + "─" * 100  # a full row: no line of the draft is long enough to look wrapped
    screen = "\n".join([wide, "", "› " + draft[0], *("  " + x for x in draft[1:]), *footer])
    assert chat_codex.parse_screen(screen)["draft"] == "\n".join(draft)


def test_a_side_panel_beside_wide_characters_is_cut_at_its_column():
    typed = "› 修复图表 的标题"
    left = [typed, "  再检查 e\u0301 一次", "", "  GPT-6-Astra medium · ~/survey", "  ? for shortcuts", ""]

    def cols(s):
        return sum(2 if "\u4e00" <= c <= "\u9fff" else 0 if c == "\u0301" else 1 for c in s)
    raw = "\n".join(f"\x1b[1m{x}\x1b[0m" + " " * (60 - cols(x)) + "\x1b[2m│\x1b[0m Preview 图 " + str(n)
                    for n, x in enumerate(left))
    got = chat_codex.parse_screen(raw)
    assert got["box"] and got["draft"] == "修复图表 的标题\n再检查 e\u0301 一次" and got["ask"] is None


def test_a_wide_line_codex_wrapped_is_joined():
    row = "图" * 38  # 76 columns of 80
    screen = "\n".join(["─" * 80, "", "› " + row, "  表", "", "  GPT-6-Astra medium · ~/survey"])
    assert chat_codex.parse_screen(screen)["draft"] == f"{row} 表"


def test_table_with_vertical_bars_in_history_does_not_clip_normal_screen():
    raw = "\n".join([
        "  col_a                    │ col_b",
        "  val_1                    │ 10",
        "  val_2                    │ 20",
        "  val_3                    │ 30",
        "",
        "› fix the table",
        "",
        "  GPT-6-Astra medium · ~/survey",
        "  ? for shortcuts",
    ])
    got = chat_codex.parse_screen(raw)
    assert got["box"] is True and got["draft"] == "fix the table"
