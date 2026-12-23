"""Putting files where a name may be taken. Nothing that is there is replaced without an answer from the person:

    ""        no answer: a taken name is refused and nothing is written
    replace   a file takes the new content; a folder keeps its other files, its files of the same names are replaced
    keep      both stay: the new one gets a free name, "name (1).ext"
    skip      what is there stays; a folder only gets the files it doesn't have

New files are made in a hidden folder next to where they go and then moved into place, so a copy that breaks off never
leaves half a file under a real name."""

import posixpath
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field

from ..core import applog, ssh_bridge
from ..core.file_names import quote, shown_name, text
from ..core.paths import no_window
from ..core.ssh import SshMaster
from ..core.text import t, tn

ANSWERS = ("replace", "keep", "skip")
NAMED = 5  # how many names a message lists; the rest are counted
MOST_ASKED = 1000  # names sent to the app to ask about one by one; "all the others" covers any more


class FsError(Exception):
    pass


class Taken(FsError):
    """Names that are there already, and no answer what to do with them. Nothing was written."""


def answer_ok(answer: str) -> str:
    if answer not in ("", *ANSWERS):
        raise ValueError(f"not an answer for a taken name: {answer!r}")
    return answer


def listed(names: list[str], count: int = 0) -> str:
    """"a, b, c and 4 more" (count: how many there are when names holds only some)."""
    more = max(count, len(names)) - len(names[:NAMED])
    shown = ", ".join(shown_name(n) for n in names[:NAMED])
    return tn("backend.files.andMore", more, names=shown) if more else shown


def refused(names: list[str], count: int = 0) -> Taken:
    n = max(count, len(names))
    return Taken(tn("backend.files.taken", n, names=listed(names, count)))


# What a Mac or a BSD server does in another way than Linux: stat, mv, cp and ls know other options there, and macOS's
# bash is 3.2.
PORTABLE_SH = r"""
GNU=; ! mv --version > /dev/null 2>&1 || GNU=1
# the ls that lists an ACL with -e; a Mac's own one is asked also when GNU's tools come first in PATH
LS_E=; [ -n "$GNU" ] || LS_E=ls
[ "$(uname)" != Darwin ] || LS_E=/bin/ls
# what stat says of $3, by GNU's format $1 or BSD's $2; $4: -L follows a link
facts() { if [ -n "$GNU" ]; then stat $4 -c "$1" -- "$3"; else stat $4 -f "$2" -- "$3"; fi; }
mode_of() { facts %a %Mp%Lp "$1" "$2"; }
# move $1 to the name $2, never over or into anything
move_new() {
  if [ -n "$GNU" ]; then mv -nT -- "$1" "$2"
  else [ -e "$2" ] || [ -L "$2" ] || mv -n -- "$1" "$2"; fi
}
# cp for a folder with all in it, and for the file a link leads to
if [ -n "$GNU" ]; then COPY_ALL=(cp -r --preserve=timestamps) COPY_FILE=(cp -L --preserve=timestamps)
else COPY_ALL=(cp -Rp) COPY_FILE=(cp -p); fi
"""

# before a script that needs GNU's tools
NEEDS_GNU_SH = r"""mv --version > /dev/null 2>&1 || {
  echo "This needs GNU's tools (rsync, stat, readlink), which macOS and BSD servers don't have. Nothing was changed" >&2
  exit 1; }
"""

