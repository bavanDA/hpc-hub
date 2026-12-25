"""Copy files between clusters directly: tar | ssh | tar, streamed through the laptop."""

import base64
import contextlib
import posixpath
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from ..core import applog, noted, ssh_bridge, stall
from ..core.file_names import quote, shown_name, text, unpack
from ..core.paths import no_window
from ..core.ssh import SshMaster
from ..core.text import message, t, tn
from . import place

CHUNK = 1024 * 1024


class TransferError(Exception):
    pass


@dataclass
class Progress:
    done: int = 0
    total: int = 0
    finished: bool = False
    error: str = ""
    cancelled: threading.Event = field(default_factory=threading.Event)
    # what the script on the cluster says while it puts files in their places (hear)
    note: str = ""  # which program that is, and on which machine (core/noted.py)
    srun: bool = False  # it is srun, and the script runs on the job's node
    begun: bool = False
    sent: bool = False  # all is there, and the script goes on by itself
    moved: float = 0.0  # when the last name was done, or all was sent
    placed: int = 0
    to_place: int = 0
    replaced: int = 0
    added: int = 0
    writing: tuple[str, str] | None = None  # a file that is being written in place, and where its old content is
    half: tuple[str, str, str] | None = None  # one that isn't whole, its old content, and on which computer that is
    end: str = ""  # its very last line (place.account): it has ended, and nothing goes on there
    spoke: float = 0.0  # when it said anything last
    heard: bool = False  # it says that it has heard Stop
    unsent: bool = False  # Stop could not be sent to it the last time


def total_size(ssh: SshMaster, path: str) -> int:
    res = ssh.run(f"du -sbD -- {quote(path)} 2>/dev/null | cut -f1", timeout=300)
    try:
        return int(res.stdout.strip() or 0)
    except ValueError:  # quiet: the size is only for the progress bar, which then counts without a total
        return 0


def arrived(ssh: SshMaster, path: str) -> tuple[int, str]:
    """(bytes, newest change time) of path on the cluster: an upload's progress, and the mark its stall watch goes by
    (the time moves even while an overwritten file keeps its size). (0, "") when it isn't there yet; raises when the
    cluster can't be asked, which counts as nothing moved. Asked every few seconds, so through a kept shell: the job's
    node's when there is one, else the login node's, never a new ssh session and du on the busy login node each time."""
    p = quote(path)
    res = ssh.run(f"{{ du -sb --time --time-style=+%s.%N -- {p} || du -sb -- {p}; }} 2>/dev/null; true", timeout=120,
                  fast=True)
    if res.returncode != 0:
        raise TransferError(res.stderr.strip() or f"exit code {res.returncode}")
    parts = res.stdout.strip().split("\t")
    if not parts[0].isdigit():
        return 0, ""
    return int(parts[0]), parts[1] if len(parts) == 3 else ""


SIZES_MARK = "hpc-hub-sizes:"  # a ~/.bashrc can print before it
SIZES_SH = f"cd -- \"$1\" && echo && echo {SIZES_MARK} && du -0 -sb -- * .[!.]* ..?* 2>/dev/null | base64"


def subfolder_sizes(ssh: SshMaster, path: str) -> list[tuple[str, int]]:
    """(name, bytes) of what is directly inside path, biggest first."""
    # bash, as a login shell like zsh runs nothing at all when one of the patterns matches nothing
    res = ssh.run(f"bash -c {quote(SIZES_SH)} _ {quote(path)}", timeout=600)
    out = []
    for line in unpack(res.stdout.partition(f"\n{SIZES_MARK}\n")[2]).split("\0"):
        size, _, name = line.partition("\t")
        if size.isdigit() and name:
            out.append((name, int(size)))
    return sorted(out, key=lambda x: -x[1])


def kind(ssh: SshMaster, path: str) -> str:
    """d for a folder (or a link to one, as the Files page shows it), f for anything else that is there, else ""."""
    p = quote(path)
    res = ssh.run(f"if [ -d {p} ]; then echo d; elif [ -e {p} ]; then echo f; fi", timeout=60)
    if res.returncode != 0:
        raise TransferError(res.stderr.strip() or f"exit code {res.returncode}")
    return res.stdout.strip()


# $1 folder: what each link in it is: kind it points to (N: nothing), NUL, its path, NUL, where it points, NUL. A Mac's
# or BSD server's find has no -printf
LINKS_SH = r"""
if find / -maxdepth 0 -printf '' 2> /dev/null; then find -H "$1" -mindepth 1 -type l -printf '%Y\0%P\0%l\0'
else
  find -H "$1" -mindepth 1 -type l -print0 | while LC_ALL=C IFS= read -r -d '' p; do
    kind=N; [ ! -e "$p" ] || kind=f
    to=$(readlink -n -- "$p" && printf x) || exit 1
    p=${p#"$1"}; printf '%s\0%s\0%s\0' "$kind" "${p#/}" "${to%x}"
  done
fi | base64 | tr -d '\n'"""


