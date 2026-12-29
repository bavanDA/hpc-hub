"""Where a safe push stands, kept in <git dir>/hpc-hub/sync.json so closing the app in between loses nothing."""

import json
import posixpath
import shlex

from ...core import applog
from ...core.ssh import SshMaster
from ..files_now import START, UNHIDE
from ..git_shell import feed, g, marks, run
from ..saved import SYNC_ASIDE, SYNC_ORIG

# refs/worktree: each linked worktree has its own
ORIG, ASIDE = SYNC_ORIG, SYNC_ASIDE


def where(ssh: SshMaster, folder: str) -> tuple[str, str]:
    m = marks()
    p = m.parts(run(ssh, f"{g(folder)} rev-parse --show-toplevel; echo {m.sep}; "
                         f"{g(folder)} rev-parse --absolute-git-dir"), 2)
    return p[0].strip(), p[1].strip()


def state_path(gitdir: str) -> str:
    return posixpath.join(gitdir, "hpc-hub", "sync.json")


def load(ssh: SshMaster, folder: str) -> dict | None:
    _, gitdir = where(ssh, folder)
    res = ssh.run(f"cat {shlex.quote(state_path(gitdir))}", timeout=30)
    if res.returncode != 0 or not res.stdout.strip():
        return None
    # a sync begun by an HPC Hub from before 2026-12-22 has not all of these
    st = json.loads(res.stdout)
    if "paused" not in st:  # that one paused only on spots in your changes, or went on from the start
        st["paused"] = st["stage"] == "back" and bool(st.get("files"))
    st.setdefault("up", f"refs/remotes/{st.get('upstream', '')}")
    return {"said": "", "files": [], "whole": [], "kept": [], "left": "",
            "join": False, "yours": False, "as_came": {}, "bare": [], "marks": 7, "to_remote": "", "to_up": "",
            "at": "", "branch": "", "version": "Before getting the latest", "tip": "", "came": "",
            "written": [], **st}


# Whole or not at all: the read fails when only part of the text arrived
SAVE = START + r"""
IFS= read -r -d '' st <&3 || { echo "Only part of the file arrived" >&2; exit 1; }
mkdir -p "$gd/hpc-hub" && printf %s "$st" > "$tmp/state" && mv -f -- "$tmp/state" "$gd/hpc-hub/sync.json"
"""


def save(ssh: SshMaster, st: dict) -> None:
    feed(ssh, SAVE, [st["root"]], [json.dumps(st)])


def clear(ssh: SshMaster, st: dict) -> None:
    G = g(st["root"])
    res = ssh.run(f"{G} update-ref -d {ORIG}; {G} update-ref -d {ASIDE}; "
                  f"rm -f {shlex.quote(state_path(st['git_dir']))} && "
                  f"{{ {{ [ ! -s {shlex.quote(posixpath.join(st['git_dir'], 'hpc-hub', 'hidden'))} ] && "
                  f"[ ! -d {shlex.quote(posixpath.join(st['git_dir'], 'hpc-hub', 'rules'))} ]; }} || echo noted; }}",
                  timeout=30)
    if res.stdout.strip():
        feed(ssh, UNHIDE, [st["root"]])
    if res.returncode != 0:  # what is left says a sync is still going on
        said = res.stderr.strip()
        getattr(ssh, "log", applog.note)(f"Sync: clearing what a sync left in {st['root']} failed (exit code "
                                         f"{res.returncode})" + (f": {said.splitlines()[-1]}" if said else ""))
