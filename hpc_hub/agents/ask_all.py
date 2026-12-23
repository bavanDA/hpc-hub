"""One prompt to several agents, each writing its answer to a shared folder; with discuss, a second round
where each reads the others' answers. One bash script in one tmux session on the node outlives the app."""

import base64
import re
import shlex
import zlib
from dataclasses import dataclass, replace
from pathlib import Path

from ..core import hub_dir
from ..core.config import AgentSettings
from . import permissions
from .catalog import AGY, CLAUDE, CLAUDE_NOTE, CLAUDE_NOTE_SET, CODEX, CODEX_NOTE, CODEX_NOTE_SET, Agent


@dataclass
class Ask:
    folder: str  # where the agents work
    out: str  # where the answers go
    prompt: str
    agents: list[tuple[Agent, AgentSettings]]
    discuss: bool = False


# An agent run with nobody watching (Ask all, a schedule, a code ask, a run's watcher) reads the agent files of its
# folder, of every folder above and below it, and of your home, and runs what their hooks and MCP servers name. The
# run starts the agent only when all of those are yours alone (owner, mode and ACLs), and stops with a message in its
# log otherwise: guard_files/own_folder.py says exactly what it checks. hpchub_own_folder [folder ...]: run in the
# agent's folder; each folder given (where answers go) must be yours alone too.
def _python(file: Path, **put: str) -> str:
    """The shell words that run a file of ours on the cluster, packed: it goes into command lines, which have a limit.
    -I: nothing in the current folder, nor what PYTHONPATH names, is imported. put: values for its empty constants."""
    text = file.read_text(encoding="utf-8")
    for name, value in put.items():
        text = text.replace(f'\n{name} = ""', f"\n{name} = {value!r}", 1)
    packed = base64.b64encode(zlib.compress(text.encode(), 9)).decode()
    return f"python3 -I -c \"import base64,zlib;exec(zlib.decompress(base64.b64decode('{packed}')))\""


OWN_FOLDER_FILE = Path(__file__).parent / "guard_files" / "own_folder.py"
OWN_FOLDER = ("hpchub_own_folder() {\n"
              "  command -v python3 >/dev/null 2>&1 || { echo \"HPC Hub did not start the agent: python3, which checks"
              " its folder first, isn't on this node.\" >&2; return 1; }\n"
              f"  {_python(OWN_FOLDER_FILE)} \"$@\"\n}}")


# git, in the run and in what the agent runs, never starts the program a repository's config names as its file system
# monitor (core.fsmonitor): -c for the run's own git (any version), GIT_CONFIG_* for the agent's (git 2.31+)
NO_FSMONITOR = ('git() { command git -c core.fsmonitor=false "$@"; }\n'
                "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=false")


# The agent gets one folder of its own ($OUT), new for each run; HPC Hub's own files lie elsewhere. hpchub_answers takes
# the answer from there: guard_files/answers.py says how.
ANSWERS_FILE = OWN_FOLDER_FILE.with_name("answers.py")
ANSWERS = f'hpchub_answers() {{ {_python(ANSWERS_FILE)} "$@"; }}'


FULL_PATHS = ('hb_p=; hb_i=$IFS; IFS=:; set -f; for hb_d in $PATH; do case $hb_d in /*) hb_p=$hb_p${hb_p:+:}$hb_d ;; '
              'esac; done; set +f; IFS=$hb_i; export PATH="$hb_p"')


def whole(script: str) -> str:
    """The script so that bash reads all of it before it starts. Programs are found by full paths in PATH only."""
    return "{\n" + FULL_PATHS + "\n" + script.rstrip("\n") + "\nexit\n}\n"


def shell_path(path: str) -> str:
    """~ and ~/x for the shell, everything else quoted."""
    path = path.strip() or "~"
    if path == "~":
        return '"$HOME"'
    if path.startswith("~/"):
        return f'"$HOME"/{shlex.quote(path[2:])}'
    return shlex.quote(path)


def pointer(prompt_file: str) -> str:
    """A shell word: the line an agent that can't read its prompt on stdin gets instead, naming the file."""
    return (shlex.quote("Your request is in the file ") + prompt_file
            + shlex.quote(". Read that file and do what it asks."))


