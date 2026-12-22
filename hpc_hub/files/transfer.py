"""Copy files between clusters directly: tar | ssh | tar, streamed through the laptop."""

import base64
import posixpath
import re
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from ..core import applog, ssh_bridge, stall
from ..core.file_names import quote, shown_name, text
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
    pid: int = 0
    placed: int = 0
    to_place: int = 0
    replaced: int = 0
    added: int = 0
    over: bool = False  # it has ended, and nothing goes on there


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


def subfolder_sizes(ssh: SshMaster, path: str) -> list[tuple[str, int]]:
    """(name, bytes) of what is directly inside path, biggest first."""
    res = ssh.run(f"cd {quote(path)} && du -sb -- * .[!.]* 2>/dev/null", timeout=600)
    out = []
    for line in res.stdout.splitlines():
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


# $1 folder: what each link in it is: kind it points to (N: nothing), NUL, its path, NUL, where it points, NUL
LINKS_SH = r"""find -H "$1" -mindepth 1 -type l -printf '%Y\0%P\0%l\0' | base64 -w0"""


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


def pack_command(src: str, skip: list[str] | None = None) -> str:
    """tar of what is in the folder src (./x), or of the file src (./name); src itself may be a link to it. skip:
    names directly inside src to leave out, each as it is written: run[1] is no pattern for run1."""
    parent, name = posixpath.split(src.rstrip("/"))
    excludes = "".join(f" --exclude={quote('./' + s)}" for s in skip or [])
    folder = quote(src.rstrip("/") or "/")
    # not the hidden folder of a copy at work: two clusters can share a disk, and it may be this one's own
    aside = "--wildcards --exclude='.hpchub-new-??????'"
    return (f"if [ -d {folder} ]; then tar cf - {aside} --anchored --no-wildcards{excludes} -C {folder} .; "
            f"else tar chf - -C {quote(parent or '/')} -- {quote('./' + name)}; fi")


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


STOP_WAIT = 120.0  # seconds Stop waits for the cluster to say that it has stopped


def hear(p: Progress, line: bytes) -> bool:
    """Take in a line of ASIDE_SH's: PID:number, AT:placed total replaced added, TICK:number while it is at work,
    END: once all is done and cleaned up. False for any other."""
    word, _, rest = line.strip().partition(b":")
    try:
        if word == b"PID":
            p.pid = int(rest)
        elif word == b"AT":
            p.placed, p.to_place, p.replaced, p.added = map(int, rest.split())
        elif word == b"END":
            p.over = True
        else:
            return word == b"TICK"
    except ValueError:  # quiet: cut off by a broken connection
        return False
    return True


def placing_line(p: Progress) -> str:
    """What a copy is doing while files go to their places; "" before that."""
    return t("backend.files.placing", done=p.placed, total=p.to_place) if p.to_place else ""


def stopped_line(p: Progress, sent: bool = False) -> str:
    """How a copy that didn't end well stands on the cluster: stopped there, or not known. sent: all had arrived there,
    so it could go on by itself."""
    if (p.to_place or sent) and not p.over:
        return t("backend.files.placingLost", done=p.placed, total=p.to_place or "?")
    if p.replaced or p.added:
        return t("backend.files.stoppedAfter", replaced=p.replaced, added=p.added)
    return t("backend.files.cancelled")


