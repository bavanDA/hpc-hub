"""Programs HPC Hub starts on a cluster and may have to stop later, from another command or another day.

A process id alone names no program: each machine counts its own, and gives a number again once its program ended.
So a note holds three things, "machine number start", and a program is only ever signalled where all three are the
same (and its command line is the one HPC Hub started, where that is known). A cluster's home folder is shared, so
the note can be read on any machine; ask() goes to the one it names."""

import re
import shlex
import subprocess
from dataclasses import dataclass

from . import applog, remote_shell
from .ssh import NODE_SSH

HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
WORD = re.compile(r"^hh=(\S*)$", re.M)

STOPPED, RUNNING, GONE, NONE = "stopped", "running", "gone", "none"
OLD = "old"  # a note with a number only (an earlier HPC Hub's): nothing can be told from it
ELSEWHERE = "elsewhere:"  # + the machine the note names: this one is another
UNREACHABLE = "unreachable"

# For sh and bash, with GNU or BSD tools, also under set -u. hh_at: when a program started, "" when it doesn't run
# (boot and clock ticks where there is /proc, else ps' time). hh_note: the note. hh_same NOTE [WORDS]: is that
# program running here, with WORDS in its command line? hh_is says what was found, hh_pid the number. hh_end: the
# same, then it and its process group are asked to end (hh_ask): again a few times over 8 seconds while any of them is
# there, as an agent that was just starting may not have heard it; then hh_is says running. A program just started may
# not have its own command line yet, so that is looked at a few times. 1 is never a program of HPC Hub's, and to kill,
# -1 is all you run.
# hh_group: "number:start" of all in the group, and "read" when the programs could be listed. The one that was noted
# may end before those it started. The group is still the same one as long as a program seen in it before is in it. It
# is taken for the same one too when the look just before found one and no new program with the group's number is in it.
# That can be wrong in one rare case: between two looks (0.1 to 0.6 s) all of the old group ended, its number came round
# again, and the new group's first program started another and ended. That other one, yours too, is then asked to end.
# hh_look: hh_now=hh_group, and where nobody is in it a second look: one that starts another and ends can be missed.
SH = r'''hh_at() {
  case ${1:-} in ''|0*|1|*[!0-9]*) return 0 ;; esac
  if [ -r /proc/self/stat ]; then
    hh_st=$(cat "/proc/$1/stat" 2>/dev/null); hh_st=${hh_st##*) }
    case $hh_st in ''|Z*|X*) return 0 ;; esac
    hh_boot=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)
    printf '%s\n' "$hh_st" | { read -r _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ hh_t _; echo "$hh_boot-$hh_t"; }
  else
    hh_st=$(LC_ALL=C TZ=UTC0 ps -o stat= -o lstart= -p "$1" 2>/dev/null)
    printf '%s\n' "$hh_st" | { read -r hh_s hh_t; case $hh_s in ''|Z*) ;; *) echo "$hh_t" | tr -s ' ' _ ;; esac; }
  fi
}
hh_args() {
  if [ -r /proc/self/stat ]; then tr '\0' ' ' 2>/dev/null < "/proc/$1/cmdline"
  else ps -ww -o args= -p "$1" 2>/dev/null; fi
}
hh_note() { echo "$(uname -n) $1 $(hh_at "$1")"; }
hh_same() {
  hh_is=none; hh_pid=
  hh_host=$(printf '%s\n' "${1:-}" | { read -r hh_a _; echo "$hh_a"; })
  hh_num=$(printf '%s\n' "${1:-}" | { read -r _ hh_a _; echo "$hh_a"; })
  hh_when=$(printf '%s\n' "${1:-}" | { read -r _ _ hh_a _; echo "$hh_a"; })
  [ -n "$hh_host" ] || return 1
  if [ -z "$hh_num" ]; then hh_is=old; return 1; fi
  if [ "$hh_host" != "$(uname -n)" ]; then hh_is=elsewhere:$hh_host; return 1; fi
  hh_i=0
  while :; do
    hh_is=gone
    [ -n "$hh_when" ] && [ "$(hh_at "$hh_num")" = "$hh_when" ] || return 1
    case "$(hh_args "$hh_num")" in *"${2:-}"*) hh_is=running; hh_pid=$hh_num; return 0 ;; esac
    hh_i=$((hh_i + 1)); [ "$hh_i" -lt 5 ] || return 1
    sleep 0.2
  done
}
hh_end() {
  hh_same "$@" || return 1
  hh_ask
}
hh_group() {
  if [ -r /proc/self/stat ]; then
    cat /proc/[0-9]*/stat 2>/dev/null | LC_ALL=C awk -v g="$hh_pid" -v me="$$" '{ p = $1 }
      sub(/^.*[)] /, "") && $1 !~ /^[ZX]/ { if (p == me) print "read"; if (p == g || $3 == g) print p ":" $20 }'
  else
    LC_ALL=C TZ=UTC0 ps -A -o pid= -o pgid= -o stat= -o lstart= | awk -v g="$hh_pid" -v me="$$" '$3 !~ /^Z/ {
      if ($1 == me) print "read"; if ($1 == g || $2 == g) print $1 ":" $4 "_" $5 "_" $6 "_" $7 "_" $8 }'
  fi
}
hh_look() {
  hh_now=$(hh_group)
  case $hh_now in *:*) ;; *read*) sleep 0.1; hh_now=$(hh_group) ;; esac
}
hh_ask() {
  hh_seen=$(hh_group); hh_n=0; hh_last=0
  while :; do
    case $hh_n in 0|5|9|13|17)
      if kill -s TERM -- "-$hh_pid" 2>/dev/null; then  # -s: dash takes no -- after -TERM
        [ "$hh_n" -gt 0 ] || hh_seen="$hh_seen $(hh_group)"  # and any that began since the first look
      else  # it has no group of its own: the number alone, while it is still that program's
        case "$hh_n $hh_seen" in 0*|*[!0-9]"$hh_pid":*) kill -TERM "$hh_pid" 2>/dev/null ;; *) false ;; esac ||
          [ "$hh_n" -gt 0 ] || { hh_is=gone; return 1; }
      fi ;;
    esac
    hh_n=$((hh_n + 1)); if [ "$hh_n" -le 5 ]; then sleep 0.1; else sleep 0.5; fi
    hh_look
    case $hh_now in *read*)
      hh_left=
      for hh_a in $hh_seen; do
        case $hh_a in *:*) case " $hh_now " in *[!0-9]"$hh_a"[!0-9]*) hh_left=1 ;; esac ;; esac
      done
      case $hh_now in *:*) ;; *) hh_is=stopped; return 0 ;; esac
      [ -n "$hh_left" ] || case "$((hh_n - hh_last)) $hh_now " in
        1*[!0-9]"$hh_pid":*|[!1]*|1[0-9]*) hh_is=running; return 1 ;;  # they can be others: they aren't asked
      esac
      hh_seen=$hh_now; hh_last=$hh_n ;;
    esac
    [ "$hh_n" -lt 20 ] || { hh_is=running; return 1; }
  done
}
'''

