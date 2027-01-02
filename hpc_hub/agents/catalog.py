"""Coding agents that run on a compute node, and the command lines that start them."""

import re
import shlex
from dataclasses import dataclass

from ..core import hub_dir
from ..core.config import AgentSettings
from ..core.text import t
from .notes import NOTE

MODEL_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")


@dataclass(frozen=True)
class Option:
    """One setting an agent understands. choices: (value, label); value "" adds no flag."""
    key: str  # AgentSettings field
    label: str
    flag: str
    choices: tuple[tuple[str, str], ...]
    prefix: str = ""  # e.g. codex -c model_reasoning_effort=<value>
    switch: bool = False  # flag alone, no value
    blank: str = ""  # what nothing chosen means: the first choice, given to the agent ("" = no flag)
    dynamic: bool = False  # choices can be refreshed live from the cluster CLI (e.g. agy models)

    def accepts(self, value: str) -> bool:
        """True when value is in the built-in choices, or a safe live model slug for dynamic options."""
        if value in {v for v, _ in self.choices}:
            return True
        return self.dynamic and bool(MODEL_SLUG.fullmatch(value))

    def args(self, value: str) -> list[str]:
        value = value or self.blank
        if not value:
            return []
        return [self.flag] if self.switch else [self.flag, shlex.quote(self.prefix + value)]


# An option's name and its choices' names are Texts (backend.agents.option.*, .choice.*): the app shows them in its
# language. Model names stay as their makers write them.
def _option(key: str) -> str:
    return t(f"backend.agents.option.{key}")


def _choice(value: str, key: str) -> tuple[str, str]:
    return (value, t(f"backend.agents.choice.{key}"))


DEFAULT = _choice("", "default")
EFFORT = (DEFAULT, _choice("low", "low"), _choice("medium", "medium"), _choice("high", "high"),
          _choice("xhigh", "extraHigh"), _choice("max", "max"))


@dataclass(frozen=True)
class Agent:
    id: str  # also the config key and chat-list kind
    name: str
    remote_label: str
    remote_hint: str
    options: tuple[Option, ...] = ()
    task_flag: str = ""  # how to give a first prompt in interactive mode ("" = as the last argument)
    remote_setting: str = ""  # settings.json key kept in step with remote control (also given --remote-control)


CLAUDE = Agent("claude", "Claude", t("backend.agents.remote.remoteControl"), t("backend.agents.remote.claudeHint"), (
    Option("model", _option("model"), "--model",
           (DEFAULT, ("fable", "Fable"), ("opus", "Opus 5.6"), ("sonnet", "Sonnet 5.6"), ("haiku", "Haiku 5.5"))),
    # auto unless you pick another: Claude checks each step itself and asks only when one looks risky
    Option("mode", _option("permissionMode"), "--permission-mode",
           (_choice("", "auto"), _choice("manual", "askBeforeChanges"), _choice("acceptEdits", "acceptEdits"),
            _choice("plan", "planOnly"), _choice("dontAsk", "dontAsk")), blank="auto"),
    Option("effort", _option("effort"), "--effort", EFFORT)), remote_setting="remoteControlAtStartup")
CODEX = Agent("codex", "ChatGPT", t("backend.agents.remote.chatgptRemote"), t("backend.agents.remote.chatgptHint"), (
    Option("sandbox", _option("sandbox"), "-s",
           (DEFAULT, _choice("read-only", "readOnly"), _choice("workspace-write", "writeInFolder"))),
    Option("approval", _option("askBeforeCommands"), "-a",
           (DEFAULT, _choice("on-request", "whenItThinks"), _choice("never", "never"))),
    Option("effort", _option("reasoningEffort"), "-c", EFFORT[:5], prefix="model_reasoning_effort=")))
AGY = Agent("agy", "Antigravity", t("backend.agents.remote.remoteControl"),
            t("backend.agents.remote.antigravityHint"), (
    Option("model", _option("model"), "--model", (DEFAULT, ("gemini-4-neon-high", "Gemini Neon"),
                                                ("gemini-4-carbon-high", "Gemini Carbon"),
                                                ("gemini-helium-high", "Gemini Helium"),
                                                ("gemini-4-hydrogen-high", "Gemini Hydrogen"),
                                                ("claude-opus-5-5-high", "Claude Opus 5.5"),
                                                ("claude-sonnet-5-5-high", "Claude Sonnet 5.5")), dynamic=True),
    Option("mode", _option("mode"), "--mode",
           (DEFAULT, _choice("accept-edits", "acceptEdits"), _choice("auto", "auto"), _choice("plan", "planOnly"))),
    Option("effort", _option("effort"), "--effort", EFFORT),
    Option("sandbox", _option("sandboxTerminal"), "--sandbox", (_choice("", "off"), _choice("on", "on")),
           switch=True)), task_flag="-i")
