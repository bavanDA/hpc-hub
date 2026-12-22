"""Files on a cluster, through the SSH master: list, read, write, zip, copy."""

import base64
import hashlib
import json
import os
import posixpath
import re
import shlex
import subprocess
import threading
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import BinaryIO

from ..core import applog, hub_dir, ssh_bridge, stall
from ..core.paths import no_window
from ..core.ssh import SshMaster
from ..core.sums import SUM, TOOLS
from ..core.text import t
from . import transfer

LIST_FORMAT = r"%Y\t%s\t%T@\t%f\0"  # \0 ends an entry: a file name can hold a newline, never a NUL
# the same listing where find has no -printf (macOS and the BSDs, which have perl)
LIST_PERL = r"""my $d = shift; opendir(my $h, $d) or die "$d: $!\n";
for my $n (readdir $h) {
  next if $n eq "." or $n eq "..";
  my @l = lstat "$d/$n" or next;
  my $k = !stat("$d/$n") ? "N" : -d _ ? "d" : -f _ ? "f" : -p _ ? "p" : -S _ ? "s" : -b _ ? "b" : "c";
  printf "%s\t%d\t%d\t%s\0", $k, $l[7], $l[9], $n;
}"""
MAX_READ = 64 * 1024 * 1024
UPLOAD_CHECK = 2.0  # seconds between asks for an upload's size on the cluster


class FsError(Exception):
    pass


@dataclass
class Entry:
    name: str
    kind: str  # d, f, l (broken link) ...
    size: int
    mtime: float

    @property
    def is_dir(self) -> bool:
        return self.kind == "d"


def ext(name: str) -> str:
    """Lower-case extension, keeping .tar.gz and friends whole."""
    low = name.lower()
    for multi in (".tar.gz", ".tar.bz2", ".tar.xz"):
        if low.endswith(multi):
            return multi
    return posixpath.splitext(low)[1]


def q(path: str) -> str:
    return shlex.quote(path)


def q_start(path: str) -> str:
    """q(path) for find's starting point: a path that starts with "-" would be read as find's own words ("-delete"
    deletes), and so would "(", ")", "!" or ",", so they go as "./-name"."""
    return q("./" + path if path.startswith("-") or path in ("(", ")", "!", ",") else path)


def parse_listing(text: str) -> list[Entry]:
    """Entries from find -printf LIST_FORMAT: ended by NUL (a name can hold a newline); a listing without NULs is
    read a line at a time."""
    out = []
    for line in text.split("\0") if "\0" in text else text.splitlines():
        parts = line.split("\t", 3)
        if len(parts) != 4 or parts[3] in (".", ".."):
            continue
        kind, size, mtime, name = parts
        try:
            out.append(Entry(name, kind, int(size), float(mtime)))
        except ValueError as e:  # left out of the listing: say which, so a missing file can be explained
            applog.note(f"files: a listing line can't be read, so {name!r} isn't shown: {e}")
            continue
    return sorted(out, key=lambda e: (not e.is_dir, e.name.lower()))


def _run(ssh: SshMaster, command: str, timeout: float = 120) -> str:
    res = ssh.run(command, timeout=timeout)
    if res.returncode != 0:
        err = res.stderr.strip()
        raise FsError(err.splitlines()[-1] if err else t("backend.files.failed", error=command))
    return res.stdout


def _long(ssh: SshMaster, command: str, timeout: float) -> None:
    """On the login node, so it doesn't end with the job."""
    res = ssh.on_login(command, timeout=timeout)
    if res.returncode != 0:
        raise FsError(res.stderr.strip() or t("backend.files.commandFailed"))


_homes: "weakref.WeakKeyDictionary[SshMaster, str]" = weakref.WeakKeyDictionary()  # login -> its $HOME


def home(ssh: SshMaster) -> str:
    """$HOME on the cluster, asked once per login (it can't change while one lasts): a path with ~ (the Files page's
    first listing, an editor tab checked every 10 s) would otherwise cost a trip to the cluster every time."""
    try:
        return _homes[ssh]
    except (KeyError, TypeError):  # quiet: not asked yet (TypeError: a stand-in that can't be a weak key)
        pass
    found = _run(ssh, 'printf %s "$HOME"').strip()
    if found:  # nothing printed: asked again next time
        try:
            _homes[ssh] = found
        except TypeError:  # quiet: a stand-in that can't be a weak key; asked again next time
            pass
    return found or "/"


