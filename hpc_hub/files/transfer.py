"""Copy files between clusters directly: tar | ssh | tar, streamed through the laptop."""

import posixpath
import re
import shlex
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from ..core import applog, noted, ssh_bridge, stall
from ..core.paths import no_window
from ..core.ssh import SshMaster
from ..core.text import message, t

CHUNK = 1024 * 1024
MAY_RUN = "backend.files.copyMayRun"  # the error of a cancelled copy that couldn't be stopped


class TransferError(Exception):
    pass


@dataclass
class Progress:
    done: int = 0
    total: int = 0
    finished: bool = False
    error: str = ""
    cancelled: threading.Event = field(default_factory=threading.Event)


def total_size(ssh: SshMaster, path: str) -> int:
    res = ssh.run(f"du -sb -- {shlex.quote(path)} 2>/dev/null | cut -f1", timeout=300)
    try:
        return int(res.stdout.strip() or 0)
    except ValueError:  # quiet: the size is only for the progress bar, which then counts without a total
        return 0


def arrived(ssh: SshMaster, path: str) -> tuple[int, str]:
    """(bytes, newest change time) of path on the cluster: an upload's progress, and the mark its stall watch goes by
    (the time moves even while an overwritten file keeps its size). (0, "") when it isn't there yet; raises when the
    cluster can't be asked, which counts as nothing moved. Asked every few seconds, so through a kept shell: the job's
    node's when there is one, else the login node's, never a new ssh session and du on the busy login node each time."""
    p = shlex.quote(path)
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
    res = ssh.run(f"cd {shlex.quote(path)} && du -sb -- * .[!.]* 2>/dev/null", timeout=600)
    out = []
    for line in res.stdout.splitlines():
        size, _, name = line.partition("\t")
        if size.isdigit() and name:
            out.append((name, int(size)))
    return sorted(out, key=lambda x: -x[1])


def pack_command(src: str, skip: list[str] | None = None) -> str:
    """tar of src; skip: names directly inside src to leave out."""
    parent, name = posixpath.split(src.rstrip("/"))
    excludes = "".join(f" --exclude={shlex.quote('./' + name + '/' + s)}" for s in skip or [])
    return f"tar cf -{excludes} -C {shlex.quote(parent or '/')} -- {shlex.quote('./' + name)}"


# GNU tar's exit 1 ("some files differ") when a file only changed while it was read: the archive is whole, each file
# as it was at that moment, as rsync copies a running folder. 2026-12-08: a Claude chat copied while it ran failed
# with "file changed as we read it". Not "file shrank" (tar pads it with zeros) nor any other message.
CHANGED_WHILE_READ = ("file changed as we read it", "file removed before we read it")


def only_changed_while_read(code: int, err: str) -> bool:
    lines = [x.strip() for x in err.splitlines() if x.strip()]
    return code == 1 and bool(lines) and all(x.endswith(CHANGED_WHILE_READ) for x in lines)


def unpack_command(dest_dir: str) -> str:
    return f"mkdir -p -- {shlex.quote(dest_dir)} && tar xf - -C {shlex.quote(dest_dir)}"


def rsync_command(src: str, dest_dir: str, skip: list[str] | None = None, job: str = "") -> str:
    """rsync of src into dest_dir on the same cluster (another group's folder), reporting bytes as it goes. Files
    get the group of the folder they land in (its nearest existing one), not the one they came from, so they count
    for that group. job: run it on that job's compute node instead of the login node. The first line is the note of
    the program to stop (core/noted.py), for cancel_command."""
    name = posixpath.basename(src.rstrip("/"))
    excludes = "".join(f" --exclude={shlex.quote('/' + name + '/' + s)}" for s in skip or [])
    dest = shlex.quote(dest_dir)
    where = f"srun --jobid={int(job)} --overlap --quiet " if job else "nice -n 10 "
    return (f'{noted.SH}\nd={dest}; while [ ! -d "$d" ]; do d=$(dirname -- "$d"); done; g=$(stat -c %G -- "$d") && '
            f'mkdir -p -- {dest} && chgrp -- "$g" {dest} && echo "PID:$(hh_note $$)" && exec {where}'
            f'rsync -rlpt --chown=":$g" --info=progress2 --no-inc-recursive{excludes} -- '
            f"{shlex.quote(src.rstrip('/'))} {shlex.quote(dest_dir.rstrip('/') + '/')}")


def cancel_command(note: str) -> str:
    """Stop the copy note names and the helpers rsync started (they would end by themselves, a little later)."""
    return (f"{noted.SH}\nif hh_same {shlex.quote(note)}; then pkill -P $hh_pid 2>/dev/null; "
            "kill $hh_pid 2>/dev/null; hh_is=stopped; fi; echo \"hh=$hh_is\"")