def links_out(ssh: SshMaster, src: str, skip: list[str] | None, same_cluster: bool,
              via_globus: bool = False) -> list[str]:
    """Links in the folder src that don't lead to the same file from its copy. A link is copied as a link: one to
    another place in the folder works in the copy too. One that leads out of it doesn't, unless it is a full path and
    the copy is on the same cluster. One that points to nothing here is copied as it is and not named. Globus takes no
    link along at all, so there every one that points to something counts."""
    res = ssh.run(f"set -o pipefail; bash -c {quote(LINKS_SH)} _ {quote(src)}", timeout=600)
    if res.returncode != 0:
        raise TransferError(res.stderr.strip() or f"exit code {res.returncode}")
    parts = text(base64.b64decode(res.stdout.strip())).split("\0")
    out = []
    for kind_, path, to in zip(parts[::3], parts[1::3], parts[2::3]):
        if kind_ in "NL?" or path.split("/")[0] in (skip or []):
            continue
        if via_globus:
            leaves = True
        elif to.startswith("/"):
            leaves = not same_cluster
        else:
            leaves = posixpath.normpath(posixpath.join(posixpath.dirname(path), to)).split("/")[0] == ".."
        if leaves:
            out.append(path)
    return sorted(out)


def links_note(ssh: SshMaster, src: str, skip: list[str] | None, same_cluster: bool,
               via_globus: bool = False) -> str:
    """What to say after a copy about the links in it that lead to something the copy doesn't have; "" for none."""
    name = shown_name(posixpath.basename(src.rstrip("/")))
    try:
        found = links_out(ssh, src, skip, same_cluster, via_globus)
    except (TransferError, ValueError, OSError, subprocess.SubprocessError) as e:
        applog.note(f"files: the links in {src!r} couldn't be checked: {message(e)}")
        return t("backend.files.linksNotChecked", name=name)
    key = "backend.files.globusLinks" if via_globus else "backend.files.linksOut"
    return tn(key, len(found), name=name, links=place.listed(found)) if found else ""


FILLING = ".hpchub-filling-" + "?" * 12  # in a new folder that isn't whole yet (ASIDE_SH's open_up)


def pack_command(src: str, skip: list[str] | None = None) -> str:
    """tar of what is in the folder src (./x), or of the file src (./name); src itself may be a link to it. skip:
    names directly inside src to leave out, each as it is written: run[1] is no pattern for run1."""
    parent, name = posixpath.split(src.rstrip("/"))
    excludes = "".join(f" --exclude={quote('./' + s)}" for s in skip or [])
    # macOS's and BSD's tar takes every name as a pattern, and ^ for its start
    patterns = "".join(f" --exclude={quote('^./' + re.sub(r'([*?[\\$])', r'\\\1', s))}" for s in skip or [])
    folder = quote(src.rstrip("/") or "/")
    # not the hidden folder of a copy at work: two clusters can share a disk, and it may be this one's own
    aside = f"--exclude='{place.HIDDEN}' --exclude='{FILLING}'"
    one = f"-C {quote(parent or '/')} -- {quote('./' + name)}"
    return (f"gnu=; ! tar --version 2>/dev/null | grep -q GNU || gnu=1; "
            f"if [ -d {folder} ]; then if [ -n \"$gnu\" ]; "
            f"then tar cf - --wildcards {aside} --anchored --no-wildcards{excludes} -C {folder} .; "
            f"else tar cf - {aside}{patterns} -C {folder} .; fi; "
            # GNU's reads \1 in a name on its command line as a character's number
            f"elif [ -n \"$gnu\" ]; then tar chf - --no-unquote {one}; else tar chf - {one}; fi")


# GNU tar's exit 1 ("some files differ") when a file only changed while it was read: the archive is whole, each file
# as it was at that moment, as rsync copies a running folder. 2026-12-08: a Claude chat copied while it ran failed
# with "file changed as we read it". Not "file shrank" (tar pads it with zeros) nor any other message.
CHANGED_WHILE_READ = ("file changed as we read it", "file removed before we read it")


def only_changed_while_read(code: int, err: str) -> bool:
    lines = [x.strip() for x in err.splitlines() if x.strip()]
    return code == 1 and bool(lines) and all(x.endswith(CHANGED_WHILE_READ) for x in lines)


def only_unreadable(err: str) -> bool:
    """tar left out what it may not read (or that changed), and all the rest is whole."""
    return all(x.strip().endswith((*CHANGED_WHILE_READ, ": Cannot open: Permission denied",
                                   "Exiting with failure status due to previous errors")) for x in err.splitlines())


