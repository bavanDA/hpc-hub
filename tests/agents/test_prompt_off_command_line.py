"""What you ask an agent is passed to it on stdin or in a private file, not as a command-line argument on the
cluster. Headless agents read it on stdin (Claude, Codex) or from a file a short line names
(Antigravity, Cursor); a tab's first task waits in a private file; Ask all's and a code ask's run.sh, and a
schedule's task, go to the cluster on stdin. The agents are stand-ins that keep their arguments and stdin."""

import base64
import shlex
import subprocess

import pytest

from hpc_hub.agents import ask_all, catalog, schedules
from hpc_hub.agents.catalog import AGY, CLAUDE, CODEX, CURSOR
from hpc_hub.code import asks
from hpc_hub.core.config import AgentSettings, ComputeProfile
from hpc_hub.latex.assist import run as latex_run
from hpc_hub.latex.assist.choice import Choice
from tests.helpers import on_linux_cluster

SECRET = "Summarise grant-7781 for jdoe's review"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def shows(line: str) -> bool:
    """The prompt, as is, quoted or in base64, on this command line."""
    return any(x in line for x in (SECRET, shlex.quote(SECRET), b64(SECRET), b64(SECRET)[:24]))


@pytest.fixture
def agents(tmp_path):
    home, bin_ = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    bin_.mkdir()
    for exe in ("claude", "codex", "agy", "cursor-agent"):  # each argument and stdin, kept
        (bin_ / exe).write_text('#!/bin/bash\nfor a in "$@"; do printf "%s\\0" "$a"; done > "$HOME/args"\n'
                                'cat > "$HOME/stdin"\n')
        (bin_ / exe).chmod(0o755)
    out = tmp_path / "out"
    out.mkdir()
    (out / "prompt.md").write_text(SECRET)
    return home, {"HOME": str(home), "PATH": f"{bin_}:/usr/bin:/bin", "USER": "jdoe", "OUT": str(out)}


@on_linux_cluster
@pytest.mark.parametrize("agent, command", [(CLAUDE, "claude"), (CODEX, "codex"), (AGY, "agy"),
                                            (CURSOR, "cursor-agent")])
def test_a_headless_agent_gets_its_prompt_off_the_command_line(agents, agent, command, tmp_path):
    home, env = agents
    line = ask_all.headless(agent, AgentSettings(command=command), '"$OUT/prompt.md"')
    res = subprocess.run(["bash", "-c", f"bash -c {shlex.quote(line)} </dev/null"], env=env, capture_output=True,
                         text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    args = (home / "args").read_text().split("\0")[:-1]
    assert not any(SECRET in a for a in args), args
    if agent in (CLAUDE, CODEX):  # on stdin
        assert (home / "stdin").read_text() == SECRET
    else:  # a copy in its own folder, named
        assert f"{env['OUT']}/request.md" in args[-1]
        assert (tmp_path / "out" / "request.md").read_text() == SECRET


def test_latex_assist_agents_get_the_prompt_off_the_command_line():
    """The paper assistant gives Codex its prompt on stdin, and Cursor and Antigravity a line naming the file."""
    for agent in catalog.AGENTS:
        for plain in (False, True):
            line = latex_run.agent_line(agent, "", Choice(agent.id), plain=plain)
            assert "$(cat" not in line, (agent.id, line)


def test_a_tabs_first_task_waits_in_a_file_not_on_the_command_line():
    for agent in catalog.AGENTS:
        line = catalog.command(agent, AgentSettings(command=agent.id), task_file='"$HOME"/.hpc-hub/agent-tasks/ab.md')
        assert '"$HOME"/.hpc-hub/agent-tasks/ab.md' in line, (agent.id, line)


def test_ask_all_runs_a_script_sent_on_stdin():
    ask = ask_all.Ask("~/proj", "~/proj/.hpc-hub/ask/1", SECRET, [(CLAUDE, AgentSettings()),
                                                                  (CURSOR, AgentSettings())], True)
    assert not shows(ask_all.command("/home/jdoe/.hpc-hub/ask-runs/Ab12Cd34Ef")) and not shows(ask_all.write_command())
    assert SECRET in base64.b64decode(ask_all.script(ask).split("printf %s ")[1].split()[0]).decode()


def test_a_schedules_task_goes_on_stdin():
    s = schedules.Schedule("grants", "claude", "~/grants", SECRET, "02:00", [1], 60)
    assert not shows(schedules.save_command(s))
    given = schedules.save_input(s, AgentSettings(command="claude"), ComputeProfile())
    assert SECRET in base64.b64decode(given.split("\n")[1]).decode()


def test_a_code_asks_run_sh_goes_on_stdin():
    a = asks.Ask(id="20261219-101500-ab12", kind="free", agent="claude", agent_name="Claude",
                 path="~/proj/main.py", question=SECRET)
    run_sh = asks.script(a, ask_all.headless(CLAUDE, AgentSettings(), '"$OUT/prompt.md"'))
    assert not shows(asks.start_command(a, asks.run_line(a)))
    assert SECRET in base64.b64decode(run_sh.split("P=$(printf %s ")[1].split()[0]).decode()


def test_the_tools_send_what_they_write_on_stdin(monkeypatch):
    """agent_start with a task and ask_start: the tab's command line holds neither the text nor its base64."""
    from hpc_hub.api.methods import tools
    from hpc_hub.compute.slurm import Allocation
    from tests.api import test_tools as tt
    ssh = tt.FakeSsh({"type -t": "@t=file\n@node=/usr/bin/node\n", 'printf %s "$HOME"': "/home/jdoe"})
    h = tt.FakeHub(tt.FakeSession(ssh, Allocation("123", "n0042")))
    monkeypatch.setattr(tools, "hub", lambda: h)
    piped = []
    monkeypatch.setattr(tools.remote_fs, "pipe", lambda ssh, script, args, data, timeout=300: piped.append(
        (script, args, data)) or ("/home/jdoe/.hpc-hub/ask-runs/Ab12Cd34Ef\n" if "ask-runs" in script else ""))
    for agent in ("claude", "codex", "agy", "cursor"):
        got = tools.agent_start("wulver", agent, "~/x", task=SECRET)
        assert not shows(" ".join(got["argv"])) and not any(shows(c) for c in ssh.ran), agent
    assert sum(SECRET.encode() == d for _, _, d in piped) == 4
    got = tools.ask_start("wulver", "~/x", "~/x/.hpc-hub/ask/1", SECRET, ["claude", "agy"])
    assert not shows(" ".join(got["argv"])) and not any(shows(c) for c in ssh.ran)
    assert any(SECRET in base64.b64decode(d.decode().split("printf %s ")[1].split()[0]).decode()
               for _, _, d in piped[4:])


@on_linux_cluster
def test_tasks_and_prompts_are_written_private(tmp_path):
    """The files that hold them are 0600 in a 0700 folder (the folder may be a shared project's)."""
    from hpc_hub.api.methods import tools
    script = tools.TASK_WRITE
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    res = subprocess.run(["bash", "-c", script, "_", "ab12.md"], input=SECRET, env=env, text=True,
                         capture_output=True)
    assert res.returncode == 0, res.stderr
    f = tmp_path / ".hpc-hub" / "agent-tasks" / "ab12.md"
    assert f.read_text() == SECRET and oct(f.stat().st_mode & 0o777) == "0o600"
    assert oct(f.parent.stat().st_mode & 0o777) == "0o700" and oct((tmp_path / ".hpc-hub").stat().st_mode & 0o777) \
        == "0o700"
