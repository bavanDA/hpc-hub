"""tmux and screen sessions on a cluster. Agent sessions run tmux on the job's node, reached with ssh from
the login node, so they end with the job. Labels and colors live in the session (@hpchub_label,
@hpchub_color)."""

import base64
import re
import secrets
import shlex
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from ..core import applog
from ..core.ssh import SshMaster
from ..core.text import t

SEP = "\x1f"
FIELDS = ["session_name", "session_created", "session_attached", "@hpchub_label", "@hpchub_color",
          "pane_current_command", "session_windows", "pane_current_path", "@hpchub_remote"]
NODE_SSH = "ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR"
NODE_MARK = "@@NODE "
# nodes read at once: one without a kept shell hops from the login node's shell, which runs 4 commands at a time
# (fastshell.SLOTS), so one slot stays free for the rest of the app even when a node takes long to answer
NODE_READS = 3
HIDDEN = "hpchub-work-"  # an install or a sign-in the Tools window shows (agents/work.py), not a terminal of yours
READ_MARK = "@@READ"  # after a node's sessions: the node answered (none listed then means none there)
# -u: without a UTF-8 locale in its environment (the shells kept on the cluster have none when ssh sends no LANG,
# as from Windows) tmux 3.2a prints "_" for the separator and 3.4 the text \037, and nothing reads as a session
_LS = f"tmux -u list-sessions -F {shlex.quote(SEP.join('#{' + f + '}' for f in FIELDS))}"
# hh_mine: your programs here, each as "number terminal state name"; from /proc where ps doesn't know these options
# (busybox), and then no terminal is told. hh_servers: the numbers of your tmux servers (a client has a terminal, or
# says it is one); by the names in /proc where there is one, as the list looks often and ps took 40 ms.
# hh_others: those that may hold the app's sessions, so not one on a socket of your own (-L, -S)
SERVERS = ('hh_mine() { hh_ps=$(ps -u "$(id -u)" -o pid= -o tty= -o stat= -o comm= 2>/dev/null) && [ -n "$hh_ps" ] || '
           'hh_ps=$(cat /proc/[0-9]*/status 2>/dev/null | awk -v u="$(id -u)" '
           "'/^Name:/ {n = $2 \" \" $3} /^State:/ {s = $2} /^Pid:/ {p = $2} "
           "/^Uid:/ && $3 == u {print p, \"?\", s, n}'); "
           "[ -n \"$hh_ps\" ] && printf '%s\\n' \"$hh_ps\"; }; "
           "hh_servers() { if [ -r /proc/self/comm ]; then "
           "hh_m=$(grep -lsx -e tmux -e 'tmux: server' /proc/[0-9]*/comm); [ $? -ne 126 ] || return 1; "
           '[ -n "$hh_m" ] || return 0; cat ${hh_m//comm/status} 2>/dev/null | awk -v u="$(id -u)" '
           "'/^State:/ {s = $2} /^Pid:/ {p = $2} /^Uid:/ && $3 == u && s !~ /^Z/ {print p}'; return 0; fi; "
           'hh_m=$(hh_mine) || return 1; printf \'%s\\n\' "$hh_m" | '
           "awk '$2 ~ /^[?-]/ && $3 !~ /^Z/ && "
           "(($4 ~ /^(.*\\/)?tmux$/ && $5 == \"\") || ($4 == \"tmux:\" && $5 == \"server\")) {print $1}'; }; "
           'hh_others() { hh_s=$(hh_servers) || return 1; for hh_o in $hh_s; do '
           'hh_a=$({ tr "\\0" " " <"/proc/$hh_o/cmdline" || ps -ww -p "$hh_o" -o args=; } 2>/dev/null); '
           'hh_re=" -[2CDhlNquUvV]*[LS]"; [[ ${hh_a%% new*} =~ $hh_re ]] || echo "$hh_o"; done; return 0; }; '
           # hh_env PID: where that server has its socket, and the libraries it needs
           'hh_env() { [ -r "/proc/$1/environ" ] || return 1; unset TMUX_TMPDIR; while IFS= read -r -d "" hh_v; do '
           'case $hh_v in TMUX_TMPDIR=*|LD_LIBRARY_PATH=*) export "$hh_v";; esac; done '
           '<"/proc/$1/environ"; } 2>/dev/null; '
           # hh_quick: what tmux says, with 2 s to answer: 124 or more when it hangs. Read up to a last line of its own,
           # not to the end: a server that hangs holds the client's output open after that was killed
           'hh_quick() { { if command -v timeout >/dev/null 2>&1; then timeout -s KILL 2 tmux "$@"; else '
           'tmux "$@" & hh_b=$!; ( sleep 2; kill -KILL $hh_b ) >/dev/null 2>&1 & hh_k=$!; '
           'wait $hh_b; hh_r=$?; kill $hh_k; ( exit $hh_r ); fi 2>&1 </dev/null 3>&-; printf "\\nhh_end %s\\n" $?; '
           "} 2>/dev/null | awk '$1 == \"hh_end\" {exit $2} {print}'; }; ")