# Shell: `replace_file PATH [SOURCE]` puts SOURCE (or stdin) in the file PATH points to, through a link (the link stays
# a link). Nobody gets more access than before, and nobody loses it: the new content goes to a temp file next to it
# that takes the old one's place, but only when that file provably has the same mode, owner, group and ACL and there is
# no hard link to keep; checked before the content goes in. Otherwise (a colleague's file, a folder you may not write
# in, an ACL that can't be copied) the file itself is written, once the new content is on the cluster whole, with a
# copy of the old content at hand until that worked. A new file gets the usual umask mode.
# `...` and not $(...) for all that this script itself runs while Stop can come (transfer.ASIDE_SH): in bash 5.2.21
# (Ubuntu 24.04) a signal with a trap that comes while it reads a $(...) breaks it. The trap isn't run, and where the
# $(...) is in "" the script ends there, and leaves the file it was making.
# chmod and chgrp take their -- first: macOS and the BSDs take one after the mode for a file's name.
REPLACE_SH = PORTABLE_SH + r"""
MASK=$(umask) || MASK=077
still() { :; }  # a script's own last look at the file $1, right before its content changes; fails to stop that
# R: twelve random characters. Stop may kill any program this script runs, and a mktemp that had just made a file could
# not say its name any more: so the shell makes the name
random() { printf -v R '%06x%06x' $(((RANDOM << 15 | RANDOM) & 0xffffff)) $(((RANDOM << 15 | RANDOM) & 0xffffff)); }
# MADE: a new empty file for you alone, whose name starts with $1
new_file() {
  local i made=
  for i in 1 2 3 4 5; do
    random; MADE=$1${R:0:6}
    umask 077; set -C; { true > "$MADE"; } 2> /dev/null && made=1; set +C; umask "$MASK"
    [ -z "$made" ] || return 0
  done
  return 1
}
gone() { rm -f -- "$1" || rm -f -- "$1"; }  # twice: Stop may end the first
into_place() { mv -f -- "$1" "$2" || { [ ! -e "$1" ] && [ ! -L "$1" ]; }; }  # Stop may end mv just after it moved $1
writing() { :; }  # called just before the file $1 itself is written, with its old content kept in $2
wrote() { :; }  # it is whole again, new or old
# all that decides who may open $1, as text; fails when it can't tell
access_of() {
  local acl
  facts '%a %u %g' '%Mp%Lp %u %g' "$1" || return 1
  if [ -n "$LS_E" ]; then acl=$("$LS_E" -lde -- "$1") || return 1; printf '%s\n' "$acl" | tail -n +2; return 0; fi
  if command -v getfattr > /dev/null 2>&1; then
    getfattr -d -m acl -e hex --absolute-names -- "$1" 2> /dev/null | tail -n +2; return 0
  fi
  case $(stat -f -c %T -- "$1") in nfs*) return 1;; esac  # its ACLs don't show in ls
  case $(LC_ALL=C ls -ld -- "$1") in ??????????+*) return 1;; esac
}
# give the still empty file $2 the access of $1; fails when it isn't the same afterwards
same_access() {
  was=`facts %g %g "$1"`; chgrp -- "$was" "$2" 2> /dev/null
  if [ -n "$GNU" ]; then  # a cp built without xattr refuses the first
    cp --attributes-only --preserve=mode,xattr -- "$1" "$2" 2> /dev/null ||
      cp --attributes-only --preserve=mode -- "$1" "$2" 2> /dev/null
  else was=`mode_of "$1"`; chmod -- "$was" "$2" 2> /dev/null; fi
  was=`access_of "$1"` && now_is=`access_of "$2"` && [ "$was" = "$now_is" ]
}
# the content of $1 into the file $2. dd empties the file itself, once it runs: with the shell's own > a program that
# can't start (126, 127) would leave an empty file
into_file() {
  local said code
  said=`dd if="$1" of="$2" bs=1048576 2>&1`; code=$?
  [ $code = 0 ] || echo "$said" >&2  # else only how much it wrote
  return $code
}
# write the content of $2 into the file $1 itself. A copy of the old content waits in the folder $3 ("": beside the
# file), or in $4 when it can't be made there. 1: nothing was changed; 2: it is as it was before; 3: it is not whole,
# HALF is the copy
write_over() {
  local dir=. i link code here
  [ -w "$1" ] || { echo "No permission to write to $1" >&2; return 1; }
  case $1 in */*) dir=${1%/*};; esac
  old=
  for i in "$3" "$4"; do
    if [ -n "$i" ]; then new_file "$i/hpchub-old-"; else new_file "$dir/.${1##*/}.hpchub-old-"; fi || continue
    old=$MADE
    if cat -- "$1" > "$old"; then break; fi
    gone "$old"; old=
  done
  [ -n "$old" ] || { echo "No room to keep the old content of $1 while it is written" >&2; return 1; }
  # not in the folder of cut saves: a link there, so that a killed save is found on this node all the same
  link=
  case $3 in "${old%/*}") ;; */cut-saves/*) ln -s -- "$old" "$3/${old##*/}" 2> /dev/null && link=$3/${old##*/};; esac
  writing "$1" "$old"
  into_file "$2" "$1"; code=$?
  if [ $code = 0 ]; then
    [ -z "$link" ] || gone "$link"
    gone "$old" || echo "$old is left over" >&2
    wrote; return 0
  fi
  for i in 1 2 3; do  # again: what stopped the first dd can stop this one too
    if [ $code = 126 ] || [ $code = 127 ] || into_file "$old" "$1"; then
      [ -z "$link" ] || gone "$link"
      gone "$old"; wrote; echo "Could not write to $1. It is as it was before" >&2; return 2
    fi
  done
  HALF=$old HALF_OF=$1
  here=`hostname`
  echo "Writing to $1 stopped part way. The file as it was before is $old on $here" >&2
  return 3
}
replace_file() {
  # x after readlink's own newline: $(...) drops trailing newlines, and a name can end in one
  target=`readlink -f -- "$1" 2>/dev/null && printf x` && [ "$target" != x ] && target=${target%?x} || target=$1
  case $target in */*) dir=${target%/*}; base=${target##*/};; *) dir=.; base=$target;; esac
  from=${2:-/dev/stdin}
  if [ ! -e "$target" ]; then
    new_file "${dir:-/}/.$base.hpchub-" || { echo "Could not make a new file in ${dir:-/}" >&2; return 1; }
    tmp=$MADE
    printf -v was %o $((0666 & ~MASK))
    cat -- "$from" > "$tmp" && chmod -- "$was" "$tmp" &&
      into_place "$tmp" "$target" || { gone "$tmp"; return 1; }
    return 0
  fi
  if [ -O "$target" ] && was=`facts %h %l "$target"` && [ "$was" = 1 ] && new_file "${dir:-/}/.$base.hpchub-"; then
    tmp=$MADE
    exec 8> "$tmp"  # opened now: the file's own mode may not let you write to it
    if same_access "$target" "$tmp"; then
      if cat -- "$from" >&8 && exec 8>&- && still "$target" && into_place "$tmp" "$target"; then return 0; fi
      exec 8>&-; gone "$tmp"; return 1
    fi
    exec 8>&-; gone "$tmp"
  fi
  if [ -n "${2:-}" ]; then
    still "$target" || return 1
    if aside=`cut_place "$target" 2> /dev/null`; then  # only a save has it (remote_fs.CUT_SH)
      write_over "$target" "$2" "$aside" "${TMPDIR:-/tmp}"; code=$?
      rmdir -- "$aside" 2> /dev/null  # not empty: the old text has to stay
      return $code
    fi
    write_over "$target" "$2" "" "${OLD_IN:-${TMPDIR:-/tmp}}"; return
  fi
  new_file "${TMPDIR:-/tmp}/hpchub-new-" || { echo "Could not make a new file in ${TMPDIR:-/tmp}" >&2; return 1; }
  held=$MADE
  cat > "$held" && write_over "$target" "$held" "" "${TMPDIR:-/tmp}"; code=$?
  gone "$held"; return $code
}
"""

