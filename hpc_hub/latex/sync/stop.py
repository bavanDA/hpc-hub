"""Stop a safe push and put everything back, unless git is no longer as the sync left it."""

import shlex

from ...core import applog
from ...core.ssh import SshMaster
from ...core.text import Text, message, t
from .. import files_now
from ..files_now import Moved
from ..git import GitError
from ..git_shell import g, run
from ..saved import _branch
from . import aside
from .record import ASIDE, ORIG, clear, load, where


def stop(ssh: SshMaster, folder: str) -> dict:
    """Put everything back. Before the push: your commits and your changes exactly as they were. After it (a spot
    when your changes came back): the files go back to the pushed version and your changes stay in Saved versions
    (kept). What you wrote in the files since is never thrown away: it is a saved version first (written: its name).
    said: git is no longer as the sync left it (a commit, another branch), so nothing was put back, and where your
    changes are."""
    st = load(ssh, folder)
    if not st:
        root, gitdir = where(ssh, folder)
        G = g(root)
        orig = ssh.run(f"{G} rev-parse -q --verify {ORIG}", timeout=30).stdout.strip()
        if not orig:
            return {"stopped": False, "kept": False, "written": "", "said": ""}
        st = {"root": root, "git_dir": gitdir, "orig": orig, "stage": "pull", "branch": _branch(ssh, folder),
              "version": "Before getting the latest", "marks": 7,
              "aside": ssh.run(f"{G} rev-parse -q --verify {ASIDE}", timeout=30).stdout.strip()}
    written = list(st.get("written", []))
    try:
        if st["stage"] == "back" and st.get("paused"):
            written += ["Before stopping"] if aside.leave(ssh, st) else []
            kept = True
        elif st["stage"] == "back" or (st["stage"] == "push" and _sent(ssh, st)):
            end = aside.bring(ssh, st, plain=True) if st["aside"] else {"kept": [], "held": ""}
            written += [f"{st['version']} (staged)"] if end["held"] else []
            kept = bool(end["kept"])
        else:
            end = aside.undo(ssh, st)
            written += end["written"]
            kept = bool(end["kept"])
    except Moved:
        return {"stopped": True, "kept": bool(st["aside"]), "written": "", "said": release(ssh, st)}
    clear(ssh, st)
    if written and kept:
        written.insert(0, st["version"])
    return {"stopped": True, "kept": kept, "written": listed(written), "said": ""}


def listed(versions: list[str]) -> str:
    """Names of versions for a text that has them in quotes."""
    return '", "'.join(dict.fromkeys(versions))


def release(ssh: SshMaster, st: dict) -> Text:
    """End a sync whose branch, commits or rebase changed outside the app: nothing is reset, pushed or put back. What
    is in the files is kept as a version too. What to say, with where the changes from before are."""
    try:
        if run(ssh, f"{g(st['root'])} status --porcelain").strip():
            files_now.keep(ssh, st["root"], "Before stopping", [])
    except GitError as e:  # the files stay as they are, so the copy is an extra
        getattr(ssh, "log", applog.note)(f"Sync: keeping a version of {st['root']} failed: {message(e)}")
    clear(ssh, st)
    names = [*([st["version"]] if st["aside"] else []), *st.get("written", [])]
    return t("backend.latex.sync.movedOn", branch=st["branch"], version=listed(names)) if names \
        else t("backend.latex.sync.movedOnClean")


def _sent(ssh: SshMaster, st: dict) -> bool:
    """The push went through before it was cut off."""
    return ssh.run(f"{g(st['root'])} merge-base --is-ancestor {shlex.quote(st.get('tip') or 'HEAD')} "
                   f"{shlex.quote(st.get('to_up') or st['up'])}",
                   timeout=30).returncode == 0