# After SH, for a script that starts a program in a group of its own and has work to do once all of the group ended.
# hh_wait NUMBER FILE, in that script after its wait: comes back when nobody is left in the group. Till then FILE says
# who is in it. hh_again LIST, in a later command after hh_end NOTE: LIST is what FILE says; where one of them is
# still in the group, the group is asked to end, though the one that was noted has ended. Else 1, and hh_is stays.
GROUP_SH = r'''hh_wait() {
  hh_pid=$1; hh_n=0; hh_kept=
  while :; do
    hh_look
    case $hh_now in
      *:*) [ "$hh_now" = "$hh_kept" ] || { { echo "$hh_now" > "$2"; } 2>/dev/null && hh_kept=$hh_now; } ;;
      *read*) return 0 ;;
    esac
    hh_n=$((hh_n + 1)); if [ "$hh_n" -le 60 ]; then sleep 0.5; else sleep 2; fi
  done
}
hh_again() {
  case ${1:-} in *:*) ;; *) return 1 ;; esac
  case ${hh_num:-} in ''|0*|1|*[!0-9]*) return 1 ;; esac
  hh_pid=$hh_num; hh_now=$(hh_group)
  for hh_a in $1; do
    case $hh_a in *:*) case " $hh_now " in *[!0-9]"$hh_a"[!0-9]*) hh_ask; return 0 ;; esac ;; esac
  done
  return 1
}
'''