# A hidden folder that a copy at work makes, as a pattern of tar, rsync and find. Its twelve random characters are why
# no file of a person's is ever taken for one.
HIDDEN = ".hpchub-new-" + "?" * 12

# Shell (bash): what is in the hidden folder $stage goes to its place by the answers for single paths (set_answer) and
# OTHERS (all the rest). What happened is printed as word, NUL, name, NUL: taken (no answer, stays put),
# blocked (it could not be placed), and at the very end over: its exit code and `account`.
#
# An end is proved: each name under a count in TOTAL ends in just one of REPLACED, ADDED, SAME, BACK and FAILED, so
# whatever breaks or is stopped on the way leaves DONE short of TOTAL, and nobody has to remember to say so.
PLACE_SH = REPLACE_SH + r"""
shopt -s nullglob dotglob
# bash 4 looks answers up (A: "x" and the path); bash 3.2 goes through all of them
MAPS=; [ "${BASH_VERSINFO[0]}" -lt 4 ] || { MAPS=1; declare -A A; }
no_answers() { A=() NAMES=() ANSWERS=(); }
set_answer() { if [ -n "$MAPS" ]; then A["x$1"]=$2; else NAMES+=("$1"); ANSWERS+=("$2"); fi; }
# ANSWER: the one for the path $1, or $2
answer_for() {
  local i
  ANSWER=$2
  if [ -n "$MAPS" ]; then ANSWER=${A["x$1"]-$2}; return; fi
  for ((i = 0; i < ${#NAMES[@]}; i++)); do [ "${NAMES[i]}" != "$1" ] || ANSWER=${ANSWERS[i]}; done
}
no_answers
OTHERS= NEAR=() stage= OWN_GROUP=1 OLD_IN= HALF=
STOPPED=  # Stop was asked
# names to place; those done, which are: written over, new, left as they are (the same, or the answer says so), put back
# to the old content after Stop, not possible. TROUBLE: other steps that failed
TOTAL=0 DONE=0 REPLACED=0 ADDED=0 SAME=0 BACK=0 FAILED=0 TROUBLE=0
tell() { :; }  # says how far it is, for a script whose words are read while it runs (transfer.ASIDE_SH)
say() { printf '%s\0%s\0' "$1" "$2"; }
account() { echo "$TOTAL $REPLACED $ADDED $SAME $BACK $FAILED $TROUBLE"; }
over() { say over "$1 $(account)"; }  # the very last; $1: the exit code
did() { (($1 += 1)); DONE=$((DONE + 1)); tell; }
trouble() { TROUBLE=$((TROUBLE + 1)); echo "$1: $2" >&2; }
# $1 stays as it was; after Stop that only means that it isn't done
fail() { [ -z "$STOPPED" ] || return 0; did FAILED; say blocked "$1"; }
all_done() { [ "$DONE" = "$TOTAL" ] && [ $((BACK + FAILED + TROUBLE)) = 0 ]; }
# run a program that can take long and may be stopped half way. Its number is in $child for the trap that stops it,
# which would otherwise wait for its end
child=
go() {
  local code
  "$@" &
  child=$!
  [ -z "$STOPPED" ] || kill "$child" 2> /dev/null
  while wait "$child"; code=$?; kill -0 "$child" 2> /dev/null; do :; done
  child=
  return "$code"
}
there() { [ -e "$1" ] || [ -L "$1" ]; }
isdir() { [ -d "$1" ] && [ ! -L "$1" ]; }
odd() { [ -e "$1" ] && [ ! -f "$1" ] && [ ! -d "$1" ]; }  # a pipe or a device: reading it can wait for ever
clean() {
  [ -n "$stage${NEAR[*]}" ] || return 0
  chmod -R -- u+rwX ${stage:+"$stage"} "${NEAR[@]}" 2> /dev/null
  rm -rf -- ${stage:+"$stage"} "${NEAR[@]}" || trouble "${stage:-${NEAR[*]}}" "this hidden folder could not be removed"
}
finish() {
  local code=$1
  trap '' TERM HUP PIPE USR1
  clean
  [ "$code" != 0 ] || [ "$TROUBLE" = 0 ] || code=1
  over "$code"; trap - EXIT; exit "$code"
}
new_stage() {
  random; stage=$1/.hpchub-new-$R OLD_IN=$1; trap 'finish $?' EXIT
  mkdir -m 700 -- "$stage" || { rmdir -- "$stage" 2> /dev/null; stage=; return 1; }
}
# FREE: the name $2, or "name (1).ext" and so on when it is taken in the folder $1; $3: d for a folder
free_name() {
  local stem=$2 ext= n=1
  if [ "$3" != d ]; then
    case $2 in
      ?*.tar.gz|?*.tar.bz2|?*.tar.xz) stem=${2%.tar.*}; ext=${2#"$stem"};;
      .*) case ${2#.} in *.*) stem=${2%.*}; ext=.${2##*.};; esac;;
      *.*) stem=${2%.*}; ext=.${2##*.};;
    esac
  fi
  FREE=$2
  while there "$1/$FREE"; do FREE="$stem ($n)$ext"; n=$((n + 1)); done
}
# move the link $1 over the file or link $2, never into the folder that leads to
move_link() { if [ -n "$GNU" ]; then mv -fT -- "$1" "$2"; else mv -fh -- "$1" "$2"; fi; }
# move $1 to the new name $2, never over anything; fails when it stayed where it was
mv_new() {
  local mode= at=$2
  if isdir "$1" && [ ! -w "$1" ]; then  # moving a folder writes in it
    mode=`mode_of "$1"` && chmod -- u+w "$1" || return 1
  fi
  move_new "$1" "$2"
  ! there "$1" || at=$1
  [ -z "$mode" ] || chmod -- "$mode" "$at" || trouble "$at" "who may open it could not be set"
  [ "$at" = "$2" ] && there "$2"
}
# say each name under $1 that is there already in $2 and has no answer; $3 is its name for people
check() {
  local e n
  there "$2" || return 0
  if isdir "$1" && [ -d "$2" ]; then
    for e in "$1"/*; do n=${e##*/}; check "$e" "$2/$n" "$3/$n"; done
  else
    answer_for "$3" "$OTHERS"
    [ -n "$ANSWER" ] || { say taken "$3"; UNANSWERED=1; }
  fi
}
# what the folder $1 gives to files made in it: its group (setgid) and its default access list, or "?"
passes_on() {
  local m g acl
  read -r m g < <(facts '%a %g' '%Mp%Lp %g' "$1" -L) || { echo '?'; return; }
  if [ -n "$LS_E" ]; then  # there every folder gives its group
    echo "g$g"; acl=$("$LS_E" -lde -- "$1/.") || { echo '?'; return; }
    printf '%s\n' "$acl" | tail -n +2; return
  fi
  case $m in [2367]???) printf 'g%s ' "$g";; esac
  command -v getfattr > /dev/null || return 0
  (set -o pipefail
   getfattr --absolute-names -d -m '^system.posix_acl_default$' -e hex -- "$1" 2> /dev/null | tail -n +2) || echo '?'
}
# NEAR_IN: a hidden folder in the folder $1 for what is new in it, when moving it there from $stage wouldn't do: $1 is a
# link, maybe to another disk (a move is a copy then), or gives its files another group or access list
near() {
  local to
  NEAR_IN=
  if [ ! -L "$1" ]; then
    [ -n "${GIVES+x}" ] || GIVES=`passes_on "$stage"`
    to=`passes_on "$1"`
    [ "$to" != "$GIVES" ] && [ -n "$to$OWN_GROUP" ] || return 0
  fi
  random; NEAR_IN=$1/.hpchub-new-$R
  mkdir -m 700 -- "$NEAR_IN" || { rmdir -- "$NEAR_IN" 2> /dev/null; return 1; }
  NEAR+=("$NEAR_IN")
}
# whether what is in $1 goes into the folder $2 that is there; $3 its name for people
into() { isdir "$1" && [ -d "$2" ] && answer_for "$3" && [ "$ANSWER" != keep ]; }
# put what is in the folder $1 into the folder $2
put_all() {
  local e n in=
  [ -w "$1" ] && [ -x "$1" ] || chmod -- u+rwx "$1"  # moving out of a folder writes in it
  for e in "$1"/*; do
    n=${e##*/}
    [ -z "$STOPPED" ] || return 0
    if ! there "$2/$n"; then
      if [ -z "$in" ]; then near "$2" || { fail "$3/$n"; continue; }; in=${NEAR_IN:--}; fi
      if [ "$in" != - ]; then  # made there, so it gets what a file made there gets
        go "${COPY_ALL[@]}" -- "$e" "$in/$n" || { fail "$3/$n"; continue; }
        e=$in/$n
      fi
    fi
    put "$e" "$2/$n" "$3/$n"
  done
}
put() {
  [ -z "$STOPPED" ] || return 0
  if into "$@"; then put_all "$@"; else put_one "$@"; fi
}
put_one() {
  local kind= answer
  if ! there "$2"; then
    if mv_new "$1" "$2"; then did ADDED; return; fi
    there "$2" && [ -z "$STOPPED" ] || { fail "$3"; return; }  # else: it came meanwhile
  fi
  answer_for "$3" "$OTHERS"; answer=$ANSWER
  if isdir "$1"; then
    kind=d
    if into "$@"; then TOTAL=$((TOTAL - 1)); count "$@"; put_all "$@"; return; fi
  fi
  case $answer in
    skip) did SAME;;
    keep)
      while :; do
        free_name "${2%/*}" "${2##*/}" "$kind"
        if mv_new "$1" "${2%/*}/$FREE"; then did ADDED; return; fi
        there "${2%/*}/$FREE" && [ -z "$STOPPED" ] || { fail "$3"; return; }
      done;;
    replace)
      if [ "$kind" = d ] || [ -d "$2" ]; then fail "$3"  # a file never replaces a whole folder, nor back
      elif [ -L "$1" ] && ! odd "$2"; then if move_link "$1" "$2" || ! there "$1"; then did REPLACED; else fail "$3"; fi
      else put_file "$@"; fi;;
    *) did FAILED; say taken "$3";;
  esac
}
# the content of $1 into the file $2. The time is only for looks (another person's file keeps its own)
put_file() {
  if odd "$1" || odd "$2"; then fail "$3"; echo "$3: a pipe or a device, not a file" >&2; return; fi
  if cmp -s -- "$1" "$2"; then did SAME
  else
    replace_file "$2" "$1"
    case $? in
      0) did REPLACED;;
      2) if [ -n "$STOPPED" ]; then did BACK; else fail "$3"; fi; return;;
      3) did FAILED; say blocked "$3"; return;;
      *) fail "$3"; return;;
    esac
  fi
  touch -r "$1" -- "$2" 2> /dev/null
}
# count into TOTAL what `put "$@"` will go through: a folder that is new there goes in one step
count() {
  local e n
  if into "$@"; then for e in "$1"/*; do n=${e##*/}; count "$e" "$2/$n" "$3/$n"; done
  else TOTAL=$((TOTAL + 1)); fi
}
# put $1 at $2 with the one answer $4 for it and everything in it; without an answer only as a new name
place() {
  OTHERS=$4; [ "$4" != keep ] || set_answer "$3" keep
  if [ -z "$4" ] || ! there "$1"; then TOTAL=1; else count "$1" "$2" "$3"; fi
  tell
  [ -z "$STOPPED" ] || return 0
  if ! there "$1"; then fail "$3"
  elif [ -n "$4" ]; then put "$1" "$2" "$3"
  elif mv_new "$1" "$2"; then did ADDED
  elif there "$2"; then did FAILED; say taken "$3"
  else fail "$3"; fi
}
"""


