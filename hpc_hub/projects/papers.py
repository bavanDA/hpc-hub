"""LaTeX papers on a cluster: a folder's main .tex, and the search for papers anywhere in your storage."""

import base64
import json
import os
import posixpath
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from ..core import applog
from ..core.file_names import quote, text
from ..core.ssh import SshMaster

# .tex files that start a document, in home, project and scratch; newest first. Hidden folders are left out, but
# not the worktrees Claude and Codex make in a project (.claude/worktrees/<name>, .codex/worktrees/<name>): a paper
# an agent writes on a branch lives there, deeper than the search went (2026-11-24 report: "why the papers can't
# find this"). Only those folders: all hidden ones (.git, .cache, ...) would make the search slow.
PAPERS = r"""R="$HOME"
for d in /mmfs1/project/*/"$USER" /mmfs1/scratch/*/"$USER" "$SCRATCH" "$PROJECT"; do
  [ -d "$d" ] && R="$R $d"
done
SKIP="-name node_modules -o -name *conda* -o -name *venv* -o -name __pycache__"
set -f  # $SKIP's patterns go to find as they are
W=$(timeout 30 find $R -maxdepth 4 \( \( -name '.*' ! -name .claude ! -name .codex \) -o $SKIP \) -prune \
  -o -type d \( -name .claude -o -name .codex \) -print -prune 2>/dev/null |
  while LC_ALL=C IFS= read -r d; do [ -d "$d/worktrees" ] && printf '%s ' "$d/worktrees"; done)
timeout 60 find $R $W -maxdepth 6 \( -name '.*' -o $SKIP \) -prune -o -name '*.tex' -type f -print0 2>/dev/null |
  head -z -n 5000 |
while LC_ALL=C IFS= read -r -d '' f; do
  grep -qs '^[^%]*\\documentclass' "$f" && printf '%s|%s\0' "$(stat -c %Y "$f")" "$f"
done | base64 -w0"""  # NUL after each: a name can hold a newline; base64: and a CR


@dataclass
class Paper:
    folder: str
    main: str  # file name inside folder
    mtime: int
    others: int = 0  # more .tex files with \documentclass in the same folder


def find_main_tex(ssh: SshMaster, folder: str) -> list[str]:
    """.tex files with \\documentclass, nearest first (relative paths)."""
    # NUL-separated all the way (xargs alone splits names on blanks and quotes), and back as base64; with the
    # options GNU and BSD tools share (grep --null, base64 joined by tr), as on a Mac standing in for the cluster
    cmd = (f"cd {quote(folder)} && find . -maxdepth 3 -name '*.tex' -type f -print0 2>/dev/null "
           f"| xargs -0 -r grep -l --null '^[^%]*\\\\documentclass' 2>/dev/null | base64 | tr -d '\\n'")
    found = [f.removeprefix("./") for f in _unpack(ssh.read(cmd, timeout=60).stdout)][:50]
    return sorted((f for f in found if f), key=lambda f: (f.count("/"), f != "main.tex", f))


def _unpack(out: str) -> list[str]:
    """NUL-separated names sent as base64; [] for anything else (a cluster that printed something of its own)."""
    try:
        raw = base64.b64decode(out.strip(), validate=True)
    except ValueError:  # quiet: binascii.Error, not base64: nothing found
        return []
    return [x for x in text(raw).split("\0") if x]


def parse_papers(text: str) -> list[Paper]:
    """One paper per folder: main.tex if there is one, else its newest file. text: PAPERS' output (base64 of
    NUL-ended records), or records a line each."""
    by_folder: dict[str, list[tuple[int, str]]] = {}
    records = _unpack(text) if text.strip() and "|" not in text else text.splitlines()
    for line in records:
        t, _, path = line.partition("|")
        if t.isdigit() and path.endswith(".tex"):
            by_folder.setdefault(posixpath.dirname(path), []).append((int(t), posixpath.basename(path)))
    out = []
    for folder, files in by_folder.items():
        files.sort(reverse=True)
        main = next((f for f in files if f[1] == "main.tex"), files[0])
        out.append(Paper(folder, main[1], max(t for t, _ in files), len(files) - 1))
    return sorted(out, key=lambda p: -p.mtime)


def find_papers(ssh: SshMaster) -> list[Paper]:
    return parse_papers(ssh.read(PAPERS, timeout=90, fast=True).stdout)


def _papers_file(cluster: str) -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "hpc-hub" / f"papers-{cluster}.json"


def save_papers(cluster: str, papers: list[Paper]) -> None:
    """What the last search found, so the list shows at once next time. One that can't be kept (a full disk) is
    said in the log: 2026-12-06, it failed the search itself, which had found them."""
    try:
        f = _papers_file(cluster)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"at": int(time.time()), "papers": [asdict(x) for x in papers]}))
    except OSError as e:
        applog.note(f"Papers: the papers found on {cluster} couldn't be kept for next time: {type(e).__name__}: {e}")


def load_papers(cluster: str) -> tuple[list[Paper], int]:
    """(papers, when they were found) from the last search; ([], 0) if none."""
    try:
        raw = json.loads(_papers_file(cluster).read_text())
        return [Paper(**x) for x in raw["papers"]], int(raw["at"])
    except (OSError, ValueError, KeyError, TypeError):  # quiet: no search yet (or damaged): the next one fills it
        return [], 0