def cancel_noted(ssh: SshMaster, note: str) -> bool:
    """Stop the copy note names. False: it may go on, as no machine answered that knows it (the log says which)."""
    try:
        got = noted.ask(ssh, cancel_command(note), timeout=30, login=True)
        why = "" if got.word in (noted.STOPPED, noted.GONE) else got.word or "no answer"
    except (OSError, subprocess.SubprocessError) as e:
        why = f"{type(e).__name__}: {e}"
    if why:
        (getattr(ssh, "log", None) or applog.note)(f"files: stopping the copy on the cluster failed: {why}")
    return not why


PROGRESS2 = re.compile(rb"^\s*([\d,]+)\s+\d+%")


def copy_here(ssh: SshMaster, src: str, dest_dir: str, progress: Progress,
              on_update: Callable[[Progress], None] = lambda p: None, skip: list[str] | None = None,
              total: int = 0, job: str = "") -> None:
    """Blocking. Copies src into dest_dir on the same cluster with rsync on the cluster itself (nothing passes
    through the laptop), on job's compute node when there is one. Copying again only sends what changed."""
    progress.total = total or total_size(ssh, src)
    argv = ssh.argv(rsync_command(src, dest_dir, skip, job))
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=ssh_bridge.env_for(argv), **no_window())
    note, line, ended, may_run = [""], b"", threading.Event(), threading.Event()

    def stop_when_asked():  # rsync says nothing while it lists the files: Stop can't wait for its next line
        while not ended.is_set():
            if progress.cancelled.wait(0.5):
                if note[0] and not cancel_noted(ssh, note[0]):
                    may_run.set()
                proc.kill()
                return
    stopping = threading.Thread(target=stop_when_asked, daemon=True)
    stopping.start()
    try:
        while chunk := proc.stdout.read1(4096):
            *done, line = re.split(rb"[\r\n]", line + chunk)
            for part in done:
                if part.startswith(b"PID:"):
                    note[0] = part[4:].decode(errors="replace").strip()
            if m := next((PROGRESS2.match(x) for x in reversed(done) if PROGRESS2.match(x)), None):
                progress.done = int(m.group(1).replace(b",", b""))
                on_update(progress)
        if progress.cancelled.is_set():
            stopping.join(timeout=60)  # rsync can end before the answer that says so
            raise TransferError(t(MAY_RUN if may_run.is_set() else "backend.files.cancelled"))
        if proc.wait() != 0:
            raise TransferError(proc.stderr.read().decode(errors="replace").strip() or t("backend.files.copyFailed"))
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
         total: int = 0) -> None:
    """Blocking. Copies src (file or folder) into dest_dir on the other cluster, leaving out skip. Stopped when no
    data moved for stall.STALL_LIMIT seconds: on a dead connection either side would wait for ever."""
    progress.total = total or total_size(src_ssh, src)
    reader = stall.popen(src_ssh.argv(pack_command(src, skip)), stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    writer = stall.popen(dst_ssh.argv(unpack_command(dest_dir)), stdin=subprocess.PIPE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    watch = stall.Watch()

    def stop() -> None:
        for p in (reader, writer):
            stall.kill(p)
    guard = stall.Guard(watch, stop, f"the copy of {posixpath.basename(src.rstrip('/'))}", lambda: progress.done,
                        getattr(dst_ssh, "log", None))
    ended = threading.Event()

    def stop_when_asked():  # a silent source (tar on a slow filesystem) sends no next piece: Stop can't wait for it
        while not ended.is_set():
            if progress.cancelled.wait(0.5):
                if not ended.is_set():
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
        writer.stdin.close()
        if (code := reader.wait()) != 0:
            err = reader.stderr.read().decode(errors="replace").strip()
            if not only_changed_while_read(code, err):
                raise TransferError(err or t("backend.files.readingSourceFailed"))
        if writer.wait() != 0:
            err = writer.stderr.read().decode(errors="replace").strip()
            raise TransferError(err or t("backend.files.writingDestinationFailed"))
    except (TransferError, OSError) as e:
        for p in (reader, writer):
            if p.poll() is None:
                p.kill()
        progress.error = (stall.message(watch.limit, "copy") if guard.fired.is_set()
                          else t("backend.files.cancelled") if progress.cancelled.is_set()
                          else message(e) if not isinstance(e, BrokenPipeError)
                          else t("backend.files.destinationClosed"))
        raise TransferError(progress.error) from e
    finally:
        ended.set()
        guard.end()
        progress.finished = True
        on_update(progress)
