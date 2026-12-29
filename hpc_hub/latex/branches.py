"""Changes kept on a branch you leave live on refs/hpc-hub/aside/<branch> until you return."""

import re
import shlex
from collections.abc import Callable

from ..core import applog
from ..core.file_names import quote, unpack
from ..core.ssh import SshMaster
from ..core.text import t, tn
from . import files_now, github, saved
from .git import ENV, GitError, names
from .git_shell import feed, g, marks, rev, run
from .history.commits import numstat

ASIDE = "refs/hpc-hub/aside/"
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)", re.M)


def _said(ssh: SshMaster, what: str, res) -> None:
    said = (res.stderr or "").strip()
    tail = f": {said.splitlines()[-1]}" if said else ""
    getattr(ssh, "log", applog.note)(f"{what} (exit code {res.returncode}){tail}")


def _target(ssh: SshMaster, folder: str, name: str) -> dict:
    """A branch name -> {name (local), ref, remote_only}. origin/x picks the local copy x if there is one."""
    G = g(folder)
    name = rev(name)
    remotes = run(ssh, f"{G} remote").split()
    local = name
    for r in remotes:
        if name.startswith(r + "/"):
            local = name[len(r) + 1:]
    if ssh.run(f"{G} rev-parse -q --verify refs/heads/{shlex.quote(local)}", timeout=30).returncode == 0:
        return {"name": local, "ref": f"refs/heads/{local}", "remote_only": False, "remote": ""}
    for r in ([name.split("/", 1)[0]] if local != name else []) + remotes:
        # r is a remote name from the repository: data, quoted like the branch (git allows ; $ ( ) in it)
        if ssh.run(f"{G} rev-parse -q --verify {shlex.quote(f'refs/remotes/{r}/{local}')}",
                   timeout=30).returncode == 0:
            return {"name": local, "ref": f"refs/remotes/{r}/{local}", "remote_only": True, "remote": r}
    raise GitError(t("backend.latex.branches.noBranch", name=name))


def check(ssh: SshMaster, folder: str, target: str) -> dict:
    """The dry run before a switch: your changes, how many files differ on the target, and the spots that would
    clash ([{path, line}]); bring is True when your changes can come along."""
    tg = _target(ssh, folder, target)
    G, qref, mk = g(folder), shlex.quote(tg["ref"]), marks()
    p = mk.parts(run(ssh, f"{G} branch --show-current; echo {mk.sep}; "
                          f"{G} diff HEAD --numstat -z --no-color -- . {saved.SKIP} | base64; "
                          f"echo {mk.sep}; cd {shlex.quote(folder)} && "
                          f"{ENV} git ls-files --full-name -o --exclude-standard -- . {saved.SKIP} | head -n 300; "
                          f"echo {mk.sep}; {G} diff --name-only HEAD {qref} -- :/"), 4)
    # names as git prints them: quoted when they hold letters beyond ASCII, a quote, a TAB or a newline
    changes = [{"path": c["path"], "added": c["added"], "removed": c["removed"], "new": False}
               for c in numstat(unpack(p[1]))]
    new = names(p[2])
    differs = set(names(p[3]))
    clash = [c["path"] for c in changes if c["path"] in differs]
    if clash and changes:
        # maybe git can carry them over anyway: merge them, in objects only, onto the target
        snap = saved.snapshot(ssh, folder, "Switch check", new_files=False)
        res = ssh.run(f"{G} merge-tree --write-tree --name-only --merge-base=HEAD {qref} "
                      f"{shlex.quote(snap['commit'])}", timeout=60)
        if res.returncode == 0:
            clash = []
        elif res.returncode == 1:
            found = names(res.stdout.split("\n\n")[0])[1:]
            clash = [n for n in found if n in differs] or clash
    clash += [n for n in new if n in differs]  # a new file of yours that the target has too
    spots = []
    for path in clash:
        d = ssh.run(f"{G} diff -U0 --no-color --no-ext-diff HEAD {qref} -- "
                    f"{quote(':(top,literal)' + path)} | head -c 20000", timeout=30).stdout
        m = HUNK_RE.search(d)
        spots.append({"path": path, "line": int(m.group(1)) if m else 0})
    return {"from": p[0].strip(), "target": tg["name"], "remote_only": tg["remote_only"], "files": len(differs),
            "changes": changes + [{"path": n, "added": 0, "removed": 0, "new": True} for n in new],
            "clash": spots, "bring": not spots}