# A shell HPC Hub's commands run in may not have the tmux your terminals started with (one in ~/.local/bin or from a
# module, on the PATH of some shells only). Then the one your running server was started from (hh_far: tmux then asks
# that server, wherever its socket is), else the usual places
FIND = SERVERS + ('hh_far=; command -v tmux >/dev/null 2>&1 || { for hh_p in $(hh_servers); do '
                  'hh_x=$(readlink "/proc/$hh_p/exe" 2>/dev/null); [ "${hh_x##*/}" = tmux ] && [ -x "$hh_x" ] && '
                  '{ PATH=$PATH:${hh_x%/*}; hh_env "$hh_p"; hh_far=1; break; }; done; '
                  'command -v tmux >/dev/null 2>&1 || '
                  'for hh_d in "$HOME/.local/bin" "$HOME/bin" /usr/local/bin /opt/homebrew/bin /opt/local/bin; do '
                  '[ -x "$hh_d/tmux" ] && { PATH=$PATH:$hh_d; break; }; done; }; ')


def found(line: str) -> str:
    """A line that uses tmux, with FIND before it; any other as it is."""
    return FIND + line if "tmux" in line else line


# hh_none TEXT: tmux's words for "no server at its usual place" (3.x, 2.x, 1.x). Not for one it may not reach, nor the
# loader's "No such file" for a library tmux needs
NONE = ('hh_none() { case $1 in *"ermission denied"*) return 1;; *"no server running"*|*"failed to connect to server"*|'
        '*"error connecting to "*"(No such file or directory)"*|*"error connecting to "*"(Connection refused)"*|'
        '*"no sessions"*|*"no current session"*) return 0;; esac; return 1; }; ')
# The sessions here; fails when they couldn't be read, so one that isn't listed may still run: also where no server
# answers but one runs (its socket was cleaned out of /tmp), unless that one says, at a place of its own, that it has
# none of the app's sessions. It says its number too: another's means a newer server took its place. Where one answers,
# the kernel's list says first, in 3 ms, whether there is another socket of yours for tmux, also one that was removed
_LOOK = (FIND + NONE + "hh_look() { hh_u=; if command -v tmux >/dev/null 2>&1; then "
         f'if [ -n "$hh_far" ]; then hh_e=$(hh_quick {_LS[5:]}) && printf "%s\\n" "$hh_e"; '
         f'else {{ hh_e=$({_LS} 2>&1 >&3); }} 3>&1; fi; if [ $? -eq 0 ]; then '
         '[ "$(grep -c " 00010000 .*/tmux-$UID/" /proc/net/unix 2>/dev/null)" != 1 ] || return 0; '
         'hh_u=$(hh_quick list-sessions -F "#{pid}") || return 1; hh_u=${hh_u%%[[:space:]]*}; '
         'else hh_none "$hh_e" || return 1; fi; fi; '
         'hh_e=$(hh_others) || return 1; hh_t=$SECONDS; for hh_o in $hh_e; do '
         '[ "$hh_o" != "$hh_u" ] || continue; [ $((SECONDS - hh_t)) -lt 4 ] || return 1; '
         '( hh_env "$hh_o" && hh_n=$(hh_quick list-sessions -F "#{pid} #{session_name}") && '
         'case "$hh_n" in "$hh_o "*|" "*|"") ;; *) false;; esac && '
         'case "$hh_n" in *" hpchub-"*) false;; esac ) || return 1; done; return 0; }; ')
UNREAD = "TMUX_UNREAD"
JOBS_FAILED = "JOB_LIST_FAILED"  # squeue didn't answer (Slurm busy): not "no jobs", or every node's tab is gone
# First line: the host, then home as $HOME has it and as the disk does (tmux gives a pane's folder the disk's way,
# /mmfs1/home/... where $HOME says /home/...), so a session's folder can read ~/...
LIST = ("printf '%s\\037%s\\037%s\\n' \"$(hostname)\" \"$HOME\" \"$(cd && pwd -P)\"; "
        "command -v tmux >/dev/null && echo TMUX_OK; "
        f"{_LOOK}hh_look || echo {UNREAD}; "
        "echo SCREEN_LIST; screen -ls 2>/dev/null; "
        f'echo JOB_LIST; squeue -h -u "$USER" -t RUNNING -o "%i %N" 2>/dev/null || echo {JOBS_FAILED}; '
        'echo NODE_LIST; squeue -h -u "$USER" -t RUNNING -o "%j %N" 2>/dev/null | '
        "awk '$1 ~ /^hpc-hub/ {print $NF}' | xargs -r -n1 scontrol show hostnames 2>/dev/null | sort -u")
# (blank lines before a session are read from the first one on, once)
SCREEN_RE = re.compile(r"(?:\A|(?<!\s)[^\S\n]*\n)\s+(\d+)\.(\S+)\s+\((?:\d.*?\)\s+\()?(Attached|Detached)\)")
AGENT_COLORS = {"claude": "#d97757", "codex": "#10a37f", "agy": "#4285f4", "cursor": "#8b8b8b",
                "ask": "#9141ac", "vscode": "#3584e4"}


