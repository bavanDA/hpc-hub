"""The Chat view of an Antigravity tab (agents/chat_agy.py): agy's conversation store (SQLite, a protobuf step per
row) read a piece at a time, the chat found from the tab alone, and what waits on you from the screen. A made-up home,
chat and screens, in the shape agy writes them; the reader runs in bash as it would on the cluster."""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_hub.agents import chat_agy

CID = "ab12cd34-0000-4000-8000-000000000001"
NEW = "ab12cd34-0000-4000-8000-000000000002"
TAG = "5e6f7a8b"
SCREENS = Path(__file__).parent / "screens"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the reader runs on the cluster's Linux")


# -- protobuf, as agy writes it (gemini_coder.Step) --------------------------------------------------------------

def _varint(n: int) -> bytes:
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def msg(*fields) -> bytes:
    out = b""
    for num, v in fields:
        if isinstance(v, int):
            out += _varint(num << 3) + _varint(v)
        else:
            v = v.encode() if isinstance(v, str) else v
            out += _varint(num << 3 | 2) + _varint(len(v)) + v
    return out


def call(tid, name, args) -> bytes:
    return msg((1, tid), (2, name), (3, json.dumps(args)))


def user(text):
    return 14, 3, msg((1, 14), (4, 3), (19, msg((2, text), (3, msg((1, text))))))


def answer(text="", calls=(), status=3):
    return 15, status, msg((1, 15), (4, status), (20, msg((1, text), *[(7, c) for c in calls])))


def tool_step(tid, name, args, result="", status=3, error=""):
    fields = [(1, 132), (4, status), (5, msg((4, call(tid, name, args)))), (140, msg((2, msg((1, result)))))]
    if error:
        fields.append((31, msg((2, error))))
    return 132, status, msg(*fields)


def note(kind=101):  # agy's own bookkeeping: a system message
    return kind, 3, msg((1, kind), (4, 3), (114, msg((1, "internal"))))


@pytest.fixture
def home(tmp_path):
    (tmp_path / ".gemini" / "antigravity-cli" / "conversations").mkdir(parents=True)
    (tmp_path / ".hpc-hub" / "agy").mkdir(parents=True)
    return tmp_path


def store(home, cid, steps, wal=False, cwd="/home/jdoe/survey"):
    """A conversation db; with wal, a connection that stays open (agy running), its rows still in the -wal file."""
    path = home / ".gemini" / "antigravity-cli" / "conversations" / f"{cid}.db"
    con = sqlite3.connect(path)
    if wal:
        con.execute("pragma journal_mode=wal")
        con.execute("pragma wal_autocheckpoint=0")
    con.execute("create table if not exists steps (idx integer primary key, step_type integer, status integer, "
                "step_payload blob)")
    con.execute("create table if not exists trajectory_metadata_blob (id text primary key, data blob)")
    con.execute("insert or replace into trajectory_metadata_blob values ('main', ?)",
                (msg((7, "file://" + cwd.replace(" ", "%20"))),))
    add(con, steps)
    return con


def add(con, steps, start=None):
    n = con.execute("select coalesce(max(idx) + 1, 0) from steps").fetchone()[0] if start is None else start
    for k, (kind, status, payload) in enumerate(steps):
        con.execute("insert or replace into steps values (?, ?, ?, ?)", (n + k, kind, status, payload))
    con.commit()


def log(home, *ids, tag=TAG):
    lines = [f"I1129 16:57:07.46 606 conversation_manager.go:1282] Streaming conversation {i}\n" for i in ids]
    (home / ".hpc-hub" / "agy" / f"{tag}.log").write_text("I1129 starting\n" + "".join(lines))


def run(home, **args) -> dict:
    cmd = chat_agy.read_command(args.pop("tag", TAG), **args)
    out = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, env={**os.environ, "HOME": str(home)})
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


CHAT = [user("How many rows has conf2027.csv?"),
        answer("I'll count them.", [call("call_1", "run_command", {"CommandLine": "wc -l conf2027.csv",
                                                                   "toolSummary": "Count rows"})]),
        tool_step("call_1", "run_command", {"CommandLine": "wc -l conf2027.csv"}, "1200 conf2027.csv"),
        note(),
        answer("It has 1200 rows.")]


# -- the tab ------------------------------------------------------------------------------------------------------

