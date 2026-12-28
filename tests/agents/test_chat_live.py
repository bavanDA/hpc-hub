"""Which program has a tab's pane: read from ps's rows (its number, its parent, its group, the group in front, its
state, its command)."""

import base64
import json
import os
import subprocess

import pytest

from hpc_hub.agents import chat_live, chat_view

LINE = "10 1 10 {0} Ss bash -ic cd ~/survey && claude --model opus; exec bash -i"
SHELL = "10 1 10 {0} Ss bash -i"
# a login shell that stays over the tab's line (tcsh), and the bash it started
STAYS = "10 1 10 {0} Ss -csh -c bash -ic 'cd ~/survey && claude; exec bash -i'"
UNDER = "15 10 10 {0} S bash -ic cd ~/survey && claude; exec bash -i"


def who(rows, session="hpchub-claude-1700001-ab12cd34"):
    wanted = chat_live.NAMES[session.split("-")[1]]
    return subprocess.run(["awk", "-v", "pane=10", "-v", f"wanted={wanted}", chat_live.WHO], check=True, text=True,
                          input="\n".join(rows) + "\n", capture_output=True).stdout.strip()


@pytest.mark.parametrize("rows, said", [
    ([LINE.format(20), "20 10 20 20 Sl+ claude --model opus"], "live"),
    ([LINE.format(20), "20 10 20 20 Sl+ my-own-script"], "apart"),  # whatever command starts it
    ([LINE.format(20), "20 10 20 20 Sl+ srun --pty claude", "21 20 20 20 S+ srun --pty claude"], "apart"),
    ([LINE.format(20), "20 10 20 20 S+ /bin/sh /home/jdoe/bin/start"], "apart"),
    ([LINE.format(10)], "unsure"),  # not started yet
    ([LINE.format(20), "20 10 20 20 T claude"], "unsure"),
    ([LINE.format(20), "20 10 20 20 S+ bash -i"], "unsure"),
    ([STAYS.format(20), UNDER.format(20), "20 15 20 20 Sl+ claude"], "live"),
    ([STAYS.format(15), "15 10 15 15 S+ bash -i"], "ended"),
    ([STAYS.format(20), "15 10 15 20 S bash -i", "20 15 20 20 S+ vim"], "unsure"),
    ([SHELL.format(10)], "ended"),
    ([SHELL.format(10), "20 10 20 10 Tl claude"], "ended"),
    ([SHELL.format(20), "20 10 20 20 S+ bash"], "ended"),
    ([SHELL.format(20), "20 10 20 20 S+ vim claude.md"], "unsure"),
    ([SHELL.format(20), "20 10 20 20 Sl+ /home/jdoe/.local/share/claude/versions/2.1.355 --resume"], "live"),
    ([SHELL.format(20), "20 10 20 20 Sl+ node /home/jdoe/.npm/bin/claude"], "live"),
    ([SHELL.format(20), "20 10 20 20 Sl+ node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"], "live"),
    ([SHELL.format(20), "20 10 20 20 S+ /bin/sh /home/jdoe/bin/claude"], "apart"),
    ([SHELL.format(20), "20 10 20 20 S+ ssh -t n0042 claude"], "apart"),
    ([SHELL.format(20), "20 10 20 20 S+ ssh claude"], "unsure"),  # a computer's name
    ([SHELL.format(20), "20 10 20 20 S+ python3 /home/jdoe/claude/train.py"], "unsure"),  # a folder's
    ([SHELL.format(20), "20 10 20 20 S+ bash /home/jdoe/claude/run.sh"], "unsure"),
    (["10 1 10 10 Ss+ claude"], "live"),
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
    assert who([SHELL.format(20), f"20 10 20 20 Sl+ {command}"], f"hpchub-{agent}-1700001-ab12cd34") == said


def test_the_shell_gets_the_readers_of_the_rows_whole():
    assert "'" not in chat_live.WHO + chat_live.MARKS  # they stand between single quotes there


def test_the_look_says_that_the_agent_has_ended():
    class Said:
        returncode, stdout, stderr = 0, "its last screen", chat_live.ENDED + "\n"
    got = chat_view.over(Said)
    assert got["ended"] and not got["box"] and not got["ready"] and "gone" not in got
    Said.stderr = ""
    assert chat_view.over(Said) is None
    Said.returncode, Said.stdout = 1, ""
    assert chat_view.over(Said)["gone"]


BLOCK = "\x1b[7m \x1b[0m"


def sign(before, after):
    """What MARKS says after a "," was typed between two looks at the pane, the cursor in the same row."""
    def look(text, was=""):
        got = subprocess.run(["awk", chat_live.MARKS], input=f"Done.\n\n{text}\n2 0\n", capture_output=True, text=True,
                             env={**os.environ, "was": was, "LC_ALL": "C"})
        assert not got.stderr
        return got.stdout.strip("\n")
    return look(after, look(before))


@pytest.mark.parametrize("before, after, said", [
    ("❯ run it", "❯ run it,", "yes"),
    ("  the end of a full row", "  ,", "yes"),  # it goes on in a new row, which moves the full one up
    ("  ", "  ,", "yes"),
    ("  ", " ,", ""),
    ("  ", ",", ""),
    ("    ", "  ,", ""),
])
def test_a_row_that_was_blank_is_no_full_row_of_claudes_box(before, after, said):
    assert sign(before + BLOCK, after + BLOCK) == said


def test_read_commands_carry_one_line_of_plain_arguments():
    line = chat_view.read_command("3f2a9c1e", session="hpchub-claude-1-3f2a9c1e", ago=3.5)
    a = json.loads(base64.b64decode(line.rsplit("' ", 1)[1].split()[0]))
    assert (a["session"], a["ago"]) == ("hpchub-claude-1-3f2a9c1e", 3.5)
