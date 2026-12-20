"""The project list in projects.toml: a named folder on a cluster each."""

import json
import shutil
import time
import tomllib
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from ..core import applog
from ..core.config import CONFIG_DIR
from ..core.text import t
from ..core.toml_file import tmp_beside, toml_value

PROJECTS_FILE = CONFIG_DIR / "projects.toml"
REMOVED = "projects-removed.json"  # next to the projects: cluster:path -> when, so a sync doesn't bring it back


@dataclass
class Project:
    name: str
    cluster: str  # cluster id
    path: str  # absolute folder on the cluster
    main_tex: str = ""  # relative to path
    opened: int = 0  # last opened, unix time
    kind: str = ""  # "code" or "latex"; empty in old files
    copy_to: str = ""  # cluster id it was last copied or synced to
    copy_into: str = ""  # folder there it went into
    updated: int = 0  # last added or changed, unix time: the newer one wins a sync (projects/sync.py)

    @property
    def is_latex(self) -> bool:
        """Old entries without a kind: a main .tex at the top."""
        return self.kind == "latex" or not self.kind and bool(self.main_tex) and "/" not in self.main_tex


GROUP_TREES = ("project", "projects", "scratch")  # /scratch/<group>/<you>, /expanse/lustre/projects/<group>/<you>
GROUP_LINKS = ("project_", "palmer_scratch_", "scratch_")  # Yale's links in home: ~/project_pi_abc


def group_of(path: str, user: str = "") -> str:
    """The group a project's folder belongs to: the folder above yours in a shared tree; "" in your own space."""
    parts = [x for x in path.split("/") if x]
    for i, seg in enumerate(parts):
        for link in GROUP_LINKS:
            if seg.startswith(link) and len(seg) > len(link):
                return seg[len(link):]
        if seg in GROUP_TREES and i + 2 < len(parts):
            group, below = parts[i + 1], parts[i + 2]
            if group != user and (not user or below == user):
                return group
    return ""


def load(path: Path = PROJECTS_FILE) -> list[Project]:
    if not path.exists():
        return []
    with open(path, "rb") as fh:
        rows = tomllib.load(fh).get("projects", [])
    names = {f.name for f in fields(Project)}
    out = []
    for r in rows:
        if isinstance(r, dict) and r.get("name") and r.get("cluster") and r.get("path"):
            out.append(Project(**{k: v for k, v in r.items() if k in names}))
    return out


SAME = ("name", "cluster", "path", "main_tex", "kind", "copy_to", "copy_into")


def save(projects: list[Project], path: Path = PROJECTS_FILE, stamp: bool = True) -> None:
    """stamp: mark what changed since the last save as changed now, and what went as removed now."""
    if stamp:
        _stamp(projects, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# HPC Hub projects", ""]
    for p in projects:
        lines.append("[[projects]]")
        lines += [f"{k} = {toml_value(v)}" for k, v in asdict(p).items()]
        lines.append("")
    tmp = tmp_beside(path)
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(path)


def _key(p: Project) -> str:
    return f"{p.cluster}:{p.path}"


def _stamp(projects: list[Project], path: Path) -> None:
    now = int(time.time())
    before = {_key(p): p for p in load(path)}
    for p in projects:
        old = before.pop(_key(p), None)
        if not old or any(getattr(p, k) != getattr(old, k) for k in SAME):
            p.updated = max(now, p.updated)
    if before:
        removed = load_removed(path.parent / REMOVED)
        removed.update({k: max(now, p.updated) for k, p in before.items()})  # a clock ahead elsewhere
        save_removed(removed, path.parent / REMOVED)


def keep_bad_copy(path: Path) -> Path:
    """A copy of a list file that can't be read, next to it (<name>.bad, taken: .bad2, ...), before HPC Hub writes
    over it; where it is. One the same already is reused, so a file that stays bad is copied once. A copy, not a move:
    on Windows an open file can't be moved. OSError when it can't be made. 2026-12-07: a damaged list was read as
    empty and the next save lost it for good."""
    kept, n = path.with_name(path.name + ".bad"), 1
    while kept.exists() or kept.is_symlink():
        if kept.is_file() and kept.read_bytes() == path.read_bytes():  # not filecmp: beta 101 lacks it
            return kept
        n += 1
        kept = path.with_name(f"{path.name}.bad{n}")
    shutil.copy2(path, kept)
    return kept


def load_removed(path: Path | None = None) -> dict[str, int]:
    """The projects removed on this computer. A file that can't be read is kept as a copy first, as the next save
    writes over it: no copy, RuntimeError (the file is left as it is). 2026-12-07: it was read as empty, the next
    save wrote over it, and the projects removed came back from another device."""
    path = path or PROJECTS_FILE.parent / REMOVED
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:  # quiet: none removed yet
        return {}
    except (OSError, ValueError) as e:
        applog.note(f"Projects: the list of removed projects can't be read: {type(e).__name__}: {e}")
        try:
            kept = keep_bad_copy(path)
        except OSError as why:
            raise RuntimeError(t("backend.projects.removedListNoCopy", path=str(path), error=str(why))) from why
        applog.note(t("backend.projects.removedListKept", path=str(kept)))
        return {}
    return {k: int(v) for k, v in data.items() if isinstance(v, (int, float))} if isinstance(data, dict) else {}


def save_removed(removed: dict[str, int], path: Path | None = None) -> None:
    path = path or PROJECTS_FILE.parent / REMOVED
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_beside(path)
    tmp.write_text(json.dumps(removed, indent=1))
    tmp.replace(path)
