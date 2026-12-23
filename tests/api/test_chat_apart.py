"""A message to a Claude whose own process the tab's node doesn't show (it runs through ssh, srun or script): Chat
presses one key first and types on only when Claude itself has drawn it. A real tmux, a stand-in Claude on a terminal
of its own, and a real bash after it."""

import os
import shlex
import shutil
import subprocess
import sys
import threading
import time

import pytest

from hpc_hub.agents import chat_ask, chat_live, chat_lock, chat_view
from hpc_hub.api.methods import chat, terminals
from hpc_hub.core import remote
from hpc_hub.core.text import t

NAME = "hpchub-claude-1700001-ab12cd34"
ROWS = "\n".join(f"row, {n}" for n in range(5))

# Draws Claude's box: the cursor hidden and parked in it, and a reversed block of its own there. Says what it was sent.
CLAUDE = r'''
import os, sys, time, tty
log, how = sys.argv[1], sys.argv[2]
words, at, asks, normal = "", 0, False, how == "vim"
thin, how = how == "thin", "pick" if how == "thin" else how  # thin: a narrow pane
field = how in ("write", "pick")  # a question whose third choice takes words; pick: several may be picked
mark, wraps = 2, len(sys.argv) > 3  # wraps: up from the first choice is the last one, but down from there is nothing
def say(what):
    with open(log, "a") as f: f.write(what + "\n")
def draw():
    on = "\x1b[7m%s\x1b[0m" if how != "shown" else "%s"
    if field:
        tick = ["", "", ""] if how == "write" else ["[ ] ", "[ ] ", "[\u2714] " if words else "[ ] "]
        shown = words + on % " " if words else on % "T" + "ype something else"
        at_ = ["\u276f" if n == mark else " " for n in range(4)]
        if mark != 2: shown = words or "Type something else"
        rows = ["\u2500" * 80, "  Ask \u00b7 City", "", "  Which city?", "  " + at_[0] + " 1. " + tick[0] + "Paris",
                "  " + at_[1] + " 2. " + tick[1] + "Rome", "  " + at_[2] + " 3. " + tick[2] + shown,
                *(["  " + at_[3] + "    Submit"] if how == "pick" else []), "",
                "  \u2191/\u2193 to navigate \u00b7 enter to submit \u00b7 ctrl+g to edit in Vim \u00b7 esc to cancel"]
        if thin:  # there the hints say less while the mark is on the choice for words, which wrap in their own way
            rows[-1] = "  enter to confirm \u00b7 ctrl+g to edit in Vim \u00b7 esc to cancel" if mark == 2 \
                else "  \u2191/\u2193 to navigate \u00b7 enter to select \u00b7 esc to cancel"
            if words[30:]:
                cut = 20 if mark == 2 else 30
                rows[6:7] = [rows[6][:rows[6].index(words[:9])] + words[:cut], " " * 11 + words[cut:]]
        line, col = (7, 8 + len(tick[2] + words)) if mark == 2 else (5 + mark, 3)
    elif asks:
        rows = ["", " Do you want to proceed?", " \u276f " + on % "1" + ". Yes", "   2. No", "", " Esc to cancel"]
        line, col = 3, 4
    else:
        here = words[at:at + 1].strip("\n")
        first = words[:at] + on % (here or " ") + words[at + len(here):]
        if not words and how == "hint": first = on % "T" + "\x1b[2mry \"fix it\"\x1b[0m"
        rows = ["\u2500" * 80, *("\u276f\u00a0" + first).replace("\n", "\n  ").split("\n"), "\u2500" * 80,
                "  ? for shortcuts"]
        line, col = 2 + words[:at].count("\n"), 3 + at - (words.rfind("\n", 0, at) + 1)
    seen = "\x1b[?25h" if how == "shown" else "\x1b[?25l"
    os.write(1, (seen + "\x1b[2J\x1b[H" + "\r\n".join(rows) + "\x1b[%d;%dH" % (line, col)).encode())
tty.setraw(0)
os.write(1, b"\x1b[?2004h")
say("pid %d" % os.getpid())
draw()
while True:
    data = os.read(0, 65536).decode()
    if how == "slow": time.sleep(.3)
    if how == "asks" and "," in data: asks = True; say("asks"); draw(); continue
    if data.count("\x01") + data.count("\x05") > 15: continue  # as the real one: dozens of keys in one go are none
    before, paste, rest = data.partition("\x1b[200~")
    if paste and not (field or asks or normal):  # as the real one: keys that come in one go with a paste are text to it
        typed = "".join(k for k in before if k >= " " and k != "\x7f")
        words, at, data = words[:at] + typed + words[at:], at + len(typed), paste + rest
    while data:
        k, data = data[0], data[1:]
        start, end = words.rfind("\n", 0, at) + 1, (words + "\n").index("\n", at)
        if k + data[:5] == "\x1b[200~":
            end = data.index("\x1b[201~")
            words, at, data = words[:at] + data[5:end] + words[at:], at + end - 5, data[end + 6:]
        elif asks: say("key %r" % k)
        elif field and k + data[:2] in ("\x1b[A", "\x1b[B"):
            last, step = 3 if how == "pick" else 2, 1 if data[1] == "B" else -1
            mark, data = last if wraps and mark + step < 0 else min(max(mark + step, 0), last), data[2:]
        elif field and k in "12" and not words and mark == 2: words, at = k, 1
        elif field and how == "pick" and mark == 3 and k in "12": pass  # on Submit a number does nothing
        elif field and mark != 2 and k in "12\r":
            say("chose " + (k if k != "\r" else str(mark + 1)))
            if mark == 3: field, words, at = False, "", 0  # Submit: its box is back
        elif k == "\r": say(("answer " if field else "message ") + words); words, at = "", 0
        elif normal: say("vim %r" % k)
        elif k == "\x7f": words, at = words[:max(at - 1, 0)] + words[at:], max(at - 1, 0)
        elif k + data[:1] == "\x1b\r": words, at, data = words[:at] + "\n" + words[at:], at + 1, data[1:]
        elif k + data[:3] == "\x1b[3~": words, data = words[:at] + words[at + 1:], data[3:]
        elif k == "\x01": at = start
        elif k == "\x0b": words = words[:at] + words[end:]
        elif k == "\x05": at = end
        elif k == "\x15": words, at = words[:start] + words[at:], start
        elif k >= " ": words, at = words[:at] + k + words[at:], at + 1
    draw()
'''
# Runs a line on a terminal of its own, as ssh, srun and script do: the tab's terminal shows only this program.
ELSEWHERE = "import pty, sys; pty.spawn(sys.argv[1:])"


