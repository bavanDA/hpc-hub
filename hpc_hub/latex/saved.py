"""Saved versions are commits on refs/hpc-hub/saved/<branch>, made with a temporary index so your
index and files are never touched, and never part of a normal push."""

import posixpath
import shlex
import threading
import time
import traceback

from ..core import applog
from ..core.ssh import SshMaster
from ..core.text import t
from . import github
from .git import BUILD_FILES, ENV, GitError, names
from .git_shell import feed, g, marks, rev, run

GAP = 300  # seconds between two automatic versions
KEEP_DAYS = 30
BIG = "10M"  # new files bigger than this stay out of a version (data, not writing)
SETTINGS = ("off", "cluster", "backup")
SKIP = " ".join(shlex.quote(f":(top,exclude)*.{e}") for e in BUILD_FILES)
IDENTITY = ('n=$(git config user.name || id -un); e=$(git config user.email || echo "$(id -un)@$(hostname)"); '
            'export GIT_AUTHOR_NAME="$n" GIT_AUTHOR_EMAIL="$e" GIT_COMMITTER_NAME="$n" GIT_COMMITTER_EMAIL="$e"')

# Your branch in $b, also while a push or Get the latest puts its commits on top of the latest (git is on none then)
BRANCH = ('b=$(git branch --show-current); [ -n "$b" ] || b=$(d=$(git rev-parse --absolute-git-dir); '
          "sed -n 's#^refs/heads/##p' \"$d/rebase-merge/head-name\" \"$d/rebase-apply/head-name\" 2>/dev/null); ")

# Before a version of $b is kept: git can't have the ref of "main" next to that of "main/two". Such a branch and yours
# can't both be there either, so its versions go on under your branch's name.
ROOM = r"""room() {
  up=refs/hpc-hub/saved/$b; under=$(git for-each-ref --format='%(refname)' "$up/")
  case $under in *$'\n'*) under= ;; esac
  while case $up in refs/hpc-hub/saved/*/*) ;; *) false ;; esac; do
    up=${up%/*}
    if git rev-parse -q --verify "$up" > /dev/null; then under=$up; fi
  done
  [ -n "$under" ] || return 0
  was=$(git rev-parse "$under") && git update-ref refs/hpc-hub/moving "$was" && git update-ref -d "$under" "$was" &&
    git update-ref -m "Branch renamed" "refs/hpc-hub/saved/$b" "$was" && git update-ref -d refs/hpc-hub/moving
}
[ -z "$b" ] || room
"""


def tree_script(folder: str, new_files: bool = True) -> str:
    """Shell that cds to the project and leaves the tree of its files now in $tree (and HEAD in $head). Without
    new_files only changes to files git has are in it."""
    return (f"cd {shlex.quote(folder)} && export {ENV} && gd=$(git rev-parse --absolute-git-dir) && "
            'export GIT_INDEX_FILE="$gd/hpc-hub-index.$$" && rm -f "$GIT_INDEX_FILE" && big="$gd/hpc-hub-big.$$" && '
            'head=$(git rev-parse -q --verify HEAD); { [ -z "$head" ] || git read-tree HEAD; } && '
            # ./ before each name (in sh: BSD sed has no -z), so a name that starts with - is a file to find
            f"git ls-files -z -o --exclude-standard -- . {SKIP} | xargs -0 -r sh -c "
            f"'for f; do set -- \"$@\" \"./$f\"; shift; done; find \"$@\" -maxdepth 0 -type f -size +{BIG} -print0' sh"
            f" > \"$big\"; "
            f"git add {'-A' if new_files else '-u'} -- . {SKIP} && "
            f"xargs -0 -r git rm -q --cached --ignore-unmatch -- < \"$big\"; "
            'tree=$(git write-tree); rm -f "$GIT_INDEX_FILE" "$big"; unset GIT_INDEX_FILE; [ -n "$tree" ]')


def snapshot(ssh: SshMaster, folder: str, message: str, new_files: bool = True) -> dict:
    """A commit of the files now (parent: HEAD), on no ref. {commit, tree, head}."""
    script = (f"{tree_script(folder, new_files)} && {IDENTITY} && "
              'c=$(git commit-tree "$tree" ${head:+-p "$head"} -m ' + shlex.quote(message) + ') && '
              'echo "$c $tree $head"')
    out = run(ssh, script).split()
    return {"commit": out[0], "tree": out[1], "head": out[2] if len(out) > 2 else ""}


def _branch(ssh: SshMaster, folder: str) -> str:
    return run(ssh, f"cd {shlex.quote(folder)} && {BRANCH}printf %s \"$b\"").strip()


def _ref(branch: str) -> str:
    return f"refs/hpc-hub/saved/{rev(branch) if branch else 'detached'}"


