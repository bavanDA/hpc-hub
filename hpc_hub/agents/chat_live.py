"""Is the agent's own program at work in a tab's pane? Told by the pane's processes, never by its words: the last screen
of an agent that ended, input box and all, stays on the pane, and what is typed there then goes to the shell it left.

A tab runs "bash -ic 'cd ... && claude ...; exec bash -i'" (core/remote.node_shell). While that bash still has its line
to run and something else is in front, that is the agent, whatever command starts it; afterwards it is a shell with no
line, and only a program with the agent's name counts (you may have started it there again). tmux starts the line
through your login shell: bash, zsh, ksh and sh put that bash in their own place, tcsh stays over it as long as the tab.
A shell with no line of its own is never the agent."""

import re
import shlex

from ..terminals import tmux

ENDED = "hpchub: the agent has ended"  # what only() says when the shell it left is in front
UNSURE = "hpchub: another program is in front"  # and when it can't tell

# the names of each agent's program
NAMES = {"claude": "claude claude-code", "codex": "codex", "agy": "agy antigravity", "cursor": "cursor-agent agent"}

# Reads "ps -o pid=,ppid=,pgid=,tpgid=,stat=,args=" rows of the pane's terminal. In front: the process group that gets
# the terminal's keys.
WHO = r'''
function last(path,   parts, n) { n = split(path, parts, "/"); sub(/\.(js|mjs|cjs)$/, "", parts[n]); return parts[n] }
function named(path,   k) {  # the program itself, or the script a program is given to run
  for (k in names) if (last(path) == names[k]) return 1
  # as installed: .../claude/versions/2.1.355, .../@anthropic-ai/claude-code/cli.js, .../cursor-agent/versions/1/node
  for (k in names) if (index(path, "/" names[k] "/versions/")) return 1
  for (k in names) if (names[k] ~ /-/ && index(path, "/" names[k] "/")) return 1
  return 0
}
BEGIN { split(wanted, names, " ") }
{
  name = last($6); sub(/^-/, "", name)
  shell = name ~ /^(ba|z|k|mk|da|a|tc|c|fi)?sh$/
  line = 0
  for (i = 7; i <= NF && $i ~ /^-/; i++) if ($i ~ /^-[a-zA-Z]*c$/) line = 1
  over[$1] = $2; group[$1] = $3
  runs[$1] = shell && line; own[$1] = name == "bash" && $7 == "-ic"
  bare = shell && !line && i > NF
  if ($3 != $4 || $5 ~ /^[TZX]/) next
  front[$1] = bare
  if (runs[$1] || bare) next
  if (named($6)) live = 1
  if (shell || name ~ /^(node|bun|deno|npx|python[0-9.]*)$/) { if (i <= NF && named($i)) live = 1 }
  else if (name ~ /^(npm|srun|ssh|env|apptainer|singularity)$/) {
    if (name == "ssh") {  # its first word names the other computer, or your account there
      while (i <= NF && $(i - 1) ~ /^-[bcDEeFIiJLlmOopQRSWw]$/) i++
      i++
    }
    for (; i <= NF; i++) if (named($i)) live = 1
  }
}
END {
  # the bash with the line of the tab: the first process of the pane, or under the login shell that started it
  for (p in own) if (own[p]) {
    for (q = p; q != pane && (q in over) && (over[q] in runs) && runs[over[q]]; q = over[q]);
    if (q == pane) waits = p
  }
  for (p in front) {
    if (front[p]) { if (!waits) left = 1 }
    else if (waits && group[p] != group[waits] && !runs[p]) live = 1
  }
  print live ? "live" : left ? "ended" : "unsure"
}'''


def _asked(session: str) -> str:
    """The words live, ended or unsure, out of ps's rows for the pane's terminal."""
    agent = re.match(r"hpchub-([a-z]+)-", session)
    wanted = NAMES.get(agent.group(1) if agent else "", NAMES["claude"])
    return (f"p=$(tmux display-message -p -t {shlex.quote(session + ':')} '#{{pane_pid}} #{{pane_tty}}' 2>/dev/null); "
            f"case $(ps -ww -o pid=,ppid=,pgid=,tpgid=,stat=,args= -t \"${{p#*/dev/}}\" 2>/dev/null | "
            f"awk -v pane=\"${{p%% *}}\" -v wanted='{wanted}' '{WHO}') in ")


def only(session: str, line: str, node: str = "") -> str:
    """line (keys for the session, without its node) run only while the agent itself is in front in its pane."""
    return tmux.on(node, f"( {_asked(session)}live) ;; ended) echo '{ENDED}' >&2; exit 98;; "
                         f"*) echo '{UNSURE}' >&2; exit 97;; esac ) && {line}")


def with_look(session: str, look: str) -> str:
    """look (a line that reads the pane), which also says ENDED on stderr when the agent left only its shell."""
    return f"( {look} || exit; {_asked(session)}ended) echo '{ENDED}' >&2;; esac )"


def ended(said) -> bool:
    """Did with_look's line say that the agent has ended?"""
    return ENDED in (said.stderr or "")