def account(line: str) -> bool:
    """Whether the very last line of a script says that all it was asked for is there and no step failed. line: its
    exit code, then account's numbers."""
    try:
        code, total, replaced, added, same, back, failed, trouble = map(int, line.split())
    except ValueError:  # quiet: cut off, so it proves nothing
        return False
    return not (code or back or failed or trouble) and replaced + added + same == total

# $1 folder, then names: "index<TAB>1 for a folder" for each that is there
TAKEN_SH = r"""
dir=$1; shift; i=0
[ ! -e "$dir" ] || [ -x "$dir" ] || { echo "No permission to look in $dir" >&2; exit 1; }
for n in "$@"; do
  if [ -e "$dir/$n" ] || [ -L "$dir/$n" ]; then f=0; [ -d "$dir/$n" ] && f=1; printf '%s\t%s\n' "$i" "$f"; fi
  i=$((i + 1))
done
"""


def run(ssh: SshMaster, script: str, args: list[str], data: bytes = b"",
        timeout: float = 3600, proved: bool = False) -> list[tuple[str, str]]:
    """A script on the login node (so it doesn't end with the job), data on its stdin; the (word, name) pairs it
    said. FsError with its last error when it fails; Taken when it says names are taken. proved: it fails too when the
    script doesn't say at its very end that all is done (PLACE_SH)."""
    argv = ssh.argv(f"bash -c {quote(script)} _ " + " ".join(quote(a) for a in args))
    res = subprocess.run(argv, input=data, capture_output=True, timeout=timeout, env=ssh_bridge.env_for(argv),
                         **no_window())
    said = read_said(res.returncode, res.stdout, res.stderr)
    if proved and not (said and said[-1][0] == "over" and account(said[-1][1])):
        why = res.stderr.decode(errors="replace").strip().splitlines()
        raise FsError(why[-1] if why else t("backend.files.endUnknown"))
    return said


