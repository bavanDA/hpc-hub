"""Stop on an ask whose agent takes its time: run.sh, the agents' real lines and the stop command run for real, with a
made-up agent that changes your file, writes once more on its way out, or doesn't listen."""

import os
import re
import shutil
import signal
import subprocess
import sys
import time

import pytest

from hpc_hub.agents.catalog import AGENTS
from hpc_hub.api.methods import code_ask
from hpc_hub.code import asks
from hpc_hub.core import noted
from hpc_hub.core.config import AgentSettings

pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("git") or not shutil.which("setsid"),
                                reason="posix: run.sh is bash with git, as on the cluster")

# Claude is first asked whether it takes the settings; the run itself comes after
AGENT = r"""#!/bin/bash
set=; for a in "$@"; do [ "$next" != 1 ] || set=$a; next=; [ "$a" != --settings ] || next=1; done
case $set in */check.json) : > "${set%/*}/check.ran"; exit ;; esac
echo changed > "$ROOT/a.py"
"""
WRITES_LATE = "trap 'sleep 2; echo late > \"$ROOT/a.py\"; exit' TERM; while :; do sleep 0.1; done\n"
DEAF = """trap '' TERM
while [ ! -e "$HOME/hear" ]; do sleep 0.1; done
trap 'echo late > "$ROOT/a.py"; exit' TERM; while :; do sleep 0.1; done
"""
EACH = pytest.mark.parametrize("agent", AGENTS, ids=lambda a: a.id)


