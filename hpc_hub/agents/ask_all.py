"""One prompt to several agents, each writing its answer to a shared folder; with discuss, a second round
where each reads the others' answers. One bash script in one tmux session on the node outlives the app."""

import base64
import shlex
from dataclasses import dataclass, replace

from ..core.config import AgentSettings
from .catalog import AGY, CLAUDE, CLAUDE_NOTE, CLAUDE_NOTE_SET, CODEX, CODEX_NOTE, CODEX_NOTE_SET, CURSOR, Agent


@dataclass
class Ask:
    folder: str  # where the agents work
    out: str  # where the answers go
    prompt: str
    agents: list[tuple[Agent, AgentSettings]]
    discuss: bool = False


# TM-C03: an agent run with nobody watching (Ask all, a schedule, a code ask) follows the agent files of its folder and
# of every folder above it (.claude/settings.json hooks, .mcp.json, CLAUDE.md, AGENTS.md, .cursor, .gemini, ...). In
# a shared project folder a group member could plant one, so the run stops before the agent starts when any of them
# can be changed by someone else: owned by another user (root's are fine), writable by others, or writable by a group
# that isn't yours alone (with one group per user, as on Wulver, your own group is you). Bulky data folders the
# agents keep (projects, sessions, ...) aren't looked through; a link to nothing is skipped.
OWN_FOLDER = r"""hpchub_own_folder() {
  local me mine d n bad
  me=$(id -un); mine=""
  [ "$(id -gn)" = "$me" ] && mine=$(id -g)
  d=$(pwd -P)
  while :; do
    for n in .claude .mcp.json CLAUDE.md CLAUDE.local.md AGENTS.md AGENTS.override.md .codex .cursor .cursorrules \
             .agents .agent GEMINI.md .gemini; do
      [ -e "$d/$n" ] || continue
      bad=$(find -L "$d/$n" -maxdepth 3 \( -type l -o -name projects -o -name sessions -o -name conversations \
            -o -name file-history -o -name todos -o -name shell-snapshots -o -name logs -o -name cache \) -prune \
            -o \( \( ! -user "$me" ! -user root \) -o -perm -0002 -o \( -perm -0020 ${mine:+! -gid "$mine"} \) \) \
            -print -quit 2>/dev/null)
      if [ -n "$bad" ]; then
        echo "HPC Hub did not start the agent: $bad can be changed by someone other than you, and an agent" \
             "running with nobody watching would follow it. Run it in a folder whose agent files only you can" \
             "change (check its owner and permissions), or start the agent in a tab." >&2
        return 1
      fi
    done
    [ "$d" = / ] && break
    d=$(dirname "$d")
  done
}"""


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


def headless(agent: Agent, s: AgentSettings, prompt_file: str) -> str:
    """Command that runs one prompt non-interactively and prints the answer. prompt_file is a shell word.
    Claude and Codex get HPC Hub's note as in a tab (catalog.command, agents/notes.py): its job-size tip used to
    reach them from their own instructions files. Their line is then one brace group, so callers can still put it
    after `cd x &&`, redirect it, or run it with bash -c.
    The prompt never goes on the agent's command line, which ps shows to every user of the node (TM-C08): Claude
    (-p) and Codex (exec -) read it on stdin; Antigravity and Cursor get a line that names the file."""
    base = s.command.strip() or agent.id
    stdin = f"< {prompt_file}"
    if agent is CODEX:
        args = ["--no-daemon", "exec", "--skip-git-repo-check", "--add-dir", '"$OUT"']
        args += ["-s", "workspace-write"]
        if s.effort:
            args += ["-c", shlex.quote(f"model_reasoning_effort={s.effort}")]
        return "{ " + CODEX_NOTE_SET + " ".join([base, *args, *CODEX_NOTE, "-", stdin]) + "; }"
    # nobody is there to answer prompts: let it edit files (commands follow the cluster's allow list)
    mode = {CLAUDE: "acceptEdits", AGY: "accept-edits"}
    s = replace(s, mode=s.mode or mode.get(agent, ""))
    opts = [a for o in agent.options for a in o.args(getattr(s, o.key))]
    if agent is AGY:  # agy's -p takes the prompt as its value, so it goes last
        return " ".join([base, "--add-dir", '"$OUT"', *opts, "-p", pointer(prompt_file)])
    if agent is CLAUDE:
        line = " ".join([base, "-p", "--add-dir", '"$OUT"', *opts, *CLAUDE_NOTE, stdin])
        return "{ " + CLAUDE_NOTE_SET + line + "; }"
    if agent is CURSOR:
        args = ["-p", "--trust", "--add-dir", '"$OUT"']
    else:
        args = ["-p"]
    return " ".join([base, *args, *opts, pointer(prompt_file)])


