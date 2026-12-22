"""Is the agent's own program at work in a tab's pane? Told by the pane's processes, never by its words: the last screen
of an agent that ended, input box and all, stays on the pane, and what is typed there then goes to the shell it left.

A tab runs "bash -ic 'cd ... && claude ...; exec bash -i'" (core/remote.node_shell). While that shell still has its line
to run and something else is in front, that is the agent, whatever command starts it. Afterwards the pane's own process
is a shell with no line, and only a program with the agent's name counts (you may have started it there again)."""

import re
import shlex

from ..terminals import tmux

ENDED = "hpchub: the agent has ended"  # what only() says when the shell it left is in front
UNSURE = "hpchub: another program is in front"  # and when it can't tell

# the names of each agent's program: a part of the path it runs from ("node .../cursor-agent/index.js"), or, after a
# "=", the program's own name only
NAMES = {"claude": "claude", "codex": "codex", "agy": "agy antigravity", "cursor": "cursor-agent =agent"}

# Reads "ps -o pid=,pgid=,tpgid=,stat=,args=" rows. In front: the process group that gets the terminal's keys.
WHO = r'''
function named(path, own,   parts, n, i, k) {
  n = split(path, parts, "/")
  for (k in names) {
    if (substr(names[k], 1, 1) == "=") { if (own && parts[n] == substr(names[k], 2)) return 1 }
    else for (i = 1; i <= n; i++) if (parts[i] == names[k]) return 1
  }
  return 0
}
BEGIN { split(wanted, names, " ") }
{
  n = split($5, path, "/"); name = path[n]; sub(/^-/, "", name)
  shell = name ~ /^(ba|z|k|mk|da|a|tc|c|fi)?sh$/
  line = 0
  for (i = 6; i <= NF && $i ~ /^-/; i++) if ($i ~ /^-[a-zA-Z]*c$/) line = 1
  if ($1 == pane) {
    group = $2
    if (shell && line) waits = 1
    if (shell && !line && i > NF && $2 == $3) left = 1
  }
  if ($2 != $3 || $4 ~ /^[TZX]/) next
  front[$2] = 1
  if (shell && line) next
  if (!shell && named($5, 1)) live = 1
  if (shell || name ~ /^(node|bun|deno|npx|srun|ssh|env|apptainer|singularity|python[0-9.]*)$/)
    for (; i <= NF; i++) if (named($i, 0)) live = 1
}
END {
  if (waits) for (g in front) if (g != group) live = 1
  print live ? "live" : left ? "ended" : "unsure"
}'''


def _asked(session: str, which: str) -> str:
    """The words live, ended or unsure, out of ps's rows for the pane's terminal (-t) or its first process (-p)."""
    agent = re.match(r"hpchub-([a-z]+)-", session)
    wanted = NAMES.get(agent.group(1) if agent else "", NAMES["claude"])
    ps = '-t "${p#*/dev/}"' if which == "-t" else '-p "${p%% *}"'
    return (f"p=$(tmux display-message -p -t {shlex.quote(session + ':')} '#{{pane_pid}} #{{pane_tty}}' 2>/dev/null); "
            f"case $(ps -ww -o pid=,pgid=,tpgid=,stat=,args= {ps} 2>/dev/null | "
            f"awk -v pane=\"${{p%% *}}\" -v wanted='{wanted}' '{WHO}') in ")


def only(session: str, line: str, node: str = "") -> str:
    """line (keys for the session, without its node) run only while the agent itself is in front in its pane."""
    return tmux.on(node, f"( {_asked(session, '-t')}live) ;; ended) echo '{ENDED}' >&2; exit 98;; "
                         f"*) echo '{UNSURE}' >&2; exit 97;; esac ) && {line}")


def with_look(session: str, look: str) -> str:
    """look (a line that reads the pane), which also says ENDED on stderr when the agent left only its shell."""
    return f"( {look} || exit; {_asked(session, '-p')}ended) echo '{ENDED}' >&2;; esac )"


def ended(said) -> bool:
    """Did with_look's line say that the agent has ended?"""
    return ENDED in (said.stderr or "")