class Run:
    def __init__(self, tmp_path, agent, does, path=""):
        self.home, self.file = tmp_path / "home", tmp_path / "home" / "p" / "a.py"
        self.file.parent.mkdir(parents=True)
        self.file.write_text("yours\n")
        made = tmp_path / "bin"
        made.mkdir()
        line = code_ask.agent_command(agent, AgentSettings(command=str(made / "agent")))
        (made / "agent").write_text(AGENT + does)
        (made / "agent").chmod(0o755)
        self.env = {"HOME": str(self.home), "PATH": path or os.environ["PATH"], "TMPDIR": str(tmp_path)}
        git = ["git", "-C", str(self.file.parent), "-c", "user.email=jdoe@example.com", "-c", "user.name=jdoe"]
        for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "start"]):
            subprocess.run([*git, *args], check=True)
        self.ask = asks.Ask(id="20261222-101500-ab12", agent=agent.id, agent_name=agent.name, kind="explain",
                            path="~/p/a.py")
        self.folder = self.home / asks.ROOT / self.ask.id
        self.group = 0
        self.run = subprocess.Popen(["bash", "-c", asks.start_command(self.ask, asks.run_line(self.ask))], text=True,
                                    env=self.env, stdin=subprocess.PIPE, start_new_session=True)
        self.run.stdin.write(asks.script(self.ask, line))
        self.run.stdin.close()
        self.until(lambda: self.file.read_text() == "changed\n" and (self.folder / "pid").read_text().strip())
        self.group = int((self.folder / "pid").read_text().split()[1])
        time.sleep(0.3)

    def until(self, what, seconds=30):
        end = time.monotonic() + seconds
        while not what():
            assert time.monotonic() < end and (self.run.poll() is None or what()), self.said()
            time.sleep(0.05)

    def said(self):
        return {p.name: p.read_text()[-500:] for p in self.folder.iterdir() if p.is_file() and p.name != "run.sh"}

    def stop(self) -> str:
        res = subprocess.run(["bash", "-c", asks.cancel_command(self.ask.id, there=True)], env=self.env, text=True,
                             capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        assert res.stderr == ""
        return noted.WORD.findall(res.stdout)[-1]

    def status(self) -> asks.Status:
        (st,) = asks.parse_list(subprocess.run(["bash", "-c", asks.list_command()], env=self.env, text=True,
                                               capture_output=True).stdout)
        return st

    def left(self) -> bool:
        out = subprocess.run(["ps", "-A", "-o", "pgid=", "-o", "stat="], capture_output=True, text=True).stdout
        return any(x.split()[0] == str(self.group) and x.split()[1][0] != "Z" for x in out.splitlines())

    def over(self):
        """All of it ended, and your file is as it was."""
        assert self.run.wait(timeout=20) == 0, self.said()
        assert not self.left() and self.file.read_text() == "yours\n"
        assert self.status().state == "cancelled" and self.status().detail == "Stopped"


@pytest.fixture
def start(tmp_path):
    runs = []

    def one(agent, does, **kw):
        runs.append(Run(tmp_path, agent, does, **kw))
        return runs[-1]
    yield one
    for r in runs:
        for group in (r.group, r.run.pid):
            try:
                if group:
                    os.killpg(group, signal.SIGKILL)
            except ProcessLookupError:
                pass
        r.run.wait(timeout=10)


@EACH
def test_a_file_is_put_back_after_the_agents_last_write(start, agent):
    r = start(agent, WRITES_LATE)
    assert r.stop() == noted.STOPPED
    r.over()


@EACH
def test_an_agent_that_does_not_listen_is_said_to_run_and_a_later_stop_ends_it(start, agent):
    r = start(agent, DEAF)
    for _ in range(2):
        assert r.stop() == noted.RUNNING
        st = r.status()
        assert r.left() and r.file.read_text() == "changed\n" and st.state == "running"
        assert "was asked to stop, but it still runs" in st.detail and "as it left them" in st.detail
        assert r.run.poll() is None and not (r.folder / "put_back").exists()
    (r.home / "hear").touch()
    time.sleep(0.5)
    assert r.stop() == noted.STOPPED
    r.over()


def test_an_agent_that_ends_by_itself_later_has_its_files_put_back_then(start):
    r = start(AGENTS[0], "trap '' TERM; sleep 14; echo late > \"$ROOT/a.py\"\n")
    assert r.stop() == noted.RUNNING and r.file.read_text() == "changed\n"
    r.over()


def test_two_stops_at_once_both_say_what_is_so(start):
    r = start(AGENTS[0], WRITES_LATE)
    line = ["bash", "-c", asks.cancel_command(r.ask.id, there=True)]
    both = [subprocess.Popen(line, env=r.env, stdout=subprocess.PIPE, text=True) for _ in range(2)]
    assert [p.communicate(timeout=30)[0].strip() for p in both] == ["hh=stopped"] * 2
    r.over()


def test_the_list_says_who_is_left_and_another_program_with_the_number_is_not_asked(start):
    r = start(AGENTS[0], DEAF)
    assert r.stop() == noted.RUNNING
    r.until((r.folder / "group").exists)
    group = (r.folder / "group").read_text()
    assert re.search(r"^\d+:\d+$", group, re.M)
    os.killpg(r.run.pid, signal.SIGKILL)  # run.sh: nobody keeps the list any more
    r.run.wait()
    (r.home / "hear").touch()
    time.sleep(0.5)
    (r.folder / "group").write_text(re.sub(r":(\d+)", r":1\1", group))
    assert r.stop() == noted.GONE and r.left()
    (r.folder / "group").write_text(group)
    assert r.stop() == noted.STOPPED and not r.left()


def test_an_agent_without_setsid_has_a_group_of_its_own_too(start, tmp_path):
    """A Mac has no setsid."""
    few = tmp_path / "few"
    few.mkdir()
    for folder in ("/usr/bin", "/bin"):
        for name in os.listdir(folder):
            if name != "setsid" and not (few / name).exists() and not (few / name).is_symlink():
                (few / name).symlink_to(f"{folder}/{name}")
    r = start(AGENTS[0], WRITES_LATE, path=str(few))
    assert os.getpgid(r.group) == r.group and r.stop() == noted.STOPPED
    r.over()


def test_an_ask_that_runs_says_what_it_does_until_it_is_stopped(start):
    r = start(AGENTS[0], "sleep 60\n")
    assert r.status().detail == f"{AGENTS[0].name} is reading a.py"
    assert r.stop() == noted.STOPPED
    r.over()