STOP_WAIT = 120.0  # seconds without a word from the cluster after which Stop gives up
STOP_AGAIN = 5.0  # seconds until Stop is asked again, when the script hasn't said that it heard
PID_WAIT = 30.0  # and for a script that is only starting to say which process it is
QUIET = 180.0  # seconds without a file done before the row says so


def hear(p: Progress, line: bytes) -> bool:
    """Take in a line of ASIDE_SH's: PID:its note (core/noted.py), "srun"; BEGIN: at its start; AT:placed total replaced
    added; WRITE: and HALF: a file and its old content, in base64; WROTE: that file is whole; TICK:number while it is at
    work; STOP: it has heard Stop; END: once all is done and cleaned up, with what it did (place.account). False for any
    other."""
    word, _, rest = line.strip().partition(b":")
    try:
        if word == b"PID":
            words = rest.decode().split()
            p.srun = words[-1:] == ["srun"]
            p.note = " ".join(words[:-1] if p.srun else words)
        elif word == b"BEGIN":
            p.begun = True
        elif word == b"AT":
            placed = p.placed
            p.placed, p.to_place, p.replaced, p.added = map(int, rest.split())
            if p.placed != placed:
                p.moved = time.monotonic()
        elif word == b"WRITE":
            file, old = _names(rest)
            p.writing = file, old
        elif word == b"HALF":
            file, old, host = _names(rest)
            p.half = file, old, host
        elif word == b"WROTE":
            p.writing = None
        elif word == b"END":
            _, p.to_place, p.replaced, p.added, *more = map(int, rest.split())
            p.placed, p.end = p.replaced + p.added + sum(more[:-1]), rest.decode()
        elif word == b"STOP":
            p.heard, p.unsent = True, False
        elif word != b"TICK":
            return False
    except ValueError:  # quiet: cut off by a broken connection
        return False
    p.spoke = time.monotonic()
    return True


def _names(b64: bytes) -> list[str]:
    return base64.b64decode(b64).decode("utf-8", "replace").split("\0")[:-1]


# what `failure` tells after Stop besides "Cancelled"
UNSURE = {f"backend.files.{k}" for k in ("placingLost", "endUnknown", "writingLost")}  # it may go on where it runs
STOP_TOLD = {f"backend.files.{k}" for k in ("stoppedAfter", "stoppedBut", "placingLost", "endUnknown", "writingLost",
                                            "halfWritten", "stopTooLate", "cancelledKept", "cancelledMoved")}


def all_sent(p: Progress) -> None:
    p.sent, p.moved = True, time.monotonic()


def placing_line(p: Progress) -> str:
    """What a copy is doing while files go to their places; "" before that."""
    if p.unsent:
        return t("backend.files.stopUnsent")
    if not (p.to_place or p.sent):
        return ""
    line = (t("backend.files.placing", done=p.placed, total=p.to_place) if p.to_place
            else t("backend.files.placingStarts"))
    quiet = time.monotonic() - p.moved if p.moved else 0
    return tn("backend.files.placingSlow", int(quiet / 60), line=line) if quiet >= QUIET else line


def failure(p: Progress, said: str, other: str) -> str:
    """"" when the script on the cluster itself said that all is done; else what to tell the person, also when Stop was
    asked and all is done all the same. said: the errors it printed; other: what to say without any."""
    if place.account(p.end):
        return t("backend.files.stopTooLate") if p.cancelled.is_set() else ""
    if p.half:
        file, old, host = p.half
        return t("backend.files.halfWritten", file=file, old=old, host=host)
    if not p.end:
        if not (p.begun or p.to_place or p.sent) and (said or p.cancelled.is_set()):
            return t("backend.files.cancelled") if p.cancelled.is_set() else said  # it never started
        line = (t("backend.files.placingLost", done=p.placed, total=p.to_place) if p.to_place
                else t("backend.files.endUnknown"))
        return t("backend.files.writingLost", lost=line, file=p.writing[0], old=p.writing[1]) if p.writing else line
    if not p.cancelled.is_set():
        return said or other
    line = (t("backend.files.stoppedAfter", replaced=p.replaced, added=p.added) if p.replaced or p.added
            else t("backend.files.cancelled"))
    failed, trouble = p.end.split()[-2:]
    return t("backend.files.stoppedBut", stopped=line, error=said.splitlines()[-1]) if said and (
        failed != "0" or trouble != "0") else line


