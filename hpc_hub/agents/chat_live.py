"""Is the agent's own program at work in a tab's pane? Told by the pane's processes: the last screen of
an agent that ended stays on the pane.

A tab runs "bash -ic 'cd ... && claude ...; exec bash -i'" (core/remote.node_shell). While that bash still has its line
to run and something else is in front, that is the agent, whatever command starts it; afterwards it is a shell with no
line, and only a program with the agent's name counts (you may have started it there again). tmux starts the line
through your login shell: bash, zsh, ksh and sh put that bash in their own place, tcsh stays over it as long as the tab.
A shell with no line of its own is never the agent.

An agent that runs through ssh, srun or script has a terminal of its own: the pane's processes show only that program,
also after the agent ended there and left a shell. Whether it is still there, only the agent can say: signed()."""

import re
import shlex

from ..terminals import tmux

ENDED = "hpchub: the agent has ended"  # what only() says when the shell it left is in front
UNSURE = "hpchub: another program is in front"  # and when it can't tell
UNSIGNED = "hpchub: the agent drew no sign"  # when signed() saw none
SHOWN = "hpchub: the cursor shows"  # and when it can't ask for one
UNMOVED = "hpchub: the mark did not move"  # when moved() saw no arrow taken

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
  if (named($6)) self = 1
  if (name ~ /^(node|bun|deno)$/) { if (i <= NF && named($i)) self = 1 }
  else if (shell || name ~ /^(npx|python[0-9.]*)$/) { if (i <= NF && named($i)) live = 1 }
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
  print self ? "live" : live ? "apart" : left ? "ended" : "unsure"
}'''


def _asked(session: str) -> str:
    """The words live (the agent's own process is in front), apart (a program that runs it is: ssh, srun, a script),
    ended or unsure, out of ps's rows for the pane's terminal."""
    agent = re.match(r"hpchub-([a-z]+)-", session)
    wanted = NAMES.get(agent.group(1) if agent else "", NAMES["claude"])
    return (f"p=$(tmux display-message -p -t {shlex.quote(session + ':')} '#{{pane_pid}} #{{pane_tty}}' 2>/dev/null); "
            f"case $(ps -ww -o pid=,ppid=,pgid=,tpgid=,stat=,args= -t \"${{p#*/dev/}}\" 2>/dev/null | "
            f"awk -v pane=\"${{p%% *}}\" -v wanted='{wanted}' '{WHO}') in ")


def only(session: str, line: str, node: str = "", apart: str = ":") -> str:
    """line (keys for the session, without its node) run only while the agent itself is in front in its pane, or a
    program that runs it; then apart, a line that ends well when the agent is there, comes first."""
    return tmux.on(node, f"( {_asked(session)}live) ;; apart) {apart} || exit;; ended) echo '{ENDED}' >&2; exit 98;; "
                         f"*) echo '{UNSURE}' >&2; exit 97;; esac ) && {line}")


# Reads the pane with its colours, then a row "the cursor's row, 1 when the cursor shows". Prints that row turned
# round and, for each reversed stretch in the cursor's row, "=" and the text before it. With such a print in $was: yes
# when Claude has drawn its block again behind a "," typed since. A shell's echo writes a "," too, but no block.
MARKS = r"""
function blocks(row,   text, on, before, codes, n, i, p) {
  while (row != "") {
    if (match(row, /^\033\[[0-9;:]*m/)) {
      codes = substr(row, 3, RLENGTH - 3); row = substr(row, RLENGTH + 1)
      n = split(codes, p, ";"); if (!n) on = 0
      for (i = 1; i <= n; i++) {
        if (p[i] == 38 || p[i] == 48 || p[i] == 58) i += p[i + 1] == 5 ? 2 : 4
        else if (p[i] == 7) on = 1
        else if (p[i] == 27 || p[i] == 0) on = 0
      }
      continue
    }
    if (on && !before) found[++many] = text
    before = on; text = text substr(row, 1, 1); row = substr(row, 2)
  }
  if (on && !before) found[++many] = text  # tmux leaves out blanks that end a row, reversed too
}
{ rows[NR] = $0 }
END {
  split(rows[NR], at, " "); blocks(rows[at[1] + 1])
  if (ENVIRON["was"] == "") {
    print at[2], at[1]
    for (i = 1; i <= many; i++) print "=" found[i]
    exit
  }
  n = split(ENVIRON["was"], was, "\n"); split(was[1], old, " ")
  for (i = 1; i <= many; i++) {
    here = full = 0  # full: a row held text, not only blanks
    for (j = 2; j <= n; j++) { if ("=" found[i] == was[j]) here = 1; if (was[j] ~ /^=.*[^ ]/) full = 1 }
    if (!here && full && found[i] ~ /^ *,$/) yes = 1  # the row was full and low in the pane: a new one moved it up
    for (j = 2; j <= n; j++) if ("=" found[i] == was[j] ",") yes = 1
    if (n < 2 && found[i] ~ /,$/) yes = 1  # it had drawn none: the terminal is not the one in use
    if (old[2] != at[1] && found[i] ~ /(^ *|,)$/) yes = 1  # the row was full: the block is in the next one
  }
  if (yes) print "yes"
}"""


LEFT = "@hpchub_sign"  # the tab's own tmux option while signed()'s "," stands in the box: the marks from before it


def _marks(target: str) -> str:
    return (f"marks() {{ tmux capture-pane -p -e -t {target} ';' display-message -p -t {target} "
            f"'#{{cursor_y}} #{{cursor_flag}}' 2>/dev/null | LC_ALL=C awk '{MARKS}'; }}; ")


def take_back(session: str) -> str:
    """A line that takes back the "," of a command that was cut off (the connection went) before its Backspace. Only
    where it is certain: tmux still has the marks from before it, and before Claude's block stands what stood there
    then and a ",", nothing else. Ends well only when it took one back."""
    target = shlex.quote(session + ":")
    return (f"( old=$(tmux show-options -qv -t {target} {LEFT} 2>/dev/null | base64 -d | tail -n 1); "
            f"case $old in =*) ;; *) exit 1;; esac; "
            f"{_marks(target)}was=; export was; had=$(marks); tmux set-option -u -t {target} {LEFT}; "
            f"case $had in 0*) ;; *) exit 1;; esac; "
            f"[ \"$(printf '%s\\n' \"$had\" | tail -n 1)\" = \"$old,\" ] || exit; "
            f"tmux send-keys -t {target} BSpace && sleep 0.2 )")


def signed(session: str, there: str) -> str:
    """A line that ends well only when Claude itself is at work in the pane: a "," is typed, Claude draws its block (it
    hides the terminal's cursor) behind it, and a Backspace takes it back; then the box is as it was (there: a line that
    ends well then). A "," because no question takes it for an answer, and Space starts Claude's voice input. The
    Backspace goes in any case: in a shell and in Claude it takes back only that ",". Where the terminal's cursor
    shows, a shell may have shown it again, and Claude (with CLAUDE_CODE_ACCESSIBILITY) draws no block: no sign, and no
    key. A "," that a cut-off command left is taken back first, and then the rows are others (take_back)."""
    target = shlex.quote(session + ":")
    keys = f"tmux send-keys -t {target}"
    return (f"( {_marks(target)}was=; export was; "
            f"if {take_back(session)}; then echo '{UNSURE}' >&2; exit 97; fi; "
            f"was=$(marks); case $was in 1*) echo '{SHOWN}' >&2; exit 96;; esac; "
            f"old=$(printf %s \"$was\" | base64 | tr -d '\\n'); {tmux.leave_scroll(target)}"
            f"tmux set-option -t {target} {LEFT} $old ';' send-keys -t {target} -l , || exit; "
            f"n=0; yes=; while [ $n -lt {SIGN_LOOKS} ]; do n=$((n+1)); yes=$(marks); [ \"$yes\" = yes ] && break; "
            f"sleep 0.03; done; {keys} BSpace ';' set-option -u -t {target} {LEFT}; "
            f"[ \"$yes\" = yes ] || {{ echo '{UNSIGNED}' >&2; exit 96; }}; "
            f"n=0; until {there} 2>/dev/null; do n=$((n+1)); [ $n -lt {SIGN_LOOKS} ] || {{ {there}; exit; }}; "
            f"sleep 0.03; done )")


SIGN_LOOKS = 40  # looks for Claude's block, and then for its box as it was, about 1.5 s; it takes about 50 ms


def with_look(session: str, look: str) -> str:
    """look (a line that reads the pane), which also says ENDED on stderr when the agent left only its shell."""
    return f"( {look} || exit; {_asked(session)}ended) echo '{ENDED}' >&2;; esac )"


def ended(said) -> bool:
    """Did with_look's line say that the agent has ended?"""
    return ENDED in (said.stderr or "")


MOVE_LOOKS = 100  # looks for the mark after an arrow, about 4 s


def moved(session: str, there: str, first: bool = False) -> str:
    """The same for a question of Claude's, where a "," draws nothing: a line that ends well only when an arrow moved
    the mark in front of the choices, and another took it back (there: the rows are as they were). Each is seen before
    anything else goes, so none is on its way when the line ends well. first: the first choice is marked. From there Up
    moves nothing, or goes to the last one, so Down goes first; else Up, and where nothing moves a Down after it: in a
    shell that leaves everything as it was."""
    target = shlex.quote(session + ":")
    keys = f"tmux send-keys -t {target}"
    there_, back = ("Down", "Up") if first else ("Up", "Down")
    undo = "" if first else f"{keys} Down; "
    return (f"( mark() {{ tmux capture-pane -p -t {target} 2>/dev/null | grep -n '^ *\u276f' | "
            f"tail -n 1 | cut -d: -f1; }}; "
            f"went() {{ n=0; while [ $n -lt {MOVE_LOOKS} ]; do n=$((n+1)); now=$(mark); "
            f"[ -n \"$now\" ] && [ \"$now\" != \"$at\" ] && return 0; sleep 0.03; done; return 1; }}; "
            f"no() {{ echo '{UNMOVED}' >&2; exit 96; }}; "
            f"home=$(mark); at=$home; [ -n \"$at\" ] || no; {tmux.leave_scroll(target)}{keys} {there_} || exit; "
            f"went || {{ {undo}no; }}; at=$now; {keys} {back}; went && [ $now -eq $home ] || no; "
            f"n=0; until {there} 2>/dev/null; do n=$((n+1)); [ $n -lt {SIGN_LOOKS} ] || {{ {there}; exit; }}; "
            f"sleep 0.03; done )")
