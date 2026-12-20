import base64
import os
import re
import subprocess

from hpc_hub.agents import ask_all, catalog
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
        ("{ " + catalog.CLAUDE_NOTE_SET + 'claude -p --setting-sources user --add-dir "$OUT" --model opus --permission-mode acceptEdits '
         f'{claude_note} < "$OUT/.p"; }}')
    assert ask_all.headless(CODEX, AgentSettings(command="codex", effort="high"), p) == \
        ("{ " + catalog.CODEX_NOTE_SET + 'codex --no-daemon exec --skip-git-repo-check --add-dir "$OUT" '
         f'-s workspace-write -c model_reasoning_effort=high {" ".join(catalog.CODEX_NOTE)} - < "$OUT/.p"; }}')
    # the prompt on stdin, or a line naming its file: never on the command line
    assert ask_all.headless(AGY, AgentSettings(command="agy"), p) == \
        'agy --add-dir "$OUT" --mode accept-edits -p ' + ask_all.pointer(p)
    assert ask_all.headless(CURSOR, AgentSettings(command="cursor-agent"), p) == \
        'cursor-agent -p --trust --add-dir "$OUT" ' + ask_all.pointer(p)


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
    prompts = [base64.b64decode(b).decode() for b in re.findall(r"printf %s (\S+) \| base64 -d", two)]
    assert prompts[0] == _ask().prompt  # the user's prompt, untouched
    assert any("write your complete answer as Markdown to ~/proj/.hpc-hub/ask/1/codex.md" in p for p in prompts)
    assert any("Round 2" in p and "cursor.md (Cursor)" in p for p in prompts)


def test_script_runs_with_fake_agents(tmp_path):
    """Fake agents: one writes its own file, one only prints. Both end up as <id>.md."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text('#!/bin/sh\necho "file answer" > "$OUT/claude.md"\n')
    (bin_dir / "codex").write_text('#!/bin/sh\necho "printed answer"\n')
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    ask = ask_all.Ask(str(tmp_path), str(tmp_path / "out"), "hi", [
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


def test_headless_claude_reads_only_your_own_settings():
    """Not the folder's .claude/settings.json or settings.local.json: a cloned project's file can't widen what a run
    with nobody watching may do."""
    line = ask_all.headless(CLAUDE, AgentSettings(command="claude"), '"$OUT/.p"')
    assert " --setting-sources user " in line
    for agent in (CODEX, AGY, CURSOR):
        assert "--setting-sources" not in ask_all.headless(agent, AgentSettings(command=agent.id), '"$OUT/.p"')
