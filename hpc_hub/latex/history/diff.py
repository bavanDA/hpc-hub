"""What changed between two versions, or since the last commit."""

import shlex

from ...core import git_look
from ...core.file_names import unpack
from ...core.ssh import SshMaster
from ...core.text import t
from ..git import ENV, GitError
from ..git_shell import EMPTY_TREE, SKIP, g, marks, rev, run
from .diff_moves import mark
from .diff_parse import parse_diff

DIFF_LIMIT = 3_000_000
NEW_LIMIT = 100  # new files shown


def changes(ssh: SshMaster, folder: str, frm: str = "", to: str = "", context: int = 3) -> dict:
    """What changed from one version to another. to "" is the files now (new files too, build files left out);
    frm "" is to's parent (HEAD for the files now)."""
    G, m, q = g(folder), marks(), shlex.quote(folder)
    look = f"{ENV} {git_look.LOOK}"  # a paper's history opens with this, so git starts no program for it
    if to:
        to = rev(to)
        if not frm:
            parents = run(ssh, f"{G} rev-list --parents -n 1 {shlex.quote(to)}").split()
            frm = parents[1] if len(parents) > 1 else EMPTY_TREE
        script = (f"{look} {q} diff --no-color -M -U{int(context)} {shlex.quote(rev(frm))} {shlex.quote(to)} "
                  f"-- :/ {SKIP} | head -c {DIFF_LIMIT}")
    else:
        has_head = ssh.run(f"{G} rev-parse -q --verify HEAD", timeout=30).returncode == 0
        frm = rev(frm) if frm else ("HEAD" if has_head else EMPTY_TREE)
        # new files are not in git yet: each one as a diff against nothing, without touching the index
        ls = f"cd {q} && {look} . ls-files -z -o --exclude-standard -- . {SKIP}"
        new = (f"{ls} | head -z -n {NEW_LIMIT} | "
               f"while LC_ALL=C IFS= read -r -d '' f; do "
               f"{look} . diff --no-color --no-index -- /dev/null \"$f\"; done")
        script = (f"{G} rev-parse --show-prefix | base64; echo {m.sep}; "
                  f"{look} {q} diff --no-color {git_look.NOT_IN_SUBMODULES} -M -U{int(context)} "
                  f"{shlex.quote(frm)} -- . {SKIP} "
                  f"| head -c {DIFF_LIMIT}; echo {m.sep}; {ls} | tr -cd '\\000' | wc -c; echo {m.sep}; "
                  f"{new} | head -c {DIFF_LIMIT}")
    res = ssh.run(script, timeout=180)
    if res.returncode != 0 and not res.stdout:
        raise GitError(res.stderr.strip() or t("backend.latex.gitCommandFailed", command="diff"))
    if to:
        files = parse_diff(res.stdout)
        cut = len(res.stdout) >= DIFF_LIMIT
    else:
        prefix, tracked, count, untracked = m.parts(res.stdout, 4)
        files = parse_diff(tracked)
        for f in parse_diff(untracked):  # named from the project folder: from the top, like the rest
            f.update(path=unpack(prefix).strip() + f["path"], old_path="", status="A")
            files.append(f)
        cut = max(len(tracked), len(untracked)) >= DIFF_LIMIT or int(count.strip() or 0) > NEW_LIMIT
    for f in files:
        if f["status"] == "A":
            f["old_path"] = ""
    moves = mark(files)
    return {"from": frm, "to": to, "files": files, "moves": moves, "truncated": cut,
            "added": sum(f["added"] for f in files), "removed": sum(f["removed"] for f in files)}
