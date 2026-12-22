"""Command lines for the cluster's shell: command lookup, cd, run on a node."""

import shlex
from dataclasses import dataclass

from .ssh import SshMaster


def command_type(ssh: SshMaster, name: str) -> str:
    """alias / function / file / '' as seen by an interactive shell (so ~/.bashrc counts)."""
    res = ssh.run(f"bash -ic {shlex.quote('type -t ' + shlex.quote(name))} 2>/dev/null </dev/null", timeout=45)
    return res.stdout.strip().splitlines()[-1] if res.stdout.strip() else ""


# What the agent's command is, and whether it can run: an npm install is a Node.js script, and with no Node.js
# (module not loaded, or removed) it stops at "/usr/bin/env: 'node': No such file or directory". The agents' own
# installers put a program that needs nothing into ~/.local/bin.
_LOOK = """t=$(type -t {n}); echo "@t=$t"
p=$(type -P {n}); [ -n "$p" ] && echo "@l=$(head -n1 "$p" 2>/dev/null | head -c 200)"
echo "@node=$(type -P node)"
f="$HOME/.local/bin/"{n}; [ -x "$f" ] && [ "$(head -c 2 "$f")" != '#!' ] && echo "@native=$f"
true"""


@dataclass(frozen=True)
class Command:
    kind: str  # alias / function / file / "" (not found), as an interactive shell sees it
    needs: str = ""  # what it needs to run that isn't there ("node"), so it would stop at once
    native: str = ""  # its own installer's copy in ~/.local/bin, which needs nothing: run that one instead


def parse_look(out: str) -> Command:
    got = dict(line[1:].split("=", 1) for line in out.splitlines() if line.startswith("@") and "=" in line)
    kind, first = got.get("t", "").strip(), got.get("l", "")
    node_script = first.startswith("#!") and any(w.rsplit("/", 1)[-1] == "node" for w in first[2:].split())
    needs = "node" if kind == "file" and node_script and not got.get("node", "").strip() else ""
    return Command(kind, needs, got.get("native", "").strip() if needs else "")


def look(ssh: SshMaster, name: str) -> Command:
    """command_type, plus whether that command can start at all."""
    script = _LOOK.replace("{n}", shlex.quote(name))
    res = ssh.run(f"bash -ic {shlex.quote(script)} 2>/dev/null </dev/null", timeout=45)
    return parse_look(res.stdout)


def _cd(workdir: str) -> str:
    if workdir == "~":
        return 'cd "$HOME"'
    if workdir.startswith("~/"):
        return f'cd "$HOME"/{shlex.quote(workdir[2:])}'
    return f"cd {shlex.quote(workdir)}"


def stoppable(script: str, token: str) -> str:
    """script, for stop_script(token) to end on the machine it was sent to. token: hex, new for each."""
    # with exit last, bash stays, and so does its command line; all it starts has the mark in its environment
    return f": hpc-hub-run-{token}; export HPC_HUB_RUN={token}; {script}; exit $?"


# left: "process id:when it started" of each program of the run that is there, so another program that got the number of
# one that ended is never taken for it. A look reads every program's parent and start at once (table), then takes the
# ones seen before, the ones with the run's mark (in the command line, or on Linux in the environment, which also finds
# one that left its parent), and all they started. more: one with the mark began after the table was read.
_STOP = r"""
if [ -e /proc/self/stat ]; then
  at() { # a process's parent (up) and when it started (began, empty when it is gone)
    s=; { IFS= read -r -d '' s <"/proc/$1/stat"; } 2>/dev/null
    set -- ${s##*) }; up=${2-} began=${20-}
    case ${1-Z} in Z|X) began=;; esac
  }
  table() {
    kids=() starts=()
    for d in /proc/[0-9]*; do
      q=${d#/proc/}; at "$q"; [ -n "$began" ] || continue
      starts[q]=$began kids[up]="${kids[up]-} $q"
    done
  }
  marked() {
    pgrep -f "$SEEN"
    grep -ls "HPC_HUB_RUN=${SEEN#hpc-hub-run-}" /proc/[0-9]*/environ | sed 's|/proc/||; s|/environ||'
  }
else
  one() { # pid, state, parent, the five words of the start
    up=${3-} began=
    case ${2-Z} in Z*) ;; *) began=$4_$5_$6_$7_$8;; esac
  }
  at() { one $(ps -o pid= -o stat= -o ppid= -o lstart= -p "$1" 2>/dev/null); }
  table() {
    kids=() starts=()
    while read -r line; do
      one $line; [ -n "$began" ] || continue
      q=${line%% *}; starts[q]=$began kids[up]="${kids[up]-} $q"
    done <<END
$(ps -A -o pid= -o stat= -o ppid= -o lstart=)
END
  }
  marked() { pgrep -f "$SEEN"; }
fi
add() {
  for q in "$@"; do
    case "$left " in *" $q:"*) continue;; esac
    [ -n "${starts[q]-}" ] || continue
    left="$left $q:${starts[q]}"; add ${kids[q]-}
  done
}
look() {
  known=$left left= more=; table
  for k in $known; do [ "${starts[${k%%:*}]-}" != "${k#*:}" ] || add "${k%%:*}"; done
  for m in $(marked); do
    at "$m"; [ -n "$began" ] || continue
    if [ "${starts[m]-}" = "$began" ]; then add "$m"; else more=1; fi
  done
}
tell() { for k in "${@:2}"; do at "${k%%:*}"; [ "$began" != "${k#*:}" ] || kill "$1" "${k%%:*}" 2>/dev/null; done; }
ask() { # each is asked once, also one that began after the others were
  for a in $left; do case "$asked " in *" $a "*) ;; *) asked="$asked $a"; tell -TERM "$a";; esac; done
}
left= n=0 asked=
while look; [ -z "$left" ] && [ $n -lt 4 ]; do n=$((n+1)); sleep 0.5; done
ask; SECONDS=0
while look; [ -n "$left$more" ]; do
  ask
  [ $SECONDS -lt 10 ] || tell -KILL $left
  [ $SECONDS -lt 15 ] || exit 1
  sleep 0.5
done
exit 0
"""


def stop_script(token: str) -> str:
    """Shell that ends what stoppable(token) started, with all it started in turn: asks (TERM), and after 10 seconds
    ends what is still there (KILL). It waits for that, and up to 2 seconds for it to begin. Exit code 0: none of it
    is left; 1: some is, 5 seconds later."""
    seen = f"hpc-hub-run-[{token[0]}]{token[1:]}"  # in brackets: this script's own command line doesn't match
    return f"SEEN={shlex.quote(seen)} bash -c {shlex.quote(_STOP)}"


def cd_part(workdir: str) -> str:
    """cd into the working folder. Spaces at either end are taken off only when the folder with them isn't there: a
    folder can be named with a space at its end, and a space can be typed by mistake around one that has none."""
    trimmed = workdir.strip() or "~"
    if trimmed == workdir:
        return _cd(trimmed)
    exact = workdir if workdir.startswith(("~/", "/")) else ""
    return f"{{ {_cd(exact)} 2>/dev/null || {_cd(trimmed)}; }}" if exact else _cd(trimmed)


def node_shell(workdir: str, command: str) -> str:
    """Run command in workdir, then stay in an interactive shell (bash -i so ~/.bashrc aliases work).
    Started inside tmux on the job's node (see tmux.open_line)."""
    inner = f"{cd_part(workdir)} && {command}; exec bash -i"
    return f"bash -ic {shlex.quote(inner)}"
