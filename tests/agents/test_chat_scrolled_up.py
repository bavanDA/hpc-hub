"""Sending, clearing and answering while the chat's terminal is scrolled up (tmux's copy mode), with a real tmux of
its own. Scrolled up, tmux takes keys as its own: sending failed with "not in a mode" when the box had text in it
(2026-12-12 report), and with an empty box the message was typed but Enter never reached the agent."""

import os
import shutil
import subprocess
import time

import pytest

from hpc_hub.agents import chat_agents, chat_agy, chat_codex, chat_cursor, chat_view
from hpc_hub.terminals import tmux

AGENTS = [chat_view, chat_codex, chat_agy, chat_cursor]
NAME = "hpchub-claude-1700001-ab12cd34"


class Tmux:
    """A tmux server only for the test, with a stand-in agent that prints each line it is given."""

    def __init__(self, tmp, socket):
        self.real, self.socket = shutil.which("tmux"), socket
        (tmp / "bin").mkdir()
        (tmp / "bin" / "tmux").write_text(f'#!/bin/sh\nexec {self.real} -S {socket} -f /dev/null "$@"\n')
        (tmp / "bin" / "tmux").chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        self.env.update(PATH=f"{tmp / 'bin'}:{os.environ['PATH']}", LC_ALL="C.UTF-8")

    def sh(self, line: str) -> subprocess.CompletedProcess:
        return subprocess.run(["sh", "-c", line], env=self.env, capture_output=True, text=True, timeout=30)

    def start(self, keys: str) -> None:
        agent = 'while IFS= read -r x; do echo "got [$x]"; done'
        res = self.sh(f"tmux new-session -d -s {NAME} -x 80 -y 24 \"sh -c '{agent}'\" && "
                      f"tmux set-option -g mode-keys {keys}".replace('"got [$x]"', '\\"got [\\$x]\\"'))
        assert res.returncode == 0, res.stderr
        time.sleep(0.3)

    def scroll_up(self) -> None:
        assert self.sh(f"tmux copy-mode -t {NAME}:").returncode == 0
        assert self.scrolled()

    def scrolled(self) -> bool:
        return self.sh(f"tmux display-message -p -t {NAME}: '#{{pane_in_mode}}'").stdout.strip() == "1"

    def screen(self, want: str = "") -> str:
        end = time.monotonic() + 5
        while True:
            text = self.sh(f"tmux capture-pane -p -t {NAME}:").stdout
            if not want or want in text or time.monotonic() > end:
                return text
            time.sleep(0.05)


@pytest.fixture(params=["emacs", "vi"])  # the two sets of scrolling keys tmux has
def term(request, tmp_path, tmp_path_factory):
    if not shutil.which("tmux"):
        pytest.skip("needs tmux")
    socket = f"/tmp/hkt-{os.getpid()}-{request.param}.sock"  # a socket's path must be short
    tm = Tmux(tmp_path, socket)
    tm.start(request.param)
    yield tm
    tm.sh("tmux kill-server")


@pytest.mark.parametrize("agent", AGENTS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
@pytest.mark.parametrize("draft", ["", "old words"])
def test_a_message_is_sent_while_scrolled_up(term, agent, draft):
    term.scroll_up()
    res = term.sh(agent.send_command(NAME, "run it again", draft))
    assert (res.returncode, res.stderr) == (0, "")
    assert "run it again]" in term.screen("run it again]")  # Enter reached it
    assert not term.scrolled()


@pytest.mark.parametrize("agent", AGENTS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_an_answer_reaches_the_agent_while_scrolled_up(term, agent):
    term.sh(f"tmux send-keys -t {NAME}: yes")
    term.scroll_up()
    res = term.sh(agent.key_command(NAME, "enter"))
    assert (res.returncode, res.stderr) == (0, "")
    assert "got [yes]" in term.screen("got [yes]")


@pytest.mark.parametrize("agent", AGENTS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_the_box_is_cleared_while_scrolled_up(term, agent):
    term.sh(f"tmux send-keys -t {NAME}: 'old words'")
    term.scroll_up()
    res = term.sh(agent.clear_command(NAME, "old words"))
    assert (res.returncode, res.stderr) == (0, "")
    term.sh(f"tmux send-keys -t {NAME}: new Enter")
    assert "old words" not in term.screen("new]").split("got [", 1)[1]


def test_not_scrolled_up_it_works_as_before(term):
    assert term.sh(chat_view.send_command(NAME, "hello")).returncode == 0
    assert "got [hello]" in term.screen("got [hello]")


def test_another_tmux_screen_is_left_too(term):
    """The list of sessions (prefix s) is a mode of its own."""
    if term.sh(f"tmux copy-mode -q -t {NAME}:").returncode != 0:
        pytest.skip("tmux before 3.2 can only leave scrolling")
    if term.sh(f"tmux choose-tree -t {NAME}:").returncode != 0 or not term.scrolled():
        pytest.skip("this tmux shows no list with nobody attached")
    assert term.sh(chat_view.send_command(NAME, "hello")).returncode == 0
    assert "got [hello]" in term.screen("got [hello]")


def test_a_session_that_is_gone_still_says_so(term):
    res = term.sh(chat_view.send_command("hpchub-claude-1700001-00000000", "hello", "old"))
    assert res.returncode != 0 and "find" in res.stderr


def test_before_tmux_3_2_scrolling_is_left_with_cancel(term, tmp_path):
    """copy-mode has no -q there (Rocky 8 has 2.7): it is refused, and cancel does it."""
    fake = tmp_path / "bin" / "tmux"
    fake.write_text('#!/bin/sh\n[ "$1 $2" = "copy-mode -q" ] && { echo "usage: copy-mode" >&2; exit 1; }\n'
                    f'exec {term.real} -S {term.socket} -f /dev/null "$@"\n')
    term.scroll_up()
    res = term.sh(chat_view.send_command(NAME, "hello", "old"))
    assert (res.returncode, res.stderr) == (0, "") and "hello]" in term.screen("hello]")
    assert term.sh(chat_view.send_command(NAME, "again")).returncode == 0  # not scrolled up: cancel's error is no error
    assert "got [again]" in term.screen("got [again]")


@pytest.mark.parametrize("session", ["hpchub-claude-1-a", "hpchub-codex-1-a", "hpchub-cursor-1-a", "hpchub-agy-1-a"])
def test_every_agents_keys_leave_scrolling_first(session):
    m = chat_agents.agent(session).module
    for line in (m.send_command(session, "x"), m.send_command(session, "x", "old"), m.clear_command(session, "old"),
                 m.key_command(session, "escape"), tmux.send_text(session, "x")):
        assert line.index("copy-mode -q") < line.index("send-keys -t" if "send-keys -t" in line else "paste-buffer")


def test_a_box_that_could_not_be_cleared_stops_the_message():
    """Never added to what was there: every step waits for the one before."""
    for m in AGENTS:
        line = m.send_command("s", "x", "old")
        assert ";" not in line.replace("|| :; }", "").replace("cancel;", "")