CURSOR = Agent("cursor", "Cursor", "", "", (
    Option("model", _option("model"), "--model", (DEFAULT, _choice("auto", "auto"), ("composer-2.5", "Composer 2.5"),
                                                ("claude-opus-5-6-high", "Claude Opus 5.6"),
                                                ("claude-sonnet-5-6-high", "Claude Sonnet 5.6"),
                                                ("gpt-6.3-astra-high", "GPT-6.3 Astra"),
                                                ("gemini-3.8-flash-high", "Gemini 3.8 Flash"),
                                                ("grok-4.7-high", "Grok 4.7")), dynamic=True),
    Option("mode", _option("mode"), "--mode", (DEFAULT, _choice("plan", "planOnly"), _choice("ask", "askReadOnly"))),
    Option("sandbox", _option("sandbox"), "--sandbox",
           (DEFAULT, _choice("enabled", "on"), _choice("disabled", "off")))))
AGENTS = [CLAUDE, CODEX, AGY, CURSOR]
BY_ID = {a.id: a for a in AGENTS}

# Each agent's own installer, as its maker documents it: one user, no root, no Node.js, into ~/.local/bin
INSTALL = {
    "claude": "curl -fsSL https://claude.ai/install.sh | bash",  # code.claude.com/docs/en/setup
    "codex": "curl -fsSL https://chatgpt.com/codex/install.sh | sh",  # learn.chatgpt.com/docs/codex/cli
    "agy": "curl -fsSL https://antigravity.google/cli/install.sh | bash",  # antigravity.google/docs/install
    "cursor": "curl -fsS https://cursor.com/install | bash",  # cursor.com/docs/cli/installation
}

# Remote-friendly sign-in command run right after install so every agent signs in immediately in the same terminal
LOGIN = {
    "claude": "claude auth login",
    "codex": "codex login --device-auth",
    "agy": "agy login --no-browser",
    "cursor": "",  # set below: grok_or_cursor (Cursor's CLI may have moved itself to Grok Build)
}


def is_grok(exe: str) -> str:
    """A shell test: has this Cursor command moved to Grok Build? (2026-12-16: Cursor's CLI switched itself to Grok
    Build 2.0 in the background; cursor-agent then points into ~/.grok, as research.py's moved check reads.) Grok Build
    takes another sign-in and starts a new chat by an id with --session-id, where the Cursor CLI took --resume."""
    first = shlex.split(exe)[0] if exe.strip() else "cursor-agent"
    return (f'case "$(readlink -f "$(command -v {shlex.quote(first)})" 2>/dev/null)" in '
            f"(*/.grok/*) true;; (*) false;; esac")


def grok_or_cursor(exe: str, grok: str, cursor: str) -> str:
    """One shell command: grok when the Cursor command is Grok Build now, else cursor. In braces, so `cd folder && ...`
    before it still holds it back."""
    return f"{{ if {is_grok(exe)}; then {grok}; else {cursor}; fi; }}"


# Grok Build signs in with a code to type on any device (device auth); the Cursor CLI prints a link
LOGIN["cursor"] = grok_or_cursor("cursor-agent", "cursor-agent login --device-auth",
                                 "NO_OPEN_BROWSER=1 cursor-agent login")


class NotInstalled(RuntimeError):
    """The agent's command isn't on the cluster; the app offers to install it (kind goes to the UI)."""
    kind = "not-installed"


PAIR_NOTE = "Pairing code below. In the ChatGPT app open Codex, then connect a machine and enter it."


CLAUDE_CLASSIC = "export CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN=1 && "  # see command()
AGY_LOGS = '"$HOME"/.hpc-hub/agy'  # agy's log for each tab (chat_agy.LOG_DIR)

# HPC Hub's note to the agents it starts (notes.py puts it there first; none there: no flag, the agent starts as
# ever). Claude adds it to its own instructions, after the person's CLAUDE.md. Codex takes it as
# developer_instructions, which would replace the person's own: a config.toml that sets them keeps them, without ours.
HUB_NOTE = '"$HOME"/' + NOTE
CLAUDE_NOTE_SET = f"hpchub_note=$(cat {HUB_NOTE}.md 2>/dev/null || true) && "
CLAUDE_NOTE = ["${hpchub_note:+--append-system-prompt}", '${hpchub_note:+"$hpchub_note"}']
CODEX_NOTE_SET = ("hpchub_note=$(grep -qsE '^[[:space:]]*developer_instructions[[:space:]]*=' "
                  f'"${{CODEX_HOME:-$HOME/.codex}}/config.toml" || cat {HUB_NOTE}.toml 2>/dev/null); ')
CODEX_NOTE = ["${hpchub_note:+-c}", '${hpchub_note:+"developer_instructions=$hpchub_note"}']


def _exe(base: str, default: str) -> str:
    return shlex.quote(shlex.split(base)[0]) if base.strip() else default


def _where(exe: str) -> str:
    """The program's real file (an update points the link in ~/.local/bin at a new one); "" when not on PATH."""
    return f"\"$(readlink -f \"$(type -P {exe})\")\""


def _warm(exe: str) -> str:
    return f"{{ cat {_where(exe)} >/dev/null 2>&1 || true; }} && "


def claude_start(base: str) -> str:
    """What runs before Claude. Its program is ~300 MB on the cluster's shared file system: started cold it
    reads itself in small pieces and took over 2 minutes on Wulver (blank tab); read in one go it takes
    seconds. A custom command or an alias that isn't on PATH is just started."""
    return CLAUDE_CLASSIC + "echo 'Starting Claude...' && " + _warm(_exe(base, "claude"))


