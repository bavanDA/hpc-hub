"""Every Claude that HPC Hub starts with nobody there (Ask all, a schedule, a code ask, the backup scan, a run's
watcher, the paper assistant) loads no settings file and no MCP server, is given no file tool that reaches every
path, and may never edit the folder's agent files. Read from the command lines HPC Hub builds, so it runs on every
system (the cluster-side runs of these lines are in test_ask_all.py and tests/multirun)."""

import shlex

import pytest

from hpc_hub.agents import ask_all, schedules
from hpc_hub.agents.catalog import CLAUDE, CODEX
from hpc_hub.api.methods import code_ask
from hpc_hub.backup import agent as backup_agent
from hpc_hub.core.config import AgentSettings, ComputeProfile
from hpc_hub.latex.assist.choice import Choice
from hpc_hub.latex.assist.run import agent_line
from hpc_hub.multirun import run_files

CLAUDE_ON = AgentSettings(command="claude", model="opus")
LIST = "YOUR-LIST-NARROWED"


@pytest.fixture(autouse=True)
def one_word_list(monkeypatch):
    """Your Permissions list narrowed, read on the cluster when it starts (over several lines), as one word here."""
    monkeypatch.setattr(ask_all, "HEADLESS_TOOLS", LIST)


def _with_p(text: str) -> str:
    [line] = [x for x in text.splitlines() if " claude " in x]
    return line


def _ask_all() -> str:
    ask = ask_all.Ask("~/proj", "~/proj/.hpc-hub/ask/1", "Why?", [(CLAUDE, CLAUDE_ON), (CODEX, AgentSettings())], True)
    lines = [shlex.split(x)[3] for x in ask_all.script(ask).splitlines() if x.startswith("run claude")]
    assert len(lines) == 2  # both rounds
    return lines[1]


LINES = {
    "Ask all": _ask_all,
    "a schedule": lambda: _with_p(schedules.script(schedules.Schedule(name="x", task="hi"), CLAUDE, CLAUDE_ON,
                                                   ComputeProfile())),
    "a code ask": lambda: code_ask.agent_command(CLAUDE, CLAUDE_ON),
    "the backup scan": lambda: backup_agent.agent_command(CLAUDE, CLAUDE_ON),
    "a run's watcher": lambda: _with_p(run_files.agent_script("claude", CLAUDE_ON)),
    "the paper assistant": lambda: agent_line(CLAUDE, "claude", Choice(model="haiku")),
}


def claude_args(name: str) -> list[str]:
    """What the line gives claude, options before -p too."""
    line = LINES[name]()
    words = shlex.split(line)
    starts = [max(i for i, w in enumerate(words[:p]) if w == "claude")  # options put before -p count too
              for p, x in enumerate(words) if x == "-p"]
    assert len(starts) == (1 if name == "the paper assistant" else 2), line
    if len(starts) == 2:  # first it is asked whether it loads your settings: no prompt, so no answer and no tool
        asked = words[starts[0] + 1:words.index("</dev/null") + 1]
        assert after(asked, "--setting-sources") == [""] and "--strict-mcp-config" in asked, asked
        assert not {"--allowedTools", "--permission-mode", "--add-dir"} & set(asked), asked
    return words[starts[-1] + 1:]


def after(args: list[str], flag: str) -> list[str]:
    return [args[i + 1] for i, a in enumerate(args) if a == flag]


@pytest.mark.parametrize("name", LINES)
def test_it_loads_no_settings_file_and_no_mcp_server(name):
    args = claude_args(name)
    assert after(args, "--setting-sources") == [""] and "--strict-mcp-config" in args


@pytest.mark.parametrize("name", LINES)
def test_it_gets_no_bare_file_tool(name):
    """A tool listed without a rule (Read, Edit, Write, Glob, Grep...) reaches every path; listed twice, both lists
    count. Each tool it may use without asking names what it may do: Bash(squeue:*), or your list narrowed to such."""
    args = claude_args(name)
    if name == "the paper assistant":
        assert after(args, "--tools") == [""] and "--allowedTools" not in args  # no tool at all
        return
    [allowed] = after(args, "--allowedTools")
    if allowed == "$hpchub_tools":
        assert LINES[name]().count(f"hpchub_tools={LIST}; ") == 1
        # what is in it: test_headless_claude_runs_only_suggested_commands_you_kept
    else:
        assert allowed and all("(" in tool and tool.endswith(")") for tool in allowed.split(",")), allowed


@pytest.mark.parametrize("name", [n for n in LINES if n != "the paper assistant"])
def test_it_never_edits_the_folders_agent_files(name):
    args = claude_args(name)
    [denied] = after(args, "--disallowedTools")
    for path in (".claude", ".claude/**", ".mcp.json", "CLAUDE.local.md", ".git/**"):
        assert f"Edit(./{path})" in denied.split(",")
    assert after(args, "--permission-mode") == ["acceptEdits"]


def test_the_watcher_may_look_at_jobs_but_never_commit_send_or_cancel_them():
    [allowed] = after(claude_args("a run's watcher"), "--allowedTools")
    tools = allowed.split(",")
    assert set(tools) == {"Bash(scontrol show:*)", "Bash(squeue:*)"}  # watch.sh commits what it leaves
    assert not [x for x in tools if x.startswith(("Bash(sbatch", "Bash(scancel", "Bash(git push", "Bash(git pull"))]
    # git diff and git log write a file of any name (--output), past the denied agent files
    assert not [x for x in tools if x.startswith(("Bash(git diff", "Bash(git log"))]