def stop_there(ssh: SshMaster, proc: subprocess.Popen, p: Progress) -> bool:
    """Stop the script on the cluster and wait until it has ended. False when that isn't sure."""
    try:
        if ssh.on_login(cancel_command(p.pid), timeout=30).returncode == 0:
            proc.wait(STOP_WAIT)
            return True
    except (OSError, subprocess.SubprocessError) as e:
        (getattr(ssh, "log", None) or applog.note)(
            f"files: stopping the copy on the cluster failed: {type(e).__name__}: {e}")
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
# it is one. Stop lets the file at work finish, or puts its old text back, and places no more.
ASIDE_SH = place.PLACE_SH + r"""
say() { echo "$2: $([ "$1" = taken ] && echo already there || echo could not be put in place)" >&2; bad=1; }
trap STOPPED=1 TERM HUP
told=
tell() {
  [ $((DONE % 10)) = 0 ] || [ "$SECONDS" != "$told" ] || return 0
  told=$SECONDS; echo "AT:$DONE $TOTAL $REPLACED $ADDED"
}
# a sign of life while one big file or the cleaning takes long; ends with this script, however that ends
( i=0; while sleep 5 < /dev/null > /dev/null 2>&1 && kill -0 $$ 2> /dev/null; do i=$((i + 1)); echo "TICK:$i"; done ) &
ticker=$!; disown
over() {
  kill "$ticker" 2> /dev/null
  { [ "$TOTAL" = 0 ] || echo "AT:$DONE $TOTAL $REPLACED $ADDED"; echo END:; } 2> /dev/null
}
trap over EXIT
MARK=.hpchub-new-folder  # in a new folder that is still filling; pack_command's pattern leaves it out too
aside() {
  INTO=$1/$2
  if [ -z "$3" ] && there "$INTO"; then say taken "$2"; return 1; fi
  if [ -d "$INTO" ]; then INTO=$INTO/.; new_stage "$INTO" 2> /dev/null && return; fi
  new_stage "$1"
}
# INTO is a new folder that an earlier copy was stopped in, and this one completed it: now it opens as its source, $1
open_up() {
  [ -f "$INTO/$MARK" ] && [ -z "${bad:-$LEFT}" ] || return 0
  chmod "$1" -- "$INTO" && rm -f -- "$INTO/$MARK"
}
"""

WHOLE = b"whole."  # sent after the tar: without it the copy broke off, and nothing is put in place

# $1 folder, $2 the name there, $3 the file's name in the tar ("": all of it, as a folder), $4 the answer when the name
# is taken
RECEIVE_SH = ASIDE_SH + rf"""
echo "PID:$$"
mkdir -p -- "$1" && aside "$1" "$2" "$4" && mkdir -- "$stage/in" || exit 1
end=$({{ tee /dev/fd/4 | {{ tar xf - -C "$stage/in" >&2 && cat > /dev/null; }} || echo failed >&4; }} 4>&1 |
  tail -c {len(WHOLE)} | tr -d '\0')
[ "$end" = {WHOLE.decode()} ] || {{ echo "The copy broke off. Nothing was changed" >&2; exit 1; }}
mode=$(stat -c %a -- "$stage/in")
place "$stage/in${{3:+/$3}}" "$INTO" "$2" "$4"
[ -n "$3" ] || open_up "$mode"
exit "${{bad:-${{LEFT:-0}}}}"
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
src=$1 dir=$2 name=$3 answer=$4 n=$5; shift 5
declare -A OUT=(); while [ "$n" -gt 0 ]; do OUT["x$1"]=1; n=$((n - 1)); shift; done
case " $*" in *" --chown="*) OWN_GROUP=;; esac  # the files get the group that names
set -- "$@" --exclude='.hpchub-new-??????'
# what $src has and the folder $1 doesn't, into $stage/list as rsync's --files-from takes it; FOUND: 0 when all of $src
# could be read
missing() {
  local p
  find "$src/" -mindepth 1 -name '.hpchub-new-??????' -prune -o -mindepth 1 -printf '%P\0' > "$stage/all"; FOUND=$?
  while IFS= read -r -d '' p; do
    [ -n "${OUT["x${p%%/*}"]-}" ] || there "$1/$p" || printf '%s\0' "$p"
  done < "$stage/all" > "$stage/list"
}
have_rsync() { command -v rsync > /dev/null || [ $# -gt 1 ]; }
[ -d "$src" ] || { echo "$src: no such folder" >&2; exit 1; }
if [ -z "$answer" ] && have_rsync "$@"; then
  to=$dir/$name; INTO=$to; mkdir -m 700 -- "$to" && : > "$to/$MARK" || exit 1
  rsync -rlt "$@" -- "$src/" "$to/"; code=$?
else
  aside "$dir" "$name" "$answer" && to=$stage/in && mkdir -- "$to" || exit 1
  if have_rsync "$@" && [ "$answer" = skip ] && [ -d "$dir/$name" ]; then
    missing "$dir/$name"
    rsync -lt "$@" --from0 --files-from="$stage/list" -- "$src/" "$to/"; code=$?
    [ $code != 0 ] || [ $FOUND = 0 ] || code=23
    (exit $code)
  elif have_rsync "$@"; then rsync -rlt "$@" --compare-dest="$dir/$name/" -- "$src/" "$to/"
  else cp -r --preserve=timestamps -- "$src/." "$to/"; fi
  code=$?
fi
case $code in 0|23|24) ;; *) exit $code;; esac  # 23, 24: some couldn't be read or are gone, the rest is whole
[ -z "$STOPPED" ] || exit 1
mode=$(stat -L -c %a -- "$src")
if [ -n "$stage" ]; then chmod "$mode" -- "$to"; place "$to" "$INTO" "$name" "$answer"; fi
open_up "$mode"
[ $code != 0 ] || code=${bad:-${LEFT:-0}}
exit $code
"""


