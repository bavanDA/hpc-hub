"""HPC Hub's note to the agents it starts (agents/notes.py): given at launch to Claude and Codex, new chats and
Continue alike; the person's own CLAUDE.md and AGENTS.md are never written to, and only HPC Hub's old marked block is
taken out of them. Run with the local bash and python3 standing in for the cluster, in a made-up home folder."""

import json
import os
import shlex
import subprocess

from hpc_hub.agents import ask_all, catalog, notes
from hpc_hub.core.config import AgentSettings
from tests.helpers import on_linux_cluster

pytestmark = on_linux_cluster


def _home(tmp_path):
    home, bin_ = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    bin_.mkdir()
    for exe in ("claude", "codex"):  # stand-ins: each argument, ending in a NUL; and what came on stdin
        (bin_ / exe).write_text('#!/bin/bash\nfor a in "$@"; do printf "%s\\0" "$a"; done > "$HOME/args"\n'
                                '[ -t 0 ] || cat > "$HOME/stdin"\n')
        (bin_ / exe).chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{bin_}:/usr/bin:/bin", "USER": "jdoe"}
    return home, env


def _sh(line, env):
    res = subprocess.run(["bash", "-c", line], env=env, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    return res.stdout


def _args(home):
    return (home / "args").read_text().split("\0")[:-1]


def test_the_note_is_short_plain_and_about_hpc_hub():
    note = notes.hub_note()
    assert note.startswith("You are running inside HPC Hub.") and "This is context, not a rule" in note
    assert "hpchub-size" in note  # the job-size tip moved here from the person's CLAUDE.md
    assert "—" not in note and "–" not in note  # no em or en dashes
    assert len(note) < 2000


def test_claude_gets_the_note_for_a_new_chat_and_on_continue(tmp_path):
    home, env = _home(tmp_path)
    _sh(notes.launch_command(), env)
    s = AgentSettings(command="claude")
    for line in (catalog.command(catalog.CLAUDE, s, session_id="0ebb16f4-aaaa", task_file="/h/t.md"),
                 catalog.command(catalog.CLAUDE, s, "0ebb16f4-aaaa")):
        _sh(line, env)
        args = _args(home)
        i = args.index("--append-system-prompt")
        assert args[i + 1] == notes.hub_note().rstrip("\n")  # word for word, one argument
    assert "--resume" in _args(home) and "--session-id" not in _args(home)


def test_claude_starts_without_a_note_when_there_is_none(tmp_path):
    home, env = _home(tmp_path)
    _sh(catalog.command(catalog.CLAUDE, AgentSettings(command="claude")), env)
    assert "--append-system-prompt" not in _args(home) and _args(home)[-2:] == ["--permission-mode", "auto"]


def test_codex_gets_the_note_as_developer_instructions_new_and_resumed(tmp_path):
    home, env = _home(tmp_path)
    _sh(notes.launch_command(), env)
    s = AgentSettings(command="codex", effort="low")
    for line in (catalog.command(catalog.CODEX, s, task_file="/h/t.md"), catalog.command(catalog.CODEX, s, "01a1")):
        _sh(line, env)
        args = _args(home)
        i = args.index("developer_instructions=" + json.dumps(notes.hub_note()))
        assert args[i - 1] == "-c"
    assert _args(home)[:3] == ["resume", "--no-daemon", "01a1"]


def test_codex_keeps_the_persons_own_developer_instructions(tmp_path):
    home, env = _home(tmp_path)
    _sh(notes.launch_command(), env)
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text('model = "x"\ndeveloper_instructions = "Mine."\n')
    _sh(catalog.command(catalog.CODEX, AgentSettings(command="codex")), env)
    assert _args(home) == ["--no-daemon"]  # nothing of ours replaces theirs


def test_codex_starts_without_a_note_when_there_is_none(tmp_path):
    home, env = _home(tmp_path)
    _sh(catalog.command(catalog.CODEX, AgentSettings(command="codex")), env)
    assert _args(home) == ["--no-daemon"]


OLD = notes.BEGIN + "\n" + notes.JOB_SIZE + notes.END


def test_only_hpc_hubs_old_block_leaves_claude_md_and_agents_md(tmp_path):
    home, env = _home(tmp_path)
    (home / ".claude").mkdir()
    (home / ".codex").mkdir()
    (home / ".claude/CLAUDE.md").write_text("# Mine\nKeep this.\n\n" + OLD + "\n")  # as an older HPC Hub left it
    (home / ".codex/AGENTS.md").write_text("Before.\n\n" + OLD + "\nAfter.\n")
    _sh(notes.launch_command(), env)
    assert (home / ".claude/CLAUDE.md").read_text() == "# Mine\nKeep this.\n"
    assert (home / ".codex/AGENTS.md").read_text() == "Before.\nAfter.\n"
    assert (home / ".hpc-hub/agents/hub-note.md").read_text() == notes.hub_note()


def test_a_claude_md_without_the_marker_is_left_alone(tmp_path):
    home, env = _home(tmp_path)
    (home / ".claude").mkdir()
    mine = home / ".claude/CLAUDE.md"
    text = "# Mine\nHPC Hub is great.\n<!-- hpc-hub: job size -->\nan opening marker alone is not our block\n"
    mine.write_text(text)
    mine.chmod(0o640)
    os.utime(mine, (1_000_000, 1_000_000))
    _sh(notes.launch_command(), env)
    _sh(notes.write_command(), env)
    assert mine.read_text() == text and mine.stat().st_mtime == 1_000_000 and (mine.stat().st_mode & 0o777) == 0o640


def test_claude_md_and_agents_md_are_never_written_to(tmp_path):
    home, env = _home(tmp_path)
    for d in (".claude", ".codex", ".gemini"):
        (home / d).mkdir()
    _sh(f"{notes.launch_command()}; {notes.write_command()}", env)
    assert not (home / ".claude/CLAUDE.md").exists() and not (home / ".codex/AGENTS.md").exists()
    assert notes.JOB_SIZE in (home / ".gemini/GEMINI.md").read_text()  # Antigravity: no launch option, as before


def test_a_linked_claude_md_stays_a_link(tmp_path):
    home, env = _home(tmp_path)
    dots = tmp_path / "dotfiles"
    dots.mkdir()
    (dots / "CLAUDE.md").write_text("Mine.\n\n" + OLD + "\n")
    (home / ".claude").mkdir()
    (home / ".claude/CLAUDE.md").symlink_to(dots / "CLAUDE.md")
    _sh(notes.launch_command(), env)
    assert (home / ".claude/CLAUDE.md").is_symlink() and (dots / "CLAUDE.md").read_text() == "Mine.\n"


# Headless runs (Ask all, schedules, code asks, the backup scan's sorting) get the same note: the job-size tip
# reached them from CLAUDE.md and AGENTS.md before


def _headless_env(tmp_path):
    home, env = _home(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / "prompt.md").write_text("Say hi.")
    # the backup scan reads $DIR/prompt.md, a code ask $HPCHUB_RUN/prompt.md
    return home, {**env, "OUT": str(out), "DIR": str(out), "HPCHUB_RUN": str(out)}


def test_headless_claude_and_codex_get_the_note_as_each_caller_runs_them(tmp_path):
    from hpc_hub.api.methods.code_ask import agent_command as code_ask_command
    from hpc_hub.backup.agent import agent_command as backup_command
    home, env = _headless_env(tmp_path)
    _sh(notes.launch_command(), env)
    p = '"$OUT/prompt.md"'
    claude, codex = AgentSettings(command="claude"), AgentSettings(command="codex")
    for agent, line, wrap in [
        (catalog.CLAUDE, ask_all.headless(catalog.CLAUDE, claude, p), "set -u; bash -c {q}"),  # Ask all's run.sh
        (catalog.CODEX, ask_all.headless(catalog.CODEX, codex, p), "set -u; bash -c {q}"),
        (catalog.CLAUDE, ask_all.headless(catalog.CLAUDE, claude, p),
         'cd "$OUT" || exit 1\n{line} > "$OUT/log" 2>&1'),  # a schedule's script
        (catalog.CLAUDE, code_ask_command(catalog.CLAUDE, claude), "bash -c {q}"),  # a code ask's run.sh
        (catalog.CODEX, backup_command(catalog.CODEX, codex), '(cd "$OUT" && {line}) > /dev/null'),  # backup scan
    ]:
        (home / "args").unlink(missing_ok=True)
        (home / "stdin").unlink(missing_ok=True)
        _sh(wrap.format(q=shlex.quote(line), line=line), env)
        args = _args(home)
        assert (home / "stdin").read_text() == "Say hi." and "Say hi." not in args  # stdin, not an argument
        if agent is catalog.CLAUDE:
            assert args[0] == "-p"
            assert args[args.index("--append-system-prompt") + 1] == notes.hub_note().rstrip("\n")
        else:
            i = args.index("developer_instructions=" + json.dumps(notes.hub_note()))
            assert args[i - 1] == "-c" and args[1] == "exec"


def test_headless_codex_keeps_the_persons_own_developer_instructions(tmp_path):
    home, env = _headless_env(tmp_path)
    _sh(notes.launch_command(), env)
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text('developer_instructions = """Mine."""\n')
    _sh(ask_all.headless(catalog.CODEX, AgentSettings(command="codex"), '"$OUT/prompt.md"'), env)
    assert not any(a.startswith("developer_instructions") for a in _args(home))


def test_headless_without_a_note_and_after_a_failed_cd(tmp_path):
    home, env = _headless_env(tmp_path)
    line = ask_all.headless(catalog.CLAUDE, AgentSettings(command="claude"), '"$OUT/prompt.md"')
    _sh(line, env)
    assert "--append-system-prompt" not in _args(home) and (home / "stdin").read_text() == "Say hi."
    (home / "args").unlink()
    subprocess.run(["bash", "-c", f"(cd {tmp_path}/missing 2>/dev/null && {line})"], env=env, timeout=30)
    assert not (home / "args").exists()  # still one command: no folder, no agent