# After SH. hh_old NUMBER WORDS FILE: end a program that an earlier HPC Hub noted in FILE with its number only, where
# it is certain that it is that one: yours, started before FILE was written, and WORDS (the path of its own folder)
# in its command line, in its parent's, or as its OUT= variable. hh_is stays as it was when it isn't.
OLD_SH = r'''hh_old() {
  [ -n "$(hh_at "${1:-}")" ] || return 1
  hh_t=$(ps -o uid= -o ppid= -o etime= -p "$1" 2>/dev/null)
  hh_up=$(printf '%s\n' "$hh_t" | awk -v me="$(id -u)" '$1 == me { print $2 }')
  [ -n "$hh_up" ] || return 1
  hh_t=$(printf '%s\n' "$hh_t" | awk '{ n = split($3, p, /[-:]/); split("1 60 3600 86400", by, " ")
    for (i = 0; i < n; i++) s += p[n - i] * by[i + 1]; print s + 0 }')
  hh_w=$(stat -c %Y "$3" 2>/dev/null || stat -f %m "$3" 2>/dev/null) || return 1
  [ $(($(date +%s) - hh_t)) -le $((hh_w + 5)) ] || return 1
  hh_t="$(hh_args "$1") $(hh_args "$hh_up")"
  if [ -r "/proc/$1/environ" ]; then hh_t="$hh_t $(tr '\0' '\n' 2>/dev/null < "/proc/$1/environ" | grep '^OUT=')/"; fi
  case $hh_t in *"$2"/*) ;; *) return 1 ;; esac
  hh_pid=$1; hh_ask
}
'''


def job_there_command(host: str) -> str:
    """Do you still have a job on host? Prints its ids after "jobs="; no such line: Slurm didn't say."""
    return f'j=$(squeue -h -u "$(id -un)" -w {shlex.quote(host.split(".")[0])} -o %i 2>/dev/null) && echo "jobs="$j'


def node_line(node: str, command: str) -> str:
    """The login node's line that runs command on node, whatever your login shell there is."""
    return f"{NODE_SSH} {shlex.quote(node)} {shlex.quote(remote_shell.line(command))}"


@dataclass
class Answer:
    word: str = ""  # one of the words above, "" when no machine answered as it should
    host: str = ""  # the machine it is about, when it couldn't be reached
    out: str = ""  # what the command printed, on the last machine that answered

    @property
    def unreachable(self) -> bool:
        return self.word == UNREACHABLE


def _said(res) -> str:
    found = WORD.findall(res.stdout or "") if res is not None else []
    return found[-1] if found else ""


def ask(ssh, command: str, timeout: float = 30, node: str = "", login: bool = False) -> Answer:
    """Run command (SH with a last line hh=$hh_is), then again on the machine its note names when that is another
    one. It must do nothing where the answer is elsewhere. node: the machine it surely is, tried first and only
    there. login: begin on the login node."""
    def hop(host: str) -> Answer:
        if not HOST.fullmatch(host):  # not a machine's name
            return Answer(UNREACHABLE, host)
        try:
            res = ssh.on_login(node_line(host, command), timeout=timeout)
        except (OSError, subprocess.SubprocessError) as e:
            applog.note(f"ssh: {host} couldn't be reached to look after a program there: {type(e).__name__}: {e}")
            return Answer(UNREACHABLE, host)
        word = _said(res)
        if word.startswith(ELSEWHERE) or not word and res.returncode != 0:
            applog.note(f"ssh: {host} couldn't be reached to look after a program there (exit code "
                        f"{res.returncode}): {(res.stderr or word).strip()[:200]}")
            return Answer(UNREACHABLE, host)
        return Answer(word, host, res.stdout or "")

    if node:
        return hop(node)
    out = ""
    word = ""
    for run in ([ssh.on_login] if login else [ssh.run, ssh.on_login]):
        res = run(command, timeout=timeout)
        word = _said(res)
        out = res.stdout or ""
        if not word.startswith(ELSEWHERE):
            return Answer(word, "", out)
    got = hop(word[len(ELSEWHERE):])
    return got if got.out else Answer(got.word, got.host, out)
