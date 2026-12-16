"""Copy a Claude chat to another cluster: the conversation, its subagents and tool output, its edit
history. Paths under the chat's old folder are changed to the new one."""

import posixpath
import re
import shlex
import subprocess
from collections.abc import Callable

from ..core.ssh import SshMaster
from ..core.text import t
from ..files import remote_fs, transfer
from .chats import Chat


def project_dir(folder: str) -> str:
    """Claude keeps a folder's chats in ~/.claude/projects/<the path with every other character as ->."""
    return re.sub(r"[^A-Za-z0-9]", "-", folder.rstrip("/") or "/")


def moved(data: bytes, old: str, new: str) -> bytes:
    """old folder -> new folder wherever it appears as a whole path (not /old2)."""
    old, new = old.rstrip("/"), new.rstrip("/")
    if not old or old == new:
        return data
    return re.sub(re.escape(old.encode()) + rb'(?=[/"\\\s\']|$)', new.encode(), data)


def _exists(ssh: SshMaster, path: str) -> bool:
    return ssh.run(f"test -e {shlex.quote(path)}", timeout=30).returncode == 0


def real_path(ssh: SshMaster, path: str) -> str:
    """The path with its links followed (Wulver's /scratch is /mmfs1/scratch), also where the folder isn't made yet:
    Claude files a folder's chats under this one."""
    got = ssh.run(f"readlink -m -- {shlex.quote(path)}", timeout=30).stdout.strip()
    return got or path


def _failed(run: subprocess.CompletedProcess, ssh: SshMaster, fallback: str) -> transfer.TransferError:
    """Why reading or writing the chat failed: ssh's own words; else a connection that is gone says so (2026-12-16:
    Wulver stopped answering, HPC Hub let the login go, and the copy said only "Could not write the chat"); else the
    exit code."""
    said = run.stderr.decode(errors="replace").strip()
    if said:
        return transfer.TransferError(said)
    alive = getattr(ssh, "alive", None)
    if callable(alive) and not alive():
        cfg = getattr(ssh, "cfg", None)
        return transfer.TransferError(t("backend.chat.connectionLost", cluster=getattr(cfg, "name", "") or "?"))
    return transfer.TransferError(t("backend.chat.failedExit", what=fallback, code=run.returncode))


def copy(src: SshMaster, chat: Chat, dst: SshMaster, dest_folder: str, progress: transfer.Progress,
         on_update: Callable[[transfer.Progress], None] = lambda p: None) -> str:
    """Blocking. Returns the folder on dst the chat now belongs to."""
    src_home, dst_home = remote_fs.home(src), remote_fs.home(dst)
    folder = real_path(dst, remote_fs.expand(dst, dest_folder).rstrip("/")).rstrip("/")
    src_dir = posixpath.join(src_home, ".claude/projects", chat.dir or project_dir(chat.cwd))
    dst_dir = posixpath.join(dst_home, ".claude/projects", project_dir(folder))
    progress.total = progress.total or chat.size

    got = subprocess.run(src.node_argv(f"cat {shlex.quote(f'{src_dir}/{chat.id}.jsonl')}"), capture_output=True,
                         stdin=subprocess.DEVNULL, timeout=600)  # never the window's pipe (api/__main__.py)
    if got.returncode != 0:
        raise _failed(got, src, t("backend.chat.unread"))
    data = moved(got.stdout, chat.cwd, folder)
    target = shlex.quote(f"{dst_dir}/{chat.id}.jsonl")
    # umask 077: on a cluster others can read a home folder that isn't 700, and a chat can hold anything
    put = subprocess.run(dst.node_argv(f"umask 077 && mkdir -p {shlex.quote(dst_dir)} && cat > {target}.new && "
                                       f"mv {target}.new {target}"), input=data, capture_output=True, timeout=600)
    if put.returncode != 0:
        raise _failed(put, dst, t("backend.chat.notWritten"))
    progress.done += len(got.stdout)
    on_update(progress)

    extras = [(f"{src_dir}/{chat.id}", dst_dir),  # subagents and saved tool output
              (f"{src_home}/.claude/file-history/{chat.id}", f"{dst_home}/.claude/file-history")]
    for path, into in extras:
        if not _exists(src, path):
            continue
        part = transfer.Progress(cancelled=progress.cancelled)
        base = progress.done

        def update(p, base=base):
            progress.done = base + p.done
            on_update(progress)
        transfer.copy(src, path, dst, into, part, update)
    return folder