# Headless Claude reads no settings file itself (--setting-sources ''): not the folder's .claude/settings*.json, which
# a cloned project brings, and not ~/.claude/settings.json, whose allow rules are for your chats, where you see each
# command. guard_files/headless.py hands over the rest of yours when it starts (hooks, deny and ask rules, sign-in,
# proxy, model; the text of your CLAUDE.md and the folder's), with the folder's own deny and ask rules, in a private
# folder that goes when the run ends. Claude is first asked whether it loads them (check.json, no API request): when it
# doesn't, the run stops. Not handed over: allow rules, skills (one can bring allow rules), plugins, MCP servers and
# your own subagents (the Permissions page and the run's log say so).
# What it may run is given here: your list on the Permissions page, narrowed to what HPC Hub suggests (commands that
# look at things), read on the cluster when it starts; the suggested list when you have none. With the trash switch
# on, HPC Hub's trash too, for files in the run's folder only (HPCHUB_TRASH_ONLY): a copy headless.py puts in the run's
# private folder and tells Claude of, allowed by its whole path. The one in ~/.local/bin may be the person's own.
# No file tool is listed: accept-edits mode reaches only the folder it runs in and --add-dir ones, and it may never
# change the agent files there that the next agent in that folder would load, or git's own.
_KEPT = ('import json,os,re,sys\n'
         'ok=sys.argv[1].split(",")\n'
         'try:\n'
         ' a=json.load(open(os.path.expanduser("~/.claude/settings.json")))["permissions"]["allow"]\n'
         ' ok=[c for c in ok if "Bash(%s:*)"%c in a] if isinstance(a,list) else ok\n'
         'except Exception:\n'
         ' pass\n'
         'p=sys.argv[2]\n'
         'if os.path.isfile(p) and re.match(r"[\\w./-]+$",p):\n'
         ' ok.append(p)\n'
         'print(",".join("Bash(%s:*)"%c for c in ok))')
# In a line of its own: a Stop that comes while it is read is heard before Claude starts, not once Claude is done.
# `...` and not $(...) once a Stop has a trap: bash 5.2.21 doesn't hear one while it reads a $(...) (place.REPLACE_SH)
HEADLESS_TOOLS = (f'`python3 -I -c {shlex.quote(_KEPT)} {",".join(sorted(permissions.SUGGESTED))} '
                  '"$hpchub_own"/trash`')
AGENT_FILES = (".claude", ".claude/**", ".mcp.json", "CLAUDE.local.md", "AGENTS.md", "AGENTS.override.md",
               ".codex", ".codex/**", ".cursor", ".cursor/**", ".cursorrules", ".agents", ".agents/**", "GEMINI.md",
               ".gemini", ".gemini/**", ".git", ".git/**")
# an Edit rule keeps Write out too; **/: there and in every folder below. headless.py adds CLAUDE.md and those of
# your home folder
HEADLESS_DENIED = tuple(f"Edit({at}/{p})" for at in (".", "**") for p in AGENT_FILES)
HEADLESS_FILE = OWN_FOLDER_FILE.with_name("headless.py")
HEADLESS_SETUP = _python(HEADLESS_FILE, TRASH=(permissions.FILES / "trash").read_text(encoding="utf-8"))
# For the other agents: whether the folder is your home, or holds what later runs read or run (headless.py: held).
# Codex then runs in a sandbox that keeps it as it is; Antigravity and Cursor start in a project folder only
_HELD = f'hpchub_held() {{ {_python(HEADLESS_FILE)} "$@"; }}; '
_OWN = '"$hpchub_own"'  # the private folder headless.py made: settings.json, and instructions.md when there are any
_NOT_KEPT = ("HPC Hub: Claude runs here with nobody watching: your deny rules, hooks, sign-in and CLAUDE.md "
             "count; your other allow rules, skills, plugins, MCP servers and own subagents are not used.")
_REJECTED = ("HPC Hub did not start the agent: Claude does not load your ~/.claude/settings.json, so your deny rules "
             "and hooks would not hold. Start claude in a terminal to see what it says about the file.")
_UNSURE = ("HPC Hub: this Claude can not be asked whether it loads your ~/.claude/settings.json, so only your deny "
           "and ask rules, hooks, sandbox, model and sign-in are handed over.")