def stop_there(ssh: SshMaster, proc: subprocess.Popen, p: Progress, tell: Callable[[], None] = lambda: None) -> bool:
    """Stop the script on the cluster and wait until it has ended. It is asked again until it says that it has heard,
    as a signal can get lost (tell: placing_line has something new to say about that). False when it can't be asked
    twice, or says nothing for STOP_WAIT: then nobody knows yet whether it goes on, and `failure` says so."""
    log = getattr(ssh, "log", None) or applog.note
    end = time.monotonic() + PID_WAIT
    while not p.note and proc.poll() is None and time.monotonic() < end:
        time.sleep(0.1)
    asked, told, unreached, start = 0, False, 0, time.monotonic()
    while p.note and proc.poll() is None and time.monotonic() - max(start, p.spoke) < STOP_WAIT:
        if not p.heard and time.monotonic() - start < STOP_WAIT:
            asked += 1
            try:
                got = noted.ask(ssh, cancel_command(p.note, p.srun, told), timeout=30, login=True)
                word, where = got.word, f"{got.word} {got.host}".strip()
                answer = {noted.STOPPED: "told", noted.GONE: "told", noted.RUNNING: "not told, though it runs"}.get(
                    word, f"failed: {where or 'no answer'}")
            except (OSError, subprocess.SubprocessError) as e:
                word, answer = "", f"failed: {type(e).__name__}: {e}"
            sent = word in (noted.STOPPED, noted.GONE)
            told, unreached = told or sent, 0 if sent or word == noted.RUNNING else unreached + 1
            log(f"files: stopping the copy on the cluster (ask {asked}, {p.placed} of {p.to_place} done) {answer}")
            if sent == p.unsent and not p.heard:
                p.unsent = not sent
                tell()
            if unreached > 1 and not told:
                break
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(STOP_AGAIN)
    if proc.poll() is not None:
        if not p.heard:
            log("files: the copy on the cluster ended without a word that it had heard Stop")
        return True
    p.begun = True  # it may be at work
    return False


class Drain(threading.Thread):
    """Reads a program's output while it runs, so it never waits for us; each line goes to on_line when given."""

    def __init__(self, stream, on_line: Callable[[bytes], None] | None = None):
        super().__init__(daemon=True, name="copy-output")
        self.stream, self.on_line, self.lines = stream, on_line, []
        self.start()

    def run(self) -> None:
        try:
            for line in self.stream:
                line = line.encode(errors="replace") if isinstance(line, str) else line
                if self.on_line:
                    self.on_line(line)
                else:
                    self.lines.append(line)
        except (OSError, ValueError):  # quiet: the program was killed and its output closed
            pass

    def text(self) -> str:
        self.join(5)
        return b"".join(self.lines).decode(errors="replace").strip()


# Everything that arrives lands in a hidden folder first (place.py). `aside FOLDER NAME ANSWER` makes it, on the same
# disk as where it goes, and says where that is in INTO: a folder that is there keeps its own mode and stays a link if
# it is one. Stop lets the file at work finish, or puts its old text back, and places no more. srun hands only USR1 on
# to the job's node, and that only to this script; TERM and HUP make it kill all there.
ASIDE_SH = place.PLACE_SH + r"""
say() { if [ "$1" = taken ]; then echo "$2: already there" >&2; else echo "$2: could not be put in place" >&2; fi; }
# Stop can be asked several times: it is answered once, on a line of its own and on 7, as what runs just then may have
# its output elsewhere. PIPE: nobody hears us any more
exec 7>&1
stop() {
  [ -n "$STOPPED" ] || { STOPPED=1; printf '\nSTOP:\n' >&7; } 2> /dev/null
  [ -z "$child" ] || kill "$child" 2> /dev/null
}
trap stop TERM HUP USR1 PIPE
echo BEGIN:
told= ticker=
tell() {
  [ $((DONE % 10)) = 0 ] || [ "$SECONDS" != "$told" ] || return 0
  told=$SECONDS; echo "AT:$DONE $TOTAL $REPLACED $ADDED"
}
names() { printf '%s\0' "$@" | base64 | tr -d '\n'; }
writing() { local both; both=`names "$1" "$2"`; echo "WRITE:$both"; }  # `...`: see place.REPLACE_SH
wrote() { echo WROTE:; }
# a sign of life while one big file or the cleaning takes long; ends with this script, however that ends. It also
# notices when nobody listens any more. $1: a hidden folder to keep fresh meanwhile
tick() {
  [ -z "$ticker" ] || kill -9 "$ticker" 2> /dev/null
  ( trap '' TERM HUP USR1 PIPE; i=0
    while sleep 5 < /dev/null > /dev/null 2>&1 7>&1; kill -0 $$ 2> /dev/null; do
      i=$((i + 1)); [ -z "$1" ] || touch -c -- "$1"
      echo "TICK:$i" 2> /dev/null || { kill -TERM $$; break; }
    done ) &
  ticker=$!; disown
}
tick
over() {
  kill -9 "$ticker" 2> /dev/null
  # on a line of their own: rsync may have been stopped in the middle of its own
  { echo
    [ -z "$HALF" ] || echo "HALF:$(names "$HALF_OF" "$HALF" "$(hostname)")"
    echo "END:$1 $(account)"; } 2> /dev/null
}
trap 'finish $?' EXIT
aside() {
  INTO=$1/$2
  if [ -z "$3" ] && there "$INTO"; then say taken "$2"; return 1; fi
  if [ -d "$INTO" ]; then INTO=$INTO/.; new_stage "$INTO" 2> /dev/null && return; fi
  new_stage "$1"
}
# whether the hidden folder $1 belongs to a copy at work: it, or something in it, changed within a minute
fresh() { local new; new=`find "$1" -maxdepth 1 -mmin -1 2> /dev/null`; [ -n "$new" ]; }
# A new folder that is still filling holds a file .hpchub-filling-…, which names the hidden folder of the copy that made
# it. When this copy has completed what an earlier one was stopped in, the folder opens as its source, $1, and what a
# copy that was killed left behind goes.
open_up() {
  local m of i
  all_done || return 0
  for m in "$INTO"/.hpchub-filling-????????????; do
    [ -f "$m" ] && [ ! -L "$m" ] && [ -O "$m" ] || continue
    read -r of < "$m"
    # right inside this folder, nowhere else: a ? stands for a / too
    case $of in */*) continue;; .hpchub-new-????????????) of=$INTO/$of;; *) continue;; esac
    if [ "$of" != "$stage" ] && isdir "$of" && [ -O "$of" ]; then
      for ((i = 0; i < 15; i++)); do fresh "$of" || break; sleep 5; done
      ! fresh "$of" || continue  # that copy is still at work, and opens the folder itself
      rm -rf -- "$of" || trouble "$of" "this hidden folder could not be removed"
    fi
    chmod -- "$1" "$INTO" && rm -f -- "$m" || trouble "$INTO" "who may open it could not be set"
  done
}
"""