AGENT_TAB = re.compile(r"^hpchub-(?!term-)[a-z0-9]+-(\d+)-[0-9a-z]+$")  # an agent's or Ask all's: names its job


def stamp(fmt: str = "%H%M%S") -> str:
    """The end of a new tab's tmux name: when it started, and 4 random hex digits, as tmux's create-or-attach would
    attach a second tab started in the same second to the first one's shell."""
    return time.strftime(fmt) + secrets.token_hex(2)


@dataclass
class Session:
    name: str
    kind: str = "tmux"  # tmux or screen
    created: int = 0
    attached: int = 0
    label: str = ""
    color: str = ""
    command: str = ""
    windows: int = 1
    path: str = ""
    remote: str = ""  # remote control link, or "code:XXXX-XXXX" (ChatGPT pairing), found in its output
    node: str = ""  # compute node its tmux runs on; "" = the login node

    @property
    def title(self) -> str:
        return self.label or self.name

    @property
    def agent(self) -> str:
        """claude / codex / agy / term / "" from our hpchub-<kind>-... names."""
        m = re.match(r"hpchub-([a-z]+)-", self.name)
        return m.group(1) if m else ""

    @property
    def job(self) -> str:
        """Slurm job the agent runs in, from hpchub-<agent>-<job>-<tag>; a plain terminal (hpchub-term-<date>-<time>)
        runs in none (as the app's nodeJob.ts AGENT_TAB)."""
        m = AGENT_TAB.match(self.name)
        return m.group(1) if m else ""


@dataclass
class Listing:
    host: str
    has_tmux: bool
    sessions: list[Session]
    nodes: dict[str, str] | None = None  # running job id -> node; None if squeue gave nothing
    homes: list[str] = field(default_factory=list)  # your home folder, as $HOME and as on disk
    # where the sessions were read: "" the login node, then compute nodes. A session on a node not here may still be
    # running: that node didn't answer (busy, a slow ssh hop) or wasn't asked (squeue didn't answer). 2026-11-23: a
    # tab said "This session has ended" while its session on the node ran on.
    read: list[str] = field(default_factory=list)


def _session(line: str, node: str = "") -> Session:
    p = (line.split(SEP) + [""] * len(FIELDS))[:len(FIELDS)]
    return Session(p[0], "tmux", _int(p[1]), _int(p[2]), p[3], p[4], p[5], _int(p[6]) or 1, p[7], p[8], node)


def parse(text: str) -> Listing:
    text = text.replace("\\037", SEP)  # tmux 3.4 prints the separator as the text \037
    text, _, node_part = text.partition("NODE_LIST\n")
    lines = text.splitlines()
    first = lines[0].split(SEP) if lines else [""]
    host = first[0].strip()
    homes = list(dict.fromkeys(h.strip() for h in first[1:] if h.strip()))
    has_tmux = "TMUX_OK" in lines[:3]
    out: list[Session] = []
    in_screen = False
    for line in lines[1:]:
        if line == "SCREEN_LIST":
            in_screen = True
            continue
        if not in_screen and SEP in line:
            out.append(_session(line))
    read = [""] if host and UNREAD not in text.partition("SCREEN_LIST")[0].splitlines() else []
    node = ""
    for line in node_part.splitlines():
        if line.startswith(NODE_MARK):
            node = line[len(NODE_MARK):].strip()
        elif node and line.strip() == READ_MARK:
            read.append(node)
        elif node and SEP in line:
            out.append(_session(line, node))
    text, found, job_part = text.partition("JOB_LIST\n")
    found = found and JOBS_FAILED not in job_part.splitlines()
    nodes = dict(line.split()[:2] for line in job_part.splitlines() if len(line.split()) >= 2) if found else None
    screen_part = text.split("SCREEN_LIST", 1)[1] if "SCREEN_LIST" in text else ""
    for m in SCREEN_RE.finditer(screen_part):
        out.append(Session(f"{m.group(1)}.{m.group(2)}", "screen", attached=int(m.group(3) == "Attached"),
                           label=m.group(2)))
    out = [s for s in out if not s.name.startswith(HIDDEN)]
    out.sort(key=lambda s: (s.kind != "tmux", -s.created, s.name))
    return Listing(host, has_tmux, out, nodes, homes, read)


def _int(v: str) -> int:
    try:
        return int(v)
    except ValueError:  # quiet: no number in that field (tmux left it empty): counted as 0
        return 0


def _t(name: str) -> str:
    return shlex.quote(f"={name}")  # exact name, no prefix matching


def _opt(name: str) -> str:
    return shlex.quote(f"={name}:")  # set-option wants a pane-style target


