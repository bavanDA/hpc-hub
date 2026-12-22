"""Windows starts no program with a command line of more than 32,767 characters. What HPC Hub saves on a cluster goes
through a program it starts here (ssh_bridge), so the files go on its stdin and the command stays short."""

import json
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from hpc_hub.agents import catalog, permissions, schedules
from hpc_hub.api import hub as hub_mod
from hpc_hub.api.methods.latex import agent as paper_agent
from hpc_hub.code import edit
from hpc_hub.core import ssh, ssh_bridge
from hpc_hub.core.config import AgentSettings, ClusterConfig, ComputeProfile
from hpc_hub.files import remote_fs
from hpc_hub.latex import assist, notes
from hpc_hub.latex.build import build_script

SHORT = 16_000
MOST = 28_000  # for one that is longer today, with room below Windows' limit
PATH = "/project/group/jdoe/" + "a folder with a long name/" * 8 + "main.tex"
SLURM = ":".join(f"/apps/easybuild/software/slurm/{i}/bin" for i in range(12))


class Far(ssh.SshMaster):
    """A login whose commands go through ssh_bridge, as on Windows, to a job's node."""

    def __init__(self, answer=""):
        super().__init__(ClusterConfig("wulver", "Wulver"), "jdoe", {}, lambda _: None)
        self.work_node, self.slurm_path, self.answer = "n0001", SLURM, answer

    def _shell_on(self, node):
        return True

    def argv(self, command=None, tty=False):
        return ssh_bridge.argv(54321, "exec", self.wrap(command))

    def run(self, command, timeout=60, fast=None):
        return subprocess.CompletedProcess([], 0, self.answer, "")


@pytest.fixture
def started(monkeypatch):
    """The programs that were started: (length of the command line, what they got on stdin)."""
    got = []

    def run(argv, input=None, **_):  # noqa: A002 - subprocess.run's name
        got.append((len(subprocess.list2cmdline(argv)), input))
        return subprocess.CompletedProcess(argv, 0, b"SAVED - 0", b"")
    monkeypatch.setattr(subprocess, "run", run)
    return got


def old_list():
    """~/.claude as an older HPC Hub left it: migrate saves it again."""
    s = permissions.apply(permissions.Permissions(allowed=set(permissions.OLD_DEFAULT)))
    return json.dumps(s) + "\n@@HPCHUB@@\n{}\n@@HPCHUB@@\n" + "0" * 64


def ask(agent, monkeypatch):
    """Papers' assistant, as its page starts it."""
    done = []
    session = SimpleNamespace(ssh=Far(assist.reply.MARK + "\nyes"), cfg=ClusterConfig("wulver", "Wulver"),
                              allocation=SimpleNamespace(node="n0001"))
    monkeypatch.setattr(hub_mod, "_hub", SimpleNamespace(
        connected=lambda _: session, emit=lambda _, data: done.append(data)))
    monkeypatch.setattr(paper_agent, "_with_node", lambda s, a: a)
    monkeypatch.setattr(paper_agent, "_choice", lambda _: assist.switch(assist.DEFAULT, agent))
    started_as = []
    monkeypatch.setattr(paper_agent.threading, "Thread", lambda target, **_: SimpleNamespace(
        start=lambda: started_as.append(target)))
    paper_agent.start("ask", "wulver", PATH, None, lambda _: ("My paper.", str, ""))
    started_as[0]()  # its thread's work, here
    assert done[-1]["ok"], done[-1]


TASK = schedules.Schedule("grants", "claude", PATH, "Read the notes. " * 500, "02:00", [1, 2, 3], 60)
SAVES = {
    "permissions": lambda _: permissions.save(Far(), permissions.Permissions(settings={"env": {"A": "x" * 40_000}})),
    "permissions, one that can't be read": lambda _: permissions.save(
        Far(), permissions.Permissions(unread=True), expect="0" * 64),
    "an older list": lambda _: permissions.migrate(Far(old_list())),
    "schedule": lambda _: schedules.save(Far(), TASK, AgentSettings(command="claude"), ComputeProfile(), ""),
    "code": lambda _: edit.save(Far(), PATH, "x\n" * 40_000, "0" * 64),
    "new code file": lambda _: edit.new_file(Far(), PATH, "x\n" * 40_000),
    "file": lambda _: remote_fs.write_bytes(Far(), PATH, b"x\n" * 40_000),
    "notes": lambda _: notes._write(Far(), PATH, [{"text": "x" * 80_000}], "0" * 40),
    **{f"paper, {a.name}": lambda m, a=a: ask(a.id, m) for a in catalog.AGENTS},
}


@pytest.mark.parametrize("what", SAVES)
def test_a_save_starts_with_a_short_command(started, monkeypatch, what):
    SAVES[what](monkeypatch)
    (length, given), = started
    assert length < SHORT, length
    assert isinstance(given, bytes)  # text would arrive with \r\n on Windows, and the cluster's shell keeps the \r


def test_compiling_a_paper_fits():
    """Its script is the command itself, inside srun's when it compiles on the job's node."""
    ssh_ = Far()
    line = f"srun --jobid=1234567 --overlap bash -c {shlex.quote(build_script(PATH, ssh_.cfg.latex))}"
    assert len(subprocess.list2cmdline(ssh_.argv(line))) < MOST


def test_what_is_fed_arrives_byte_for_byte():
    res = ssh.feed([sys.executable, "-c", "import sys; print(sys.stdin.buffer.read().hex())"], "é a\nb\n", 60)
    assert res.returncode == 0 and bytes.fromhex(res.stdout.strip()) == "é a\nb\n".encode()
