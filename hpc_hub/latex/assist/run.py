"""The agent as a job on a node: its folder, run.sh, and the lines that start and cancel it."""

import base64
import re
import shlex

from ...agents.ask_all import HEADLESS_SETUP, pointer, whole
from ...agents.catalog import AGY, CLAUDE, CODEX, CURSOR, Agent
from ...core import hub_dir, noted
from ...core.text import t
from .choice import Choice, option
from .reply import MARK

TIMEOUT = 900  # seconds the agent may take
RUN_ROOT = ".hpc-hub/paper-agent"  # under $HOME: the prompt and run.sh while a job runs
ID_RE = re.compile(r"^[0-9a-f]{6,32}$")


def check_id(job_id: str) -> str:
    if not ID_RE.fullmatch(job_id or ""):
        raise ValueError(t("backend.latex.assist.badJobId"))
    return job_id


def run_dir(job_id: str) -> str:
    return f'"$HOME"/{RUN_ROOT}/{check_id(job_id)}'


# your sign-in settings (an API key helper, a proxy, Bedrock or Vertex), without hooks or rules; none: signed in as ever
SIGN_IN = (f'(umask 077; {HEADLESS_SETUP} sign-in > "$D/settings.json" 2>/dev/null || echo "{{}}" > '
           '"$D/settings.json")')


def agent_line(agent: Agent, command: str, c: Choice, plain: bool = False) -> str:
    """The agent once on "$D/prompt.md", printing its answer. No tools: everything it needs is in the prompt (Claude:
    and no settings file or MCP server, only what signs you in from yours, in "$D/settings.json").
    plain: only the flags every version knows (a cluster with an older agent). The prompt (your paper) is not passed
    as a command-line argument: Claude and Codex read it on stdin,
    Cursor and Antigravity get a line that names the file (it is in their folder)."""
    base = command.strip() or agent.id
    opts = [a for key in ("model", "effort") if (o := option(agent, key)) for a in o.args(getattr(c, key))]
    prompt = pointer('"$D/agent/prompt.md"')
    if agent is CLAUDE:
        if plain:
            return " ".join([base, "-p", *option(agent, "model").args(c.model), '< "$D/prompt.md"'])
        # no settings file (your hooks would run on your paper) and no MCP server: their tools aren't built in
        line = " ".join([base, "-p", "--tools", "''", "--setting-sources", "''", "--strict-mcp-config",
                         "--no-session-persistence", *opts, "--settings", '"$D/settings.json"', '< "$D/prompt.md"'])
        return f'{SIGN_IN}; {line}'
    if agent is CODEX:
        return " ".join([base, "--no-daemon", "exec", "--skip-git-repo-check", "-s", "read-only", *opts, "-",
                         '< "$D/prompt.md"'])
    if agent is CURSOR:
        return " ".join([base, "-p", "--trust", "--mode", "ask", *opts, prompt])
    if agent is AGY:  # -p takes the prompt as its value, so it goes last
        return " ".join([base, *opts, "-p", prompt])
    return " ".join([base, "-p", prompt])


def run_script(job_id: str, agent: Agent, command: str, c: Choice, timeout: int = TIMEOUT) -> str:
    """run.sh: the agent in its own folder, agent/ (no project files, nothing to load), its pid kept for Cancel, the
    answer printed after MARK, then all of it removed. HPC Hub's own files lie above agent/, out of the agent's way."""
    warm = ""
    if agent is CLAUDE:  # read the ~300 MB program in one go, not in small pieces (catalog.claude_start)
        exe = shlex.quote(shlex.split(command)[0]) if command.strip() else "claude"
        warm = f'{{ cat "$(readlink -f "$(type -P {exe})")" >/dev/null 2>&1 || true; }}'
    go = (f"go() {{ timeout {int(timeout)} bash -c \"$1\" > \"$D/out\" 2> \"$D/err\" & N=$(hh_note $!); "
          # cancelled while it was being noted: cancel_line found no note to go by
          "echo \"$N\" > \"$D/pid\"; [ ! -e \"$D/cancelled\" ] || hh_end \"$N\"; wait $!; }")
    own = 'mkdir "$D/agent" && cd "$D/agent"'
    if agent not in (CLAUDE, CODEX):  # these read the file, not stdin
        own += ' && cp "$D/prompt.md" prompt.md'
    lines = [f"D={run_dir(job_id)}", "export D", f"{own} || exit 1", noted.SH, go, warm,
             '[ -e "$D/cancelled" ] && { cd / && rm -rf "$D"; exit 130; }',
             f"go {shlex.quote(agent_line(agent, command, c))}", "rc=$?"]
    plain = agent_line(agent, command, c, plain=True)
    if plain != agent_line(agent, command, c):
        lines += ['if [ $rc -ne 0 ] && grep -qiE "unknown option|unexpected argument|unrecognized" "$D/err"; then',
                  f"  go {shlex.quote(plain)}; rc=$?", "fi"]
    lines += [f"echo {MARK}", 'cat "$D/out"', '[ $rc -eq 0 ] || tail -n 20 "$D/err" >&2', 'cd / && rm -rf "$D"',
              "exit $rc"]
    return whole("\n".join(x for x in lines if x))


def prepare_input(run_sh: str, prompt: str) -> bytes:
    """What prepare_script reads on stdin: run.sh as one base64 line (too long for a command line on Windows), then
    the prompt."""
    return base64.b64encode(run_sh.encode()) + b"\n" + prompt.encode()


def prepare_script(job_id: str) -> str:
    """For the login node, prepare_input on stdin: the job's folder with prompt.md and run.sh."""
    return (f"umask 077 && {hub_dir.PRIVATE} && D={run_dir(job_id)} && mkdir -p \"$D\" && chmod 700 \"$D\" && "
            "IFS= read -r run && printf %s \"$run\" | base64 -d > \"$D/run.sh\" && cat > \"$D/prompt.md\"")


def start_line(job_id: str) -> str:
    """On the node: run.sh from a login shell, so the agent's PATH (set in ~/.bashrc) is there."""
    return f"bash -ic {shlex.quote(f'bash {run_dir(job_id)}/run.sh')} </dev/null"


def cancel_line(job_id: str) -> str:
    """On the node: stop the agent (timeout passes the signal on), if it is still the one its note names
    (core/noted.py); run.sh then cleans up."""
    d = run_dir(job_id)
    return f'{noted.SH}\ntouch {d}/cancelled 2>/dev/null; hh_end "$(cat {d}/pid 2>/dev/null)"; echo "hh=$hh_is"'