class Tab:
    def __init__(self, tmp, monkeypatch):
        self.tmp, self.log, self.before_keys, self.lines = tmp, tmp / "log", None, []
        self.log.touch()
        (tmp / "bin").mkdir()
        socket = f"/tmp/hka-{os.getpid()}.sock"
        self.last = tmp / "last"  # what is run right before tmux types a message, once
        (tmp / "bin/tmux").write_text(
            f'#!/bin/sh\n[ "$1" = if-shell ] && [ -e {self.last} ] && . {self.last} && unlink {self.last}\n'
            f'exec {shutil.which("tmux")} -S {socket} -f /dev/null "$@"\n')
        (tmp / "bin/tmux").chmod(0o755)
        (tmp / "claude.py").write_text(CLAUDE)
        (tmp / "elsewhere.py").write_text(ELSEWHERE)
        self.env = {**{k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")},
                    "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}", "LC_ALL": "C.UTF-8", "HOME": str(tmp)}
        for where in (chat, terminals):
            monkeypatch.setattr(where, "hub", lambda: type("H", (), {
                "connected": lambda _, c: type("S", (), {"ssh": self})(), "log": lambda *a: None})())

    def run(self, line, timeout=30):
        return subprocess.run(["sh", "-c", line], env=self.env, capture_output=True, text=True, timeout=timeout)

    def on_login(self, line, timeout=30):
        self.lines.append(line)
        return self.run(line)

    def fed(self, command, data, timeout=30):  # keys go in as a line on stdin (tmux.run)
        self.lines.append(data)
        if "send-keys" in data and self.before_keys:
            act, self.before_keys = self.before_keys, None
            act()
        return subprocess.run(["sh", "-c", command], env=self.env, input=data, capture_output=True, text=True,
                              timeout=timeout)

    def start(self, how="plain", prompt="$ ", apart=True, last=""):
        """The tab, with the stand-in in it. prompt and last: what its terminal has once the stand-in is gone."""
        rc = self.tmp / "rc"
        rc.write_text(f"PS1={shlex.quote(prompt)}\nhistory -s {shlex.quote(last or 'true')}\n")
        program = self.tmp / "claude"
        program.symlink_to(sys.executable)
        claude = f"{program} {self.tmp}/claude.py {self.log} {how}"
        inside = (f"exec 3>&2 2>/dev/null; {claude} 2>&3; exec 2>&3; "
                  f"exec bash --noprofile --rcfile {rc} -i")
        away = f"{shlex.quote(sys.executable)} {self.tmp}/elsewhere.py bash -c {shlex.quote(inside)}"
        line = away if apart else claude
        res = self.run(f"tmux -u new-session -d -s {NAME} -x 80 -y 24 "
                       f"{shlex.quote(remote.node_shell(str(self.tmp), line))}")
        assert res.returncode == 0, res.stderr
        self.until(lambda: (now := chat.screen("w", NAME))["box"] or now["ask"])

    def until(self, ok):
        end = time.monotonic() + 10
        while not ok():
            assert time.monotonic() < end, self.pane()
            time.sleep(0.05)

    def pane(self):
        return self.run(f"tmux capture-pane -p -t {NAME}:").stdout

    def keys(self, keys):
        self.run(f"tmux send-keys -t {NAME}: {keys}")
        time.sleep(0.3)

    def said(self):
        time.sleep(1)
        return [r for r in self.log.read_text().splitlines() if not r.startswith("pid ")]

    def kill(self):
        """The stand-in is stopped hard; the shell's prompt lands in the box it leaves."""
        os.kill(int(self.log.read_text().split()[1]), 9)
        time.sleep(0.7)


@pytest.fixture
def tab(tmp_path, monkeypatch):
    if not shutil.which("tmux"):
        pytest.skip("needs tmux")
    c = Tab(tmp_path, monkeypatch)
    chat.no_key(NAME)  # every test has a tab of this name
    yield c
    c.run("tmux kill-server")


NO_SIGN = t("backend.chat.noSign", agent="Claude")


@pytest.mark.parametrize("prompt", ["", "$ ", "   % ", "me@n0042:~$ ", r"\[\e[7m\] n0042 \[\e[0m\] ", "\\r>",
                                    r"\[\e[?25h\]$ "])
def test_a_message_goes_only_to_a_claude_that_is_there(tab, prompt):
    tab.start(prompt=prompt)
    tab.kill()
    ran = tab.tmp / "ran"
    with pytest.raises(RuntimeError):
        chat.send("w", NAME, f"touch {ran}")
    tab.keys("Enter")
    assert not ran.exists() and "touch" not in tab.pane() and "command not found" not in tab.pane()


def test_it_ends_between_the_look_and_the_keys(tab):
    tab.start()
    tab.before_keys = tab.kill
    with pytest.raises(RuntimeError, match="nothing was"):  # its prompt can read as a text in the box
        chat.send("w", NAME, f"touch {tab.tmp}/ran")
    tab.keys("Enter")
    assert not (tab.tmp / "ran").exists()


@pytest.mark.parametrize("how", ["plain", "hint", "slow"])
def test_a_message_reaches_a_claude_elsewhere_as_it_is(tab, how):
    tab.start(how)
    assert chat.send("w", NAME, "two rows,\nof words") == {"replaced": False}
    assert tab.said() == ["message two rows,", "of words"]


@pytest.mark.parametrize("draft, move", [("some words", ""), ("some words", "C-a"), ("ends in a blank ", ""),
                                         ("a, b,", ""), ("long " * 14 + "abc", ""),
                                         (ROWS, ""), (ROWS, "C-a BSpace C-a BSpace")])
@pytest.mark.parametrize("apart", [False, True])
def test_a_draft_is_replaced_whole(tab, draft, move, apart):
    tab.start(apart=apart)
    for n, row in enumerate(draft.split("\n")):
        tab.keys(("M-Enter ';' send-keys " if n else "") + f"-l {shlex.quote(row)}")
    if move:
        tab.keys(move)
    over = chat.screen("w", NAME)["draft"]  # as the view has it, and gave it to you to edit
    assert over.replace("\n", "") == draft.strip().replace("\n", "")
    assert chat.send("w", NAME, "/compact", over=over) == {"replaced": True}
    assert tab.said() == ["message /compact"]


def write(tab, rows):
    for n in range(rows):
        tab.keys(("M-Enter ';' send-keys " if n else "") + f"-l 'row, {n}'")


@pytest.mark.parametrize("over", ["", "another text"])
@pytest.mark.parametrize("apart", [False, True])
def test_what_you_wrote_in_the_terminal_stays(tab, over, apart):
    tab.start(apart=apart)
    tab.keys("-l 'my own'")
    with pytest.raises(RuntimeError, match="text you haven't sent"):
        chat.send("w", NAME, "words", over=over)
    assert tab.said() == [] and chat.screen("w", NAME)["draft"] == "my own"


def test_a_draft_too_long_to_clear_in_one_go_stays_until_you_clear_it(tab):
    tab.start(apart=False)
    write(tab, 12)
    was = chat.screen("w", NAME)["draft"]
    assert was.count("\n") == 11
    with pytest.raises(RuntimeError, match="the text is still there"):
        chat.send("w", NAME, "words", over=was)
    assert tab.said() == [] and chat.screen("w", NAME)["draft"] == was
    assert chat.clear("w", NAME) == {"cleared": True}
    chat.send("w", NAME, "words")
    assert tab.said() == ["message words"]


def test_a_draft_that_its_keys_do_not_clear_stays(tab, monkeypatch):
    tab.start(apart=False)
    tab.keys("-l 'my own'")
    monkeypatch.setattr(chat_view, "clear_keys", lambda draft: ["C-e"])
    with pytest.raises(RuntimeError, match="the text is still there"):
        chat.send("w", NAME, "words", over="my own")
    assert tab.said() == [] and "my own" in tab.pane()


def test_what_you_type_at_the_last_moment_does_not_mix_with_the_message(tab):
    """After every look: tmux itself sees that the cursor has moved on."""
    tab.start(apart=False)
    tab.last.write_text(f"tmux send-keys -t {NAME}: -l mine; sleep 0.5; true")
    with pytest.raises(RuntimeError, match="text you haven't sent"):
        chat.send("w", NAME, "words")
    assert tab.said() == [] and chat.screen("w", NAME)["draft"] == "mine"


def test_a_question_that_comes_up_at_the_key_is_not_answered(tab):
    tab.start("asks")
    with pytest.raises(RuntimeError):
        chat.send("w", NAME, "words")
    assert tab.said() == ["asks", "key '\\x7f'"]


def test_vims_normal_mode_gets_no_message(tab):
    tab.start("vim")
    with pytest.raises(RuntimeError, match=NO_SIGN[:30]):
        chat.send("w", NAME, "dd")
    assert tab.said() == ["vim ','", "vim '\\x7f'"]  # once: it isn't tried again


def test_a_claude_elsewhere_that_shows_the_terminals_cursor_is_refused_with_the_reason(tab):
    tab.start("shown")
    with pytest.raises(RuntimeError, match="the terminal's cursor shows"):
        chat.send("w", NAME, "words")
    assert tab.said() == []


@pytest.mark.parametrize("how", ["asks", "shown"])  # it would ask at the first ","
def test_a_claude_in_the_tab_itself_is_asked_for_nothing(tab, how):
    tab.start(how, apart=False)
    chat.send("w", NAME, "words")
    assert tab.said() == ["message words"]


def test_words_with_marks_of_every_kind_arrive_as_they_are(tab):
    tab.start(apart=False)
    text = "a 'b' \"c\" $(d) `e` #{f} ; g \\ % h"
    chat.send("w", NAME, text)
    assert tab.said() == ["message " + text]


# -- Rename, and the code editor's Ask

@pytest.mark.parametrize("apart", [False, True])
def test_nothing_is_typed_where_the_agent_has_ended(tab, apart):
    tab.start(apart=apart)
    tab.kill()
    ran = tab.tmp / "ran"
    with pytest.raises(RuntimeError, match="nothing was (sent|typed)"):
        terminals.send("w", NAME, f"look at `touch {ran}`")
    if not apart:  # known for sure: and where this was asked there is no Continue
        with pytest.raises(RuntimeError, match="has ended in that tab"):
            terminals.send("w", NAME, "a question")
    note = terminals.rename("w", NAME, f"thesis $(touch {ran})", chat=True)["note"]
    assert "keeps its old one" in note and "nothing was" in note
    tab.keys("Enter")
    assert not ran.exists()
    label = tab.run(f"tmux show-options -qv -t {NAME}: @hpchub_label").stdout
    assert label.startswith("thesis $(touch")  # the tab has its new name


@pytest.mark.parametrize("apart", [False, True])
def test_what_you_had_not_sent_stays_and_is_not_sent(tab, apart):
    tab.start(apart=apart)
    tab.keys("-l 'my own, draft'")
    assert "text you haven't sent" in terminals.rename("w", NAME, "thesis", chat=True)["note"]
    with pytest.raises(RuntimeError, match="text you haven't sent"):
        terminals.send("w", NAME, "a question")
    assert tab.said() == [] and "my own, draft" in tab.pane()
    tab.keys("C-u")
    assert terminals.rename("w", NAME, "thesis", chat=True) == {"note": ""}
    terminals.send("w", NAME, "a question")
    assert tab.said() == ["message /rename thesis", "message a question"]


def test_a_terminal_without_an_agent_gets_no_message(tab):
    with pytest.raises(ValueError, match="No agent runs"):
        terminals.send("w", "hpchub-term-1201-080000", "ls")
    assert not tab.lines


# -- an answer in your own words

@pytest.mark.parametrize("apart", [False, True])
def test_your_own_words_answer_a_question(tab, apart):
    tab.start("write", apart=apart)
    ask = chat.screen("w", NAME)["ask"]
    assert chat.answer("w", NAME, "3", "Lisbon, 1", ask=ask["id"]) == {"pressed": True, "sent": True}
    assert tab.said() == ["answer Lisbon, 1"]


def test_your_own_words_are_not_typed_where_the_agent_has_ended(tab):
    """The question's rows still show."""
    tab.start("write", prompt="")
    ask = chat.screen("w", NAME)["ask"]
    tab.kill()
    with pytest.raises(RuntimeError, match="nothing was answered"):
        chat.answer("w", NAME, "3", f"touch {tab.tmp}/ran", ask=ask["id"])
    assert "touch" not in tab.pane()


@pytest.mark.parametrize("prompt", ["", "  ", "\\n", "\\r", "$ "])
@pytest.mark.parametrize("order", ["words, Submit, Submit", "Submit", "up, Submit", "words, up, Submit"])
def test_an_answer_goes_only_to_a_claude_that_is_there(tab, prompt, order):
    """Also where the terminal shows nothing of what is typed."""
    ran = tab.tmp / "ran"
    tab.start("pick", prompt=prompt, last=f"touch {ran}")
    if order != "up, Submit":
        tab.keys("Down")
    ask = chat.screen("w", NAME)["ask"]
    submit = next(o["key"] for o in ask["options"] if o["label"] == "Submit")
    tab.kill()
    for act in order.split(", "):
        press = {"words": lambda: chat.answer("w", NAME, "3", "Lisbon", ask=ask["id"]),
                 "up": lambda: chat.key("w", NAME, "pick:3", ask=ask["id"]),
                 "Submit": lambda: chat.key("w", NAME, submit, ask=ask["id"])}[act]
        try:
            assert press() == {"pressed": False, "changed": True}
        except RuntimeError as e:
            assert "answer there if it still runs" in str(e)
        assert not ran.exists()
    tab.keys("Enter")  # nor does it wait there for your own Enter
    assert not ran.exists() and "Lisbon" not in tab.pane()


def test_a_digit_for_an_agent_that_has_ended_is_not_called_pressed(tab):
    tab.start("write", prompt="")
    tab.keys("Up")
    ask = chat.screen("w", NAME)["ask"]
    tab.kill()
    with pytest.raises(RuntimeError, match="answer there if it still runs"):
        chat.key("w", NAME, "1", ask=ask["id"])


@pytest.mark.parametrize("apart", [False, True])
@pytest.mark.parametrize("up", [0, 1, 2])  # where its mark is: at the first choice an arrow up moves nothing, or wraps
@pytest.mark.parametrize("wraps", ["", " wraps"])
def test_a_choice_of_a_claude_elsewhere_is_taken(tab, apart, up, wraps):
    tab.start("write" + wraps, apart=apart)
    if up:
        tab.keys("Up " * up)
    ask = chat.screen("w", NAME)["ask"]
    assert chat.answer("w", NAME, "3", "Lisbon", ask=ask["id"]) == {"pressed": True, "sent": True} if not up \
        else chat.key("w", NAME, "2", ask=ask["id"]) == {"pressed": True}
    assert tab.said() == (["chose 2"] if up else ["answer Lisbon"])


@pytest.mark.parametrize("how,apart", [("write", False), ("write", True), ("write wraps", True), ("pick", False)])
@pytest.mark.parametrize("words", ["", "Lisbon"])
def test_a_number_takes_its_choice_while_the_mark_is_where_your_words_go(tab, how, apart, words):
    """Claude writes a number into that choice while the mark is on it."""
    tab.start(how, apart=apart)
    if words:
        tab.keys(words)
    ask = chat.screen("w", NAME)["ask"]
    assert "\u276f 3." in tab.pane()
    assert chat.key("w", NAME, "1", ask=ask["id"]) == {"pressed": True}
    assert tab.said() == ["chose 1"]
    assert (words or "Type something else") in tab.pane()  # what you wrote there stays


def test_a_number_is_not_called_pressed_when_the_mark_stays_where_your_words_go(tab, monkeypatch):
    tab.start("write", apart=False)
    ask = chat.screen("w", NAME)["ask"]
    monkeypatch.setattr(chat, "_answered", lambda *a: True)  # the arrow is lost
    with pytest.raises(RuntimeError, match="did not take the answer"):
        chat.key("w", NAME, "1", ask=ask["id"])
    assert tab.said() == [] and "1." in tab.pane()


def test_a_tmux_too_old_for_the_last_look_is_named(tab):
    """Before 2.4 it knows no comparisons, and before 2.0 no names for what it holds."""
    tab.start(apart=False)
    tmux = tab.tmp / "bin/tmux"
    old = "case \"$*\" in *load-buffer*) exit 1;; *'#{==:'*) set -- display-message -p ' claude';; esac"
    tmux.write_text(tmux.read_text().replace("exec ", f"{old}\nexec "))
    with pytest.raises(RuntimeError, match="tmux there is too old"):
        chat.send("w", NAME, "words")
    assert tab.said() == []


def test_where_several_may_be_picked_your_words_wait_for_submit(tab):
    """Its tick comes with the first letter, and no Enter follows."""
    tab.start("pick")
    ask = chat.screen("w", NAME)["ask"]
    assert chat.answer("w", NAME, "3", "Lisbon", ask=ask["id"]) == {"pressed": True, "sent": False}
    assert tab.said() == [] and "Lisbon" in tab.pane()


@pytest.mark.parametrize("apart", [False, True])
@pytest.mark.parametrize("words", ["", "Lisbon", "Lisbon and the towns along the river there"])
def test_submit_is_reached_past_the_choice_for_your_words_in_a_narrow_pane(tab, words, apart):
    """Where the hints and the words' rows are others while the mark is on them."""
    tab.start("thin", apart=apart)
    if words:
        tab.keys(f"-l {shlex.quote(words)}")
    tab.keys("Up Up")
    ask = chat.screen("w", NAME)["ask"]
    assert [bool(o.get("type")) for o in ask["options"]] == [False, False, True, False]
    assert chat.key("w", NAME, ask["options"][3]["key"], ask=ask["id"]) == {"pressed": True}
    assert tab.said() == ["chose 4"]


@pytest.mark.parametrize("apart", [False, True])
def test_a_number_takes_its_choice_while_the_mark_is_on_submit(tab, apart):
    tab.start("pick", apart=apart)
    tab.keys("Down")
    ask = chat.screen("w", NAME)["ask"]
    assert chat.key("w", NAME, "1", ask=ask["id"]) == {"pressed": True}
    assert tab.said() == ["chose 1"]


# -- the last moment, two at once, and a command that was cut off

def test_a_claude_that_ends_right_before_the_words_leaves_them_untyped(tab):
    """After every look: tmux itself sees that another program is in front."""
    tab.start(apart=False)
    ran = tab.tmp / "ran"
    tab.last.write_text(f"kill -9 $(head -n 1 {tab.log} | cut -d' ' -f 2); sleep 1; true")
    with pytest.raises(RuntimeError):
        chat.send("w", NAME, f"touch {ran}")
    tab.keys("Enter")
    assert not ran.exists() and not tab.last.exists()
    assert not tab.run("tmux list-buffers").stdout  # nor do they stay in tmux


@pytest.mark.parametrize("apart", [False, True])
def test_messages_sent_at_once_arrive_one_by_one(tab, apart):
    tab.start(apart=apart)
    words = [f"message number {n} of several" for n in range(5)]
    threads = [threading.Thread(target=chat.send, args=("w", NAME, w)) for w in words]
    for x in threads:
        x.start()
    for x in threads:
        x.join()
    assert sorted(tab.said()) == [f"message {w}" for w in words]


def test_who_waits_too_long_for_the_tab_is_told(tab, monkeypatch):
    monkeypatch.setattr(chat_lock, "WAIT", 0.1)
    held, done = threading.Event(), threading.Event()

    def hold():
        with chat_lock.typing("w", "", NAME):
            held.set()
            done.wait(10)
    other = threading.Thread(target=hold)
    other.start()
    held.wait(10)
    for press in (lambda: chat.send("w", NAME, "words"), lambda: chat.stop("w", NAME),
                  lambda: chat.key("w", NAME, "1")):
        with pytest.raises(RuntimeError, match="still typing"):
            press()
    with chat_lock.typing("w", "n0042", NAME):  # another tab is not held up
        pass
    done.set()
    other.join()
    assert not tab.lines


@pytest.mark.parametrize("draft", ["", "keep me"])
def test_the_key_of_a_command_that_was_cut_off_is_taken_back(tab, draft):
    tab.start()
    if draft:
        tab.keys(f"-l '{draft}'")
    whole = chat_live.signed(NAME, "true")
    cut = whole[:whole.index("n=0; yes=;")] + ")"  # the "," has gone, its Backspace hasn't
    assert tab.run(cut).returncode == 0
    time.sleep(0.3)
    assert chat.screen("w", NAME)["draft"] == draft + ","
    if draft:
        with pytest.raises(RuntimeError, match="text you haven't sent"):
            terminals.send("w", NAME, "a question")
        assert chat.screen("w", NAME)["draft"] == draft
    else:
        terminals.send("w", NAME, "a question")
        assert tab.said() == ["message a question"]
    tab.run(cut)
    tab.keys("-l ' and more'")  # you went on: it isn't the last key any more
    with pytest.raises(RuntimeError, match="text you haven't sent"):
        terminals.send("w", NAME, "a question")
    assert chat.screen("w", NAME)["draft"] == f"{draft}, and more".strip()


def test_a_comma_of_your_own_stays(tab):
    """After a command was cut off, you took its "," away and wrote something else that ends in one."""
    tab.start()
    whole = chat_live.signed(NAME, "true")
    tab.run(whole[:whole.index("n=0; yes=;")] + ")")
    tab.keys("C-u")
    tab.keys("-l 'first this,'")
    with pytest.raises(RuntimeError, match="text you haven't sent"):
        terminals.send("w", NAME, "a question")
    assert chat.screen("w", NAME)["draft"] == "first this,"


def test_only_a_message_waits_for_the_sign():
    rows = "\u276f"
    assert chat_live.UNSIGNED in chat_ask.guarded(NAME, rows, chat_view.send_command(NAME, "x"), sign=True)
    assert chat_live.UNSIGNED not in chat_ask.guarded(NAME, rows, chat_view.key_command(NAME, "escape"))