_UNSAFE = ("HPC Hub did not start the agent: this Claude can not be asked whether it loads your "
           "~/.claude/settings.json, and the file has a hook or sign-in setting HPC Hub does not know, for which "
           "Claude may leave out your deny rules: ")


def _start(base: str, trash: bool) -> str:
    """Up to Claude itself: its private folder, and Claude asked (no prompt, so no API request) if it loads the file."""
    ask = (f"{base} -p --setting-sources '' --strict-mcp-config --no-session-persistence --input-format stream-json "
           f'--output-format stream-json --verbose --settings {_OWN}/"$1".json </dev/null >/dev/null 2>&1')
    run = "run $$" if trash else "run $$ no-trash"
    return (f"hpchub_own=$({HEADLESS_SETUP} {run}) && "
            f"( trap 'rm -rf {_OWN}' EXIT; trap 'exit 143' HUP INT TERM; "
            # on the way out no signal counts any more: Stop asks a few times, and the folder is cleared to the end
            "hpchub_out() { trap '' HUP INT TERM; exit \"$1\"; }; trap 'hpchub_out 143' HUP INT TERM; "
            f'export HPCHUB_TRASH_ONLY="$PWD"; hpchub_text=; echo {shlex.quote(_NOT_KEPT)} >&2; '
            f'[ ! -f {_OWN}/instructions.md ] || hpchub_text={_OWN}/instructions.md; hpchub_set=settings; '
            f'hpchub_loads() {{ {ask}; [ -e {_OWN}/"$1".ran ]; }}; '
            f"hpchub_loads check || {{ if hpchub_loads control; then "
            f"echo {shlex.quote(_REJECTED)} >&2; hpchub_out 1; fi; "
            f"if [ ! -f {_OWN}/safe.json ]; then hpchub_why=`cat {_OWN}/unsafe`; "
            f"echo {shlex.quote(_UNSAFE)}\"$hpchub_why\" >&2; hpchub_out 1; fi; "
            f"echo {shlex.quote(_UNSURE)} >&2; hpchub_set=safe; }}; ")


_TEXT = ["${hpchub_text:+--append-system-prompt-file}", '${hpchub_text:+"$hpchub_text"}']


def headless(agent: Agent, s: AgentSettings, prompt_file: str, denied: tuple[str, ...] = (),
             tools: str | None = None) -> str:
    """Command that runs one prompt non-interactively and prints the answer. prompt_file is a shell word.
    Claude and Codex get HPC Hub's note as in a tab (catalog.command, agents/notes.py): its job-size tip used to
    reach them from their own instructions files. Their line is then one brace group, so callers can still put it
    after `cd x &&`, redirect it, or run it with bash -c. It ends with an error, and Claude isn't started, when
    your settings.json can't be read (headless.py).
    The prompt is not passed as a command-line argument: Claude
    (-p) and Codex (exec -) read it on stdin; Antigravity and Cursor get a line that names a copy in their own folder.
    $OUT must be that: a folder new for this run, with nothing of HPC Hub's in it."""
    base = s.command.strip() or agent.id
    stdin = f"< {prompt_file}"
    if agent is CODEX:
        # $hpchub_temp: options that close /tmp and TMPDIR to it, as your programs are there; $OUT is then its TMPDIR
        args = ["--no-daemon", "exec", "--skip-git-repo-check", "--add-dir", '"$OUT"', "-s", "workspace-write",
                "$hpchub_temp"]
        end = ["-c", shlex.quote(f"model_reasoning_effort={s.effort}")] if s.effort else []
        end += [*CODEX_NOTE, "-", stdin]
        return ("{ " + CODEX_NOTE_SET + _HELD + "if hpchub_temp=$(hpchub_held free </dev/null); then "
                + '[ -z "$hpchub_temp" ] || export TMPDIR="$OUT"; ' + " ".join([base, *args, *end])
                + "; else " + " ".join(["hpchub_held codex", shlex.quote(base), *end]) + "; fi; }")
    # nobody is there to answer prompts: let it edit files (commands follow the cluster's allow list)
    mode = {CLAUDE: "acceptEdits", AGY: "accept-edits"}
    s = replace(s, mode=s.mode or mode.get(agent, ""))
    opts = [a for o in agent.options for a in o.args(getattr(s, o.key))]
    asked = '"$OUT/request.md"'
    alone = (f"{{ {_HELD}hpchub_held free {shlex.quote(agent.name)} </dev/null && cat {stdin} > {asked} && ")
    if agent is AGY:  # agy's -p takes the prompt as its value, so it goes last
        return alone + " ".join([base, "--add-dir", '"$OUT"', *opts, "-p", pointer(asked)]) + "; }"
    if agent is CLAUDE:  # denied: more tools it may never use (Bash, for the backup scan); tools: in place of yours
        alone = ["--setting-sources", "''", "--strict-mcp-config", "--settings", f'{_OWN}/"$hpchub_set".json',
                 "--allowedTools", '"$hpchub_tools"' if tools is None else shlex.quote(tools),
                 "--disallowedTools", shlex.quote(",".join((*denied, *HEADLESS_DENIED)))]
        trash = tools is None and "Bash" not in denied
        line = " ".join([base, "-p", *alone, "--add-dir", '"$OUT"', *opts, *CLAUDE_NOTE, *_TEXT, stdin])
        may = f"hpchub_tools={HEADLESS_TOOLS}; " if tools is None else ""
        return "{ " + CLAUDE_NOTE_SET + _start(base, trash) + may + line + "; hpchub_out $? ); }"
    return alone + " ".join([base, "-p", "--trust", "--add-dir", '"$OUT"', *opts, pointer(asked)]) + "; }"


