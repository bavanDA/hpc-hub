"""An answer belongs to the question it was given to. With a real tmux and a stand-in Claude that asks one thing
after another."""

import os
import shlex
import shutil
import subprocess
import time

import pytest

from hpc_hub.agents import chat_ask, chat_live, chat_view
from hpc_hub.api.methods import chat
from hpc_hub.core import remote
from tests.helpers import QUIET_BASH, python_named

NAME = "hpchub-claude-1700001-ab12cd34"

# Claude's screens, drawn by a script that takes its keys: a question per name in the plan, or its input box
# (with the no-break space Claude draws after its prompt)
AGENT = r'''
import os, sys, termios, tty
plan, log = sys.argv[1].split(","), open(sys.argv[2], "a", buffering=1)
RULE, DOTS = "\u2500" * 78, "\u254c" * 78
fd = sys.stdin.fileno()
tty.setraw(fd)
mark, picked, words, box = 0, set(), "", ""
def draw():
    now = plan[0] if plan else "box"
    if now == "box":
        rows = [RULE, "\u276f\u00a0" + box, RULE, "  \u23f8 manual mode on \u00b7 ? for shortcuts"]
    elif now == "several":
        names = ["Apple", "Pear", words or "Type something else"]
        rows = [RULE, "  Ask \u00b7 Fruits", "", "  Which fruits?", ""]
        for i, n in enumerate(names):
            on = "\u2714" if i in picked or (i == 2 and words) else " "
            rows.append("  %s %d. [%s] %s" % ("\u276f" if mark == i else " ", i + 1, on, n))
        rows += ["  %s    Submit" % ("\u276f" if mark == 3 else " "), ""]
        rows += ["  \u2191/\u2193 to navigate \u00b7 esc to cancel"]
    elif now == "city":
        rows = [RULE, "  Ask \u00b7 City", "", "  Which city?", ""]
        for i, n in enumerate(["Paris", "Rome", words or "Type something else"]):
            rows.append("  %s %d. %s" % ("\u276f" if mark == i else " ", i + 1, n))
        rows += ["", "  \u2191/\u2193 to navigate \u00b7 enter to select \u00b7 esc to cancel"]
    else:
        rows = [RULE, " Bash command", DOTS, " run " + now, DOTS, " Do you want to proceed?"]
        rows += [" %s %d. %s" % ("\u276f" if mark == i else " ", i + 1, n) for i, n in enumerate(["Yes", "No"])]
        if now.startswith("cut"):
            rows = rows[3:] + [" \u2191 9 more lines"]
        rows += ["", " tab to amend \u00b7 esc to cancel"]
    os.write(1, ("\x1b[2J\x1b[H" + "\r\n".join(rows) + ("\x1b[2;3H" if now == "box" else "")).encode())
def done(said):
    global mark, picked, words
    log.write("%s: %s\n" % (plan.pop(0), said))
    mark, picked, words = 0, set(), ""
draw()
while True:
    data = os.read(fd, 65536).decode()
    paste = data.startswith("\x1b[200~")
    keys = [data] if paste else data.replace("\x1b[A", "\x01").replace("\x1b[B", "\x02").replace("\x1b[Z", "\x03")
    for k in keys:
        now = plan[0] if plan else "box"
        text = k.replace("\x1b[200~", "").replace("\x1b[201~", "") if paste else k
        if k == "\x01": mark = max(0, mark - 1)
        elif k == "\x02": mark += 1
        elif now == "box":
            if k == "\r": log.write("message: %s\n" % box); box = ""
            elif k == "\x03": log.write("mode\n")
            else: box += text
        elif now in ("city", "several") and mark == 2 and (paste or k not in "\r"): words += text
        elif now == "several" and k == "\r":
            if mark == 3: done(sorted(picked) + [words])
        elif now == "several" and k in "12": picked ^= {int(k) - 1}
        elif k == "\r": done(words if now == "city" and mark == 2 else mark + 1)
        elif k == "\x03": done("accept edits")
        elif k in "12": done(k)
        elif k == "3" and now == "city": mark = 2
    draw()
'''