WHOLE = b"whole."  # sent after the tar: without it the copy broke off, and nothing is put in place

# $1 folder, $2 the name there, $3 the file's name in the tar ("": all of it, as a folder), $4 the answer when the name
# is taken
RECEIVE_SH = noted.SH + ASIDE_SH + rf"""
me=`hh_note $$`; echo "PID:$me"
mkdir -p -- "$1" && aside "$1" "$2" "$4" || exit 1
if tar --version 2> /dev/null | grep -q GNU; then  # BSD's may send a closed folder first and what is in it much later
  unpack=(--delay-directory-restore -C "$stage/in"); mkdir -- "$stage/in" || exit 1
elif [ -n "$3" ]; then unpack=(-C "$stage/in"); mkdir -- "$stage/in" || exit 1
else unpack=(-C "$stage" -s ',^\.,in,S'); fi  # BSD's leaves the mode of a folder that is there, so it makes "in"
end=`{{ tee /dev/fd/4 | {{ tar xf - "${{unpack[@]}}" >&2 && cat > /dev/null; }} || echo failed >&4; }} 4>&1 |
  tail -c {len(WHOLE)} | tr -d '\0'`
[ "$end" = {WHOLE.decode()} ] || {{ echo "The copy broke off. Nothing was changed" >&2; exit 1; }}
isdir "$stage/in" || mkdir -- "$stage/in" || exit 1  # nothing in the tar was for it
mode=`mode_of "$stage/in"` || trouble "$2" "who may open it could not be read"
place "$stage/in${{3:+/$3}}" "$INTO" "$2" "$4"
[ -n "$3" ] || open_up "$mode"
all_done
"""


def receive_command(dest_dir: str, name: str, folder: bool, answer: str = "", src_name: str = "") -> str:
    """pack_command's tar and then WHOLE into dest_dir as name. answer (place.py): "" makes it new and fails when it
    is there; replace and skip go into the folder that is there."""
    args = " ".join(quote(a) for a in (dest_dir, name, "" if folder else src_name or name, answer))
    return f"bash -c {quote(RECEIVE_SH)} _ {args}"


def rsync_name(name: str) -> str:
    """A name for --exclude that means only itself. rsync takes * ? [ as a pattern, and then a backslash too."""
    return re.sub(r"([*?\[\\])", r"\\\1", name) if re.search(r"[*?\[]", name) else name