def save(ssh: SshMaster, folder: str, kind: str = "Saved", force: bool = False) -> dict:
    """Keep a version now, unless the setting is off, the last one is under 5 minutes old (force skips that), or
    nothing changed. {saved: hash or "", why: off|soon|same|clean|""}."""
    now = int(time.time())
    script = (f"{tree_script(folder)} && "
              'setting=$(git config hpc-hub.saved || echo cluster); ' + BRANCH + ROOM +
              'ref="refs/hpc-hub/saved/${b:-detached}"; '
              'if [ "$setting" = off ]; then echo off; exit 0; fi; '
              'last=$(git rev-parse -q --verify "$ref"); '
              f'if [ -n "$last" ] && [ {int(not force)} = 1 ] && '
              f'[ $(( {now} - $(git log -1 --format=%ct "$last") )) -lt {GAP} ]; then echo soon; exit 0; fi; '
              'if [ -n "$last" ] && [ "$(git rev-parse "$last^{tree}")" = "$tree" ]; '
              'then echo same "$last"; exit 0; fi; '
              'base=$(git rev-parse -q --verify "$last^2" || git rev-parse -q --verify "$last^1"); '
              'if [ -z "$last" ] || [ "$base" != "$head" ]; '
              f'then if [ -n "$head" ] && [ "$(git rev-parse "$head^{{tree}}")" = "$tree" ] && [ {int(force)} = 0 ]; '
              'then echo clean; exit 0; fi; fi; '
              f"{IDENTITY}; "
              # one name a line, as git prints them (quoted when they hold a newline, a quote or a backslash)
              'files=$(printf "files:\\n"; git -c core.quotePath=false diff --name-only "${last:-${head:-' +
              "4b825dc642cb6eb9a060e54bf8d69288fbee4904" + '}}" "$tree" | head -n 20); '
              'c=$(git commit-tree "$tree" ${last:+-p "$last"} ${head:+-p "$head"} -m ' + shlex.quote(kind) +
              ' -m "$files") && git update-ref -m ' + shlex.quote(kind) + ' "$ref" "$c" && echo "saved $c" && '
              'if [ "$setting" = backup ] && git remote | grep -qx origin; then '
              f'{github.SETUP}(timeout 60 git "$@" push -q -f origin '
              '"$ref:refs/heads/saved/$(id -un)/${b:-detached}" >/dev/null 2>&1 &); '
              'fi')
    out = run(ssh, script).split()
    if out and out[0] == "saved":
        return {"saved": out[1], "why": ""}
    return {"saved": "", "why": out[0] if out else "", "last": out[1] if len(out) > 1 else ""}


VERSION_FMT = "{RS}%H{FS}%ct{FS}%P{FS}%s{FS}%b"  # Marks.fmt()


def _after(body: str, head: str) -> list[str]:
    """The lines of a version's message under a line `head`, to the next empty one."""
    lines = body.split("\n")
    rest = lines[lines.index(head) + 1:] if head in lines else []
    return rest[:rest.index("")] if "" in rest else rest


def files_of(body: str) -> list[str]:
    """A saved version's files from its message: a "files:" line, then one name a line as git prints them; or,
    from an HPC Hub before 2026-12, "files: a.tex b.tex" on one line."""
    for line in body.split("\n"):
        if line.startswith("files: "):
            return line[7:].split()
        if line == "files:":
            return names("\n".join(_after(body, line)))
    return []


def versions(ssh: SshMaster, folder: str, branch: str = "") -> list[dict]:
    """The saved versions of a branch (yours now if ""), newest first: {hash, time, kind, files, base (the commit
    you were on), previous}."""
    G = g(folder)
    b = branch or _branch(ssh, folder)
    m = marks()
    res = ssh.run(f"{G} log --first-parent -n 400 --format={shlex.quote(m.fmt(VERSION_FMT))} "
                  f"{shlex.quote(_ref(b))} --",
                  timeout=60)
    if res.returncode != 0:
        return []
    out = []
    for rec in res.stdout.split(m.rs)[1:]:
        f = rec.split(m.fs)
        if len(f) != 5:
            continue
        ps = f[2].split()
        files = files_of(f[4])
        out.append({"hash": f[0], "time": int(f[1] or 0), "kind": f[3], "files": files,
                    "previous": ps[0] if len(ps) == 2 else "", "base": ps[-1] if ps else ""})
        if len(ps) < 2:  # the first one: its only parent is the commit it was made on
            break
    return out