def with_home(home_dir: str, path: str) -> str:
    """~ and ~/x with your home put in; any other path (~name/x too) as it is."""
    return home_dir + path[1:] if path == "~" or path.startswith("~/") else path


USER_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")


def expand(ssh: SshMaster, path: str) -> str:
    """~/x -> /home/you/x (asks the cluster only when needed). ~name/x is name's home, as the cluster's shell says
    (POSIX tilde-prefix), or the path as it is when there is no such user: never your home with name glued on."""
    if path == "~" or path.startswith("~/"):
        return with_home(home(ssh), path)
    name, slash, rest = path[1:].partition("/")
    if path.startswith("~") and USER_NAME.fullmatch(name):  # only a user name's characters reach the shell
        found = _run(ssh, f"printf %s ~{name}").strip()
        if found.startswith("/"):
            return found.rstrip("/") + slash + rest if found != "/" else "/" + rest
    return path


def list_dir(ssh: SshMaster, path: str) -> list[Entry]:
    # -H: if path is a link to a folder (Yale's ~/project_pi_xyz), list the folder it points to. base64: the
    # listing comes back as bytes, so a CR or newline in a name isn't turned into a line end on the way
    gnu = f"find -H {q_start(path)} -mindepth 1 -maxdepth 1 -printf {q(LIST_FORMAT)}"
    raw = _run(ssh, f"set -o pipefail; case ${{OSTYPE-}} in darwin*|*bsd*) perl -e {q(LIST_PERL)} -- {q(path)};; "
                    f"*) {gnu};; esac | base64 -w0", timeout=60)
    return parse_listing(base64.b64decode(raw.strip()).decode("utf-8", "replace"))


# Where people keep work on clusters: $HOME, $SCRATCH/$PROJECT/$WORK, site scratch/project trees, links in ~.
PLACES = r"""
emit() { [ -d "$2" ] && printf '%s	%s	%s
' "$1" "$2" "$(readlink -f "$2")"; }
emit Home "$HOME"
for v in SCRATCH PROJECT WORK; do eval "p=\${$v:-}"; [ -n "$p" ] && emit "$(printf %s "$v" | tr A-Z a-z)" "$p"; done
for p in /scratch/$USER /scratch/*/$USER /mmfs1/scratch/*/$USER /project/*/$USER /mmfs1/project/*/$USER \
         /nfs/*/project/*/$USER /nfs/*/scratch/*/$USER /expanse/lustre/projects/*/$USER \
         /expanse/lustre/scratch/$USER/temp_project /gpfs/*/$USER /work/$USER; do
  [ -d "$p" ] || continue
  d=$(dirname "$p"); emit "$(basename "$(dirname "$d")")/$(basename "$d")" "$p"
done 2>/dev/null
find "$HOME" -mindepth 1 -maxdepth 1 -type l -xtype d -printf '%f\0' 2>/dev/null | sort -z |
  while IFS= read -r -d '' n; do case $n in *$'\n'*|*$'\t'*) continue;; esac; emit "$n" "$HOME/$n"; done
"""


@dataclass
class Place:
    """A folder people keep work in. label: the cluster's name for it, or Home, Project, Scratch (English, for
    logs); kind: home, project or scratch ("" for others), what the app compares and shows in its words; group:
    the group in "Project (mygroup)" when there are several."""
    label: str
    path: str
    kind: str = ""
    group: str = ""

    def __post_init__(self):
        if not self.kind:  # a place made with only its label (older code, tests): its kind from the label
            word, _, rest = self.label.partition(" (")
            if word in KINDS and (not rest or rest.endswith(")")):
                self.kind, self.group = KINDS[word], self.group or rest[:-1]


KINDS = {"Home": "home", "Project": "project", "Scratch": "scratch"}