def read_said(code: int, out: bytes, err: bytes) -> list[tuple[str, str]]:
    parts = text(out).split("\0")
    said = list(zip(parts[::2], parts[1::2]))
    why = err.decode(errors="replace").strip().splitlines()
    if taken_ := [n for w, n in said if w == "taken"]:
        raise refused(taken_)
    if blocked := [n for w, n in said if w == "blocked"]:
        applog.note(f"files: {len(blocked)} could not be put in place: {' / '.join(why[-3:])}")
        raise FsError(t("backend.files.notPlaced", names=listed(blocked), error=why[-1] if why else ""))
    if code != 0:
        raise FsError(why[-1] if why else t("backend.files.commandFailed"))
    return said


def only_one(said: list[tuple[str, str]]) -> str:
    if not said:
        raise FsError(t("backend.files.commandFailed"))
    return said[0][1]


@dataclass
class There:
    name: str
    folder: bool


def taken(ssh: SshMaster, folder: str, names: list[str]) -> list[There]:
    """Those of names that are in folder already (a folder that isn't there yet has none)."""
    if not names:
        return []
    res = ssh.run(f"bash -c {quote(TAKEN_SH)} _ {quote(folder)} "
                  + " ".join(quote(n) for n in names), timeout=60)
    if res.returncode != 0:  # never read as "nothing is there"
        said = res.stderr.strip().splitlines()
        raise FsError(said[-1] if said else t("backend.files.commandFailed"))
    out = []
    for line in res.stdout.splitlines():
        i, _, is_dir = line.partition("\t")
        if i.isdigit() and int(i) < len(names):
            out.append(There(names[int(i)], is_dir == "1"))
    return out


