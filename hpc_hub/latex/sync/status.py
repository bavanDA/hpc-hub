"""Where a push or Get the latest stands, with the spots left to settle."""

import posixpath
import shlex

from ...core import git_look
from ...core.file_names import quote
from ...core.ssh import SshMaster
from ...files import remote_fs
from ..git import ENV, names
from ..git_shell import g, marks, run
from .record import load
from .spots import blocks


def status(ssh: SshMaster, folder: str) -> dict | None:
    """Where a push or Get the latest stands, with the spots to settle; None when none is under way."""
    st = load(ssh, folder)
    if not st:
        return None
    root, G = st["root"], g(st["root"])
    if st["stage"] == "pull":
        files = names(run(ssh, f"{ENV} {git_look.LOOK} {shlex.quote(root)} diff {git_look.NOT_IN_SUBMODULES} "
                               "--name-only --diff-filter=U"))
    else:
        files = st.get("files", [])
    m = marks()
    who_fmt = shlex.quote(m.fmt("%h{FS}%s{FS}%an"))
    mine = run(ssh, f"{G} log -1 --format={who_fmt} REBASE_HEAD 2>/dev/null || true").strip("\n").split(m.fs) \
        if st["stage"] == "pull" else []
    spots = []
    for f in files:
        text = remote_fs.read_bytes(ssh, posixpath.join(root, f)).decode("utf-8", "replace")
        found = blocks(text)
        if not found:
            continue
        who = run(ssh, f"{G} log -1 --format={who_fmt} {shlex.quote(st['orig'] + '..' + st['upstream'])} -- "
                       f"{quote(':(top,literal)' + f)} 2>/dev/null || true").strip("\n").split(m.fs)
        for k, b in enumerate(found):
            spots.append({"path": f, "index": k, **b,
                          "theirs_commit": dict(zip(("hash", "subject", "author"), who, strict=False))
                          if len(who) == 3 else None,
                          "mine_commit": dict(zip(("hash", "subject", "author"), mine, strict=False))
                          if len(mine) == 3 else None})
    return {**st, "spots": spots}
