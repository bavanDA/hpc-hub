"""Which program has a tab's pane: read from ps's rows (its number, group, the group in front, state, command)."""

import subprocess

import pytest

from hpc_hub.agents import chat_live, chat_view

LINE = "10 10 {0} Ss bash -ic cd ~/survey && claude --model opus; exec bash -i"
SHELL = "10 10 {0} Ss bash -i"


def who(rows, session="hpchub-claude-1700001-ab12cd34"):
    wanted = chat_live.NAMES[session.split("-")[1]]
    return subprocess.run(["awk", "-v", "pane=10", "-v", f"wanted={wanted}", chat_live.WHO], check=True, text=True,
                          input="\n".join(rows) + "\n", capture_output=True).stdout.strip()


@pytest.mark.parametrize("rows, said", [
    ([LINE.format(20), "20 20 20 Sl+ claude --model opus"], "live"),
    ([LINE.format(20), "20 20 20 Sl+ my-own-script"], "live"),  # whatever command starts it
    ([LINE.format(20), "20 20 20 Sl+ srun --pty claude", "21 20 20 S+ srun --pty claude"], "live"),
    ([LINE.format(10)], "unsure"),  # not started yet
    ([LINE.format(20), "20 20 20 T claude"], "unsure"),
    ([SHELL.format(10)], "ended"),
    ([SHELL.format(10), "20 20 10 Tl claude"], "ended"),
    ([SHELL.format(20), "20 20 20 S+ vim claude.md"], "unsure"),
    ([SHELL.format(20), "20 20 20 Sl+ /home/jdoe/.local/share/claude/versions/2.1.355 --resume"], "live"),
    ([SHELL.format(20), "20 20 20 Sl+ node /home/jdoe/.npm/bin/claude"], "live"),
    ([SHELL.format(20), "20 20 20 S+ /bin/sh /home/jdoe/bin/claude"], "live"),
    (["10 10 10 Ss+ claude"], "live"),
    ([], "unsure"),
])
def test_who_has_the_pane(rows, said):
    assert who(rows) == said


@pytest.mark.parametrize("agent, command, said", [
    ("codex", "node /home/jdoe/bin/codex", "live"), ("agy", "/home/jdoe/.local/bin/agy", "live"),
    ("cursor", "/home/jdoe/.local/bin/agent", "live"),
    ("cursor", "/home/jdoe/.local/share/cursor-agent/versions/1/node index.js", "live"),
    ("cursor", "python /home/jdoe/agent/run.py", "unsure"), ("codex", "claude", "unsure"),
])
def test_each_agent_has_its_own_names(agent, command, said):
    assert who([SHELL.format(20), f"20 20 20 Sl+ {command}"], f"hpchub-{agent}-1700001-ab12cd34") == said


def test_the_look_says_that_the_agent_has_ended():
    class Said:
        returncode, stdout, stderr = 0, "its last screen", chat_live.ENDED + "\n"
    got = chat_view.over(Said)
    assert got["ended"] and not got["box"] and not got["ready"] and "gone" not in got
    Said.stderr = ""
    assert chat_view.over(Said) is None
    Said.returncode, Said.stdout = 1, ""
    assert chat_view.over(Said)["gone"]