# A folder on the same cluster. $1 it, $2 the folder it goes to, $3 its name there, $4 the answer, $5 how many names
# directly in it stay out, those names, then rsync's options.
# A new one fills under its own name, for you alone: rsync gives a file its name when it is whole, so a big copy that
# stopped can go on where it was. Into one that is there, only what differs goes aside and then to its place.
FOLDER_SH = ASIDE_SH + r"""
src=$1 dir=$2 name=$3 answer=$4 N_OUT=$5; shift 5
OUT=/ n=$N_OUT; while [ "$n" -gt 0 ]; do OUT=$OUT$1/; n=$((n - 1)); shift; done
case " $*" in *" --chown="*) OWN_GROUP=;; esac  # the files get the group that names
set -- "$@" --exclude='HIDDEN' --exclude='FILLING'
# what $src has and the folder $1 doesn't, into $stage/list as rsync's --files-from takes it; FOUND: 0 when all of $src
# could be read
missing() {
  local p
  find "$src/" -mindepth 1 \( -name 'HIDDEN' -o -name 'FILLING' \) -prune -o -mindepth 1 -printf '%P\0' \
    > "$stage/all"; FOUND=$?
  # / before each: rsync takes a line that begins with ; or # for a comment. It drops that /, while ./ would
  # also send the folder itself
  # LC_ALL=C wherever names are read: else bash 5 takes the NUL after a name ending in \xe9 for a part of that letter
  while LC_ALL=C IFS= read -r -d '' p; do
    case $OUT in *"/${p%%/*}/"*) continue;; esac
    there "$1/$p" || printf '/%s\0' "$p"
  done < "$stage/all" > "$stage/list"
}
# whether each name of the list came into $to: rsync's 0 doesn't prove it. A pipe or a device it leaves out
arrived() {
  local p
  while LC_ALL=C IFS= read -r -d '' p; do
    p=${p#/}
    there "$to/$p" || ! there "$src/$p" || odd "$src/$p" || trouble "$p" "it did not arrive"
  done < "$stage/list"
}
# not a Mac's own rsync with names to leave out: whether it reads them as this one does isn't known
have_rsync() {
  [ -n "$GNU" ] || [ "$N_OUT" = 0 ] || return 1
  command -v rsync > /dev/null || [ $# -gt $((2 + N_OUT)) ]
}
# without rsync: all of $src into $to, but for the names that stay out
copy_all() {
  local e list=() LC_ALL=C
  if [ "$N_OUT" = 0 ]; then go "${COPY_ALL[@]}" -- "$src/." "$to/"; return; fi
  [ -r "$src" ] && [ -x "$src" ] || { echo "$src: could not be read" >&2; return 1; }
  for e in "$src"/* "$src"/.[!.]* "$src"/..?*; do
    there "$e" || continue
    case $OUT in *"/${e##*/}/"*) ;; *) list+=("$e");; esac
  done
  [ ${#list[@]} = 0 ] || go "${COPY_ALL[@]}" -- "${list[@]}" "$to/"
}
[ -d "$src" ] || { echo "$src: no such folder" >&2; exit 1; }
if [ -z "$answer" ] && [ -n "$GNU" ] && have_rsync "$@"; then
  to=$dir/$name INTO=$dir/$name TOTAL=1 new=1
  mkdir -m 700 -- "$to" && new_stage "$to" && random &&
    echo "${stage##*/}" > "$to/.hpchub-filling-$R" || exit 1
  tick "$stage"
  # its half files go to the hidden folder, so none stays in $to however rsync ends
  go rsync -rlt "$@" --temp-dir="$stage" -- "$src/" "$to/"; code=$?
else
  new=
  aside "$dir" "$name" "$answer" && to=$stage/in && mkdir -- "$to" || exit 1
  if [ -n "$GNU" ] && have_rsync "$@" && [ "$answer" = skip ] && [ -d "$dir/$name" ]; then
    missing "$dir/$name"
    go rsync -lt "$@" --from0 --files-from="$stage/list" -- "$src/" "$to/"; code=$?
    [ $code != 0 ] || arrived
    [ $code != 0 ] || [ $FOUND = 0 ] || code=23
    (exit $code)
  elif have_rsync "$@"; then
    go rsync -rlt "$@" --compare-dest="$dir/$name/" -- "$src/" "$to/"; code=$?
    # a Mac's own rsync may not know an option: 1, 2, 4
    if [ -z "$GNU$STOPPED" ]; then case $code in 1|2|4) copy_all; code=$?;; esac; fi
    (exit $code)
  else copy_all; fi
  code=$?
fi
case $code in 0|23|24) ;; *) exit $code;; esac  # 23, 24: some couldn't be read or are gone, the rest is whole
[ -z "$STOPPED" ] || [ "$new$code" = 10 ] || exit 1
mode=`mode_of "$src" -L` || trouble "$name" "who may open it could not be read"
if [ -n "$new" ]; then did ADDED
else
  chmod -- "$mode" "$to" || trouble "$name" "who may open it could not be set"
  place "$to" "$INTO" "$name" "$answer"
fi
open_up "$mode"
[ $code != 0 ] || all_done || code=1
exit $code
""".replace("HIDDEN", place.HIDDEN).replace("FILLING", FILLING)

# $1 a job, then a command: runs it on that job's node. srun ends its programs with KILL when it is asked to end or
# can't write any more (the app was closed), so it isn't asked: this stays between, and hands both on as USR1.
SRUN_SH = noted.SH + r"""
job=$1; shift
d=$(mktemp -d) && mkfifo -- "$d/out" "$d/err" || exit 1
srun --jobid="$job" --overlap --quiet "$@" < /dev/null > "$d/out" 2> "$d/err" &
s=$!
exec 3< "$d/out" 4< "$d/err"
rm -f -- "$d/out" "$d/err"; rmdir -- "$d"
echo "PID:$(hh_note "$s") srun"
{ cat <&4 >&2 || cat <&4 > /dev/null; } 2> /dev/null &
cat <&3 2> /dev/null || { kill -USR1 "$s"; cat <&3 > /dev/null; }
wait "$s"; code=$?
wait; exit $code
"""


