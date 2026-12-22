"""Stop a safe push and put everything back."""

import shlex

from ...core.ssh import SshMaster
from ..git_shell import g
from . import aside
from .record import ASIDE, ORIG, clear, load, where


def stop(ssh: SshMaster, folder: str) -> dict:
    """Put everything back. Before the push: your commits and your changes exactly as they were. After it (a spot
    when your changes came back): the files go back to the pushed version and your changes stay in Saved versions
    (kept). What you wrote in the files since is never thrown away: it is a saved version first (written: its name)."""
    st = load(ssh, folder)
    if not st:
        root, gitdir = where(ssh, folder)
        G = g(root)
        orig = ssh.run(f"{G} rev-parse -q --verify {ORIG}", timeout=30).stdout.strip()
        if not orig:
            return {"stopped": False, "kept": False, "written": ""}
        branch = ssh.run(f"{G} branch --show-current", timeout=30).stdout.strip()
        st = {"root": root, "git_dir": gitdir, "orig": orig, "stage": "pull", "branch": branch,
              "aside": ssh.run(f"{G} rev-parse -q --verify {ASIDE}", timeout=30).stdout.strip()}
    if st["stage"] == "back" and st.get("paused"):
        written, kept = aside.leave(ssh, st), True
    elif st["stage"] == "back" or (st["stage"] == "push" and _sent(ssh, st)):
        written, kept = "", bool(st["aside"] and aside.bring(ssh, st, plain=True)["kept"])
    else:
        end = aside.undo(ssh, st)
        written, kept = end["written"], bool(end["kept"])
    clear(ssh, st)
    return {"stopped": True, "kept": kept, "written": "Before stopping" if written else ""}


def _sent(ssh: SshMaster, st: dict) -> bool:
    """The push went through before it was cut off."""
    return ssh.run(f"{g(st['root'])} merge-base --is-ancestor HEAD {shlex.quote(st['up'])}",
                   timeout=30).returncode == 0
