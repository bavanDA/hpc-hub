"""Commits: the log, one commit, what two branches do not share, and a file as it was."""

import shlex

from ...core.file_names import quote
from ...core.ssh import SshMaster
from ...core.text import t
from ..git import GitError, Marks
from ..git_shell import g, marks, rev, run

FMT = "{RS}" + "{FS}".join(["%H", "%h", "%an", "%ae", "%at", "%P", "%D", "%s", "%b"]) + "{ES}"  # Marks.fmt()


def numstat(text: str) -> list[dict]:
    """git's --numstat -z as {path, added, removed, binary}: each file is "added<TAB>removed<TAB>name" ending in NUL,
    and a rename has no name there but its old name and its new one after, each ending in NUL. The names are as they
    are: no quoting, and no " => " that could be part of a name."""
    out, items, i = [], text.split("\0"), 0
    while i < len(items):
        cols = items[i].lstrip("\n").split("\t", 2)
        i += 1
        if len(cols) != 3:
            continue
        a, d, p = cols
        if not p:  # a rename: the old name, then the new one
            p = items[i + 1] if i + 1 < len(items) else ""
            i += 2
        out.append({"path": p, "added": int(a) if a.isdigit() else 0,
                    "removed": int(d) if d.isdigit() else 0, "binary": a == "-"})
    return out


def parse_log(text: str, m: Marks) -> list[dict]:
    """git log --format=m.fmt(FMT) output as commits."""
    out = []
    for rec in text.split(m.rs)[1:]:
        head, _, stats = rec.partition(m.es)
        f = head.split(m.fs)
        if len(f) != 9:
            continue
        files = numstat(stats)
        refs = [r.strip() for r in f[6].split(",") if r.strip()]
        out.append({"hash": f[0], "short": f[1], "author": f[2], "email": f[3], "time": int(f[4] or 0),
                    "parents": f[5].split(), "tags": [r[5:] for r in refs if r.startswith("tag: ")],
                    "branches": [r.removeprefix("HEAD -> ") for r in refs if not r.startswith("tag: ") and r != "HEAD"],
                    "subject": f[7], "body": f[8].strip(), "files": files,
                    "added": sum(x["added"] for x in files), "removed": sum(x["removed"] for x in files)})
    return out


def log(ssh: SshMaster, folder: str, ref: str = "HEAD", limit: int = 300, stats: bool = True) -> list[dict]:
    """Commits newest first, each with its files and lines added and removed. [] before the first commit."""
    numstat, m = "--numstat -z" if stats else "", marks()
    res = ssh.run(f"{g(folder)} log {shlex.quote(rev(ref))} -n {int(limit)} {numstat} --no-color "
                  f"--format={shlex.quote(m.fmt(FMT))} --", timeout=120)
    if res.returncode != 0:
        if "does not have any commits" in res.stderr or "unknown revision" in res.stderr:
            return []
        raise GitError(res.stderr.strip() or t("backend.latex.gitCommandFailed", command="log"))
    return parse_log(res.stdout, m)


def commit(ssh: SshMaster, folder: str, ref: str) -> dict:
    m = marks()
    found = parse_log(run(ssh, f"{g(folder)} log -1 --numstat -z --no-color --format={shlex.quote(m.fmt(FMT))} "
                               f"{shlex.quote(rev(ref))} --"), m)
    if not found:
        raise GitError(t("backend.latex.noCommit", ref=ref))
    return found[0]


def lanes(ssh: SshMaster, folder: str, a: str, b: str) -> dict:
    G, qa, qb = g(folder), shlex.quote(rev(a)), shlex.quote(rev(b))
    base = run(ssh, f"{G} merge-base {qa} {qb} || true").strip()
    m = marks()
    f = shlex.quote(m.fmt(FMT))
    p = m.parts(run(ssh, f"{G} log -n 200 --no-color --format={f} {qb}..{qa} --; echo {m.sep}; "
                         f"{G} log -n 200 --no-color --format={f} {qa}..{qb} --"), 2)
    return {"base": base, "a": a, "b": b, "only_a": parse_log(p[0], m), "only_b": parse_log(p[1], m)}


def file_at(ssh: SshMaster, folder: str, at: str, path: str) -> str:
    if path.startswith("/") or ".." in path.split("/"):
        raise GitError(t("backend.latex.badPath"))
    return run(ssh, f"{g(folder)} show {quote(rev(at) + ':' + path)} | head -c 8000000")
