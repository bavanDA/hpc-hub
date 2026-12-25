import base64
import json
import os
import re
import shlex
import subprocess
import sys

import pytest

from hpc_hub.agents import ask_all, catalog, permissions
from hpc_hub.agents.catalog import AGY, CLAUDE, CODEX, CURSOR
from hpc_hub.core.config import AgentSettings


def _ask(discuss=False):
    return ask_all.Ask("~/proj", "~/proj/.hpc-hub/ask/1", "What's wrong with 'main.py'?\n$HOME `x`", [
        (CLAUDE, AgentSettings(command="claude", model="opus")),
        (CODEX, AgentSettings(command="codex", effort="high")),
        (AGY, AgentSettings(command="agy")),
        (CURSOR, AgentSettings(command="cursor-agent")),
    ], discuss)


def test_headless_flags():
    p = '"$OUT/.p"'
    # Claude and Codex: HPC Hub's note too, as in a tab (tests/agents/test_hub_note.py runs these lines)
    claude_note = " ".join(catalog.CLAUDE_NOTE)
    assert ask_all.headless(CLAUDE, AgentSettings(command="claude", model="opus"), p) == \
        ("{ " + catalog.CLAUDE_NOTE_SET + ask_all._start("claude", True) + f"hpchub_tools={ask_all.HEADLESS_TOOLS}; "
         + "claude -p --setting-sources '' --strict-mcp-config "
         f'--settings "$hpchub_own"/"$hpchub_set".json --allowedTools '
         '"$hpchub_tools" --disallowedTools '
         f"{shlex.quote(','.join(ask_all.HEADLESS_DENIED))} "
         f'--add-dir "$OUT" --model opus --permission-mode acceptEdits {claude_note} '
         f'{" ".join(ask_all._TEXT)} < "$OUT/.p"; hpchub_out $? ); }}')
    assert ask_all.headless(CODEX, AgentSettings(command="codex", effort="high"), p) == \
        ("{ " + catalog.CODEX_NOTE_SET + ask_all._HELD + "if hpchub_temp=$(hpchub_held free </dev/null); then "
         '[ -z "$hpchub_temp" ] || export TMPDIR="$OUT"; '
         'codex --no-daemon exec --skip-git-repo-check --add-dir "$OUT" -s workspace-write $hpchub_temp '
         f'-c model_reasoning_effort=high {" ".join(catalog.CODEX_NOTE)} - < "$OUT/.p"; else hpchub_held codex codex '
         f'-c model_reasoning_effort=high {" ".join(catalog.CODEX_NOTE)} - < "$OUT/.p"; fi; }}')
    # the prompt on stdin, or a line naming a copy in the agent's own folder: never on the command line
    copy, named = 'cat < "$OUT/.p" > "$OUT/request.md" && ', ask_all.pointer('"$OUT/request.md"')
    assert ask_all.headless(AGY, AgentSettings(command="agy"), p) == \
        (f"{{ {ask_all._HELD}hpchub_held free Antigravity </dev/null && {copy}"
         'agy --add-dir "$OUT" --mode accept-edits -p ' + named + "; }")
    assert ask_all.headless(CURSOR, AgentSettings(command="cursor-agent"), p) == \
        (f"{{ {ask_all._HELD}hpchub_held free Cursor </dev/null && {copy}"
         'cursor-agent -p --trust --add-dir "$OUT" ' + named + "; }")


def test_shell_path():
    assert ask_all.shell_path("~") == '"$HOME"'
    assert ask_all.shell_path("~/a b") == "\"$HOME\"/'a b'"
    assert ask_all.shell_path("/x") == "/x"


def test_script_is_valid_bash_and_has_rounds():
    one = ask_all.script(_ask())
    two = ask_all.script(_ask(discuss=True))
    for text in (one, two):
        assert subprocess.run(["bash", "-n"], input=text, text=True).returncode == 0
    assert one.count("wait") == 1 and two.count("wait") == 2
    assert "run claude.round2 " in two and "round2" not in one
    [asked] = re.findall(r"^printf %s (\S+) \| base64 -d", two, re.M)
    assert base64.b64decode(asked).decode() == _ask().prompt  # the user's prompt, untouched
    prompts = [base64.b64decode(b).decode() for b in re.findall(r"^run \S+ (\S+) ", two, re.M)]
    assert len(prompts) == 8
    assert all(f"as Markdown to {ask_all.HERE}/answer.md" in p for p in prompts)
    assert any("Round 2" in p and f"in {ask_all.HERE}/round1: " in p and "cursor.md (Cursor)" in p for p in prompts)