def _mouse(name: str) -> str:
    """For the app's own sessions: with tmux's mouse off the wheel sends arrow keys, which an agent's input box takes
    as going through its history; and clearing the screen no longer copies it into the history (tmux 3.3 and later),
    so an agent's redraw doesn't leave its answer there twice. Only that session changes, never your own settings."""
    if not name.startswith("hpchub-"):
        return ""
    # tmux 3.3 and later: an agent's redraw (it clears the screen) doesn't copy the old screen into the history
    return (f"tmux set-option -t {_opt(name)} mouse on 2>/dev/null; "
            f"tmux set-option -w -t {_opt(name)} scroll-on-clear off 2>/dev/null; ")


def on(node: str, line: str, tty: bool = False) -> str:
    """Run line on a compute node (ssh from the login node), or right here when node is ""."""
    if not node:
        return line
    return f"{NODE_SSH}{' -t' if tty else ''} {shlex.quote(node)} {shlex.quote(line)}"


def read_on(ssh: SshMaster, node: str, line: str, timeout: float = 20):
    """A read-only line on node ("": the login node). On a node, through the shell kept open there: about 15 ms on
    Wulver, where an ssh hop from the login node for each took about 0.5 s (the Chat view reads the screen every
    1.5 s). The hop when no shell is kept there; a read may run twice, so that fallback is safe."""
    line = found(line)
    if node:
        res = ssh.run_on_host(node, line, timeout)
        if res is not None:
            return res
    return ssh.on_login(on(node, line), timeout=timeout)


def runs(ssh: SshMaster, session: str, node: str = "") -> bool:
    """Whether this session is there on node, so that opening it again only attaches to it."""
    there = f"tmux has-session -t {shlex.quote('=' + session)} 2>/dev/null && echo here; true"
    res = read_on(ssh, node, there)
    if res.returncode:  # not known: never "no", or a tab that runs would lose what it has
        raise RuntimeError(res.stderr.strip() or t("backend.terminals.tmuxFailed"))
    return "here" in res.stdout.split()


def folder_of(ssh: SshMaster, session: str, node: str = "") -> str:
    """The folder a session's program works in; "" when it can't be told."""
    pane = shlex.quote("=" + session + ":")
    res = read_on(ssh, node, f"tmux display -p -t {pane} '#{{pane_current_path}}' 2>/dev/null")
    said = res.stdout.strip()
    return said if res.returncode == 0 and said.startswith("/") else ""


HISTORY_LIMIT = 50_000  # lines an app session keeps; tmux's default is 2000
PLACEHOLDER = "sleep 300"  # holds a session open for a moment while its real pane is made


def new_session(name: str, command: str, cwd: str = "") -> str:
    """Start a detached session. tmux fixes a pane's history limit when the pane is made, so an app session (hpchub-) is
    born with a placeholder pane, gets the higher limit on the session alone, and its real pane is split off that. If
    the split fails the placeholder turns into the real pane instead, with tmux's default limit. Shell line."""
    c = f" -c {shlex.quote(cwd)}" if cwd else ""
    cmd = f" {shlex.quote(command)}" if command else ""
    if not name.startswith("hpchub-"):
        return f"tmux new-session -d -s {shlex.quote(name)}{c}{cmd}"
    t = _opt(name)
    return (f"tmux new-session -d -s {shlex.quote(name)}{c} {shlex.quote(PLACEHOLDER)} && "
            f"{{ tmux set-option -t {t} history-limit {HISTORY_LIMIT} 2>/dev/null; "
            f"if tmux split-window -t {t}{c}{cmd} 2>/dev/null; then tmux kill-pane -a -t {t}; "
            f"else tmux respawn-pane -k -t {t}{c}{cmd}; fi; }}")


def create(name: str, command: str, label: str = "", color: str = "", cwd: str = "") -> str:
    """Start a detached session unless it exists, then tag it. Shell line."""
    new = new_session(name, command, cwd)
    tags = "".join(f" && tmux set-option -t {_opt(name)} {opt} {shlex.quote(val)}"
                   for opt, val in (("@hpchub_label", label), ("@hpchub_color", color)) if val)
    return f"tmux has-session -t {_t(name)} 2>/dev/null || {{ {new}{tags}; }}"


def open_line(name: str, command: str, label: str = "", color: str = "", cwd: str = "", node: str = "") -> str:
    """Create (if needed) and attach, on node if given. Without tmux, just run the command: it ends with its tab, and
    RAW names it with its process, so Stop can end it too."""
    fallback = f"export {RAW}={shlex.quote(name)}.$$; " + (f"exec {command}" if command else "exec bash -l")
    line = (f"if command -v tmux >/dev/null 2>&1; then {create(name, command, label, color, cwd)} && "
            f"{{ {_mouse(name)}exec tmux attach-session -t {_t(name)}; }}; else {fallback}; fi")
    return f"exec {on(node, line, tty=True)}" if node else line


RAW = "HPCHUB_SESSION"

GONE = "This terminal has ended: its compute node's time ran out, or it was closed. Start a new one in Terminals."