def switch(ssh: SshMaster, folder: str, target: str, mode: str, step: Callable[[str], None]) -> dict:
    """mode bring: your changes come along; keep: they stay with the branch you leave (and come back when you
    return to it). A safe copy is kept first either way."""
    if mode not in ("bring", "keep"):
        raise ValueError(t("backend.latex.branches.noMode", mode=mode))
    # git switches the whole repository, also from a folder in it
    folder = run(ssh, f"{g(folder)} rev-parse --show-toplevel").removesuffix("\n")
    c = check(ssh, folder, target)
    tg = _target(ssh, folder, target)
    G, here = g(folder), c["from"]
    if not here:
        here = "detached"
    tracked = [x for x in c["changes"] if not x["new"]]
    if mode == "bring" and c["clash"]:
        raise GitError(t("backend.latex.branches.clash", branch=tg["name"], path=c["clash"][0]["path"], here=here))
    if c["changes"]:
        n = len(c["changes"])
        step(tn("backend.latex.branches.madeSafeCopy", n))
        saved.save(ssh, folder, f"Before switching to {tg['name']}", force=True)
    remotes = run(ssh, f"{G} remote").split()
    if remotes:
        step(t("backend.latex.branches.gotLatest"))
        remote = tg["remote"] or ("origin" if "origin" in remotes else remotes[0])
        got = ssh.run(github.net(folder, f"fetch -q {shlex.quote(remote)}"), timeout=300)
        if got.returncode != 0:  # the switch goes on with what was fetched before
            _said(ssh, f"Branches: getting the latest from {remote} failed", got)
    to = _commits(ssh, folder, tg["ref"])
    n = _whole(ssh, folder, tg["name"], to)
    if n and not c["changes"]:
        step(tn("backend.latex.branches.madeSafeCopy", n))
    step(tn("backend.latex.branches.updating", c["files"]))
    if mode == "keep" and tracked:
        laid = feed(ssh, files_now.LAY_BY, [folder, ASIDE + here, here, f"Kept on {here}", *to])
        if files_now.said(laid)[0] != "laid by":
            raise GitError(t("backend.latex.saved.filesChanged"))
        tracked = []
    feed(ssh, files_now.HIDE, [folder])
    # git writes over a file it ignores without a word, unless told not to
    merge = "--no-overwrite-ignore" + (" -m" if tracked else "")
    if tg["remote_only"]:
        cmd = f"{G} checkout -q {merge} -b {shlex.quote(tg['name'])} --track {shlex.quote(tg['ref'][13:])}"
    else:
        cmd = f"{G} checkout -q {merge} {shlex.quote(tg['name'])}"
    res = ssh.run(cmd, timeout=300)
    if res.returncode != 0:
        if mode == "keep" and c["changes"]:
            restore_aside(ssh, folder, here)
        feed(ssh, files_now.UNHIDE, [folder])
        raise GitError(res.stderr.strip() or t("backend.latex.branches.couldNotSwitch"))
    if not tracked:
        # the latest from origin, when just newer
        got = ssh.run(f"{G} merge -q --ff-only --no-overwrite-ignore '@{{u}}'", timeout=120)
        if got.returncode != 0:  # no upstream, or both moved on: the branch stays as it was
            _said(ssh, f"Branches: {tg['name']} wasn't moved up to its remote", got)
    back = restore_aside(ssh, folder, tg["name"])
    feed(ssh, files_now.UNHIDE, [folder])
    return {"branch": tg["name"], "from": here, "brought": len(c["changes"]) if mode == "bring" else 0,
            "kept": len(c["changes"]) if mode == "keep" else 0, "back": back}


def _commits(ssh: SshMaster, folder: str, ref: str) -> list[str]:
    """What a switch to ref makes of the files: its commit, and the one of the branch it follows, when it has one."""
    G, q = g(folder), shlex.quote
    return run(ssh, f"{G} rev-parse --verify {q(ref + '^{commit}')} && "
                    f"{{ up=$({G} for-each-ref --format='%(upstream)' {q(ref)}); [ -z \"$up\" ] || "
                    f"{G} rev-parse -q --verify \"$up^{{commit}}\" || true; }}").split()


def _whole(ssh: SshMaster, folder: str, target: str, to: list[str]) -> int:
    """Keep the files that the switch writes and that hold more than git has of them (a notebook's results). How many
    there are."""
    return int(files_now.said(feed(ssh, files_now.WHOLE, [folder, f"Before switching to {target}", *to]))[1])


def restore_aside(ssh: SshMaster, folder: str, branch: str) -> str:
    """Changes kept with a branch come back when you are on it again: "back", "kept" (they would not apply
    cleanly, so they wait), or "" (none)."""
    G, qref = g(folder), shlex.quote(ASIDE + branch)  # quoted, not rev(): any name git allows, incl. one you left
    aside = ssh.run(f"{G} rev-parse -q --verify {qref}", timeout=30).stdout.strip()
    if not aside:
        return ""
    res = ssh.run(f"cd {shlex.quote(folder)} && top=$(git rev-parse --show-toplevel) && "
                  f"{G} diff --binary --no-color --no-ext-diff {shlex.quote(aside + '^')} {shlex.quote(aside)} "
                  f"| (cd \"$top\" && {ENV} git apply --binary -)",
                  timeout=120)
    if res.returncode != 0:
        return "kept"
    root = run(ssh, f"{G} rev-parse --show-toplevel").removesuffix("\n")
    try:
        files_now.said(feed(ssh, files_now.LAID_BY, [root, ASIDE + branch, branch, f"Kept on {branch}"]))
    except files_now.Refused:  # quiet: "kept" says it: too much to keep of what is there now, so what waited stays
        return "kept"
    run(ssh, f"{G} update-ref -d {qref}")
    return "back"


def new_branch(ssh: SshMaster, folder: str, name: str, start: str = "") -> str:
    """A new branch from a commit (HEAD if ""), switched to; your changes not committed yet come along."""
    G = g(folder)
    if ssh.run(f"{G} check-ref-format --branch {shlex.quote(name)}", timeout=30).returncode != 0 or \
            name.startswith("-"):
        raise GitError(t("backend.latex.branches.notABranchName", name=name))
    if start:
        top = run(ssh, f"{G} rev-parse --show-toplevel").removesuffix("\n")
        _whole(ssh, top, name, _commits(ssh, top, rev(start)))
        feed(ssh, files_now.HIDE, [top])
        try:
            run(ssh, f"{G} checkout -q --no-overwrite-ignore -b {shlex.quote(name)} {shlex.quote(rev(start))}")
        finally:
            feed(ssh, files_now.UNHIDE, [top])
    else:
        run(ssh, f"{G} checkout -q -b {shlex.quote(name)}")
    return name