RUNS = ".hpc-hub/ask-runs"  # under $HOME: new folders for each ask, one for its run.sh and one for the run itself
HERE = "@@HPCHUB_OUT@@"  # in a prompt: the agent's own folder, known when the run starts


def round1_prompt(ask: Ask, agent: Agent) -> str:
    names = ", ".join(a.name for a, _ in ask.agents)
    return (f"{ask.prompt.strip()}\n\n---\n"
            f"You are {agent.name}, one of several AI agents ({names}) answering this same request in parallel. "
            f"Work in {ask.folder}. When you are done, write your complete answer as Markdown to "
            f"{HERE}/answer.md.\n")


def round2_prompt(ask: Ask, agent: Agent) -> str:
    names = ", ".join(a.name for a, _ in ask.agents)
    files = ", ".join(f"{a.id}.md ({a.name})" for a, _ in ask.agents)
    return (f"Round 2. These agents answered the request below: {names}.\n"
            f"Their answers are in {HERE}/round1: {files}. Yours is {agent.id}.md.\n"
            "Read all of them. Say where you agree, where you disagree and why, and what the others missed. "
            "Then give your improved final answer.\n"
            f"Write it as Markdown to {HERE}/answer.md.\n\n"
            f"The request was:\n\n{ask.prompt.strip()}\n")


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def script(ask: Ask) -> str:
    """The bash script that runs both rounds. ask.out, which may lie in the project the agents work in, only gets
    copies: HPC Hub's files (prompts, logs, answers) are in a new folder of its own ($HPCHUB_RUN) below ~/.hpc-hub,
    and in there each agent has one for itself for each round."""
    lines = ["set -u", "umask 077", NO_FSMONITOR, f"ANSWERS={shell_path(ask.out)}", 'mkdir -p "$ANSWERS"',
             f"cd {shell_path(ask.folder)} || exit 1", OWN_FOLDER, ANSWERS,
             'hpchub_own_folder "$ANSWERS" || exit 1',  # the answers' folder too: only yours
             f'{hub_dir.PRIVATE} && mkdir -p "$HOME"/{RUNS} && HPCHUB_RUN=$(mktemp -d "$HOME"/{RUNS}/XXXXXXXXXX) || '
             "exit 1",
             "export HPCHUB_RUN",
             'hpchub_answers mark "$ANSWERS" "$HPCHUB_RUN/answers.json" || exit 1',
             'give() { hpchub_answers give "$HPCHUB_RUN/answers.json" "$HPCHUB_RUN/$1" "$1"; }',
             f"printf %s {_b64(ask.prompt)} | base64 -d > \"$HPCHUB_RUN/prompt.md\"",
             "give prompt.md || exit 1",
             "run() {  # run <name> <prompt> <command>: <name>.log: its output, also <name>.md if it wrote none",
             '  OUT=$HPCHUB_RUN/$1; export OUT',
             '  P=$(printf %s "$2" | base64 -d)',
             f'  P=${{P//{HERE}/"$OUT"}}',  # not inside "...": there a Mac's bash 3.2 leaves the quotes in the text
             '  printf "%s\\n" "$P" > "$HPCHUB_RUN/$1.prompt"',
             '  echo "$(date +%H:%M:%S)  $1 started"',
             '  bash -c "$3" > "$HPCHUB_RUN/$1.log" 2>&1 </dev/null',
             '  rc=$?',
             '  hpchub_answers take "$OUT" answer.md "$HPCHUB_RUN/$1.md"',
             '  [ -s "$HPCHUB_RUN/$1.md" ] || cp "$HPCHUB_RUN/$1.log" "$HPCHUB_RUN/$1.md"',
             '  give "$1.log"; give "$1.md" || echo "The answer of $1 stays in $HPCHUB_RUN/$1.md"',
             '  echo "$(date +%H:%M:%S)  $1 finished (exit $rc)"',
             "}"]
    rounds = [("", round1_prompt)] + ([(".round2", round2_prompt)] if ask.discuss else [])
    for n, (suffix, make) in enumerate(rounds, 1):
        lines.append(f'echo "Round {n}: {", ".join(a.name for a, _ in ask.agents)}"')
        for agent, _ in ask.agents:  # new, and filled before its agent starts
            own = f'"$HPCHUB_RUN/{agent.id}{suffix}"'
            lines.append(f"mkdir {own} || exit 1")
            if suffix:
                told = " ".join(f'"$HPCHUB_RUN/{a.id}.md"' for a, _ in ask.agents)
                lines.append(f"mkdir {own}/round1 && cp {told} {own}/round1/")
        for agent, s in ask.agents:
            line = headless(agent, s, f'"$HPCHUB_RUN/{agent.id}{suffix}.prompt"')
            lines.append(f"run {agent.id}{suffix} {_b64(make(ask, agent))} {shlex.quote(line)} &")
        lines.append("wait")
    # once more: an agent that works in the project could change the copies there while the others still ran
    names = " ".join(f"{a.id}{suffix}" for suffix, _ in rounds for a, _ in ask.agents)
    lines += ["give prompt.md", f'for n in {names}; do give "$n.log"; give "$n.md"; done']
    lines += ['echo', 'echo "All done. Answers are in $ANSWERS:"', 'ls -1 "$ANSWERS"/*.md']
    return whole("\n".join(lines))