def free_name(ssh: SshMaster, folder: str, name: str, is_dir: bool) -> str:
    return only_one(run(ssh, PLACE_SH + 'free_name "$1" "$2" "$3"; say free "$FREE"',
                    [folder, name, "d" if is_dir else "f"], timeout=60))


@dataclass
class Spot:
    """Where something lands: its name there and what to do with what is there ("" when that name is free)."""
    name: str
    answer: str = ""
    skipped: bool = False  # a file that stays out: the one there stays


def settle(ssh: SshMaster, folder: str, name: str, is_dir: bool, answer: str) -> Spot:
    """The spot for name in folder by the person's answer; Taken when it is there and there is no answer."""
    found = taken(ssh, folder, [name])
    return decide(name, is_dir, answer, found[0] if found else None, lambda: free_name(ssh, folder, name, is_dir))


def decide(name: str, is_dir: bool, answer: str, there: There | None, free: Callable[[], str]) -> Spot:
    answer_ok(answer)
    if there is None:
        return Spot(name)
    if not answer:
        raise refused([name])
    if answer == "keep":
        return Spot(free())
    if answer == "skip" and not (is_dir and there.folder):
        return Spot(name, answer, skipped=True)
    if is_dir != there.folder:
        raise FsError(t("backend.files.folderThere" if there.folder else "backend.files.fileThere", name=name))
    return Spot(name, answer)


