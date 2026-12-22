"""Copy a Claude chat to another cluster: the conversation, its subagents and tool output, its edit
history. Paths under the chat's old folder are changed to the new one."""

import posixpath
import re
import shlex
import subprocess
import time
from collections.abc import Callable

from ..core import applog, ssh_bridge
from ..core.paths import no_window
from ..core.ssh import REFUSED, REFUSED_WAITS, SshMaster
from ..core.text import t
from ..files import remote_fs, transfer
from .chats import Chat


def _run_ssh(ssh: SshMaster, command: str, data: bytes | None = None,
             timeout: float = 600) -> subprocess.CompletedProcess:
    """Run an SSH command carrying stdin/stdout with MaxSessions retry and login-node fallback if node SSH fails."""
    kwargs = {"capture_output": True, "timeout": timeout, **no_window()}
    kwargs["input" if data is not None else "stdin"] = data if data is not None else subprocess.DEVNULL
    res = None
    for use_node in (True, False):
        argv = ssh.node_argv(command) if use_node else ssh.argv(command)
        if not use_node and argv == ssh.node_argv(command):
            break
        kwargs["env"] = ssh_bridge.env_for(argv)
        for wait in (*REFUSED_WAITS, None):
            res = subprocess.run(argv, **kwargs)
            err = res.stderr.decode(errors="replace")
            if wait is None or REFUSED not in err:
                break
            time.sleep(wait)
        if res.returncode != 255:  # only ssh itself failing goes to the login node
            break
    assert res is not None
    return res


def project_dir(folder: str) -> str:
    """Claude keeps a folder's chats in ~/.claude/projects/<the path with every other character as ->."""
    return re.sub(r"[^A-Za-z0-9]", "-", folder.rstrip("/") or "/")


# Where a path in a chat ends, so the folder in it is whole (not /old2, /old.bak): a slash, a quote, a backslash (a
# JSON escape), a space, Markdown code or a closing bracket, or the end; or . , : ; ! ? ending a sentence, so followed
# by one of those.
PATH_END = rb'(?=[/"\\\s\'`)\]}>]|$|[.,:;!?]+(?:[/"\\\s\'`)\]}>]|$))'


def moved(data: bytes, old: str, new: str) -> bytes:
    """old folder -> new folder wherever it appears as a whole path (not /old2)."""
    old, new = old.rstrip("/"), new.rstrip("/")
    if not old or old == new:
        return data
    return re.sub(re.escape(old.encode()) + PATH_END, new.encode(), data)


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


def write_command(folder: str, chat_id: str, size: int) -> str:
    """The line that writes a chat of size bytes from its stdin into folder: a part of it never takes its name. umask
    077: on a cluster others can read a home folder that isn't 700, and a chat can hold anything."""
    target = shlex.quote(f"{folder}/{chat_id}.jsonl")
    return (f"umask 077 && mkdir -p {shlex.quote(folder)} && cat > {target}.new && "
            f'[ "$(wc -c < {target}.new)" -eq {int(size)} ] && mv {target}.new {target}')


def copy(src: SshMaster, chat: Chat, dst: SshMaster, dest_folder: str, progress: transfer.Progress,
         on_update: Callable[[transfer.Progress], None] = lambda p: None) -> str:
    """Blocking. Returns the folder on dst the chat now belongs to."""
    src_home, dst_home = remote_fs.home(src), remote_fs.home(dst)
    folder = real_path(dst, remote_fs.expand(dst, dest_folder).rstrip("/")).rstrip("/")
    src_dir = posixpath.join(src_home, ".claude/projects", chat.dir or project_dir(chat.cwd))
    dst_dir = posixpath.join(dst_home, ".claude/projects", project_dir(folder))
    progress.total = progress.total or chat.size

    got = _run_ssh(src, f"cat {shlex.quote(f'{src_dir}/{chat.id}.jsonl')}")
    if got.returncode != 0:
        applog.note(f"chat_copy: reading {src_dir}/{chat.id}.jsonl failed (exit {got.returncode}): "
                    f"{got.stderr.decode(errors='replace').strip()}")
        raise _failed(got, src, t("backend.chat.unread"))
    data = moved(got.stdout, chat.cwd, folder)
    put = _run_ssh(dst, write_command(dst_dir, chat.id, len(data)), data=data)
    if put.returncode != 0:
        applog.note(f"chat_copy: writing {dst_dir}/{chat.id}.jsonl failed (exit {put.returncode}): "
                    f"{put.stderr.decode(errors='replace').strip()}")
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
            progress.sent, progress.moved = p.sent, p.moved
            progress.placed, progress.to_place = p.placed, p.to_place
            on_update(progress)
        transfer.copy(src, path, dst, into, part, update, answer="replace")  # a chat copied before: brought up to date
    return folder
