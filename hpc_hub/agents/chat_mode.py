"""Claude's permission mode: which one its screen names, and whether Shift+Tab can lead through Bypass.

Shift+Tab goes ask, edits, plan, then bypass where Claude was started with it, then auto where it is there
(code.claude.com/docs/en/permission-modes). In Bypass Claude asks nothing, so the Chat view never presses a key that
could lead there: it looks first how the Claude in the pane was started."""

import re
import shlex
import subprocess

from ..core.ssh import SshMaster
from ..terminals import tmux

ORDER = ("ask", "edits", "plan", "bypass", "auto")  # Shift+Tab's; plan, bypass and auto only where Claude has them
NAMES = {"manual mode": "ask", "accept edits": "edits", "plan mode": "plan", "auto mode": "auto",
         "bypass permissions": "bypass", "don't ask": "dontAsk"}
# "⏸ plan mode on (shift+tab to cycle)", the row's first words; the rows of your own status line may stand around it
NAMED = re.compile(rf"^\s*(⏵⏵|⏸)?\s*({'|'.join(NAMES)}) on\b", re.I)
PLAIN = re.compile(r"^\s*(\? for shortcuts|esc to interrupt)\b", re.I)  # older Claudes name every mode but ask


def named(rows: list[str]) -> tuple[str, int]:
    """The mode the rows under Claude's box name, and which row does; "" when none does, or two disagree."""
    said = [(m, i) for i, r in enumerate(rows) if (m := NAMED.match(r.replace("’", "'")))]
    said = [x for x in said if x[0].group(1)] or said
    modes = {NAMES[m.group(2).lower()] for m, _ in said}
    if len(modes) == 1:
        return modes.pop(), said[-1][1]
    plain = [i for i, r in enumerate(rows) if PLAIN.match(r)]
    return ("ask", plain[-1]) if plain and not modes else ("", 0)


def skipped(before: str, now: str, want: str) -> bool:
    """Did Shift+Tab go from before to now past want, so that Claude doesn't have it?"""
    if before == now or now not in ORDER:
        return False
    at = ORDER.index(before) if before in ORDER else -1
    while True:
        at = (at + 1) % len(ORDER)
        if ORDER[at] == now:
            return False
        if ORDER[at] == want:
            return True


def past_edits(now: str, want: str) -> bool:
    """Does the way from now to want have a press after which Bypass can come?"""
    if now == want or now == "bypass" and want != "plan" or now == "auto" and want != "plan":
        return False
    return (now, want) != ("ask", "edits")


# Prints yes, no or unknown: can Shift+Tab reach Bypass in the Claude of this pane? Claude has it only when it was
# started with one of these options or with the setting. /proc where there is one, else ps (a Mac).
STARTED = r'''
import glob, json, os, subprocess, sys
def run(*a):
    return subprocess.run(a, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
def say(x):
    print(x)
    sys.exit()
WORD = "bypassPermissions"
top = run("tmux", "display-message", "-p", "-t", sys.argv[1], "#{pane_pid}").strip()
if not top.isdigit():
    say("unknown")
kids, args = {}, {}
if os.path.isdir("/proc/self"):
    for d in glob.glob("/proc/[0-9]*"):
        pid = os.path.basename(d)
        try:
            stat = open(d + "/stat", errors="replace").read()
            args[pid] = open(d + "/cmdline", "rb").read().decode("utf-8", "replace").rstrip("\0").split("\0")
        except OSError:
            continue
        kids.setdefault(stat.rsplit(")", 1)[1].split()[1], []).append(pid)
else:
    for line in run("ps", "-Aww", "-o", "pid=,ppid=,command=").split("\n"):
        w = line.split()
        if len(w) > 2 and w[0].isdigit() and w[1].isdigit():
            args[w[0]] = w[2:]
            kids.setdefault(w[1], []).append(w[0])
def claude(a):
    names = [os.path.basename(x) for x in a[:2]]
    return "claude" in names or names[:1] in (["node"], ["bun"]) and "claude" in "".join(a[1:2])
found, look = "", [top]
while look and not found:
    found = next((p for p in look if claude(args.get(p, []))), "")
    look = [k for p in look for k in kids.get(p, [])]
if not found:
    say("unknown")
a = args[found]
def holds(path, named=False):  # named: in its options, from the folder it was started in
    if named and not os.path.isabs(os.path.expanduser(path)):
        path = os.path.join(os.readlink("/proc/" + found + "/cwd"), path)
    try:
        return WORD in open(os.path.expanduser(path), errors="replace").read()
    except FileNotFoundError:
        if named:
            raise
        return False
for i, x in enumerate(a):
    if x.startswith(("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions")):
        say("yes")
    flag, _, given = x.partition("=")
    given = given or "".join(a[i + 1:i + 2])
    if flag == "--permission-mode" and given == WORD:
        say("yes")
    try:
        if flag == "--settings" and (WORD in given or not given.lstrip().startswith("{") and holds(given, True)):
            say("yes")
    except OSError:
        say("unknown")
home = ""
try:
    for x in open("/proc/" + found + "/environ", errors="replace").read().split("\0"):
        if x.startswith("CLAUDE_CONFIG_DIR="):
            home = x.partition("=")[2]
except OSError:
    pass
home = home or os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
managed = ["/etc/claude-code", "/Library/Application Support/ClaudeCode"]
files = [home + "/settings.json", home + "/remote-settings.json"]
for m in managed:
    files += [m + "/managed-settings.json"] + glob.glob(m + "/managed-settings.d/*.json")
try:
    say("yes" if any([holds(f) for f in files]) else "no")
except OSError:
    say("unknown")
'''


def bypass_there(ssh: SshMaster, session: str, node: str = "") -> str:
    """yes, no or unknown: can Shift+Tab reach Bypass in this session?"""
    line = f"python3 -I -c {shlex.quote(STARTED)} {shlex.quote(session + ':')}"
    try:
        said = tmux.read_on(ssh, node, line).stdout.strip().split("\n")[-1]
    except (RuntimeError, OSError, subprocess.SubprocessError):  # quiet: unknown is said to the user (chat.mode)
        return "unknown"
    return said if said in ("yes", "no") else "unknown"