# $1 the hidden folder, $2 a name in it, $3 the folder it goes to, $4 the answer for it and everything inside
PLACE_ONE_SH = PLACE_SH + r"""
stage=$1 OLD_IN=$3; place "$stage/$2" "$3/$2" "$2" "$4"
stage=  # the rest of an upload still lands in it: only what was made on the way goes now
all_done; finish $?
"""


@dataclass
class Stage:
    """A hidden folder in folder on the cluster, for an upload to land in before it is put in its place."""
    ssh: SshMaster
    folder: str
    path: str = field(init=False, default="")

    def __enter__(self) -> "Stage":
        res = self.ssh.on_login(f"mktemp -d -- {quote(self.folder.rstrip('/') + '/.hpchub-new-XXXXXXXXXXXX')}",
                                timeout=60)
        self.path = res.stdout.strip()
        if res.returncode != 0 or not self.path:
            said = res.stderr.strip().splitlines()
            raise FsError(said[-1] if said else t("backend.files.uploadFailed"))
        return self

    def place(self, name: str, answer: str) -> None:
        run(self.ssh, PLACE_ONE_SH, [self.path, name, self.folder.rstrip("/"), answer], proved=True)

    def __exit__(self, *_exc) -> None:
        try:
            run(self.ssh, PLACE_SH + 'stage=$1; clean', [self.path], timeout=600)
        except (FsError, OSError, subprocess.SubprocessError) as e:  # the connection went: say what stays behind
            (getattr(self.ssh, "log", None) or applog.note)(f"files: {self.path} is left on the cluster: {e}")


