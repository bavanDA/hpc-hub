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


# Shell: `replace_file PATH [SOURCE]` puts SOURCE (or stdin) in the file PATH points to, through a link (the link stays
# a link). Nobody gets more access than before, and nobody loses it: the new content goes to a temp file next to it
# that takes the old one's place, but only when that file provably has the same mode, owner, group and ACL and there is
# no hard link to keep; checked before the content goes in. Otherwise (a colleague's file, a folder you may not write
# in, an ACL that can't be copied) the file itself is written, once the new content is on the cluster whole, with a
# copy of the old content at hand until that worked. A new file gets the usual umask mode.
REPLACE_SH = r"""
# all that decides who may open $1, as text; fails when it can't tell
access_of() {
  stat -c '%a %u %g' -- "$1" || return 1
  if command -v getfattr > /dev/null 2>&1; then
    getfattr -d -m acl -e hex --absolute-names -- "$1" 2> /dev/null | tail -n +2; return 0
  fi
  case $(stat -f -c %T -- "$1") in nfs*) return 1;; esac  # its ACLs don't show in ls
  case $(LC_ALL=C ls -ld -- "$1") in ??????????+*) return 1;; esac
}
# give the still empty file $2 the access of $1; fails when it isn't the same afterwards
same_access() {
  chgrp "$(stat -c %g -- "$1")" -- "$2" 2> /dev/null
  cp --attributes-only --preserve=mode,xattr -- "$1" "$2" 2> /dev/null
  was=$(access_of "$1") && now_is=$(access_of "$2") && [ "$was" = "$now_is" ]
}
# write the content of $2 into the file $1 itself; a copy of the old content waits in the folder $3
write_over() {
  [ -w "$1" ] || { echo "No permission to write to $1" >&2; return 1; }
  old=$(mktemp -- "$3/hpchub-old-XXXXXX") || return 1
  cat -- "$1" > "$old" || { rm -f -- "$old"; return 1; }
  if cat -- "$2" > "$1"; then rm -f -- "$old"; return 0; fi
  if cat -- "$old" > "$1"; then
    rm -f -- "$old"; echo "Could not write to $1. It is as it was before" >&2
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
    cat -- "$from" > "$tmp" && chmod "$(printf %o $((0666 & ~$(umask))))" -- "$tmp" &&
      mv -f -- "$tmp" "$target" || { rm -f -- "$tmp"; return 1; }
    return 0
  fi
  if [ -O "$target" ] && [ "$(stat -c %h -- "$target")" = 1 ] &&
      tmp=$(mktemp -- "${dir:-/}/.$base.hpchub-XXXXXX" 2> /dev/null); then
    exec 8> "$tmp"  # opened now: the file's own mode may not let you write to it
    if same_access "$target" "$tmp"; then
      if cat -- "$from" >&8 && exec 8>&- && mv -f -- "$tmp" "$target"; then return 0; fi
      exec 8>&-; rm -f -- "$tmp"; return 1
    fi
    exec 8>&-; rm -f -- "$tmp"
  fi
  if [ -n "${2:-}" ]; then write_over "$target" "$2" "${TMPDIR:-/tmp}"; return; fi
  held=$(mktemp -- "${TMPDIR:-/tmp}/hpchub-new-XXXXXX") || return 1
  cat > "$held" && write_over "$target" "$held" "${TMPDIR:-/tmp}"; code=$?
  rm -f -- "$held"; return $code
}
"""

