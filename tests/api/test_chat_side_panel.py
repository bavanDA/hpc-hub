"""ChatGPT works on behind an open side panel: Stop and Close reach it though its working row keeps moving, and a
question that comes up meanwhile gets no Esc. With a real tmux and a stand-in ChatGPT."""

import json
import shlex
import shutil
import sys
import time

import pytest

from hpc_hub.api.methods import chat
from hpc_hub.core import remote
from tests.api.test_chat_bound import Claude
from tests.helpers import on_linux_cluster

pytestmark = [on_linux_cluster, pytest.mark.skipif(not shutil.which("tmux"), reason="with a real tmux")]
NAME = "hpchub-codex-1700001-ab12cd34"

# draws what the file argv[1] says: {seconds, panel, work, ask}; each Esc is written down and closes what is on top
AGENT = r'''
import json, os, select, sys, tty
state, log = sys.argv[1], open(sys.argv[2], "a", buffering=1)
tty.setraw(0)
was = None
while True:
    now = json.load(open(state))
    if now != was:
        rows = ["  >_ OpenAI Codex (v0.172.0)", ""]
        if now["ask"]:
            rows += ["  Would you like to run the following command?", "", "  $ touch x", "",
                     "\u203a 1. Yes, proceed (y)", "  2. No, and tell Codex what to do differently (esc)", "",
                     "  Press enter to confirm or esc to cancel"]
        else:
            if now["work"]:
                dot = "\u2022\u25e6"[now["seconds"] % 2]
                rows += ["%s Working (%ds \u2022 esc to interrupt)" % (dot, now["seconds"]), ""]
            rows += ["\u203a ", "", "  GPT-6 medium \u00b7 ~/survey", "  ? for shortcuts"]
        if now["panel"]:
            side = [" notes"] * (len(rows) - 1) + [" esc close"]
            rows = [r.ljust(60) + "\u2502" + s for r, s in zip(rows, side)]
        at = next(i for i, r in enumerate(rows, 1) if r.startswith("\u203a"))  # the cursor in its box, as the real one
        os.write(1, ("\x1b[2J\x1b[H" + "\r\n".join(rows) + "\x1b[%d;3H" % at).encode())
        was = now
    if select.select([0], [], [], .02)[0] and os.read(0, 100) == b"\x1b":
        top = next(k for k in ("ask", "panel", "work", "seconds") if now[k])
        log.write(top + "\n")
        with open(state + ".new", "w") as f:
            json.dump({**now, top: 0}, f)
        os.rename(state + ".new", state)
'''


class ChatGPT(Claude):
    def __init__(self, tmp, monkeypatch):
        super().__init__(tmp, monkeypatch)
        (tmp / "agent.py").write_text(AGENT)
        self.state = tmp / "state"
        self.state.write_text(json.dumps({"seconds": 3, "panel": 1, "work": 1, "ask": 0}))
        line = f"{shlex.quote(sys.executable)} {tmp}/agent.py {self.state} {self.log}"
        line = shlex.quote(remote.node_shell(str(tmp), line))
        res = self.run(f"tmux -u new-session -d -s {NAME} -x 100 -y 30 {line}")
        assert res.returncode == 0, res.stderr
        self.shows("Working (3s")

    def shows(self, words):
        end = time.monotonic() + 30
        while words not in self.run(f"tmux capture-pane -p -t {NAME}:").stdout:
            assert time.monotonic() < end, words
            time.sleep(0.02)

    def draws(self, words, **change):
        now = {**json.loads(self.state.read_text()), **change}
        new = self.state.with_suffix(".test")
        new.write_text(json.dumps(now))
        new.rename(self.state)
        self.shows(words)

    def fed(self, command, data, timeout=30):
        if "send-keys" in data and self.before_keys:
            self.before_keys()  # each time, not only the first
        act, self.before_keys = self.before_keys, None
        try:
            return super().fed(command, data, timeout)
        finally:
            self.before_keys = act


@pytest.fixture
def chatgpt(tmp_path, monkeypatch):
    c = ChatGPT(tmp_path, monkeypatch)

    def tick():
        now = json.loads(c.state.read_text())
        if now["work"]:
            c.draws(f"Working ({now['seconds'] + 1}s", seconds=now["seconds"] + 1)
    c.before_keys = tick
    yield c
    c.run("tmux kill-server")


def test_stop_reaches_chatgpt_behind_its_panel_while_the_seconds_go_on(chatgpt):
    assert chat.stop("wulver", NAME) == {"stopped": True}
    assert chatgpt.said(2) == ["panel", "work"]


def test_close_closes_the_panel_while_the_seconds_go_on(chatgpt):
    assert chat.close_menu("wulver", NAME) == {"closed": True}
    assert chatgpt.said() == ["panel"]


@pytest.mark.parametrize("press", [chat.stop, chat.close_menu])
@pytest.mark.parametrize("panel", [0, 1])
def test_a_question_that_comes_up_meanwhile_gets_no_esc(chatgpt, press, panel):
    chatgpt.before_keys = lambda: chatgpt.draws("Would you like to run", ask=1, panel=panel)
    assert not any(press("wulver", NAME).values())
    time.sleep(0.3)
    assert chatgpt.said(0) == []