def attach(s: Session) -> str:
    if s.kind == "screen":
        return f"exec screen -x {shlex.quote(s.name)}"
    # without the check tmux only says "no sessions" and the tab closes
    line = (f"{FIND}tmux has-session -t {_t(s.name)} 2>/dev/null || {{ echo {shlex.quote(GONE)}; exit 1; }}; "
            f"{_mouse(s.name)}exec tmux attach-session -t {_t(s.name)}")
    return f"exec {on(s.node, line, tty=True)}" if s.node else line


def set_label(s: Session, label: str) -> str:
    if s.kind == "screen":
        return f"screen -S {shlex.quote(s.name)} -X sessionname {shlex.quote(re.sub(r'[^\w.-]+', '-', label))}"
    return on(s.node, f"tmux set-option -t {_opt(s.name)} @hpchub_label {shlex.quote(label)}")


SAID = "hpchub-stop "  # then one of these words, and the computer's name
KILLED, NOT_THERE, RUNS, LEFT, DENIED, UNSURE = "killed", "gone", "runs", "left", "denied", "unsure"
# Looks again after the kill instead of trusting its words, which differ by version: only a session that isn't there
# any more has ended. $1: its name. hh_ask answers 0: not on that server (any more), 2: no server;
# else it says what is wrong and ends
_STOP = "hh_had=$(command -v tmux); " + FIND + NONE + r"""
hh_say() { echo "hpchub-stop $1 $(hostname)"; exit 0; }
hh_ask() {
  command -v tmux >/dev/null 2>&1 || return 2
  hh_quick kill-session -t "=$1" >/dev/null 2>&1; hh_r=$?
  [ $hh_r -lt 124 ] || hh_say unsure
  [ $hh_r -ne 0 ] || hh_did=killed
  for hh_i in 1 2 3; do
    hh_l=$(hh_quick list-sessions -F '#{session_name}'); hh_r=$?
    [ $hh_r -lt 124 ] || hh_say unsure
    if [ $hh_r -eq 0 ]; then
      printf '%s\n' "$hh_l" | grep -qxF -e "$1" || return 0
      hh_say runs
    fi
    if hh_none "$hh_l"; then [ $hh_did = killed ] && return 0; return 2; fi
    case $hh_l in *"ermission denied"*|*"not permitted"*|*"access not allowed"*) hh_say denied;; esac
    sleep 0.2  # its last session ended, and the server is on its way out
  done
  hh_say unsure
}
hh_did=gone
hh_ask "$1" && [ $hh_did = killed ] && hh_say killed
# not at the usual place: a server whose socket is elsewhere, or was cleaned out of /tmp, may still have it. There a
# newer server may answer in its place, which its number tells
hh_all=$(hh_others) || hh_say unsure
for hh_p in $hh_all; do
  hh_was=$( hh_env "$hh_p" || hh_say unsure
    hh_u=$(hh_quick list-sessions -F '#{pid}') || hh_say unsure
    [ -z "$hh_u" ] || [ "${hh_u%%[[:space:]]*}" = "$hh_p" ] || hh_say unsure
    hh_ask "$1" && hh_say $hh_did; hh_say unsure )
  case $hh_was in *" gone "*) ;; *) echo "$hh_was"; exit 0;; esac
done
# Started where there was no tmux (open_line): the tab's shell W has the mark NAME.W, and so has all it starts. Of the
# tab is only W itself and what is still in W's session: a server that made its own is not, and while anyone is in it
# the number is no other session's.
case $1 in hpchub-*) ;; *) hh_say gone;; esac
if [ ! -r /proc/self/environ ]; then  # it can't be looked for: gone only where the tab had tmux
  [ -n "$hh_had" ] || hh_say unsure
  hh_say gone
fi
# What a program still has of the terminal: "in" it reads from it, "out" it only writes to it, "pipe" it reads from
# another program, "none" as nohup leaves it, "?" not told
hh_io() {
  hh_0=$(readlink "/proc/$1/fd/0" 2>/dev/null) || { [ -r "/proc/$1/fd" ] && echo none || echo "?"; return; }
  case $hh_0 in /dev/pts/*|/dev/tty*) echo in; return;; esac
  case "$(readlink "/proc/$1/fd/1" "/proc/$1/fd/2" 2>/dev/null)" in */dev/pts/*|*/dev/tty*) echo out; return;; esac
  case $hh_0 in pipe:*|socket:*) echo pipe;; *) echo none;; esac
}
hh_tab() {  # for each of the tab: its number, W, its group, the group in front ("-1": the terminal is gone), hh_io
  hh_f=$(hh_mine | awk '$3 !~ /^Z/ {print "/proc/" $1 "/environ"}')
  for hh_f in $(grep -lszF -e "HPCHUB_SESSION=$1." $hh_f /dev/null); do
    hh_p=${hh_f#/proc/}; hh_p=${hh_p%/environ}
    hh_w=$( { tr '\0' '\n' <"$hh_f" | sed -n 's/^HPCHUB_SESSION=//p' | head -n 1; } 2>/dev/null )
    case $hh_w in "$1".*) hh_w=${hh_w#"$1".};; *) continue;; esac
    case $hh_w in ''|*[!0-9]*) continue;; esac
    hh_st=$(cat "/proc/$hh_p/stat" 2>/dev/null)
    echo "${hh_st##*) }" | { read -r _ _ hh_g hh_sid _ hh_front _
      if [ "$hh_p" = "$hh_w" ] || [ "$hh_sid" = "$hh_w" ]; then
        echo "$hh_p $hh_w $hh_g $hh_front $(hh_io "$hh_p")"
      fi; }
  done
}
# Who has to end: W, and of the group that was in front its leader and all that may still be of the tab. A job a script
# or an agent started with nohup is in that group too, and is yours to keep: it has nothing of the terminal. Where the
# tab was closed first, nobody can say any more which group was in front. The rest of the tab goes by the same rule.
hh_left() {
  if [ -n "$hh_front1" ]; then
    # also one that isn't yours to ask (sudo). A program's own name may hold a newline: its number is on the first line
    for hh_p in $(cat /proc/[0-9]*/stat 2>/dev/null | awk -v w="$hh_w1" -v g="$hh_front1" '/^[0-9]+ \(/ { p = $1 }
        { sub(/^.*[)] /, "") } $1 !~ /^[ZX]/ && $3 == g && $4 == w && p != w {print p}'); do
      [ "$hh_p" = "$hh_front1" ] || [ "$(hh_io "$hh_p")" != none ] && echo "$hh_p"
    done
  fi
  hh_tab "$1" | awk -v g="$hh_front1" '$1 == $2 || ($5 != "none" && $3 != g) {print $1}'
}
# One look can miss a program that just starts its successor and ends: only two empty ones in a row say none is left
hh_any() { hh_l=$(hh_left "$1"); [ -n "$hh_l" ] || hh_l=$(hh_left "$1"); [ -n "$hh_l" ]; }
hh_first=$(hh_tab "$1" | awk '$1 == $2 && $4 > 0 {print $2, $4; exit}')
hh_w1=${hh_first% *}; hh_front1=${hh_first#* }
[ -n "$hh_first" ] || hh_any "$1" || hh_say gone  # an open tab's shell was just found: no need to look again
hh_p=$(hh_tab "$1" | awk '$1 == $2 {print $1}'); [ -z "$hh_p" ] || kill -HUP $hh_p 2>/dev/null
SECONDS=0; hh_asked=
while :; do
  sleep 0.2
  hh_any "$1" || hh_say killed
  if [ -n "$hh_front1" ] && [ -z "$hh_asked" ] && [ $SECONDS -ge 2 ]; then
    # an agent that takes no notice of a closed terminal. Only what surely used it: any other is told, not ended
    hh_asked=1; hh_p=$(hh_tab "$1" | awk -v g="$hh_front1" '$3 == g && ($5 == "in" || ($1 == g && $5 == "out")) {
      print $1}')
    [ -z "$hh_p" ] || kill -TERM $hh_p 2>/dev/null
  elif [ $SECONDS -ge 10 ] || { [ $SECONDS -ge 5 ] &&
      # a look takes long on a busy computer: when all it saw has ended by now, look again instead of telling it
      cat $(printf '/proc/%s/stat ' $hh_l) 2>/dev/null | grep -q ') [^ZX] '; }; then break; fi
done
hh_names=$(for hh_p in $(printf '%s\n' "$hh_l" | head -n 3); do  # a program can give itself any name
  hh_n=$(LC_ALL=C tr -cd '[:print:]' <"/proc/$hh_p/comm" 2>/dev/null) && [ -n "${hh_n// /}" ] && printf ', %s (%s)' \
    "$hh_n" "$hh_p"; done)
echo "hpchub-stop left $(hostname) ${hh_names#, }"
"""
# A screen session's name starts with its process: that one is looked at, whatever screen says and wherever it is
_STOP_SCREEN = r"""
hh_say() { echo "hpchub-stop $1 $(hostname)"; exit 0; }
hh_runs() {  # yours, by who started it: screen may be installed to run as root
  hh_l=$(ps -p "${1%%.*}" -o ruid= -o stat= -o comm= 2>/dev/null) && [ -n "$hh_l" ] ||
    hh_l=$(awk '/^Name:/ {n = $2} /^State:/ {s = $2} /^Uid:/ {print $2, s, n}' "/proc/${1%%.*}/status" 2>/dev/null)
  echo "$hh_l" | awk -v u="$(id -u)" '$1 == u && $2 !~ /^Z/ && tolower($3) ~ /screen/ {y = 1} END {exit !y}'
}
ps -p $$ >/dev/null 2>&1 || [ -r "/proc/$$/status" ] || hh_say unsure
hh_runs "$1" || hh_say gone
command -v screen >/dev/null 2>&1 || hh_say unsure
screen -S "${1%%.*}." -X quit >/dev/null 2>&1
for hh_i in 1 2 3 4 5 6 7 8 9 10; do hh_runs "$1" || hh_say killed; sleep 0.2; done
hh_say runs
"""