def test_the_tab_name_says_which_chat():
    assert chat_agy.tag_of(f"hpchub-agy-1606417-{TAG}") == TAG
    assert chat_agy.tag_of("hpchub-agy-1606417-142233") == ""  # started before HPC Hub gave it a log
    assert chat_agy.tag_of(f"hpchub-claude-1606417-{TAG}") == ""


# -- finding the chat ---------------------------------------------------------------------------------------------

def test_the_log_names_the_chat_and_follows_clear(home):
    store(home, CID, CHAT).close()
    log(home, CID)
    first = run(home)
    assert first["file"] == f"~/.gemini/antigravity-cli/conversations/{CID}.db" and first["id"] == CID
    store(home, NEW, [user("Start over with draft-a")]).close()
    log(home, CID, NEW)  # /clear: agy streams a new conversation
    after = run(home, file=first["file"], offset=first["offset"])
    assert after["id"] == NEW and after["lines"][0]["user"] == "Start over with draft-a"  # the new one from its start


def test_a_resumed_chat_is_found_by_its_tag_without_a_log(home):
    store(home, CID, CHAT).close()
    got = run(home, tag=CID[:8])
    assert got["id"] == CID and len(got["lines"]) == 5


def test_no_chat_yet_waits(home):
    assert run(home) == {"waiting": True}
    log(home, CID)  # agy named it, but hasn't written it yet
    assert run(home) == {"waiting": True}


def test_only_conversation_files_are_read(home):
    store(home, CID, CHAT).close()
    assert run(home, tag="", file="~/../../etc/passwd") == {"waiting": True}
    assert run(home, tag="../../x") == {"waiting": True}


# -- reading it ---------------------------------------------------------------------------------------------------

def test_steps_become_the_chat(home):
    store(home, CID, CHAT).close()
    log(home, CID)
    got = run(home)
    assert got["cwd"] == "/home/jdoe/survey" and got["offset"] == 5 and not got["trimmed"]
    ev = chat_agy.events(got["lines"], got["id"])
    assert [(e["kind"], e.get("text") or e.get("name")) for e in ev] == [
        ("user", "How many rows has conf2027.csv?"), ("text", "I'll count them."), ("tool", "Bash"),
        ("result", "1200 conf2027.csv"), ("text", "It has 1200 rows.")]
    assert ev[2]["input"] == {"command": "wc -l conf2027.csv", "description": "Count rows"}
    assert ev[3]["tool"] == "call_1" and not ev[3]["error"]
    assert len({e["id"] for e in ev}) == len(ev)


def test_it_reads_on_from_where_it_stopped(home):
    con = store(home, CID, CHAT[:2])
    log(home, CID)
    first = run(home)
    add(con, CHAT[2:])
    con.close()
    more = run(home, file=first["file"], offset=first["offset"])
    assert [d["i"] for d in more["lines"]] == [2, 3, 4]


def test_a_step_still_running_is_read_again(home):
    con = store(home, CID, [user("Plot it"), answer("Plotting", [call("call_2", "run_command", {})]),
                            tool_step("call_2", "run_command", {}, status=2)])
    log(home, CID)
    first = run(home)
    assert [d["i"] for d in first["lines"]] == [0, 1] and first["offset"] == 2
    add(con, [tool_step("call_2", "run_command", {}, "done")], start=2)
    con.close()
    again = run(home, file=first["file"], offset=first["offset"])
    assert [(d["i"], d["result"]) for d in again["lines"]] == [(2, "done")]


def test_steps_still_in_the_wal_file_are_read(home):
    con = store(home, CID, CHAT, wal=True)  # agy runs: nothing checkpointed into the db file yet
    log(home, CID)
    db = home / ".gemini" / "antigravity-cli" / "conversations" / f"{CID}.db"
    assert (db.parent / f"{CID}.db-wal").stat().st_size > 0
    try:
        assert len(run(home)["lines"]) == 5
    finally:
        con.close()


def test_a_closed_chat_is_read_without_writing_next_to_it(home):
    store(home, CID, CHAT).close()
    log(home, CID)
    run(home)
    left = sorted(p.name for p in (home / ".gemini" / "antigravity-cli" / "conversations").iterdir())
    assert left == [f"{CID}.db"]  # no -wal or -shm made by the reader