def test_script_runs_with_fake_agents(tmp_path):
    """Fake agents: one writes its own file, one only prints. Both end up as <id>.md. In round 2 each finds both."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(
        '#!/bin/sh\n{ [ ! -d "$OUT/round1" ] || cat "$OUT/round1/claude.md" "$OUT/round1/codex.md"; '
        'echo "file answer"; } > "$OUT/answer.md"\n')
    (bin_dir / "codex").write_text('#!/bin/sh\necho "printed answer"\n')
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    (tmp_path / "proj").mkdir()
    ask = ask_all.Ask(str(tmp_path / "proj"), str(tmp_path / "out"), "hi", [
        (CLAUDE, AgentSettings(command="claude")), (CODEX, AgentSettings(command="codex"))], discuss=True)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)}
    wrote = subprocess.run(["bash", "-c", ask_all.write_command()], input=ask_all.script(ask), env=env, text=True,
                           capture_output=True)
    assert wrote.returncode == 0, wrote.stderr
    res = subprocess.run(["bash", "-c", ask_all.command(wrote.stdout.strip())], env=env, capture_output=True,
                         text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    out = tmp_path / "out"
    assert (out / "claude.md").read_text() == "file answer\n"
    assert (out / "codex.md").read_text() == "printed answer\n"
    assert (out / "claude.round2.md").read_text() == "file answer\nprinted answer\nfile answer\n"
    assert sorted(f.name for f in out.iterdir()) == sorted(
        ["prompt.md"] + [f"{a}{r}.{x}" for a in ("claude", "codex") for r in ("", ".round2") for x in ("md", "log")])
    assert (out / "codex.round2.md").exists() and (out / "prompt.md").read_text() == "hi"
    assert "All done" in res.stdout


def write_run(home, text="echo ran\n"):
    res = subprocess.run(["bash", "-c", ask_all.write_command()], input=text, env={"HOME": str(home),
                         "PATH": "/usr/bin:/bin"}, text=True, capture_output=True, timeout=30)
    assert res.returncode == 0, res.stderr
    return res.stdout.strip()


def test_run_sh_waits_in_a_new_private_folder_of_its_own(tmp_path):
    """Not in the answers' folder (it may be a shared project's): a new folder under ~/.hpc-hub each time."""
    first, second = write_run(tmp_path), write_run(tmp_path)
    assert first != second
    for d in (first, second):
        assert os.path.dirname(d) == str(tmp_path / ".hpc-hub" / "ask-runs")
        assert re.fullmatch(ask_all.RUN_DIR, d), d
        assert os.stat(d).st_mode & 0o777 == 0o700 and os.stat(f"{d}/run.sh").st_mode & 0o777 == 0o600
    assert os.stat(tmp_path / ".hpc-hub").st_mode & 0o777 == 0o700
    res = subprocess.run(["bash", "-c", ask_all.command(first)], env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                         capture_output=True, text=True, timeout=30)
    assert res.stdout == "ran\n"


def test_the_run_folder_is_found_among_what_a_login_shell_prints():
    """~/.bashrc may print lines before it (a greeting, a quota); one that only looks like a path isn't it."""
    d = "/home/jdoe/.hpc-hub/ask-runs/Ab12Cd34Ef"
    assert ask_all.run_dir_in(f"{d}\n") == ask_all.run_dir_in(f"Welcome to Wulver\n/home/jdoe\n{d}\n\n") == d
    assert ask_all.run_dir_in("Welcome\n") == ask_all.run_dir_in("") == ask_all.run_dir_in(f"{d}; touch x\n") == ""