def kill(s: Session) -> str:
    """Ends the session, and says on its last line what became of it (SAID): one that had ended already is no error."""
    # its own shell with nothing on stdin: the line itself may come on stdin
    script = _STOP_SCREEN if s.kind == "screen" else _STOP
    return on("" if s.kind == "screen" else s.node, f"( set -- {shlex.quote(s.name)}; {script}) </dev/null")


# a cluster that lets you onto a node only while a job of yours runs there; not a key that isn't taken
NO_JOB = re.compile(r"access denied|no active jobs", re.I)
JOBS = ('hh_j=$(squeue -h -u "$USER" -t RUNNING,SUSPENDED,COMPLETING -o "%A %i %N") && echo JOBS_READ && '
        'printf \'%s\\n\' "$hh_j" | while read -r a i n; do echo "$a $i" $(scontrol show hostnames "$n"); done')


def job_over(ssh: SshMaster, s: Session) -> bool:
    """Whether the job s ran in has ended, or no job of yours is on its node any more. False when that isn't known."""
    try:
        res = ssh.on_login(JOBS, timeout=10)
    except (subprocess.SubprocessError, OSError):  # quiet: not known, and the caller says so
        return False
    mark, *rows = res.stdout.splitlines() or [""]
    if mark != "JOBS_READ" or res.stderr.strip():  # it said something: the list may not be all
        return False
    jobs = [r.split() for r in rows if r.strip()]
    if any(len(j) < 3 for j in jobs):  # a job whose nodes weren't told
        return False
    return not any(s.node in j[2:] or (s.job and s.job in j[:2]) for j in jobs)


