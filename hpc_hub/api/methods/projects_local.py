"""A project from this computer to a cluster, with the Claude chats started in it (projects/from_laptop.py). The
copies report `transfer` events like a copy between clusters, and the project joins your list when its files are
there."""

import contextlib
import os
import posixpath
import shlex
import subprocess

from ...agents import chat_copy
from ...core import stall, text
from ...files import remote_fs, transfer
from ...files.status import size_text
from ...projects import from_laptop
from ...projects.store import Project
from ..hub import hub
from ..server import method
from .projects import _add
from .projects_copy import _copying, _error, _Report, _start


def _folder(folder: str) -> str:
    """The folder you picked, checked: a real folder, and not your whole home folder or the disk."""
    path = os.path.abspath(os.path.expanduser(folder.strip())) if folder.strip() else ""
    if not path or not os.path.isdir(path):
        raise ValueError(text.t("backend.projects.pickLocalFolder"))
    home = os.path.realpath(os.path.expanduser("~"))
    if os.path.realpath(path) == home or os.path.dirname(path) == path:
        raise ValueError(text.t("backend.projects.notWholeHome"))
    return path


@method("projects.local_plan")
def local_plan(folder: str) -> dict:
    """What is in a folder on this computer (biggest first) and the Claude chats started in it. Reads that folder and
    only its own chats."""
    path = _folder(folder)
    out: dict = {"name": os.path.basename(path), "folder": path, "parts": [], "chats": [], "parts_error": "",
                 "chats_error": ""}
    try:
        out["parts"] = [{"name": n, "size": size, "keep": n != ".claude"} for n, size in from_laptop.parts(path)]
    except OSError as e:
        out["parts_error"] = _error(e)
    try:
        out["chats"] = [{"id": c.id, "name": c.name, "size": c.size} for c in from_laptop.chats(path)]
    except OSError as e:
        out["chats_error"] = _error(e)
    return out


class _Sent:
    """A program's input, written in pieces that each count as data moving, for the stall watch: one write of a
    big chat would otherwise look like nothing moved until all of it went."""

    PIECE = 64 * 1024

    def __init__(self, out, watch: stall.Watch):
        self.out, self.watch, self.n = out, watch, 0

    def write(self, b) -> int:
        view = memoryview(b)
        for i in range(0, len(view), self.PIECE):
            piece = view[i:i + self.PIECE]
            self.out.write(piece)
            self.n += len(piece)
            self.watch.saw(self.n)
        return len(view)