CODEX_UPDATED = "Codex updated itself: starting it again..."


def codex_start(base: str, line: str) -> str:
    """Codex, read in one go first as Claude is (its program is ~320 MB too: 11 s cold on Wulver just to print its
    version). And when it updates itself on start it says "Please restart Codex" and quits: the tab was left at a
    shell, and plain `codex` typed there waits on Codex's shared background server, which on a cluster never
    answers (2026-11-24: "codex starting is very slow"). So a Codex whose program changed while it ran is
    started again, the same way (--no-daemon)."""
    exe = _exe(base, "codex")
    # in braces: one command, so `cd folder && ...` before it still holds it back
    return (f"{{ echo 'Starting Codex...' && {_warm(exe)}was={_where(exe)}; {line}; "
            f"if [ -n \"$was\" ] && [ {_where(exe)} != \"$was\" ]; then "
            f"echo {shlex.quote(CODEX_UPDATED)}; {line}; fi; }}")


TASKS = ".hpc-hub/agent-tasks"  # under $HOME: a tab's first task, 0600 (tools.agent_start writes it from stdin)


def command(agent: Agent, s: AgentSettings, chat_id: str = "", task_file: str = "", session_id: str = "",
            tag: str = "") -> str:
    """Shell line that starts (or resumes) the agent; task_file (a shell word) holds a first prompt it starts working
    on: the agent is told to read it, so the text is not passed as a command-line argument. session_id: a
    new Claude or Cursor chat's id, chosen here so the Chat view finds its file (agents/chat_view.py, chat_cursor.py).
    tag: the end of an Antigravity tab's tmux name; agy logs to ~/.hpc-hub/agy/<tag>.log, where the Chat view reads
    which chat it shows (agents/chat_agy.py). Logs a month old go.
    Claude runs with its classic screen: what it prints lands in the terminal's scrollback, and the mouse
    stays with the terminal (select, scroll, links), instead of its full-screen view."""
    base = s.command.strip() or agent.id
    opts = [a for o in agent.options for a in o.args(getattr(s, o.key))]
    chat = shlex.quote(chat_id) if chat_id else ""
    if agent is CODEX:
        # --no-daemon: Codex's shared background server keeps its socket in the job's private /tmp,
        # so from any other job it is unreachable ("app server did not become ready").
        args = ["resume", "--no-daemon", chat, *opts] if chat else ["--no-daemon", *opts]
        line = codex_start(base, CODEX_NOTE_SET + " ".join([base, *args, *CODEX_NOTE, *_task(agent, task_file)]))
        if s.remote:
            # one remote server per account: stop the old one, start it in this job (tmux keeps it alive)
            line = (f"{base} remote-control stop >/dev/null 2>&1; "
                    f"{base} remote-control start >/dev/null && echo {shlex.quote(PAIR_NOTE)} && "
                    f"{base} remote-control pair --json; {line}")
        return line
    args = list(opts)
    if s.remote and agent.remote_label:
        args.append("--remote-control")  # Claude prints its link only when started with it, not by its setting
    if chat:
        args += ["--conversation", chat] if agent is AGY else ["--resume", chat]
    elif session_id and agent is CLAUDE:
        args += ["--session-id", shlex.quote(session_id)]
    elif session_id and agent is CURSOR:  # the Chat view finds the new chat's file by this id (chat_cursor.py)
        # the Cursor CLI starts a new chat by an id it hasn't seen given to --resume; Grok Build, which Cursor's CLI
        # moved itself to, would open its session picker for one and pick an id of its own: it takes --session-id
        line = " ".join([base, *args, "$hpchub_new", shlex.quote(session_id), *_task(agent, task_file)])
        return ("{ hpchub_new=--resume; if " + is_grok(base) + "; then hpchub_new=--session-id; fi; "
                + line + "; }")
    if agent is CLAUDE:
        args += CLAUDE_NOTE
    keep = ""
    if agent is AGY and re.fullmatch(r"[0-9a-f]{8}", tag):
        args += ["--log-file", f"{AGY_LOGS}/{tag}.log"]
        keep = (f"{hub_dir.PRIVATE} && mkdir -p {AGY_LOGS} && chmod 700 {AGY_LOGS} && "
                f"{{ find {AGY_LOGS} -name '*.log' -mtime +30 -delete 2>/dev/null; true; }} && ")
    line = keep + " ".join([base, *args, *_task(agent, task_file)])
    return claude_start(base) + CLAUDE_NOTE_SET + line if agent is CLAUDE else line


def task_pointer(task_file: str) -> str:
    """A shell word: the first prompt that names the file the task is in."""
    return (shlex.quote("Your task is in the file ") + task_file
            + shlex.quote(". Read that file and do what it asks."))


def _task(agent: Agent, task_file: str) -> list[str]:
    if not task_file.strip():
        return []
    word = task_pointer(task_file)
    return [agent.task_flag, word] if agent.task_flag else [word]