# Shell (bash 4): what is in the hidden folder $stage goes to its place by the answers in A ("x" and a path: its own
# answer) and OTHERS (all the rest). What happened is printed as word, NUL, name, NUL: taken (no answer, stays put),
# blocked (it could not be placed).
PLACE_SH = REPLACE_SH + r"""
shopt -s nullglob dotglob
declare -A A=(); OTHERS= NEAR=() stage= OWN_GROUP=1
STOPPED= LEFT=  # Stop was asked; and something was left undone by it
TOTAL=0 DONE=0 REPLACED=0 ADDED=0
tell() { :; }  # says how far it is, for a script whose words are read while it runs (transfer.ASIDE_SH)
over() { :; }  # the very last
say() { printf '%s\0%s\0' "$1" "$2"; }
there() { [ -e "$1" ] || [ -L "$1" ]; }
isdir() { [ -d "$1" ] && [ ! -L "$1" ]; }
clean() {
  trap '' TERM HUP PIPE
  chmod -R u+rwX -- "$stage" "${NEAR[@]}" 2> /dev/null; rm -rf -- "$stage" "${NEAR[@]}"
  over
}
new_stage() { stage=$(mktemp -d -- "$1/.hpchub-new-XXXXXX") && trap clean EXIT; }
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
# move $1 to the new name $2, never over anything; fails when it stayed where it was
mv_new() {
  local mode=
  if isdir "$1" && [ ! -w "$1" ]; then mode=$(stat -c %a -- "$1"); chmod u+w -- "$1"; fi  # moving a folder writes in it
  mv -nT -- "$1" "$2"
  if there "$1"; then [ -z "$mode" ] || chmod "$mode" -- "$1"; return 1; fi
  [ -z "$mode" ] || chmod "$mode" -- "$2"
}
# say each name under $1 that is there already in $2 and has no answer; $3 is its name for people
check() {
  local e n
  there "$2" || return 0
  if isdir "$1" && [ -d "$2" ]; then
    for e in "$1"/*; do n=${e##*/}; check "$e" "$2/$n" "$3/$n"; done
  elif [ -z "${A["x$3"]-$OTHERS}" ]; then say taken "$3"; UNANSWERED=1
  fi
}
# what the folder $1 gives to files made in it: its group (setgid) and its default access list
passes_on() {
  local m g
  read -r m g < <(stat -L -c '%a %g' -- "$1")
  case $m in [2367]???) printf 'g%s ' "$g";; esac
  getfattr --absolute-names -d -m '^system.posix_acl_default$' -e hex -- "$1" 2> /dev/null | tail -n +2
}
# NEAR_IN: a hidden folder in the folder $1 for what is new in it, when moving it there from $stage wouldn't do: $1 is a
# link, maybe to another disk (a move is a copy then), or gives its files another group or access list
near() {
  local to
  NEAR_IN=
  if [ ! -L "$1" ]; then
    [ -n "${GIVES+x}" ] || GIVES=$(passes_on "$stage")
    to=$(passes_on "$1")
    [ "$to" != "$GIVES" ] && [ -n "$to$OWN_GROUP" ] || return 0
  fi
  NEAR_IN=$(mktemp -d -- "$1/.hpchub-new-XXXXXX") && NEAR+=("$NEAR_IN")
}
# put what is in the folder $1 into the folder $2
put_all() {
  local e n in=
  [ -w "$1" ] && [ -x "$1" ] || chmod u+rwx -- "$1"  # moving out of a folder writes in it
  for e in "$1"/*; do
    n=${e##*/}
    if [ -n "$STOPPED" ]; then LEFT=1; return 0; fi
    if ! there "$2/$n"; then
      if [ -z "$in" ]; then near "$2" || { say blocked "$3/$n"; continue; }; in=${NEAR_IN:--}; fi
      if [ "$in" != - ]; then  # made there, so it gets what a file made there gets
        cp -r --preserve=timestamps -- "$e" "$in/$n" || { [ -n "$STOPPED" ] || say blocked "$3/$n"; continue; }
        e=$in/$n
      fi
    fi
    put "$e" "$2/$n" "$3/$n"
  done
}
put() {
  if [ -n "$STOPPED" ]; then LEFT=1; return 0; fi
  if isdir "$1" && [ -d "$2" ] && [ "${A["x$3"]-}" != keep ]; then put_all "$@"; return 0; fi
  put_one "$@"; DONE=$((DONE + 1)); tell
}
put_one() {
  local kind= answer
  if ! there "$2"; then
    if mv_new "$1" "$2"; then ADDED=$((ADDED + 1)); return 0; fi
    there "$2" || { say blocked "$3"; return 0; }  # else: it came meanwhile
  fi
  answer=${A["x$3"]-$OTHERS}
  if isdir "$1"; then
    kind=d
    if [ -d "$2" ] && [ "${A["x$3"]-}" != keep ]; then put_all "$@"; return 0; fi
  fi
  case $answer in
    skip) ;;
    keep)
      while :; do
        free_name "${2%/*}" "${2##*/}" "$kind"
        if mv_new "$1" "${2%/*}/$FREE"; then ADDED=$((ADDED + 1)); return 0; fi
        there "${2%/*}/$FREE" || { say blocked "$3"; return 0; }
      done;;
    replace)
      if [ "$kind" = d ] || [ -d "$2" ]; then say blocked "$3"  # a file never replaces a whole folder, nor back
      elif [ -L "$1" ]; then mv -fT -- "$1" "$2" && REPLACED=$((REPLACED + 1)) || say blocked "$3"
      elif cmp -s -- "$1" "$2"; then touch -r "$1" -- "$2" 2> /dev/null; :
      elif replace_file "$2" "$1"; then REPLACED=$((REPLACED + 1)); touch -r "$1" -- "$2" 2> /dev/null; :
      else say blocked "$3"; fi;;
    *) say taken "$3";;
  esac
}
# count into TOTAL what `put $1 $2` will go through: a folder that is new there goes in one step
count() {
  local e
  if isdir "$1" && [ -d "$2" ]; then for e in "$1"/*; do count "$e" "$2/${e##*/}"; done
  else TOTAL=$((TOTAL + 1)); fi
}
# put $1 at $2 with the one answer $4 for it and everything in it; without an answer only as a new name
place() {
  there "$1" || { say blocked "$3"; return 0; }
  if [ -n "$STOPPED" ]; then LEFT=1; return 0; fi
  OTHERS=$4; [ "$4" != keep ] || A["x$3"]=keep
  if [ -n "$4" ]; then count "$1" "$2"; tell; put "$1" "$2" "$3"
  elif ! mv_new "$1" "$2"; then
    if there "$2"; then say taken "$3"; else say blocked "$3"; fi
  fi
}
"""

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
        timeout: float = 3600) -> list[tuple[str, str]]:
    """A script on the login node (so it doesn't end with the job), data on its stdin; the (word, name) pairs it
    said. FsError with its last error when it fails; Taken when it says names are taken."""
    argv = ssh.argv(f"bash -c {quote(script)} _ " + " ".join(quote(a) for a in args))
    res = subprocess.run(argv, input=data, capture_output=True, timeout=timeout, env=ssh_bridge.env_for(argv),
                         **no_window())
    return read_said(res.returncode, res.stdout, res.stderr)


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
stage=$1; place "$stage/$2" "$3/$2" "$2" "$4"
"""


@dataclass
class Stage:
    """A hidden folder in folder on the cluster, for an upload to land in before it is put in its place."""
    ssh: SshMaster
    folder: str
    path: str = field(init=False, default="")

    def __enter__(self) -> "Stage":
        res = self.ssh.on_login(f"mktemp -d -- {quote(self.folder.rstrip('/') + '/.hpchub-new-XXXXXX')}",
                                timeout=60)
        self.path = res.stdout.strip()
        if res.returncode != 0 or not self.path:
            said = res.stderr.strip().splitlines()
            raise FsError(said[-1] if said else t("backend.files.uploadFailed"))
        return self

    def place(self, name: str, answer: str) -> None:
        run(self.ssh, PLACE_ONE_SH, [self.path, name, self.folder.rstrip("/"), answer])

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
while IFS= read -r -d '' k && IFS= read -r -d '' v; do A["x$k"]=$v; done
OTHERS=$3
new_stage . || exit 1
BROKE= UNANSWERED=
{_unpack(name)}
chmod u+rwx -- "$stage"  # the archive's own ./ may be read-only
[ -z "$BROKE" ] || {{ A=(); OTHERS=skip; }}
for e in "$stage"/*; do n=${{e##*/}}; check "$e" "./$n" "$n"; done
[ -z "$UNANSWERED" ] || exit 0
for e in "$stage"/*; do n=${{e##*/}}; put "$e" "./$n" "$n"; done
[ -z "$BROKE" ]
"""


