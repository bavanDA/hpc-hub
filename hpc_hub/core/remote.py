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


def mark(token: str) -> str:
    """Shell that marks what runs after it as the run token's, for stop_script(token). It is one `&&` part. A script
    with a setup of the person's own puts it after that (latex.build.with_setup): what the setup leaves running (a
    tmux server, an ssh connection others use) is not the run's."""
    return f": hpc-hub-run-{token} && export HPC_HUB_RUN={token}"


def stoppable(script: str, token: str) -> str:
    """script, for stop_script(token) to end on the machine it was sent to. token: hex, new for each. All of it is
    marked, unless it has mark(token) at a place of its own."""
    # with exit last, bash stays, and so does its command line
    first = f": hpc-hub-run-{token}" if mark(token) in script else mark(token)
    return f"{first}; {script}; exit $?"


# left: "process id:when it started" of each program of the run that is there, so another program that got the number of
# one that ended is never taken for it. A look reads every program's parent and start at once (table), then takes the
# ones seen before, the ones with the run's mark (in the command line, or on Linux in the environment, which also finds
# one that left its parent), and all they started. more: one with the mark began after the table was read.
# table, what was seen and the marks go to one awk: a busy login node has thousands of programs. A table that was read
# has this script in it; without one, nothing is ever called ended. (bash 4.4 needs the quotes around $$.)
_STOP = r"""
if [ -e /proc/self/stat ]; then
  at() { # when a process started (began, empty when it is gone)
    s=; { IFS= read -r -d '' s <"/proc/$1/stat"; } 2>/dev/null
    set -- ${s##*) }; began=${20-}
    case ${1-Z} in Z|X) began=;; esac
  }
  table() { # all, number, parent, start. A name can hold a line's end and brackets: 40 words follow its last bracket
    cat /proc/[0-9]*/stat 2>/dev/null | LC_ALL=C awk '{
      whole = whole $0; rest = whole; sub(/.*\) /, "", rest)
      if (split(rest, f, " ") < 40) { whole = whole "\n"; next }
      split(whole, id, " "); whole = ""
      if (f[1] != "Z" && f[1] != "X") print "all", id[1], f[2], f[20]
    }'
  }
  marked() { # "read" at the end: grep and sed went through all of them, to the line it gets last
    pgrep -f "$SEEN"; id=${SEEN#hpc-hub-run-} # [a]bc, which finds abc
    printf '%s\n' "HPC_HUB_RUN=${id:1:1}${id:3}" | LC_ALL=C grep -ls "HPC_HUB_RUN=$id" /proc/[0-9]*/environ - |
      sed 's|/proc/||; s|/environ||; s|^(standard input)$|read|'
  }
  tell() { for k in "${@:2}"; do at "${k%%:*}"; [ "$began" != "${k#*:}" ] || kill "$1" "${k%%:*}" 2>/dev/null; done; }
  unsure() { return 1; }
else
  table() {
    LC_ALL=C ps -A -o pid= -o stat= -o ppid= -o lstart= |
      awk '$2 !~ /^Z/ { print "all", $1, $3, $4 "_" $5 "_" $6 "_" $7 "_" $8 }'
  }
  at() { began=$(table | awk -v p="$1" '$2 == p { print $4 }'); }
  marked() { pgrep -f "$SEEN"; echo read; }
  tell() { # one ps for all of them: thousands would take minutes
    now=$({ printf 'seen %s\n' "${@:2}"; table; } |
      awk '$1 == "seen" { seen[$2] } $1 == "all" && ($2 ":" $4) in seen { print $2 }')
    [ -z "$now" ] || kill "$1" $now 2>/dev/null
  }
  ages() { # number, parent, whose, seconds since it started, program
    LC_ALL=C ps -A -o pid= -o stat= -o ppid= -o uid= -o etime= -o comm= | awk '$2 !~ /^Z/ {
      n = split($5, t, /[-:]/); s = 0; split("1 60 3600 86400", by, " ")
      for (i = 0; i < n; i++) s += t[n - i] * by[i + 1]
      print $1, $3, $4, s, $6
    }'
  }
  # Nothing here tells whose a program is that left its parent. So: is there one of yours without a parent that began
  # since the run did, and is not macOS's own? Also when none of the run was seen. macOS starts its own at any time, and
  # some show only a name, without the folder: those are the ones launchd says it runs as com.apple.* (but it names
  # others' com.apple.xpc.launchd.*). It is asked after the list was read, so a number it gives is not one of the run's
  # that ended since. It has 2 seconds (macOS has no timeout), and without its whole answer none is macOS's own.
  unsure() {
    there=$(ages); clock=$(date +%s) # in this order: a slow ps says greater ages than there were before it
    [ -n "$since" ] && [ -n "$clock" ] || return 0
    jobs=$(perl -e 'alarm 2; exec @ARGV' launchctl list 2>/dev/null) || jobs=
    { printf '%s\n' "$jobs" | awk '
        $3 ~ /^com[.]apple[.]/ && $3 !~ /^com[.]apple[.]xpc[.]launchd[.]/ { print "apple", $1 }'
      printf '%s\n' "$there"; } | awk -v me="$(id -u)" -v most="$((clock-since+1))" -v self="$$" '
      $1 == "apple" { apple[$2]; next }
      $1 == self { read = 1 }
      $2 == 1 && $3 == me && $4 <= most && $5 !~ "^/(System|usr/libexec|usr/sbin)/" && !($1 in apple) { n++ }
      END { exit read && me != "" && !n }'
  }
fi
look() {
  known=$left
  left=$({ printf 'seen %s\n' $left; table; for m in $(marked); do
    if [ "$m" = read ]; then echo marks; else at "$m"; echo "mark $m $began"; fi
  done; } |
    LC_ALL=C awk -v self="$$" '
      $1 == "seen" && NF > 1 { seen[++s] = $2 }
      $1 == "all" { start[$2] = $4; kids[$3] = kids[$3] " " $2 }
      $1 == "marks" { marks = 1 }
      $1 == "mark" && NF > 2 { marked[++m] = $2; began[$2] = $3 }
      END {
        for (i = 1; i <= s; i++) {
          c = index(seen[i], ":"); p = substr(seen[i], 1, c - 1)
          if ((start[p] "") == (substr(seen[i], c + 1) "")) take[++n] = p
        }
        for (i = 1; i <= m; i++) {
          p = marked[i]
          if ((start[p] "") == (began[p] "")) take[++n] = p; else more = " more"
        }
        for (i = 1; i <= n; i++) {
          p = take[i]
          if (p in taken || start[p] == "") continue
          taken[p]; printf " %s:%s", p, start[p]
          k = split(kids[p], kid, " "); for (j = 1; j <= k; j++) take[++n] = kid[j]
        }
        print more ((self in start) && marks ? " read" : "")
      }')
  case $left in
    *" read") left=${left% read} more=; [ "$left" = "${left% more}" ] || { more=1; left=${left% more}; } ;;
    *) left=$known more=1 ;; # no awk, or ps, cat, grep or sed failed: what is there is not known, so look again
  esac
}
ask() { # each is asked once, also one that began after the others were
  new=; for a in $left; do case "$asked " in *" $a "*) ;; *) new="$new $a";; esac; done
  asked="$asked$new"; [ -z "$new" ] || tell -TERM $new
}
left= n=0 asked= since=
while look; [ -z "$left" ] && [ $n -lt 4 ]; do n=$((n+1)); sleep 0.5; done
if [ -n "$left" ] && [ ! -e /proc/self/stat ]; then # since: when the first of the run that is there began
  clock=$(date +%s) # before a ps that may be slow, so it is never too late
  since=$({ printf 'seen %s\n' $left; ages; } | awk '
    $1 == "seen" { split($2, k, ":"); seen[k[1]]; next } $1 in seen && $4 >= most+0 { most = $4 } END { print most }')
  [ -n "$clock" ] || since=
  [ -z "$since" ] || since=$((clock-since))
fi
ask; SECONDS=0 n=0
while look; [ -n "$left$more" ] || { [ $n -lt 4 ] && unsure; }; do
  [ -n "$left$more" ] || n=$((n+1)) # what was asked can take a moment to end
  ask
  [ $SECONDS -lt 10 ] || tell -KILL $left
  [ $SECONDS -lt 15 ] || exit 1
  sleep 0.5
done
[ $n -lt 4 ] || exit 1
exit 0
"""


def stop_script(token: str) -> str:
    """Shell that ends what stoppable(token) started, with all it started in turn: asks (TERM), and after 10 seconds
    ends what is still there (KILL). It waits for that, and up to 2 seconds for it to begin. Exit code 0: none of it
    is left; 1: some is, 5 seconds later, or may be: on a Mac, as the mark can't be read there, or where the programs
    couldn't be listed (no awk)."""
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
