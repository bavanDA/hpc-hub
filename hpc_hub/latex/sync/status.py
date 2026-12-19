"""Where a push or Get the latest stands, with the spots left to settle."""

import posixpath
import shlex

from ...core.ssh import SshMaster
from ...files import remote_fs
from ..git import FS, fmt, names
from ..git_shell import g, run
from .record import load
from .spots import blocks


def status(ssh: SshMaster, folder: str) -> dict | None:
    """Where a push or Get the latest stands, with the spots to settle; None when none is under way."""
    st = load(ssh, folder)
    if not st:
        return None
    root, G = st["root"], g(st["root"])
    if st["stage"] == "pull":
        files = names(run(ssh, f"{G} diff --name-only --diff-filter=U"))
    else:
        files = st.get("files", [])
    who_fmt = shlex.quote(fmt("%h{FS}%s{FS}%an"))
    mine = run(ssh, f"{G} log -1 --format={who_fmt} REBASE_HEAD 2>/dev/null || true").strip("\n").split(FS) \
        if st["stage"] == "pull" else []
    spots = []
    for f in files:
        text = remote_fs.read_bytes(ssh, posixpath.join(root, f)).decode("utf-8", "replace")
        found = blocks(text)
        if not found:
            continue
        who = run(ssh, f"{G} log -1 --format={who_fmt} {st['orig']}..{shlex.quote(st['upstream'])} -- "
                       f"{shlex.quote(':(top,literal)' + f)} 2>/dev/null || true").strip("\n").split(FS)
        for k, b in enumerate(found):
            spots.append({"path": f, "index": k, **b,
                          "theirs_commit": dict(zip(("hash", "subject", "author"), who, strict=False))
                          if len(who) == 3 else None,
                          "mine_commit": dict(zip(("hash", "subject", "author"), mine, strict=False))
                          if len(mine) == 3 else None})
    return {**st, "spots": spots}