def parse_places(text: str) -> list[Place]:
    """One place per real folder, first label wins."""
    seen, out = set(), []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 3 or not parts[1]:
            continue
        label, path, real = parts
        if real in seen:
            continue
        seen.add(real or path)
        out.append(Place(label.strip("/") or path, path))
    return out


def places(ssh: SshMaster) -> list[Place]:
    return parse_places(ssh.run(f"bash -c {q(PLACES)}", timeout=30).stdout)


def storage(found: list[Place]) -> list[Place]:
    """Home, Project and Scratch out of the places; "Project (mygroup)" when there are several."""
    picked = []
    for p in found:
        low = p.path.lower()  # scratch first: Expanse scratch is .../scratch/you/temp_project
        kind = "Home" if p.kind == "home" else "Scratch" if "scratch" in low else "Project" if "project" in low else ""
        if kind:
            picked.append((kind, p))
    kinds = [k for k, _ in picked]
    out = []
    for k, p in picked:
        group = "" if kinds.count(k) == 1 else p.label.rsplit("/", 1)[-1]
        out.append(Place(f"{k} ({group})" if group else k, p.path, KINDS[k], group))
    return out


def head_bytes(ssh: SshMaster, path: str, n: int) -> bytes:
    """Up to the first n bytes (plus one, so callers can tell it was cut)."""
    res = ssh.run(f"set -o pipefail; head -c {int(n) + 1} -- {q(path)} | base64 -w0", timeout=300, fast=True)
    if res.returncode != 0:
        raise FsError(res.stderr.strip() or t("backend.files.couldNotReadFile"))
    return base64.b64decode(res.stdout)