def folder_script(src: str, dest_dir: str, name: str, answer: str, skip: list[str] | None = None,
                  options: str = "") -> str:
    """The line that runs FOLDER_SH; skip: names directly inside src to leave out, each as it is written; options:
    rsync's, quoted."""
    skip = skip or []
    args = " ".join(quote(a) for a in (src.rstrip("/"), dest_dir, name, answer, str(len(skip)), *skip))
    excludes = "".join(f" --exclude={quote('/' + rsync_name(s))}" for s in skip)
    return f"bash -c {quote(FOLDER_SH)} _ {args} {options}{excludes}"


def rsync_command(src: str, dest_dir: str, skip: list[str] | None = None, job: str = "", name: str = "",
                  answer: str = "") -> str:
    """rsync of the folder src into dest_dir on the same cluster (another group's folder) as name (its own unless
    given), reporting bytes as it goes. Files get the group of the folder they land in (its nearest existing one),
    not the one they came from, so they count for that group. job: run it on that job's compute node instead of the
    login node. answer (place.py): "" makes the folder new and fails when it is there. The first line is the
    note of the program to stop, for cancel_command."""
    name = name or posixpath.basename(src.rstrip("/"))
    dest, source = quote(dest_dir), quote(src.rstrip("/"))
    options = f'{"" if answer else "-p "}--chown=":$g" --info=progress2 --no-inc-recursive'
    where = (f"exec bash -c {quote(SRUN_SH)} _ {int(job)} " if job
             else f'{noted.SH}\necho "PID:$(hh_note $$)" && exec nice -n 10 ')
    return (f'{place.NEEDS_GNU_SH}[ -d {source} ] || {{ echo {quote(src + ": no such folder")} >&2; exit 1; }}; '
            f'd={dest}; while [ ! -d "$d" ]; do d=$(dirname -- "$d"); done; g=$(stat -c %G -- "$d") && '
            f'mkdir -p -- {dest} && chgrp -- "$g" {dest} || exit 1; {where}'
            + folder_script(src, dest_dir, name, answer, skip, options))


def cancel_command(note: str, srun: bool = False, again: bool = False) -> str:
    """Stop the script that note names (hear): it is told first, so it knows why the program it runs ends, then that
    program (a job's script does that itself, SRUN_SH). For noted.ask, so on its own machine and only while it is still
    that one: "running" when it runs and wasn't told. again: only the script is told, as the program that it runs now
    may be the one that puts an old text back; with the other signal, in case it is TERM that doesn't reach it."""
    tell, helpers = ("kill -USR1", "") if srun or again else ("kill", "pkill -P $hh_pid 2>/dev/null; ")
    return (f"{noted.SH}\nif hh_same {quote(note)}; then "
            f"if {tell} $hh_pid 2>/dev/null; then hh_is=stopped; {helpers}"
            'elif [ -z "$(hh_at $hh_pid)" ]; then hh_is=gone; fi; fi; echo "hh=$hh_is"')


PROGRESS2 = re.compile(rb"^\s*([\d,]+)\s+\d+%")


def copy_here(ssh: SshMaster, src: str, dest_dir: str, progress: Progress,
              on_update: Callable[[Progress], None] = lambda p: None, skip: list[str] | None = None,
              total: int = 0, job: str = "", name: str = "", answer: str = "") -> None:
    """Blocking. Copies the folder src into dest_dir (as name) on the same cluster with rsync on the cluster itself
    (nothing passes through the laptop), on job's compute node when there is one. Copying again (answer replace)
    only sends what changed."""
    progress.total = total or total_size(ssh, src)
    argv = ssh.argv(rsync_command(src, dest_dir, skip, job, name, answer))
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=ssh_bridge.env_for(argv), **no_window())
    line, ended, said = b"", threading.Event(), Drain(proc.stderr)

    def stop_when_asked():  # rsync says nothing while it lists the files: Stop can't wait for its next line
        while not ended.is_set():
            if progress.cancelled.wait(0.5):
                # 2026-12-06: when this failed (the connection broke) the thread ended before the kill below, so Stop
                # did nothing at all
                if not stop_there(ssh, proc, progress, lambda: on_update(progress)):
                    proc.kill()
                return
    threading.Thread(target=stop_when_asked, daemon=True).start()
    try:
        while chunk := proc.stdout.read1(4096):
            *done, line = re.split(rb"[\r\n]", line + chunk)
            if any([hear(progress, part) for part in done]) and progress.to_place:
                on_update(progress)
            if m := next((PROGRESS2.match(x) for x in reversed(done) if PROGRESS2.match(x)), None):
                progress.done = int(m.group(1).replace(b",", b""))
                on_update(progress)
        hear(progress, line)
        proc.wait()
        if why := failure(progress, said.text(), t("backend.files.copyFailed")):
            raise TransferError(why)
        progress.done = max(progress.done, progress.total)
    except (TransferError, OSError) as e:
        if proc.poll() is None:
            proc.kill()
        progress.error = message(e)
        raise TransferError(progress.error) from e
    finally:
        ended.set()
        progress.finished = True
        on_update(progress)


