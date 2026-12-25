"""Where a paper's repository stands, read in one trip."""

import shlex

from ...core import git_look
from ...core.file_names import unpack
from ...core.ssh import SshMaster
from ...core.text import t
from ..git import ENV, GitError, not_yours
from ..git_shell import SKIP, g, marks
from ..saved import ONLY_LFS
from .commits import numstat


def state(ssh: SshMaster, folder: str) -> dict:
    """Where the paper stands, in one trip: branch, last commit, its upstream and how far apart, when origin was
    last fetched, who you are to git, the changes not committed yet (with line counts), and the saved-versions
    setting; saved_why "filter" when no version is saved by itself (saved.py). root "" when it is not a repository."""
    q, G, m = shlex.quote(folder), g(folder), marks()
    script = f"; echo {m.sep}; ".join([
        f"{G} rev-parse --show-toplevel || exit 3",
        f"{G} rev-parse --absolute-git-dir",
        f"{G} rev-parse --show-prefix | base64",
        f"{G} branch --show-current",
        f"{G} rev-parse -q --verify HEAD",
        f"r=$({G} symbolic-ref -q HEAD) && {G} for-each-ref --format='%(upstream:short)' \"$r\"",
        f"{G} rev-list --left-right --count 'HEAD...@{{u}}' 2>/dev/null",
        f"stat -c %Y \"$({G} rev-parse --absolute-git-dir)/FETCH_HEAD\" 2>/dev/null",
        f"{G} config user.name || echo; {G} config user.email || echo; id -un",
        f"{ENV} {git_look.LOOK} {q} diff HEAD --numstat -z --no-color {git_look.NOT_IN_SUBMODULES} -- . {SKIP} "
        "2>/dev/null | base64",
        f"cd {q} && {ENV} {git_look.LOOK} . ls-files -z -o --exclude-standard -- . {SKIP} | head -z -n 300 | "
        "while LC_ALL=C IFS= read -r -d '' f; do "
        "printf '%s\\t%s\\0' \"$(wc -l < \"$f\" 2>/dev/null || echo 0)\" \"$f\"; done | base64",
        f"{G} config hpc-hub.saved",
        f"b=$({G} branch --show-current); {G} log -1 --format=%ct \"refs/hpc-hub/saved/${{b:-detached}}\" 2>/dev/null",
        f"test -f \"$({G} rev-parse --absolute-git-dir)/hpc-hub/sync.json\" && echo yes",
        f"{G} remote",
        f"cd {q} && export {ENV} && {{ {ONLY_LFS} || echo filter; }}",
    ]) + "; true"
    res = ssh.run(script, timeout=60)
    if res.returncode == 3:
        not_yours(res.stderr)
        return {"root": ""}
    if res.returncode != 0:
        raise GitError(res.stderr.strip() or t("backend.latex.gitFailed"))
    p = m.parts(res.stdout, 16)
    root, prefix = p[0].strip(), unpack(p[2]).strip()
    ahead_behind = p[6].split()
    who = p[8].splitlines() + ["", "", ""]
    changes = [{"path": f["path"], "added": f["added"], "removed": f["removed"], "new": False}
               for f in numstat(unpack(p[9]))]
    for line in unpack(p[10]).split("\0"):  # NUL after each: a name may hold a newline
        n, _, path = line.partition("\t")
        if path:
            changes.append({"path": prefix + path, "added": int(n) if n.strip().isdigit() else 0, "removed": 0,
                            "new": True})
    return {"root": root, "git_dir": p[1].strip(), "prefix": prefix, "branch": p[3].strip(), "head": p[4].strip(),
            "upstream": p[5].strip(), "ahead": int(ahead_behind[0]) if len(ahead_behind) == 2 else 0,
            "behind": int(ahead_behind[1]) if len(ahead_behind) == 2 else 0,
            "fetched": int(p[7].strip() or 0), "user": who[0] or who[2], "email": who[1], "login": who[2],
            "changes": changes, "saved": (p[11].strip() or "cluster"), "saved_at": int(p[12].strip() or 0),
            "syncing": p[13].strip() == "yes", "remotes": p[14].split(),
            "saved_why": p[15].strip()}