def read_bytes(ssh: SshMaster, path: str, limit: int = MAX_READ) -> bytes:
    data = head_bytes(ssh, path, limit)
    if len(data) > limit:
        raise FsError(t("backend.files.fileTooLarge", mb=limit // (1024 * 1024)))
    return data


# Shell: `replace_file PATH [SOURCE]` puts SOURCE (or stdin) in the file PATH points to, through a link (the link stays
# a link). Nobody gets more access than before, and nobody loses it: the new content goes to a temp file next to it
# that takes the old one's place, but only when that file provably has the same mode, owner, group and ACL and there is
# no hard link to keep; checked before the content goes in. Otherwise (a colleague's file, a folder you may not write
# in, an ACL that can't be copied) the file itself is written, once the new content is on the cluster whole, with a
# copy of the old content at hand until that worked. A new file gets the usual umask mode.
# chmod and chgrp take their -- first: macOS and the BSDs take one after the mode for a file's name.
REPLACE_SH = r"""
still() { :; }  # a script's own last look at the file $1, right before its content changes; fails to stop that
GNU=; ! mv --version > /dev/null 2>&1 || GNU=1
# the ls that lists an ACL with -e; a Mac's own one is asked also when GNU's tools come first in PATH
LS_E=; [ -n "$GNU" ] || LS_E=ls
[ "$(uname)" != Darwin ] || LS_E=/bin/ls
# what stat says of $3, by GNU's format $1 or BSD's $2 (a Mac's own tools); $4: -L follows a link
facts() { if [ -n "$GNU" ]; then stat $4 -c "$1" -- "$3"; else stat $4 -f "$2" -- "$3"; fi; }
mode_of() { facts %a %Mp%Lp "$1" "$2"; }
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
  chgrp -- "$(facts %g %g "$1")" "$2" 2> /dev/null
  if [ -n "$GNU" ]; then  # a cp built without xattr (Homebrew's) refuses the first
    cp --attributes-only --preserve=mode,xattr -- "$1" "$2" 2> /dev/null ||
      cp --attributes-only --preserve=mode -- "$1" "$2" 2> /dev/null
  else chmod -- "$(mode_of "$1")" "$2" 2> /dev/null; fi
  was=$(access_of "$1") && now_is=$(access_of "$2") && [ "$was" = "$now_is" ]
}
# write the content of $2 into the file $1 itself; a copy of the old content waits in the folder $3, or in $4 when $3
# has no room for it
write_over() {
  [ -w "$1" ] || { echo "No permission to write to $1" >&2; return 1; }
  for place in "$3" "${4:-}"; do
    [ -n "$place" ] && old=$(mktemp -- "$place/hpchub-old-XXXXXX") || { old=; continue; }
    if cat -- "$1" > "$old"; then break; fi
    rm -f -- "$old"; old=
  done
  [ -n "$old" ] || return 1
  link=
  # not in the folder of cut saves: a link there, so that a killed save is found on this node all the same
  case $3 in "${old%/*}") ;; */cut-saves/*) ln -s -- "$old" "$3/${old##*/}" 2> /dev/null && link=$3/${old##*/};; esac
  if cat -- "$2" > "$1"; then rm -f -- "$old" ${link:+"$link"}; return 0; fi
  if cat -- "$old" > "$1"; then
    rm -f -- "$old" ${link:+"$link"}; echo "Could not write to $1. It is as it was before" >&2
  else
    echo "Writing to $1 stopped part way. The file as it was before is $old on $(hostname)" >&2
  fi
  return 1
}
replace_file() {
  # x after readlink's own newline: $(...) drops trailing newlines, and a name can end in one
  target=$(readlink -f -- "$1" 2>/dev/null && printf x) && [ "$target" != x ] && target=${target%?x} || target=$1
  case $target in */*) dir=${target%/*}; base=${target##*/};; *) dir=.; base=$target;; esac
  from=${2:-/dev/stdin}
  if [ ! -e "$target" ]; then
    tmp=$(mktemp -- "${dir:-/}/.$base.hpchub-XXXXXX") || return 1
    cat -- "$from" > "$tmp" && chmod -- "$(printf %o $((0666 & ~$(umask))))" "$tmp" &&
      mv -f -- "$tmp" "$target" || { rm -f -- "$tmp"; return 1; }
    return 0
  fi
  if [ -O "$target" ] && [ "$(facts %h %l "$target")" = 1 ] &&
      tmp=$(mktemp -- "${dir:-/}/.$base.hpchub-XXXXXX" 2> /dev/null); then
    exec 8> "$tmp"  # opened now: the file's own mode may not let you write to it
    if same_access "$target" "$tmp"; then
      if cat -- "$from" >&8 && exec 8>&- && still "$target" && mv -f -- "$tmp" "$target"; then return 0; fi
      exec 8>&-; rm -f -- "$tmp"; return 1
    fi
    exec 8>&-; rm -f -- "$tmp"
  fi
  if [ -n "${2:-}" ]; then
    still "$target" || return 1
    aside=$(cut_place "$target" 2> /dev/null) || aside=${TMPDIR:-/tmp}
    write_over "$target" "$2" "$aside" "${TMPDIR:-/tmp}"; code=$?
    case $aside in */cut-saves/*) rmdir -- "$aside" 2> /dev/null;; esac  # not empty: the old text has to stay
    return $code
  fi
  held=$(mktemp -- "${TMPDIR:-/tmp}/hpchub-new-XXXXXX") || return 1
  cat > "$held" && write_over "$target" "$held" "${TMPDIR:-/tmp}"; code=$?
  rm -f -- "$held"; return $code
}
"""

# Shell: `whole FILE BYTES [SHA]` puts stdin in FILE, and fails when fewer than BYTES came (a lost connection ends stdin
# as a finished upload does) or their sha256 is another one. Without SHA more is fine, a log can grow while it is sent.
WHOLE_SH = SUM + r"""
sha_of() { hpchub_sum < "$1"; }
no_sum() { echo "There is no TOOLS here to check the file with, so nothing was saved" >&2; }
whole() {
  cat > "$1" || return 1
  [ "$(wc -c < "$1")" -ge "$2" ] || { echo "Only part of the file arrived, so nothing was saved" >&2; return 1; }
  [ -n "${3:-}" ] || return 0
  hpchub_sum < /dev/null > /dev/null || { no_sum; return 1; }
  [ "$(sha_of "$1")" = "$3" ] || { echo "The file didn't arrive as it was sent, so nothing was saved" >&2; return 1; }
}
""".replace("TOOLS", TOOLS)

# Shell: lock_9 locks the open file 9, for SECONDS at most (then 75, someone else has it; 1: nothing here can lock). An
# fcntl lock is seen on every node of the cluster; on GPFS flock only counts on its own node. Taken for the open file
# (37: F_OFD_SETLK), it stays when python ends. A python3 that hangs, prints, or finds a struct.py of yours changes
# nothing: only its own word for a lock counts. One that hung ($hung) isn't asked again by the same script.
LOCK_SH = r"""
hung=
limit() { if command -v timeout > /dev/null 2>&1; then timeout -k 1 "$@"; else shift; "$@"; fi; }
lock_9() {
  local until said ended got wait=3
  until=$((SECONDS + ${1:-20}))
  while [ -z "$hung" ] && [ "$(uname)" = Linux ]; do  # a Mac without python3 opens a window that offers to install it
    said=$(limit $wait python3 -I -S -c '
import fcntl, struct
try:
    fcntl.fcntl(9, 37, struct.pack("hhqqi4x", fcntl.F_WRLCK, 0, 0, 0, 0))
    print("hub:locked")
except OSError as e:
    if e.errno in (11, 13): print("hub:busy")' 2> /dev/null); ended=$?
    case $said in
      *hub:locked*) return 0;;
      *hub:busy*) [ $SECONDS -lt $until ] || return 75; sleep 0.1;;
      # it can start slowly, from a disk nobody read for a while: once more, with more time
      *) case $wait:$ended in 3:124|3:137) wait=9;; 9:124|9:137) hung=1;; *) break;; esac;;
    esac
  done
  flock -w "${1:-20}" -E 75 9 2> /dev/null; got=$?
  [ $got = 0 ] || [ $got = 75 ] || got=1
  return $got
}
"""

# Shell: `cut_place PATH` makes and prints a folder of your own for the old text of a file that is written itself: a
# killed save leaves it there, in your home on every node, and `cut_save PATH` finds it when the file is opened.
CUT_SH = SUM + r"""
cut_key() { printf %s "$1" | hpchub_sum | cut -c1-16; }  # nothing: no file's, so no folder is made or looked for
cut_place() {
  key=$(cut_key "$1"); [ -n "$key" ] || return 1
  """ + hub_dir.PRIVATE + r""" && mkdir -p "$HOME/.hpc-hub/cut-saves" &&
    mktemp -d "$HOME/.hpc-hub/cut-saves/$key-XXXXXX"
}
# no save of the file $1 runs now. Where nothing can lock, one that began over an hour ago ($2) counts as ended
no_save_runs() {
  local got=1
  if { exec 9<> "$1"; } 2> /dev/null; then lock_9 0; got=$?; exec 9>&-; fi  # not in a subshell: it would forget $hung
  [ $got = 0 ] || { [ $got != 75 ] && [ -n "$(find "$2" -maxdepth 0 -mmin +60)" ]; }
}
# prints where the text of the file $1 from before a cut save is, a tab, and the node when only that one has it; until
# its folder has a file "told" (the app makes it once it has the answer)
cut_save() {
  key=$(cut_key "$1"); [ -n "$key" ] || return 0
  for d in "$HOME/.hpc-hub/cut-saves/$key"-*; do
    [ -d "$d" ] && [ ! -e "$d/told" ] && [ -n "$(find "$d" -maxdepth 0 -mmin +1)" ] || continue
    no_save_runs "$1" "$d" || continue
    for f in "$d"/hpchub-old-*; do
      [ -f "$f" ] && [ -O "$f" ] || continue
      # all of it is in the file still: stopped before or after the writing
      if head -c "$(wc -c < "$f")" -- "$1" | cmp -s - "$f"; then
        [ ! -L "$f" ] || rm -f -- "$(readlink -- "$f")"
        rm -f -- "$f"
      else printf '%s\t%s\n' "$f" "$([ ! -L "$f" ] || hostname)"; fi
    done
    rmdir -- "$d" 2> /dev/null
  done
  return 0
}
"""

# Shell: a save in steps, for a script that looks at the file in between: `receive PATH BYTES SHA` (stdin goes to the
# temp file $sent; $at is the file PATH points to), then `lock_file`, then the script's check, then
# `put_in_place`, or `put_if_new` (2 when there is a file by now). `save_file PATH BYTES SHA` is all
# of them.
SAVE_STEPS_SH = LOCK_SH + CUT_SH + REPLACE_SH + WHOLE_SH + r"""
sent=
trap '[ -z "$sent" ] || rm -f -- "$sent"' EXIT
trap 'exit 1' HUP INT TERM
receive() {
  # x after readlink's own newline: $(...) drops trailing newlines, and a name can end in one
  at=$(readlink -f -- "$1" 2>/dev/null && printf x) && [ "$at" != x ] && at=${at%?x} || at=$1
  case $at in */*) near=${at%/*}/.${at##*/};; *) near=./.$at;; esac
  for left in "$near".hpchub-??????; do  # of a save killed days ago: ours by name, owner and age
    [ -f "$left" ] && [ ! -L "$left" ] && [ -O "$left" ] && [ -n "$(find "$left" -maxdepth 0 -mmin +1440)" ] &&
      rm -f -- "$left"
  done
  if ! sent=$(mktemp -- "$near.hpchub-XXXXXX" 2> /dev/null); then
    # a file of yours in a folder you may not write in
    if [ -e "$at" ]; then sent=$(mktemp -- "${TMPDIR:-/tmp}/hpchub-new-XXXXXX") || return 1
    else sent=$(mktemp -- "$near.hpchub-XXXXXX") || return 1; fi
  fi
  whole "$sent" "$2" "$3"
}
# One save of a file at a time. The lock is on the file itself, so there is no lock file to leave behind, and it ends
# with the script, killed or not. The file may be another one once the lock is there (the save before put its own in
# place): then that one is locked. Where nothing can lock, there is only the script's check.
# Which file is open is known from its path, the same before and after: macOS answers something else for /dev/fd/9.
# A file that is another one at every look is not saved, and that is said: the text is still in the app.
id_at() { stat -L -c %d:%i -- "$at" 2>/dev/null; }
lock_file() {
  local until id got tries=0
  until=$((SECONDS + 60))
  while [ -e "$at" ]; do
    tries=$((tries + 1))
    [ $tries -le 100 ] && [ $SECONDS -le $until ] ||
      { echo "The file keeps changing, so it wasn't saved. Try again" >&2; return 1; }
    id=$(id_at)
    { exec 9<"$at"; } 2>/dev/null || return 0
    [ "$id" = "$(id_at)" ] || continue
    { exec 9<>/dev/fd/9; } 2>/dev/null  # fcntl and NFS only lock a file that is open for writing
    lock_9; got=$?
    [ $got != 75 ] || { echo "Another save of this file isn't done yet" >&2; return 1; }
    [ $got = 0 ] || return 0
    [ "$id" != "$(id_at)" ] || return 0
  done
  return 0
}
# all bytes are here: a connection that ends now doesn't stop it halfway
put_in_place() { trap '' HUP INT TERM; replace_file "$at" "$sent"; }
put_if_new() {
  chmod -- "$(printf %o $((0666 & ~$(umask))))" "$sent" || return 1
  ln -- "$sent" "$at" 2>/dev/null && return 0  # fails when there is one, also one made just now
  [ ! -e "$at" ] && [ ! -L "$at" ] || return 2
  put_in_place  # a disk without hard links
}
save_file() { receive "$1" "$2" "$3" && lock_file && put_in_place; }
"""


def _piped(code: int, out: bytes, err: bytes) -> str:
    if code != 0:
        said = err.decode(errors="replace").strip().splitlines()
        raise FsError(said[-1] if said else t("backend.files.couldNotSaveFile"))
    return out.decode(errors="replace")


def pipe(ssh: SshMaster, script: str, args: list[str], data: bytes, timeout: float = 300) -> str:
    """Run a bash script on the cluster with args, data on its stdin. Its stdout; FsError with its last error."""
    cmd = f"bash -c {q(script)} _ " + " ".join(q(a) for a in args)
    argv = ssh.node_argv(cmd)
    res = subprocess.run(argv, input=data, capture_output=True, timeout=timeout, env=ssh_bridge.env_for(argv),
                         **no_window())
    return _piped(res.returncode, res.stdout, res.stderr)


PIECE = 64 * 1024


def pipe_file(ssh: SshMaster, script: str, args: list[str], data: BinaryIO, sent: Callable[[int], None],
              timeout: float = 900) -> str:
    """pipe for an open file, a piece at a time: sent(bytes so far) after each, for a percentage."""
    cmd = f"bash -c {q(script)} _ " + " ".join(q(a) for a in args)
    argv = ssh.node_argv(cmd)
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env=ssh_bridge.env_for(argv), **no_window())
    late = threading.Timer(timeout, p.kill)  # a dead connection leaves the write below waiting for ever
    late.start()
    try:
        n = 0
        try:
            while piece := data.read(PIECE):
                p.stdin.write(piece)
                n += len(piece)
                sent(n)
            p.stdin.flush()
        except (BrokenPipeError, OSError):  # quiet: the script ended early; its own error says why, below
            pass
        out, err = p.communicate()
    finally:
        late.cancel()
        if p.poll() is None:
            p.kill()
            p.wait()
    return _piped(p.returncode, out, err)


def sizes(data: bytes) -> list[str]:
    """What `whole` checks the bytes by."""
    return [str(len(data)), hashlib.sha256(data).hexdigest()]


def write_bytes(ssh: SshMaster, path: str, data: bytes) -> None:
    pipe(ssh, SAVE_STEPS_SH + 'save_file "$1" "$2" "$3"', [path, *sizes(data)], data)


# Shell: copy the file $1 to $1.bad (taken: $1.bad2, $1.bad3, ...) and print where it went. A copy that is the
# same already is the one printed, so a file that stays unreadable isn't copied again each time it is read.
KEEP_BAD_SH = r"""
f=$1; b=$f.bad; n=1
while [ -e "$b" ] || [ -L "$b" ]; do
  if cmp -s -- "$f" "$b"; then printf %s "$b"; exit 0; fi
  n=$((n + 1)); b=$f.bad$n
done
cp -p -- "$f" "$b" && printf %s "$b"
"""


def keep_bad_copy(ssh: SshMaster, path: str) -> str:
    """A copy of a list file that can't be read, next to it, before HPC Hub writes over it; where it is. FsError when
    it can't be made. 2026-12-07: a half-written list was read as empty and the next save lost it for good."""
    return _run(ssh, f"bash -c {q(KEEP_BAD_SH)} keep {q(path)}", timeout=60).strip()


def mkdir(ssh: SshMaster, path: str) -> None:
    _run(ssh, f"mkdir -p -- {q(path)}")


def rename(ssh: SshMaster, src: str, dst: str) -> None:
    _run(ssh, f"test ! -e {q(dst)} && mv -- {q(src)} {q(dst)} || {{ echo 'Name already exists' >&2; exit 1; }}")


# Shell: move each argument after the first into the folder $1; one whose name is taken there stays put and is
# printed as "taken", NUL, its name, NUL; one that is the folder itself or holds it as "inside" (NULs: a name can
# hold any other character)
MOVE_SH = r"""
# names by parameter expansion, and an x after pwd's output: $(...) drops trailing newlines, and a name can end in one
phys() { p=$(cd -- "$1" && pwd -P && printf x) && p=${p%?x}; }
say() { printf '%s\0%s\0' "$1" "$2"; }
dst=$1; shift
[ -d "$dst" ] || { echo "$dst is not a folder" >&2; exit 1; }
phys "$dst" || exit 1; real=$p
for src in "$@"; do
  while case $src in ?*/) true;; *) false;; esac; do src=${src%/}; done
  name=${src##*/}
  case $src in */*) dir=${src%/*}; dir=${dir:-/};; *) dir=.;; esac
  phys "$dir" || p=; s=$p/$name
  case "$real/" in "$s"/*) say inside "$name"; continue;; esac
  [ "$p" = "$real" ] && continue
  if [ -e "$dst/$name" ] || [ -L "$dst/$name" ]; then say taken "$name"; continue; fi
  mv -- "$src" "$dst/$name" || exit 1
done
"""


def move(ssh: SshMaster, paths: list[str], folder: str) -> list[str]:
    """Moves files and folders into folder, never over something there. Answers why any stayed put."""
    if not paths:
        return []
    out = _run(ssh, f"bash -c {q(MOVE_SH)} move {q(folder)} {' '.join(q(p) for p in paths)}", timeout=600)
    why = {"taken": "backend.files.alreadyThere", "inside": "backend.files.cantGoInside"}
    items = out.split("\0")
    return [t(why[kind], name=shown_name(name)) for kind, name in zip(items[::2], items[1::2]) if kind in why]


def shown_name(name: str) -> str:
    """A file's name for a message: as it is, or, when it holds a control character (a newline, a tab...), quoted
    with that character escaped (a\\nb), so it can't read as another name."""
    if not any(c < " " or c == "\x7f" for c in name):
        return name
    return json.dumps(name, ensure_ascii=False).replace("\x7f", "\\u007f")


def remove(ssh: SshMaster, path: str) -> None:
    if len([part for part in path.split("/") if part not in ("", ".", "~")]) < 2:
        raise FsError(t("backend.files.refuseDelete"))
    _long(ssh, f"rm -rf -- {q(path)}", timeout=600)


def zip_command(path: str) -> str:
    parent, name = posixpath.split(path.rstrip("/"))
    name = "./" + name  # a name like "--checkpoint-action=..." must never pass as an option
    return (f"cd {q(parent or '/')} && if command -v zip >/dev/null; then zip -qry {q(name + '.zip')} {q(name)}; "
            f"else tar czf {q(name + '.tar.gz')} {q(name)}; fi")


def zip_many_command(paths: list[str], name: str) -> str:
    """Several files or folders of one folder into one archive, name.zip there (name.tar.gz without zip)."""
    folders = {posixpath.split(p.rstrip("/"))[0] or "/" for p in paths}
    if not paths or len(folders) != 1:
        raise FsError(t("backend.files.pickFromOneFolder"))
    name = name.strip().removesuffix(".zip").removesuffix(".tar.gz")
    if not name or "/" in name or name in (".", ".."):
        raise FsError(t("backend.files.zipNameNoSlashes"))
    items = " ".join(q("./" + posixpath.basename(p.rstrip("/"))) for p in paths)  # never read as options
    out = "./" + name
    return (f"cd {q(folders.pop())} && if command -v zip >/dev/null; then zip -qry {q(out + '.zip')} {items}; "
            f"else tar czf {q(out + '.tar.gz')} {items}; fi")


def unzip_command(path: str) -> str:
    parent, name = posixpath.split(path)
    name = "./" + name  # never an option, whatever the file is called
    if name.endswith(".zip"):
        extract = f"unzip -oq {q(name)}"
    elif name.endswith((".tar.gz", ".tgz", ".tar", ".tar.bz2", ".tar.xz")):
        extract = f"tar xf {q(name)}"
    else:
        raise FsError(t("backend.files.notArchive"))
    return f"cd {q(parent or '/')} && {extract}"


def make_zip(ssh: SshMaster, path: str) -> None:
    _long(ssh, zip_command(path), timeout=3600)


def zip_many(ssh: SshMaster, paths: list[str], name: str) -> None:
    _long(ssh, zip_many_command(paths, name), timeout=3600)


def extract(ssh: SshMaster, path: str) -> None:
    _long(ssh, unzip_command(path), timeout=3600)


def upload(ssh: SshMaster, local_path: str, remote_dir: str) -> None:
    """Copy local_path into remote_dir; stopped with a message when no data moved for stall.STALL_LIMIT seconds."""
    name = os.path.basename(local_path.rstrip("/\\"))
    target = posixpath.join(remote_dir, name)
    code, err = stall.run(ssh.copy_argv(local_path, ":" + remote_dir.rstrip("/") + "/"),
                          lambda: transfer.arrived(ssh, target), f"the upload of {name}", every=UPLOAD_CHECK,
                          log=getattr(ssh, "log", None))
    if code != 0:
        raise FsError(err.strip() or t("backend.files.uploadFailed"))