RUN_DIR = r"/[^\s'\"\\$`]+/\.hpc-hub/ask-runs/[A-Za-z0-9]{10}"  # what write_command prints


def run_dir_in(printed: str) -> str:
    """The folder write_command printed: its last line that is one, as a login shell may print lines of its own
    (~/.bashrc). "" when there is none."""
    return next((x.strip() for x in reversed(printed.splitlines()) if re.fullmatch(RUN_DIR, x.strip())), "")


def write_command() -> str:
    """Puts run.sh (it holds the prompt) from stdin in a new folder of its own with a name nobody can guess, under
    ~/.hpc-hub (only yours), not in the answers' folder (which may be a shared project's); prints that folder.
    Month-old files go, and the folders they leave empty (one an agent works in may be empty for hours)."""
    runs = f'"$HOME"/{RUNS}'
    return (f"umask 077 && {hub_dir.PRIVATE} && mkdir -p {runs} && chmod 700 {runs} && "
            f"{{ find {runs} -mindepth 2 ! -type d -mtime +30 -delete 2>/dev/null; "
            f"find {runs} -mindepth 2 -type d -empty -mtime +30 -delete 2>/dev/null; "
            f"find {runs} -mindepth 1 -maxdepth 1 -type d -empty -mmin +60 -delete 2>/dev/null; true; }} && "
            f'D=$(mktemp -d {runs}/XXXXXXXXXX) && cat > "$D/run.sh" && printf "%s\\n" "$D"')


def command(run_dir: str) -> str:
    """The tab's line: the run.sh write_command put in run_dir, run only while it and its folder are still yours
    and run.sh is a file, not a link."""
    d = shlex.quote(run_dir)
    return f"[ -O {d} ] && [ ! -L {d} ] && [ -f {d}/run.sh ] && [ ! -L {d}/run.sh ] && [ -O {d}/run.sh ] && " \
           f"bash {d}/run.sh"