def test_the_first_read_takes_the_end_of_a_long_chat(home):
    steps = [user(f"question {n}") for n in range(chat_agy.FIRST_STEPS + 20)]
    store(home, CID, steps).close()
    log(home, CID)
    got = run(home)
    assert got["trimmed"] and len(got["lines"]) == chat_agy.FIRST_STEPS and got["lines"][0]["i"] == 20


def test_long_strings_are_cut(home):
    long = "x" * (chat_agy.STRING_MAX + 50)
    store(home, CID, [answer(long), (132, 3, msg((1, 132), (4, 3), (140, msg((2, msg((1, long)))))))]).close()
    log(home, CID)
    said, tool = run(home)["lines"]
    assert said["text"] == long  # what Antigravity says is read whole
    assert tool["result"].endswith("[50 more characters]")


class FakeSsh:
    def __init__(self, out, node_shell=False):
        self.out, self.ran, self.on_node, self.node_shell = out, [], [], node_shell

    def on_login(self, line, timeout=0):
        self.ran.append(line)
        return subprocess.CompletedProcess(line, 0, self.out, "")

    def run_on_host(self, node, line, timeout=15):
        """None: no shell kept on that node, as when two other nodes hold them."""
        if not self.node_shell:
            return None
        self.on_node.append((node, line))
        return subprocess.CompletedProcess(line, 0, self.out, "")


def test_read_runs_on_the_tabs_node_and_gives_the_view_its_events(home):
    store(home, CID, CHAT).close()
    log(home, CID)
    ssh = FakeSsh(json.dumps(run(home)))
    got = chat_agy.read(ssh, f"hpchub-agy-1700001-{TAG}", node="n0042")
    assert ssh.ran[0].startswith("ssh -o BatchMode=yes") and " n0042 " in ssh.ran[0]
    assert got["cwd"] == "/home/jdoe/survey" and got["links"] == [] and len(got["events"]) == 5
    assert got["file"].endswith(f"{CID}.db") and got["offset"] == 5
    assert chat_agy.read(FakeSsh(""), "hpchub-agy-1700001-142233") == {"waiting": True, "unknown": True}


def test_read_goes_through_the_shell_kept_on_the_node(home):
    """Each read an ssh hop from the login node took about 0.5 s on Wulver; the kept shell about 15 ms."""
    store(home, CID, CHAT).close()
    log(home, CID)
    ssh = FakeSsh(json.dumps(run(home)), node_shell=True)
    got = chat_agy.read(ssh, f"hpchub-agy-1700001-{TAG}", node="n0042")
    assert ssh.ran == [] and ssh.on_node[0][0] == "n0042" and ssh.on_node[0][1].startswith("python3 -I -c ")
    assert len(got["events"]) == 5


# -- the events ---------------------------------------------------------------------------------------------------

def test_a_refused_tool_is_an_error_result():
    lines = [{"i": 2, "t": 132, "s": 7, "call": {"id": "call_3", "name": "run_command",
                                                  "args": '{"CommandLine": "rm -r out"}'},
              "error": "user denied permission to run command"}]
    ev = chat_agy.events(lines, CID)
    assert ev[0]["kind"] == "tool" and ev[0]["name"] == "Bash"  # its call was in an earlier read
    assert ev[1] == {"kind": "result", "id": "ab12cd34-2-result", "tool": "call_3",
                     "text": "user denied permission to run command", "error": True}


def test_a_stopped_answer_says_so():
    ev = chat_agy.events([{"i": 4, "t": 15, "s": 12, "text": "", "calls": []}], CID)
    assert ev == [{"kind": "note", "id": "ab12cd34-4-stop", "text": "Stopped"}]


