"""Claude's mode as its screen names it, and whether the Claude in a pane was started with Bypass."""

import os
import shutil
import subprocess
import sys

import pytest

from hpc_hub.agents import chat_mode, chat_view
from tests.helpers import tmux_socket

RULE = "─" * 100
FOOT = {"ask": "  ⏸ manual mode on · ? for shortcuts",
        "edits": "  ⏵⏵ accept edits on (shift+tab to cycle)", "plan": "  ⏸ plan mode on (shift+tab to cycle)",
        "auto": "  ⏵⏵ auto mode on (shift+tab to cycle)",
        "bypass": "  ⏵⏵ bypass permissions on (shift+tab to cycle)",
        "dontAsk": "  ⏵⏵ don't ask on (shift+tab to cycle)"}


def screen(*under, box="❯\u00a0"):
    return chat_view.parse_screen("\n".join(["● Done", "", RULE, box, RULE, *under]))


@pytest.mark.parametrize("mode", FOOT)
@pytest.mark.parametrize("own", [[], ["  [Opus] main"], ["  [Opus] main", "  ctx 42%"], ["  a", "  b", "  c", "  d"]])
def test_each_mode_by_its_name_whatever_your_status_line_says(mode, own):
    for rows in ([*own, FOOT[mode]], [FOOT[mode], *own]):
        got = screen(*rows)
        assert got["mode"] == mode and got["box"]
        assert FOOT[mode].strip() in got["at"]["foot"]  # a press goes in only while this mode still shows


@pytest.mark.parametrize("rows", [[], ["  ctx 42%"], ["  ! 14 new features"],
                                  [FOOT["plan"], FOOT["auto"]], ["  I turned accept edits on"]])
def test_no_mode_is_shown_when_claude_names_none(rows):
    assert screen(*rows)["mode"] == ""


def test_an_older_claude_names_no_mode_when_it_asks():
    assert screen("  ? for shortcuts")["mode"] == "ask" and screen("  esc to interrupt")["mode"] == "ask"
    assert screen("  ctx 42%", "  ? for shortcuts")["mode"] == "ask"
    assert screen("  ? for shortcuts", FOOT["plan"])["mode"] == "plan"


def test_the_presses_shift_tab_takes():
    assert chat_mode.skipped("plan", "ask", "auto") and chat_mode.skipped("bypass", "ask", "auto")
    assert not chat_mode.skipped("plan", "auto", "auto") and not chat_mode.skipped("ask", "edits", "auto")
    assert not chat_mode.skipped("dontAsk", "ask", "auto") and chat_mode.skipped("edits", "auto", "plan")


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
@pytest.mark.parametrize("args,settings,said", [
    ("--model opus --permission-mode auto", '{"model": "opus"}', "no"),
    ("--permission-mode default", '{"permissions": {"disableBypassPermissionsMode": "disable"}}', "no"),
    ("--allow-dangerously-skip-permissions", "{}", "yes"), ("--dangerously-skip-permissions", "{}", "yes"),
    ("--permission-mode bypassPermissions", "{}", "yes"), ("--permission-mode=bypassPermissions", "{}", "yes"),
    ("--settings {here}/mine.json", "{}", "yes"), ("--settings mine.json", "{}", "yes"),
    ("--settings=plain.json", "{}", "no"), ("--settings nowhere.json", "{}", "unknown"),
    ("--model opus", '{"permissions": {"defaultMode": "bypassPermissions"}}', "yes")])
def test_how_the_claude_in_the_pane_was_started(tmp_path, args, settings, said):
    if args.split("=")[0].split()[0] == "--settings" and "{here}" not in args and not os.path.isdir("/proc/self"):
        said = "unknown"  # a Mac doesn't tell the folder that it was started in
    (tmp_path / "claude").write_text("import time\ntime.sleep(60)\n")
    (tmp_path / "mine.json").write_text('{"permissions": {"defaultMode": "bypassPermissions"}}')
    (tmp_path / "plain.json").write_text('{"model": "opus"}')
    (tmp_path / "home/.claude").mkdir(parents=True)
    (tmp_path / "home/.claude/settings.json").write_text(settings)
    sock = tmux_socket()
    (tmp_path / "tmux").write_text(f'#!/bin/sh\nexec {shutil.which("tmux")} -S {sock} -f /dev/null "$@"\n')
    (tmp_path / "tmux").chmod(0o755)
    keep = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE", "CLAUDE_CONFIG_DIR")}
    env = {**keep, "PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": str(tmp_path / "home")}

    class Ssh:
        def on_login(self, line, timeout=30):
            return subprocess.run(["sh", "-c", line], env=env, capture_output=True, text=True, timeout=timeout)
    inside = f"cd {tmp_path}; {sys.executable} {tmp_path}/claude {args.format(here=tmp_path)}; true"
    try:
        assert Ssh().on_login(f"tmux new-session -d -s chat 'sh -c \"{inside}\"'").returncode == 0
        for _ in range(50):
            if (got := chat_mode.bypass_there(Ssh(), "chat")) != "unknown":
                break
        assert got == said
        assert chat_mode.bypass_there(Ssh(), "nobody") == "unknown"
        Ssh().on_login("tmux new-session -d -s shell sh")
        assert chat_mode.bypass_there(Ssh(), "shell") == "unknown"
    finally:
        Ssh().on_login("tmux kill-server")