def prune(ssh: SshMaster, folder: str, days: int = KEEP_DAYS, branch: str = "") -> int:
    """Clear versions older than `days`: the chain is made again from the oldest one kept, with the same dates.
    Returns how many were cleared."""
    G = g(folder)
    b = branch or _branch(ssh, folder)
    found = versions(ssh, folder, b)
    cut = time.time() - days * 86400
    keep = [v for v in found if v["time"] >= cut]
    if len(keep) == len(found):
        return 0
    qref = shlex.quote(_ref(b))
    if not keep:
        run(ssh, f"{G} update-ref -d {qref}")
        return len(found)
    lines = [f"cd {shlex.quote(folder)}", f"export {ENV}", IDENTITY, 'prev=""']
    for v in reversed(keep):
        date = f"@{v['time']} +0000"
        h, tree = shlex.quote(v["hash"]), shlex.quote(v["hash"] + "^{tree}")
        base = f"-p {shlex.quote(v['base'])}" if v["base"] else ""
        lines.append(f"msg=$(git log -1 --format=%B {h}) && t=$(git rev-parse {tree}) && "
                     f"prev=$(GIT_AUTHOR_DATE={shlex.quote(date)} GIT_COMMITTER_DATE={shlex.quote(date)} "
                     f"git commit-tree \"$t\" ${{prev:+-p \"$prev\"}} {base} "
                     f"-m \"$msg\") || exit 1")
    lines.append(f"git update-ref -m prune {qref} \"$prev\"")
    run(ssh, " && ".join(lines[:3]) + "; " + "; ".join(lines[3:]))
    return len(found) - len(keep)


def setting(ssh: SshMaster, folder: str, mode: str) -> str:
    if mode not in SETTINGS:
        raise ValueError(t("backend.latex.saved.noSetting", mode=mode))
    run(ssh, f"{g(folder)} config hpc-hub.saved {mode}")
    if mode == "backup":
        save(ssh, folder, "Saved", force=True)
    return mode


def restore(ssh: SshMaster, folder: str, version: str) -> dict:
    """Make the files what they were in a saved version (or any commit). What you have now is saved first, as a
    version, so you can come back to it. Nothing is committed and the index stays as it is."""
    from . import files_now  # it builds on this module
    G, version = g(folder), rev(version)
    q = shlex.quote(version)
    root = run(ssh, f"{G} rev-parse --show-toplevel").removesuffix("\n")
    also = names("\n".join(_after(run(ssh, f"{G} log -1 --format=%b {q} --"), "also:")))
    if also:  # made around a push or Get the latest, of the whole repository
        prefix = ""
    else:
        prefix = run(ssh, f"{G} rev-parse --show-prefix").removesuffix("\n")
    there = files_now.said(feed(ssh, files_now.THERE, [root, version]))[1:]
    if also or there:
        before = files_now.keep(ssh, root, "Before restoring", also + there)
    else:
        now = save(ssh, folder, "Before restoring", force=True)
        before = now["saved"] or now.get("last") or snapshot(ssh, folder, "Before restoring")["commit"]
    build = [p for p in also if p.endswith(tuple(f".{e}" for e in BUILD_FILES))]
    if feed(ssh, files_now.RESTORE, [root, before, version, prefix], build)[0] == "changed":
        raise GitError(t("backend.latex.saved.changedSince"))
    return {"before": before}


def put_back(ssh: SshMaster, path: str, line: int, expect: list[str], lines: list[str]) -> None:
    """Replace lines [line, line + len(expect)) of a file with `lines`, if they still read `expect`."""
    from ..files import remote_fs
    text = remote_fs.read_bytes(ssh, path).decode("utf-8", "replace")
    rows = text.split("\n")
    at = max(0, int(line) - 1)
    if rows[at:at + len(expect)] != list(expect):
        raise GitError(t("backend.latex.saved.changedSince"))
    rows[at:at + len(expect)] = list(lines)
    remote_fs.write_bytes(ssh, path, "\n".join(rows).encode())


_last: dict[tuple[int, str], float] = {}
_pruned: dict[tuple[int, str], float] = {}
_lock = threading.Lock()


def auto(ssh: SshMaster, path: str, kind: str) -> None:
    """After a save or a compile: keep a version in the background, at most every 5 minutes per folder. Never shown
    (not a repository, no git, off); an error goes in the cluster's log only."""
    folder = posixpath.dirname(path) if posixpath.splitext(path)[1] else path
    key = (id(ssh), folder)
    with _lock:
        if time.monotonic() - _last.get(key, -GAP) < GAP:
            return
        _last[key] = time.monotonic()

    def work():
        try:
            G = g(folder)
            res = ssh.run(f"{G} rev-parse --show-toplevel && {G} rev-parse -q --verify HEAD", timeout=30)
            root = res.stdout.split("\n")[0].strip()
            if res.returncode != 0 or not root:
                return
            top = (id(ssh), root)
            with _lock:
                if top != key and time.monotonic() - _last.get(top, -GAP) < GAP:
                    return
                _last[top] = time.monotonic()
            save(ssh, root, kind)
            if time.monotonic() - _pruned.get(top, -86400) >= 86400:
                _pruned[top] = time.monotonic()
                prune(ssh, root)
        except Exception:  # noqa: BLE001 (a version is a bonus, never an error to show, but logged)
            getattr(ssh, "log", applog.note)(f"Saved versions: keeping a version of {folder} failed:\n"
                                             f"{traceback.format_exc().rstrip()}")
    threading.Thread(target=work, daemon=True, name="saved-version").start()