def test_tools_read_as_the_cards_know_them():
    assert chat_agy.tool("view_file", '{"AbsolutePath": "/home/jdoe/survey/a.py", "StartLine": 1}') == \
        ("Read", {"file_path": "/home/jdoe/survey/a.py"})
    assert chat_agy.tool("write_to_file", '{"TargetFile": "/home/jdoe/n.txt", "CodeContent": "hi"}') == \
        ("Write", {"file_path": "/home/jdoe/n.txt", "content": "hi"})
    assert chat_agy.tool("replace_file_content", json.dumps({"TargetFile": "a.py", "TargetContent": "x = 1",
                                                             "ReplacementContent": "x = 2"})) == \
        ("Edit", {"file_path": "a.py", "old_string": "x = 1", "new_string": "x = 2"})
    assert chat_agy.tool("grep_search", '{"Query": "k=80", "SearchPath": "/home/jdoe"}') == \
        ("Grep", {"pattern": "k=80", "path": "/home/jdoe"})
    assert chat_agy.tool("manage_task", '{"Action": "list", "toolSummary": "x"}') == ("manage_task", {"Action": "list"})
    assert chat_agy.tool("run_command", "not json") == ("Bash", {"command": "", "description": ""})


# -- the screen ---------------------------------------------------------------------------------------------------

def screen(name):
    return chat_agy.parse_screen((SCREENS / name).read_text())


def test_idle_screen():
    s = screen("agy-idle.txt")
    assert (s["busy"], s["mode"], s["ask"], s["ready"], s["box"], s["draft"]) == (False, "ask", None, True, True, "")


def test_busy_screen_and_its_mode():
    s = screen("agy-busy.txt")
    assert s["busy"] and s["mode"] == "edits" and s["box"] and not s["ask"]


def test_a_permission_question():
    s = screen("agy-permission.txt")
    assert not s["busy"] and not s["box"] and s["ready"]
    ask = s["ask"]
    assert ask["question"] == "Run this command?" and ask["permission"]
    assert ask["detail"] == "Requesting permission for:\npytest -q tests"  # its panel only, not the chat above
    assert [o["key"] for o in ask["options"]] == ["1", "2", "3", "4"]
    assert ask["options"][2]["label"].endswith("(Persist to settings.json)")  # its second row joins it
    assert ask["options"][3]["label"] == "No, cancel"


def test_a_question_with_choices():
    ask = screen("agy-question.txt")["ask"]
    assert ask["question"] == "Bars or lines?" and not ask["permission"] and ask["detail"] == ""
    assert [(o["key"], o["label"]) for o in ask["options"]] == [("1", "bars"), ("2", "lines"), ("3", "Write-in...")]


def test_a_menu_without_numbers_moves_to_its_choice():
    ask = screen("agy-trust.txt")["ask"]
    assert ask["question"] == "Do you trust the contents of this project?"
    assert [(o["key"], o["label"]) for o in ask["options"]] == [("move:+0", "Yes, I trust this folder"),
                                                                ("move:+1", "No, exit")]


def test_what_is_typed_in_the_box_and_plan_mode():
    s = screen("agy-typed.txt")
    assert s["draft"] == "and now the columns, please\nsplit by survey wave" and s["mode"] == "plan"


def test_starting_screen_is_not_ready():
    s = chat_agy.parse_screen("Starting Antigravity...\n")
    assert not s["ready"] and not s["box"]


def test_login_method_screen_is_sign_in_and_uses_enter_keys():
    """agy's login selector ignores digit keys and needs Enter (move:+N), and Chat view switches to Terminal."""
    raw = "\n".join([
        "Welcome to the Antigravity CLI. You are currently not signed in.",
        "",
        "Select login method:",
        "> 1. Continue with Google",
        "  2. Use enterprise SSO",
        "",
        "  ↑/↓ Navigate · enter Select",
    ])
    s = chat_agy.parse_screen(raw)
    ask = s["ask"]
    assert ask and ask["signIn"] is True
    assert [(o["key"], o["label"]) for o in ask["options"]] == [
        ("move:+0", "Continue with Google"),
        ("move:+1", "Use enterprise SSO"),
    ]


def test_oauth_url_and_onboarding_screens_trigger_sign_in():
    oauth = "\n".join([
        "Open the URL below in your browser:",
        "https://accounts.google.com/o/oauth2/auth?client_id=abc",
        "After authenticating, copy the code displayed in the browser and paste it below:",
        "authorization code...",
    ])
    s = chat_agy.parse_screen(oauth)
    assert s["ask"] and s["ask"]["signIn"] is True and s["ask"]["menu"] is True

    theme = "\n".join(["Welcome to Antigravity CLI!", "", "Choose your color scheme:", "  > terminal"])
    s2 = chat_agy.parse_screen(theme)
    assert s2["ask"] and s2["ask"]["signIn"] is True