def stop(ssh: SshMaster, s: Session, ran_on: str = "") -> str:
    """End the session; one that is gone already is fine. RuntimeError, in the app's words, when it still runs or that
    can't be told. ran_on: the login node it was last listed on, as signing in again may reach another one.
    Answers what to say about one that has ended, "" for nothing."""
    place = ("" if s.kind == "screen" else s.node) or t("backend.terminals.theLoginNode")
    try:
        res = _run(ssh, kill(s), again=True)
    except (subprocess.SubprocessError, OSError) as e:
        applog.note(f"terminals: {s.name} couldn't be stopped: {type(e).__name__}: {e}")
        raise RuntimeError(t("backend.terminals.stopNoAnswer", place=place)) from e
    said = [x[len(SAID):].split() for x in res.stdout.splitlines() if x.startswith(SAID)]
    word, host = (said[-1] + ["", ""])[:2] if said else ("", "")
    if word == KILLED:
        return ""
    if word == NOT_THERE:
        if ran_on and host and ran_on != host:
            raise RuntimeError(t("backend.terminals.stopElsewhere", host=ran_on, here=host))
        return ""
    refused = not word and re.search(r"denied|not permitted", res.stderr)
    if refused and s.node and s.kind == "tmux" and NO_JOB.search(res.stderr) and job_over(ssh, s):
        return t("backend.terminals.stopJobOver", place=place)
    applog.note(f"terminals: {s.name} wasn't stopped ({word or f'exit code {res.returncode}'}): "
                f"{res.stderr.strip()[:300]}")
    if word == RUNS:
        raise RuntimeError(t("backend.terminals.stopStillRuns", place=place))
    if word == LEFT:
        programs = "".join(c for c in " ".join(said[-1][2:]) if c.isprintable())[:120]
        if not programs:
            raise RuntimeError(t("backend.terminals.stopLeftUnnamed", place=place))
        raise RuntimeError(t("backend.terminals.stopLeft", place=place, programs=programs))
    if word == DENIED or refused:
        raise RuntimeError(t("backend.terminals.stopNotAllowed", place=place))
    raise RuntimeError(t("backend.terminals.stopUnsure" if word else "backend.terminals.stopNoAnswer", place=place))


SEND_MAX = 200_000  # characters pasted into a session at once


def leave_scroll(target: str) -> str:
    """Put before keys for a program: scrolled up, tmux takes them as its own scrolling keys. Enter was swallowed, so
    a message stayed in the box unsent, and clearing the box failed with "not in a mode" (2026-12-12 report). target
    is quoted. copy-mode -q is tmux 3.2 and later; before it, cancel, an error when not scrolled up.
    Never fails itself: what comes after says when the session is gone."""
    return f"{{ tmux copy-mode -q -t {target} || tmux send-keys -X -t {target} cancel || :; }} 2>/dev/null && "


def send_text(name: str, text: str, node: str = "", enter: bool = True) -> str:
    """Paste text into a session as one bracketed paste (several lines arrive as one message to an agent),
    then press Enter. Through a tmux buffer, so quoting and newlines survive."""
    if len(text) > SEND_MAX:
        raise ValueError(t("backend.terminals.tooMuchText"))
    buf = "hpchub-send-" + secrets.token_hex(3)
    data = base64.b64encode(text.encode()).decode()
    line = (f"{leave_scroll(_opt(name))}printf %s {data} | base64 -d | tmux load-buffer -b {buf} - && "
            f"tmux paste-buffer -p -d -b {buf} -t {_opt(name)}")
    if enter:
        line += f" && tmux send-keys -t {_opt(name)} Enter"
    return on(node, line)