def _stream(dst, command: str, write, name: str, receives: transfer.Progress | None = None,
            update=lambda p: None) -> None:
    """Run command on the cluster with write(stdin) feeding it; a failure on either side raises, and so does no data
    moving for stall.STALL_LIMIT seconds (a dead connection would leave it waiting for ever). receives: command is
    transfer.receive_command, which goes on by itself once all is sent. It is no stall while it says how far it is
    (update), receives.cancelled stops it, and only its own word that all is done counts."""
    proc = stall.popen(dst.ssh.argv(command), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    watch = stall.Watch()
    there = transfer.Progress(cancelled=receives.cancelled) if receives else None

    def heard(line: bytes) -> None:
        if there and transfer.hear(there, line) and there.sent:
            watch.saw(line)
            update(there)
    hearing, err = transfer.Drain(proc.stdout, heard), transfer.Drain(proc.stderr)
    out = _Sent(proc.stdin, watch)
    guard = stall.Guard(watch, lambda: stall.kill(proc), f"the upload of {name}", lambda: out.n,
                        getattr(dst.ssh, "log", None))
    try:
        try:
            write(out)
            if there:
                transfer.all_sent(there)
            proc.stdin.close()
        except (OSError, InterruptedError) as e:
            stall.kill(proc)
            proc.wait()
            if guard.fired.is_set():
                raise transfer.TransferError(stall.message(watch.limit)) from e
            if isinstance(e, InterruptedError):
                raise transfer.TransferError(text.t("backend.files.cancelled")) from e
            raise transfer.TransferError(err.text() or str(e)) from e
        while proc.poll() is None:
            if there and there.cancelled.is_set() and not transfer.stop_there(
                    dst.ssh, proc, there, lambda: update(there)):
                stall.kill(proc)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(0.2)
        if there:
            hearing.join(5)
            if why := transfer.failure(there, err.text(), text.t("backend.projects.writingFailed")):
                raise transfer.TransferError(why)
        elif proc.returncode != 0:
            if guard.fired.is_set():
                raise transfer.TransferError(stall.message(watch.limit))
            raise transfer.TransferError(err.text() or text.t("backend.projects.writingFailed"))
    finally:
        guard.end()


def _files(path: str, dst, parent: str, dest: str, skip: list[str], size: int):
    def work(p: transfer.Progress, report: _Report):
        p.total = size
        update = _copying(report)

        def counted(n: int):
            p.done += n
            update(p)
        name = os.path.basename(path)

        def send(out):
            from_laptop.pack(path, out, skip, counted, p.cancelled.is_set)
            out.write(transfer.WHOLE)
        _stream(dst, transfer.receive_command(parent, name, False), send, name, p, update)
        p.finished = True
        try:
            _add(Project(os.path.basename(path), dst.cfg.id, dest, kind="code"))
            report(text.t("backend.projects.doneInProjects", size=size_text(p.done)))
        except ValueError:  # quiet: already in the list (copied before)
            report(text.t("backend.files.doneSize", size=size_text(p.done)))
    return work


def _chats(path: str, picked: list[str], dst, dest: str):
    def work(p: transfer.Progress, report: _Report):
        found = [c for c in from_laptop.chats(path) if c.id in picked]
        roots = [os.path.realpath(path), path]
        p.total = sum(c.size for c in found)
        home = remote_fs.home(dst.ssh)
        there = chat_copy.real_path(dst.ssh, dest).rstrip("/")
        for c in found:
            if p.cancelled.is_set():
                raise transfer.TransferError(text.t("backend.files.cancelled"))
            old = next((r for r in roots if c.cwd == r or c.cwd.startswith((r + "/", r + "\\"))), path)
            below = c.cwd[len(old):].replace("\\", "/").strip("/")
            cwd = posixpath.join(there, below) if below else there
            chat_dir = posixpath.join(home, ".claude/projects", chat_copy.project_dir(cwd))
            local = from_laptop.claude_home() / "projects" / c.dir / f"{c.id}.jsonl"
            data = from_laptop.moved_from(local.read_bytes(), old, there)
            _stream(dst, chat_copy.write_command(chat_dir, c.id, len(data)),
                    lambda out, data=data: out.write(data), f"chat {c.id}")
            p.done += len(data)
            report(text.t("backend.projects.copying"), now=False)
            # its subagents and saved tool output, and its edit history, as a copy between clusters takes them
            extras = [(str(local.with_suffix("")), chat_dir),
                      (str(from_laptop.claude_home() / "file-history" / c.id), f"{home}/.claude/file-history")]

            def counted(n: int):
                p.done += n
                report(text.t("backend.projects.copying"), now=False)
            for extra, into in extras:
                if os.path.exists(extra):
                    def send(out, extra=extra):
                        from_laptop.pack_paths([(extra, ".")], out, counted, p.cancelled.is_set)
                        out.write(transfer.WHOLE)
                    _stream(dst, transfer.receive_command(into, c.id, True, "replace"), send, f"chat {c.id}'s files",
                            p, _copying(report))
        p.finished = True
        report(text.tn("backend.projects.copiedChats", len(found), cluster=dst.cfg.name))
    return work


@method("projects.local_copy")
def local_copy(folder: str, to: str, into: str = "~", skip: list[str] | None = None,
               chats: list[str] | None = None) -> dict:
    """Start copying a folder on this computer into a folder on a cluster, leaving out skip (names directly inside
    it), plus the picked Claude chats of it. Answers the transfer ids at once."""
    path = _folder(folder)
    skip = skip or []
    dst = hub().connected(to)
    parent = remote_fs.expand(dst.ssh, into.strip() or "~").rstrip("/") or "/"
    name = os.path.basename(path)
    dest = posixpath.join(parent, name)
    if dst.ssh.run(f"test -e {shlex.quote(dest)}", timeout=30).returncode == 0:
        raise ValueError(text.t("backend.projects.alreadyExistsOn", path=dest, cluster=dst.cfg.short_name))
    size = sum(n for part, n in from_laptop.parts(path) if part not in skip)
    files = _start(text.t("backend.files.uploadTitle", what=name, cluster=dst.cfg.short_name, folder=dest),
                   _files(path, dst, parent, dest, skip, size))
    talk = _start(text.tn("backend.projects.chatsTitle", len(chats), name=name, cluster=dst.cfg.short_name),
                  _chats(path, chats, dst, dest)) if chats else ""
    return {"id": files, "chats": talk}