def test_a_run_sh_replaced_by_a_link_is_not_run(tmp_path):
    d = write_run(tmp_path)
    other = tmp_path / "other.sh"
    other.write_text("touch ran-other\n")
    os.replace(f"{d}/run.sh", tmp_path / "kept.sh")
    os.symlink(other, f"{d}/run.sh")
    res = subprocess.run(["bash", "-c", ask_all.command(d)], cwd=tmp_path, env={"HOME": str(tmp_path),
                         "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=30)
    assert res.returncode != 0 and not (tmp_path / "ran-other").exists()


def test_the_run_stops_when_the_answers_folder_is_not_yours_alone(tmp_path):
    work, out = tmp_path / "work", tmp_path / "answers"
    work.mkdir()
    out.mkdir(mode=0o777)
    os.chmod(out, 0o777)
    ask = ask_all.Ask(str(work), str(out), "hi", [(CLAUDE, AgentSettings(command="true"))])
    d = write_run(tmp_path, ask_all.script(ask))
    res = subprocess.run(["bash", "-c", ask_all.command(d)], env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 1 and "answers" in res.stderr and not (out / "prompt.md").exists()


def test_headless_claude_never_reads_the_folders_settings():
    """Not the folder's .claude/settings.json or settings.local.json: a cloned project's file can't widen what a run
    with nobody watching may do (nor your own allow rules; the rest of yours: test_headless_settings.py)."""
    line = ask_all.headless(CLAUDE, AgentSettings(command="claude"), '"$OUT/.p"')
    assert " --setting-sources '' " in line
    for agent in (CODEX, AGY, CURSOR):
        assert "--setting-sources" not in ask_all.headless(agent, AgentSettings(command=agent.id), '"$OUT/.p"')


def _claude_args(tmp_path, settings=None):
    """The argv a headless Claude line gives claude, run by bash with a fake claude that prints it."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "claude").write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
    (bin_dir / "claude").chmod(0o755)
    if settings is not None:
        (tmp_path / ".claude").mkdir(exist_ok=True)
        (tmp_path / ".claude" / "settings.json").write_text(settings)
    (tmp_path / ".p").write_text("Why is the loss flat?\n")
    line = ask_all.headless(CLAUDE, AgentSettings(command="claude"), '"$OUT/.p"')
    res = subprocess.run(["bash", "-c", line], capture_output=True, text=True, check=True,
                         env={"HOME": str(tmp_path), "OUT": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin"})
    return res.stdout.splitlines()


def _after(args, flag):
    return [args[i + 1] for i, a in enumerate(args) if a == flag]


@pytest.mark.skipif(sys.platform == "win32", reason="the cluster's bash")
def test_headless_claude_loads_no_settings_file_and_no_mcp_server(tmp_path):
    args = _claude_args(tmp_path)
    assert _after(args, "--setting-sources") == [""] and "--strict-mcp-config" in args


@pytest.mark.skipif(sys.platform == "win32", reason="the cluster's bash")
def test_headless_claude_runs_only_suggested_commands_you_kept(tmp_path):
    """Your list on the Permissions page, narrowed to what HPC Hub suggests: a command you added for your own chats
    (python here) or a file tool listed bare (it would reach every path) never reaches a run with nobody there."""
    allow = ["Bash(grep:*)", "Bash(cat:*)", "Bash(python:*)", "Read", "Edit", "Write(/**)", "WebFetch"]
    [tools] = _after(_claude_args(tmp_path, json.dumps({"permissions": {"allow": allow}})), "--allowedTools")
    assert tools.split(",") == ["Bash(cat:*)", "Bash(grep:*)"]


@pytest.mark.skipif(sys.platform == "win32", reason="the cluster's bash")
@pytest.mark.parametrize("settings", [None, "{}", '{"permissions": {}}'])
def test_headless_claude_without_a_list_of_yours_gets_the_suggested_one(tmp_path, settings):
    [tools] = _after(_claude_args(tmp_path, settings), "--allowedTools")
    assert tools.split(",") == [f"Bash({c}:*)" for c in sorted(permissions.SUGGESTED)]


@pytest.mark.skipif(sys.platform == "win32", reason="the cluster's bash")
def test_headless_claude_never_edits_the_folders_agent_files(tmp_path):
    args = _claude_args(tmp_path)
    [denied] = _after(args, "--disallowedTools")
    for path in (".claude/**", ".mcp.json", "CLAUDE.local.md", "AGENTS.md", ".git/**"):
        assert f"Edit(./{path})" in denied.split(",")
    assert _after(args, "--permission-mode") == ["acceptEdits"] and _after(args, "--add-dir") == [str(tmp_path)]


def test_the_backup_agent_gets_no_file_tool_that_reaches_every_path():
    from hpc_hub.backup import agent as backup_agent
    line = backup_agent.agent_command(CLAUDE, AgentSettings(command="claude"))
    for listed in re.findall(r"--allowedTools ('[^']*'|\S+)", line):
        assert not {"Read", "Edit", "Write"} & set(listed.strip("'").split(","))
    assert "Bash" in re.search(r"--disallowedTools '([^']*)'", line).group(1).split(",")


def test_a_caller_can_give_headless_claude_fewer_tools():
    line = ask_all.headless(CLAUDE, AgentSettings(command="claude"), '"$1"', denied=("Bash(git push:*)",),
                            tools="Bash(squeue:*)")
    assert " --allowedTools 'Bash(squeue:*)' " in line and ask_all.HEADLESS_TOOLS not in line
    assert line.count("--allowedTools") == line.count("--disallowedTools") == 1
    assert line.count("--setting-sources ''") == line.count("claude -p") == 2  # asked about the settings, then run
    assert "--disallowedTools 'Bash(git push:*),Edit(./.claude)," in line