def text_at_once(name: str, text: str) -> tuple[str, str, str]:
    """(line, buffer, commands) for the same, in two steps: line puts the text into a buffer of tmux's; commands, for
    one call of tmux, paste it and press Enter, so nothing but that call comes after a look at the pane."""
    if len(text) > SEND_MAX:
        raise ValueError(t("backend.terminals.tooMuchText"))
    buf, target = "hpchub-send-" + secrets.token_hex(3), _opt(name)
    data = base64.b64encode(text.encode()).decode()
    return (f"{leave_scroll(target)}printf %s {data} | base64 -d | tmux load-buffer -b {buf} -", buf,
            f"paste-buffer -p -d -b {buf} -t {target} ; send-keys -t {target} Enter")


def save_buffer(node: str) -> str:
    return on(node, "tmux save-buffer - 2>/dev/null")


def _on_node(ssh: SshMaster, node: str) -> str:
    line = f"{_LOOK}hh_look && echo {READ_MARK}"  # printed on the node, so only when it was reached and tmux answered
    try:
        res = ssh.run_on_host(node, line) or ssh.on_login(on(node, line), timeout=20)
    except subprocess.TimeoutExpired:
        # quiet: a busy node didn't answer in time; left out of Listing.read, so its tabs stay as they were and the
        # rest still lists (2026-12-21 report: the whole sidebar showed the timeout)
        return f"{NODE_MARK}{node}\n"
    return f"{NODE_MARK}{node}\n{res.stdout}"


def list_sessions(ssh: SshMaster, *also: str) -> Listing:
    """Sessions on the login node and on the nodes of our own jobs; also: other nodes to look at (the one in use, a
    tab's). Listing.read says which places answered."""
    text, _, nodes = ssh.on_login(LIST, timeout=30).stdout.partition("NODE_LIST\n")
    places = sorted({*nodes.split(), *also} - {""})
    # the nodes all at once (each has its own shell, or hops from the login node's), so a listing takes about two
    # trips to the cluster, not one more for each node; map keeps them in order
    with ThreadPoolExecutor(max_workers=max(1, min(len(places), NODE_READS))) as pool:
        found = list(pool.map(lambda n: _on_node(ssh, n), places))
    # the mark always: with no answer from the login node, the nodes' part mustn't read as the login node's
    return parse(text + "NODE_LIST\n" + "".join(found))


def _on_which(line: str) -> tuple[str, str]:
    """(node, its own line) for a line on() made for a node; ("", line) for any other."""
    if not line.startswith(NODE_SSH + " "):
        return "", line
    try:
        words = shlex.split(line[len(NODE_SSH) + 1:])
    except ValueError:  # quiet: not a line HPC Hub wrote (unbalanced quotes): the line as it is
        return "", line
    return (words[0], words[1]) if len(words) == 2 and not words[0].startswith("-") else ("", line)


def _run(ssh: SshMaster, line: str, again: bool = False) -> subprocess.CompletedProcess:
    """again: it may run twice, so where the shell kept on the node broke, the hop from the login node tries it too."""
    node, there = _on_which(line)
    res = ssh.once_on_host(node, there, 30) if node else None
    if res is None or (again and res.returncode == 255):
        # the line on stdin (it may hold what you type to an agent), never in a command line there
        hop = f"{NODE_SSH} {shlex.quote(node)} bash -s" if node else "bash -s"
        res = ssh.fed(hop, (there if node else line) + "\n", timeout=30)
    return res


NO_TMUX = re.compile(r"\btmux: (?:command )?not found")
ENDED = re.compile(r"can't find (?:session|window|pane)|no such session|session not found|no server running|"
                   r"no current session|error connecting to .*\(No such file or directory\)|"
                   r"failed to connect to server(?!.*denied)|No screen session found")


def run(ssh: SshMaster, line: str) -> None:
    """The line itself says which node. Keys for a node go through the shell kept there (as read_on), so a press in
    the Chat view skips the ssh hop from the login node (about 0.5 s on Wulver); never twice, though."""
    node, there = _on_which(line)
    res = _run(ssh, on(node, FIND + there))
    if res.returncode == 0:
        return
    why = res.stderr.strip()
    said = why or res.stdout.strip()  # screen says it on stdout
    if "hpchub: " not in why:  # else it is a guarded line's own word (chat_ask.press reads it)
        if NO_TMUX.search(why):
            raise RuntimeError(t("backend.terminals.noTmux"))
        if ENDED.search(said):
            raise RuntimeError(t("backend.terminals.sessionEnded"))
    raise RuntimeError(why or t("backend.terminals.tmuxFailed"))