def extract(ssh: SshMaster, path: str, answers: dict[str, str] | None = None, others: str = "") -> None:
    """Unpack an archive into the folder it is in. answers: by name in the archive; others: for the rest."""
    folder, name = posixpath.split(path)
    data = "".join(f"{k}\0{answer_ok(v)}\0" for k, v in (answers or {}).items()).encode("utf-8", "surrogateescape")
    run(ssh, extract_script(name), ["./" + name, folder or "/", answer_ok(others)], data)


# $1 the archive (./name), $2 its folder, $3 the most to name: "there" and each file in it that is in the folder
# already (a file where the archive has a folder too), then "count" and how many there are
INSIDE_SH = r"""
cd -- "$2" || exit 1
say() { printf '%s\0%s\0' "$1" "$2"; }
there() { [ -e "$1" ] || [ -L "$1" ]; }
found() { n=$((n + 1)); [ $n -gt "$most" ] || say there "$1"; }
n=0; most=$3; declare -A LOOKED=()
while IFS= read -r p; do
  while case $p in ./*) true;; *) false;; esac; do p=${p#./}; done
  case $p in '') continue;; */) p=${p%/}; up=$p;; */*) up=${p%/*};; *) up=;; esac
  [ "$up" = "$p" ] || ! there "./$p" || found "$p"
  while [ -n "$up" ] && [ -z "${LOOKED["x$up"]-}" ]; do  # the folders it is in
    LOOKED["x$up"]=1
    [ -d "./$up" ] || ! there "./$up" || found "$up"
    case $up in */*) up=${up%/*};; *) up=;; esac
  done
done < <(case $1 in *.zip) unzip -Z1 "$1";; *) tar tf "$1" --quoting-style=literal;; esac)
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