def folder_script(src: str, dest_dir: str, name: str, answer: str, skip: list[str] | None = None,
                  options: str = "") -> str:
    """The line that runs FOLDER_SH; options: rsync's, quoted."""
    skip = skip or []
    args = " ".join(quote(a) for a in (src.rstrip("/"), dest_dir, name, answer, str(len(skip)), *skip))
    return f"bash -c {quote(FOLDER_SH)} _ {args} {options}"


def rsync_command(src: str, dest_dir: str, skip: list[str] | None = None, job: str = "", name: str = "",
                  answer: str = "") -> str:
    """rsync of the folder src into dest_dir on the same cluster (another group's folder) as name (its own unless
    given), reporting bytes as it goes. Files get the group of the folder they land in (its nearest existing one),
    not the one they came from, so they count for that group. job: run it on that job's compute node instead of the
    login node. answer (place.py): "" makes the folder new and fails when it is there. The first line is the
    process id to stop, for cancel_command."""
    name = name or posixpath.basename(src.rstrip("/"))
    excludes = "".join(f" --exclude={quote('/' + rsync_name(s))}" for s in skip or [])
    dest, source = quote(dest_dir), quote(src.rstrip("/"))
    options = f'{"" if answer else "-p "}--chown=":$g" --info=progress2 --no-inc-recursive{excludes}'
    where = f"srun --jobid={int(job)} --overlap --quiet " if job else "nice -n 10 "
    return (f'[ -d {source} ] || {{ echo {quote(src + ": no such folder")} >&2; exit 1; }}; '
            f'd={dest}; while [ ! -d "$d" ]; do d=$(dirname -- "$d"); done; g=$(stat -c %G -- "$d") && '
            f'mkdir -p -- {dest} && chgrp -- "$g" {dest} && echo PID:$$ && exec {where}'
            + folder_script(src, dest_dir, name, answer, skip, options))


def cancel_command(pid: int) -> str:
    """Stop the copy and the helpers rsync started (they would end by themselves, a little later)."""
    return f"pkill -P {int(pid)} 2>/dev/null; kill {int(pid)} 2>/dev/null; true"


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
                if not progress.pid or not stop_there(ssh, proc, progress):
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
        if proc.wait() != 0:
            if progress.cancelled.is_set() or (progress.to_place and not progress.over):
                raise TransferError(stopped_line(progress))
            raise TransferError(said.text() or t("backend.files.copyFailed"))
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
    sent, one = threading.Event(), threading.Lock()

    def heard(line: bytes) -> None:
        if hear(progress, line) and sent.is_set():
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
                    there = sent.is_set() and progress.pid
                if not ended.is_set() and not (there and stop_there(dst_ssh, writer, progress)):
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
            sent.set()
        writer.stdin.write(WHOLE)
        writer.stdin.close()
        if writer.wait() != 0:
            hearing.join(5)
            raise TransferError(write_err.text() or t("backend.files.writingDestinationFailed"))
        if code and not only_changed_while_read(code, unread):  # the rest is there: say what isn't
            raise TransferError(unread)
    except (TransferError, OSError) as e:
        for p in (reader, writer):
            if p.poll() is None:
                p.kill()
        hearing.join(5)
        progress.error = (stopped_line(progress, sent=True) if sent.is_set() and progress.pid
                          and (progress.cancelled.is_set() or not progress.over)
                          else stall.message(watch.limit, "copy") if guard.fired.is_set()
                          else t("backend.files.cancelled") if progress.cancelled.is_set()
                          else message(e) if not isinstance(e, BrokenPipeError)
                          else t("backend.files.destinationClosed"))
        raise TransferError(progress.error) from e
    finally:
        ended.set()
        guard.end()
        progress.finished = True
        on_update(progress)