def _unpack(name: str) -> str:
    """The shell line that unpacks the archive "$1" into "$stage"."""
    if name.endswith(".zip"):  # unzip's 1: only warnings, everything came out
        return 'unzip -oq "$1" -d "$stage"; [ $? -le 1 ] || BROKE=1'
    if name.endswith((".tar.gz", ".tgz", ".tar", ".tar.bz2", ".tar.xz")):
        return 'tar xf "$1" -C "$stage" || BROKE=1'
    raise FsError(t("backend.files.notArchive"))


def extract_script(name: str) -> str:
    """$1 the archive (./name), $2 its folder, $3 the answer for names without their own; stdin: name, NUL, answer,
    NUL... Everything is unpacked aside first; a taken name without an answer stops it before anything moves. When the
    archive can't be unpacked whole, what came out only goes to free names, and it fails."""
    return PLACE_SH + rf"""
cd -- "$2" || exit 1
while LC_ALL=C IFS= read -r -d '' k && IFS= read -r -d '' v; do set_answer "$k" "$v"; done
OTHERS=$3
new_stage . || exit 1
BROKE= UNANSWERED=
{_unpack(name)}
chmod -- u+rwx "$stage"  # the archive's own ./ may be read-only
[ -z "$BROKE" ] || {{ no_answers; OTHERS=skip; }}
for e in "$stage"/*; do n=${{e##*/}}; check "$e" "./$n" "$n"; done
[ -z "$UNANSWERED" ] || exit 0
for e in "$stage"/*; do n=${{e##*/}}; count "$e" "./$n" "$n"; done
for e in "$stage"/*; do n=${{e##*/}}; put "$e" "./$n" "$n"; done
[ -z "$BROKE" ] && all_done
"""


def extract(ssh: SshMaster, path: str, answers: dict[str, str] | None = None, others: str = "") -> None:
    """Unpack an archive into the folder it is in. answers: by name in the archive; others: for the rest."""
    folder, name = posixpath.split(path)
    data = "".join(f"{k}\0{answer_ok(v)}\0" for k, v in (answers or {}).items()).encode("utf-8", "surrogateescape")
    run(ssh, extract_script(name), ["./" + name, folder or "/", answer_ok(others)], data, proved=True)


# $1 the archive (./name), $2 its folder, $3 the most to name: "there" and each file in it that is in the folder
# already (a file where the archive has a folder too), then "count" and how many there are
INSIDE_SH = r"""
cd -- "$2" || exit 1
say() { printf '%s\0%s\0' "$1" "$2"; }
there() { [ -e "$1" ] || [ -L "$1" ]; }
found() { n=$((n + 1)); [ $n -gt "$most" ] || say there "$1"; }
# whether the folder $1 was looked at before; now it is
if [ "${BASH_VERSINFO[0]}" -ge 4 ]; then
  declare -A LOOKED
  looked() { [ -n "${LOOKED["x$1"]-}" ] || { LOOKED["x$1"]=1; return 1; }; }
else
  LOOKED=/
  looked() { case $LOOKED in *"//$1//"*) return 0;; esac; LOOKED=$LOOKED/$1//; return 1; }
fi
names() {
  case $1 in
    (*.zip) unzip -Z1 "$1";;
    (*) if tar --version | grep -q GNU; then tar tf "$1" --quoting-style=literal; else tar tf "$1"; fi;;
  esac
}
n=0; most=$3
while LC_ALL=C IFS= read -r p; do
  while case $p in ./*) true;; *) false;; esac; do p=${p#./}; done
  case $p in '') continue;; */) p=${p%/}; up=$p;; */*) up=${p%/*};; *) up=;; esac
  [ "$up" = "$p" ] || ! there "./$p" || found "$p"
  while [ -n "$up" ] && ! looked "$up"; do  # the folders it is in
    [ -d "./$up" ] || ! there "./$up" || found "$up"
    case $up in */*) up=${up%/*};; *) up=;; esac
  done
done < <(names "$1")
say count $n
"""


def taken_inside(ssh: SshMaster, path: str) -> tuple[list[str], int]:
    """(names, how many): the files in an archive that are in its folder already. Only to ask with: unpacking looks
    again itself."""
    folder, name = posixpath.split(path)
    _unpack(name)  # refuses anything but an archive
    said = run(ssh, INSIDE_SH, ["./" + name, folder or "/", str(MOST_ASKED)], timeout=600)
    count = next((int(n) for w, n in said if w == "count"), 0)
    return [n for w, n in said if w == "there"], count
