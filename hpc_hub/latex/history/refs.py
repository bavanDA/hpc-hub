"""Branches, remote branches, tags and the quick picks of the version menu."""

import shlex

from ...core.ssh import SshMaster
from ..git_shell import g, marks, run

REF_FMT = ("%(refname){FS}%(objectname){FS}%(committerdate:unix){FS}%(authorname){FS}%(upstream:short){FS}"
           "%(subject)")  # Marks.ref_fmt()


def refs(ssh: SshMaster, folder: str) -> dict:
    """Your branches (with how many commits each has that yours doesn't), branches only on a remote, tags, and the
    quick picks: the last pull and your last commit."""
    G, m = g(folder), marks()
    script = (f"{G} for-each-ref --sort=-committerdate --count=400 --format={shlex.quote(m.ref_fmt(REF_FMT))}"
              f" refs/heads refs/remotes refs/tags; echo {m.sep}; "
              f"{G} branch --show-current; echo {m.sep}; "
              f"for b in $({G} for-each-ref --sort=-committerdate --count=40 --format='%(refname:short)' refs/heads); "
              f"do printf '%s\\t%s\\n' \"$b\" \"$({G} rev-list --count \"HEAD..$b\" 2>/dev/null)\"; done; "
              f"echo {m.sep}; "
              f"{G} reflog -n 400 --format={shlex.quote(m.fmt('%H{FS}%ct{FS}%gs'))} HEAD 2>/dev/null; echo {m.sep}; "
              f"e=$({G} config user.email); "
              f"{G} log -1 --format={shlex.quote(m.fmt('%H{FS}%ct{FS}%s'))} --author=\"${{e:-$(id -un)}}\" "
              "2>/dev/null; true")
    p = m.parts(run(ssh, script, timeout=60), 5)
    current = p[1].strip()
    new = dict(line.split("\t", 1) for line in p[2].split("\n") if "\t" in line)
    branches, remote, tags = [], [], []
    for line in p[0].split("\n"):
        f = line.split(m.fs)
        if len(f) != 6:
            continue
        name, item = f[0], {"hash": f[1], "time": int(f[2] or 0), "author": f[3], "subject": f[5]}
        if name.startswith("refs/heads/"):
            short = name[11:]
            branches.append({**item, "name": short, "upstream": f[4], "current": short == current,
                             "new": int(new.get(short, "0") or 0)})
        elif name.startswith("refs/remotes/") and not name.endswith("/HEAD"):
            remote.append({**item, "name": name[13:]})
        elif name.startswith("refs/tags/"):
            tags.append({**item, "name": name[10:]})
    local = {b["name"] for b in branches}
    ups = {b["upstream"] for b in branches}
    only = [{**r, "local": r["name"].split("/", 1)[-1]} for r in remote
            if r["name"] not in ups and r["name"].split("/", 1)[-1] not in local
            and not r["name"].split("/", 1)[-1].startswith("saved/")]
    pull = next((x.split(m.fs) for x in p[3].split("\n") if x.count(m.fs) == 2
                 and x.split(m.fs)[2].startswith("pull")), [])
    mine = p[4].strip("\n").split(m.fs)
    return {"current": current, "branches": branches, "remote": remote, "remote_only": only, "tags": tags,
            "last_pull": {"hash": pull[0], "time": int(pull[1])} if len(pull) == 3 else None,
            "mine": {"hash": mine[0], "time": int(mine[1]), "subject": mine[2]} if len(mine) == 3 else None}