def copy(src_ssh: SshMaster, src: str, dst_ssh: SshMaster, dest_dir: str, progress: Progress,
         on_update: Callable[[Progress], None] = lambda p: None, skip: list[str] | None = None,
         total: int = 0, name: str = "", answer: str = "") -> None:
    """Blocking. Copies src (file or folder) into dest_dir on the other cluster as name (its own unless given),
    leaving out skip. answer: what to do when it is there already (place.py); without one it fails. Stopped when no
    data moved for stall.STALL_LIMIT seconds: on a dead connection either side would wait for ever."""
    own = posixpath.basename(src.rstrip("/"))
    try:
        what = kind(src_ssh, src)
        if not what:
            raise TransferError(t("backend.files.notThere", path=src))
        progress.total = total or total_size(src_ssh, src)
    except (TransferError, OSError, subprocess.SubprocessError) as e:
        progress.error, progress.finished = message(e), True
        on_update(progress)
        raise TransferError(progress.error) from e
    reader = stall.popen(src_ssh.argv(pack_command(src, skip)), stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    receive = receive_command(dest_dir, name or own, what == "d", answer, own)
    writer = stall.popen(dst_ssh.argv(receive), stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    watch = stall.Watch()
    # sent: all is there, and the cluster puts it in place by itself: from then on it is asked to stop, and what it says
    # is what moves
    one = threading.Lock()

    def heard(line: bytes) -> None:
        if hear(progress, line) and progress.sent:
            watch.saw(line)
            on_update(progress)
    hearing, read_err, write_err = Drain(writer.stdout, heard), Drain(reader.stderr), Drain(writer.stderr)

    def stop() -> None:
        for p in (reader, writer):
            stall.kill(p)
    guard = stall.Guard(watch, stop, f"the copy of {posixpath.basename(src.rstrip('/'))}", lambda: progress.done,
                        getattr(dst_ssh, "log", None))
    ended = threading.Event()

    def stop_when_asked():  # a silent source (tar on a slow filesystem) sends no next piece: Stop can't wait for it
        while not ended.is_set():
            if progress.cancelled.wait(0.5):
                with one:
                    there = progress.sent
                if not ended.is_set() and not (
                        there and stop_there(dst_ssh, writer, progress, lambda: on_update(progress))):
                    stop()
                return
    threading.Thread(target=stop_when_asked, daemon=True, name="copy-stop").start()
    try:
        while chunk := reader.stdout.read1(CHUNK):  # read1: a slow source still counts as moving
            if progress.cancelled.is_set():
                raise TransferError(t("backend.files.cancelled"))
            writer.stdin.write(chunk)
            progress.done += len(chunk)
            watch.saw(progress.done)
            on_update(progress)
        if progress.cancelled.is_set():  # the source ended because Stop killed it
            raise TransferError(t("backend.files.cancelled"))
        code = reader.wait()
        unread = read_err.text() if code else ""
        if code and not (unread and only_unreadable(unread)):
            raise TransferError(unread or t("backend.files.readingSourceFailed"))
        with one:
            if progress.cancelled.is_set():
                raise TransferError(t("backend.files.cancelled"))
            all_sent(progress)
        with contextlib.suppress(OSError):  # it has ended already, and what it said is told below
            writer.stdin.write(WHOLE)
            writer.stdin.close()
        writer.wait()
        hearing.join(5)
        if why := failure(progress, write_err.text(), t("backend.files.writingDestinationFailed")):
            raise TransferError(why)
        if code and not only_changed_while_read(code, unread):  # the rest is there: say what isn't
            raise TransferError(unread)
    except (TransferError, OSError) as e:
        for p in (reader, writer):
            if p.poll() is None:
                p.kill()
        progress.error = (message(e) if progress.sent
                          else stall.message(watch.limit, "copy") if guard.fired.is_set()
                          else t("backend.files.cancelled") if progress.cancelled.is_set()
                          else message(e) if not isinstance(e, BrokenPipeError)
                          else write_err.text() or t("backend.files.destinationClosed"))
        raise TransferError(progress.error) from e
    finally:
        ended.set()
        guard.end()
        progress.finished = True
        on_update(progress)