def round1_prompt(ask: Ask, agent: Agent) -> str:
    names = ", ".join(a.name for a, _ in ask.agents)
    return (f"{ask.prompt.strip()}\n\n---\n"
            f"You are {agent.name}, one of several AI agents ({names}) answering this same request in parallel. "
            f"Work in {ask.folder}. When you are done, write your complete answer as Markdown to "
            f"{ask.out}/{agent.id}.md. Do not change the other files in {ask.out}.\n")


def round2_prompt(ask: Ask, agent: Agent) -> str:
    names = ", ".join(a.name for a, _ in ask.agents)
    files = ", ".join(f"{a.id}.md ({a.name})" for a, _ in ask.agents)
    return (f"Round 2. These agents answered the request below: {names}.\n"
            f"Their answers are in {ask.out}: {files}. Yours is {agent.id}.md.\n"
            "Read all of them. Say where you agree, where you disagree and why, and what the others missed. "
            "Then give your improved final answer.\n"
            f"Write it as Markdown to {ask.out}/{agent.id}.round2.md. Do not change the other files.\n\n"
            f"The request was:\n\n{ask.prompt.strip()}\n")


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def script(ask: Ask) -> str:
    """The bash script that runs both rounds and keeps answers in ask.out."""
    lines = ["set -u", "umask 077", f"OUT={shell_path(ask.out)}", 'mkdir -p "$OUT"',
             f"cd {shell_path(ask.folder)} || exit 1", OWN_FOLDER, "hpchub_own_folder || exit 1",
             f"printf %s {_b64(ask.prompt)} | base64 -d > \"$OUT/prompt.md\"",
             "run() {  # run <name> <command>: output goes to <name>.log, and to <name>.md if the agent wrote none",
             '  echo "$(date +%H:%M:%S)  $1 started"',
             '  bash -c "$2" > "$OUT/$1.log" 2>&1 </dev/null',
             '  rc=$?',
             '  [ -s "$OUT/$1.md" ] || cp "$OUT/$1.log" "$OUT/$1.md"',
             '  echo "$(date +%H:%M:%S)  $1 finished (exit $rc)"',
             "}",
             "export OUT"]
    rounds = [("", round1_prompt)] + ([(".round2", round2_prompt)] if ask.discuss else [])
    for n, (suffix, make) in enumerate(rounds, 1):
        lines.append(f'echo "Round {n}: {", ".join(a.name for a, _ in ask.agents)}"')
        for agent, s in ask.agents:
            pfile = f'"$OUT/.prompt.{agent.id}{suffix}"'
            lines.append(f"printf %s {_b64(make(ask, agent))} | base64 -d > {pfile}")
            lines.append(f"run {agent.id}{suffix} {shlex.quote(headless(agent, s, pfile))} &")
        lines.append("wait")
    lines += ['echo', 'echo "All done. Answers are in $OUT:"', 'ls -1 "$OUT"/*.md']
    return "\n".join(lines) + "\n"


def write_command(ask: Ask) -> str:
    """Puts run.sh, which holds the prompt, in ask.out from stdin: on a command line ps would show it to every user
    of the node (TM-C08). Only you may read it (the answers' folder may be a shared project's)."""
    return f"umask 077 && mkdir -p {shell_path(ask.out)} && cat > {shell_path(ask.out)}/run.sh"


def command(ask: Ask) -> str:
    """The tab's line: run.sh that write_command put there."""
    return f"bash {shell_path(ask.out)}/run.sh"