class Claude:
    def __init__(self, tmp, monkeypatch):
        self.log, self.before_keys = tmp / "log", None
        self.log.touch()
        (tmp / "bin").mkdir()
        self.socket = f"/tmp/hkb-{os.getpid()}.sock"
        (tmp / "bin/tmux").write_text(f'#!/bin/sh\nexec {shutil.which("tmux")} -S {self.socket} -f /dev/null "$@"\n')
        (tmp / "bin/tmux").chmod(0o755)
        (tmp / "agent.py").write_text(AGENT)
        self.tmp = tmp
        self.env = {**{k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")},
                    "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}", "LC_ALL": "C.UTF-8", "HOME": str(tmp), **QUIET_BASH}
        monkeypatch.setattr(chat, "hub", lambda: type("H", (), {
            "connected": lambda _, c: type("S", (), {"ssh": self})(), "log": lambda *a: None})())

    def run(self, line, timeout=30):
        return subprocess.run(["sh", "-c", line], env=self.env, capture_output=True, text=True, timeout=timeout)

    def on_login(self, line, timeout=30):
        return self.run(line)

    def fed(self, command, data, timeout=30):  # keys go in as a line on stdin (tmux.run)
        if "send-keys" in data and self.before_keys:  # what happens on the cluster while the keys are on their way
            act, self.before_keys = self.before_keys, None
            act()
        return subprocess.run(["sh", "-c", command], env=self.env, input=data, capture_output=True, text=True,
                              timeout=timeout)

    def line(self, plan, agent="agent.py"):
        """What a tab runs: the agent, by its name, in a shell that stays when it ends."""
        if not (self.tmp / "claude").exists():
            python_named(self.tmp / "claude")
        return shlex.quote(remote.node_shell(str(self.tmp), f"{self.tmp}/claude {self.tmp}/{agent} {plan} {self.log}"))

    def asks(self, *plan):
        res = self.run(f"tmux -u new-session -d -s {NAME} -x 80 -y 24 {self.line(','.join(plan))}")
        assert res.returncode == 0, res.stderr
        return self.until(lambda s: s.get("ask") or s.get("box"))

    def until(self, ok):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            seen = chat.screen("wulver", NAME)
            if ok(seen):
                return seen
            time.sleep(0.05)
        raise AssertionError(self.run(f"tmux capture-pane -p -t {NAME}:").stdout)

    def press(self, key):
        """Someone answers in the terminal meanwhile, and the next thing shows."""
        was = chat.screen("wulver", NAME)["ask"]
        self.run(f"tmux send-keys -t {NAME}: {key}")
        self.until(lambda s: (s["ask"] or {}).get("id") != (was or {}).get("id"))

    def said(self, lines=1):
        end = time.monotonic() + 5
        while len(self.log.read_text().splitlines()) < lines and time.monotonic() < end:
            time.sleep(0.05)
        return self.log.read_text().splitlines()


@pytest.fixture
def claude(tmp_path, monkeypatch):
    if not shutil.which("tmux"):
        pytest.skip("needs tmux")
    c = Claude(tmp_path, monkeypatch)
    chat.no_key(NAME)  # every test has a tab of this name
    yield c
    c.run("tmux kill-server")


REFUSED = {"pressed": False, "changed": True}


def test_an_answer_counts_for_its_own_question(claude):
    first = claude.asks("one", "two")["ask"]
    assert chat.key("wulver", NAME, "1", ask=first["id"]) == {"pressed": True}
    claude.until(lambda s: "run two" in s["ask"]["detail"])
    assert chat.key("wulver", NAME, "1", ask=first["id"]) == REFUSED
    with pytest.raises(RuntimeError, match="Load this page again"):  # an answer that doesn't say to what
        chat.key("wulver", NAME, "1")
    assert claude.said() == ["one: 1"]


def test_an_answer_waits_for_a_new_look_when_the_question_changes(claude):
    first = claude.asks("one", "two")["ask"]
    claude.before_keys = lambda: claude.press("2")
    assert chat.key("wulver", NAME, "1", ask=first["id"]) == REFUSED
    assert claude.said() == ["one: 2"]


def test_an_answer_after_the_last_question_is_not_typed_into_the_box(claude):
    only = claude.asks("one", "box")["ask"]
    claude.before_keys = lambda: claude.press("2")
    assert chat.key("wulver", NAME, "1", ask=only["id"]) == REFUSED
    assert claude.until(lambda s: s["box"])["draft"] == ""


def test_a_message_goes_into_the_input_box_only(claude):
    claude.asks("box")
    claude.before_keys = lambda: claude.run(
        f"tmux respawn-pane -k -t {NAME}: {claude.line('one')}; sleep 1")
    with pytest.raises(RuntimeError, match="asking something"):
        chat.send("wulver", NAME, "go on")
    assert claude.said(0) == []


def test_the_mode_is_switched_at_the_input_box_only(claude):
    claude.asks("box")
    claude.before_keys = lambda: claude.run(
        f"tmux respawn-pane -k -t {NAME}: {claude.line('one')}; sleep 1")
    with pytest.raises(RuntimeError, match="question first"):
        chat.mode("wulver", NAME, "edits")
    assert claude.said(0) == []


def test_a_message_and_its_box_still_work(claude):
    claude.asks("box")
    assert chat.send("wulver", NAME, "go on; echo \"$HOME\" 'x'") == {"replaced": False}
    assert claude.said() == ["message: go on; echo \"$HOME\" 'x'"]


def test_yes_to_something_cut_waits_until_you_looked_and_no_does_not(claude):
    ask = claude.asks("cut-a", "cut-b")["ask"]
    assert ask["cut"] == 9
    with pytest.raises(RuntimeError, match="9 lines"):
        chat.key("wulver", NAME, "1", ask=ask["id"])
    assert claude.said(0) == []
    assert chat.key("wulver", NAME, "2", ask=ask["id"]) == {"pressed": True}
    ask = claude.until(lambda s: s["ask"] and s["ask"]["id"] != ask["id"])["ask"]
    assert chat.key("wulver", NAME, "1", ask=ask["id"], looked=True) == {"pressed": True}
    assert claude.said(2) == ["cut-a: 2", "cut-b: 1"]


def test_several_are_picked_with_words_of_your_own_and_submitted(claude):
    ask = claude.asks("several", "box")["ask"]
    chat.key("wulver", NAME, "1", ask=ask["id"])
    chat.key("wulver", NAME, "2", ask=ask["id"])  # before the first shows: still the same question
    ask = claude.until(lambda s: [o.get("checked") for o in s["ask"]["options"]][:2] == [True, True])["ask"]
    assert chat.answer("wulver", NAME, "3", "Mango and\nkiwi", ask=ask["id"]) == {"pressed": True, "sent": False}
    ask = claude.until(lambda s: s["ask"]["options"][2]["label"] == "Mango and kiwi")["ask"]
    submit = ask["options"][3]
    assert submit["label"] == "Submit"
    assert chat.key("wulver", NAME, submit["key"], ask=ask["id"]) == {"pressed": True}
    assert claude.said() == ["several: [0, 1, 'Mango and kiwi']"]


def test_an_answer_in_your_own_words(claude):
    ask = claude.asks("city", "one")["ask"]
    assert chat.answer("wulver", NAME, "3", "Lisbon 1 2", ask=ask["id"]) == {"pressed": True, "sent": True}
    assert claude.said() == ["city: Lisbon 1 2"]
    assert chat.answer("wulver", NAME, "3", "Lisbon", ask=ask["id"]) == REFUSED
    now = claude.until(lambda s: s["ask"]["permission"])["ask"]
    assert chat.answer("wulver", NAME, "1", "Lisbon", ask=now["id"]) == REFUSED  # not a choice that takes words


def test_the_check_ends_only_itself_in_a_shell_that_stays_open():
    line = chat_ask.guarded(NAME, "no such rows", chat_view.key_command(NAME, "1"))
    res = subprocess.run(["sh", "-c", f"{line}; echo still here"], capture_output=True, text=True)
    assert "still here" in res.stdout and chat_live.UNSURE in res.stderr  # no such session


def test_a_page_from_before_can_say_no_and_is_told_to_load_again_for_yes(claude):
    claude.asks("one", "box")
    with pytest.raises(RuntimeError, match="Load this page again"):
        chat.key("wulver", NAME, "1")
    assert chat.key("wulver", NAME, "2") == {"pressed": True}
    assert claude.said() == ["one: 2"]
