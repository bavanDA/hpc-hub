"""Where a push or Get the latest stands, with the spots left to settle."""

import posixpath
import shlex

from ...core.file_names import quote
from ...core.ssh import SshMaster
from ...core.text import t
from ...files import remote_fs
from ..git_shell import feed, g, marks, run
from . import aside
from .record import load
from .spots import blocks

# git's entries for the files it could not settle, each with "same" when the file still is as it came in
UNMERGED = aside.HEAD + r"""
git ls-files -u -z | while IFS= read -r -d '' e; do
  f=${e#*$'\t'} entry=${e%%$'\t'*}
  is=
  case $entry in *" 2") [ -L "$f" ] || [ ! -f "$f" ] || [ "$(git hash-object --path="$f" -- "$f")" != "$(
    printf %s "$entry" | cut -d ' ' -f 2)" ] || is=same ;; esac
  printf '%s\0%s\0' "$e" "$is"
done
"""


def unmerged(ssh: SshMaster, st: dict) -> dict[str, dict]:
    """The files of your commit that git could not settle: {file: {theirs, mine (None for a side without it), same:
    the file still is as it came in}}."""
    out: dict[str, dict] = {}
    got = feed(ssh, UNMERGED, [st["root"]])
    for line, same in zip(got[::2], got[1::2], strict=True):
        head, path = line.split("\t", 1)
        mode, blob, stage = head.split(" ")
        sides = out.setdefault(path, {"theirs": None, "mine": None, "same": False})
        if stage != "1":  # to git "ours" is what came in in a rebase, and yours in a merge
            sides["theirs" if (stage == "2") != st["join"] else "mine"] = (mode, blob)
        sides["same"] = sides["same"] or bool(same)
    return out


def why(said: str) -> str:
    """git's reason, out of all it says: its first error, else its last line."""
    lines = [x.strip() for x in said.splitlines() if x.strip()]
    first = next((x for x in lines if x.startswith(("error: ", "fatal: "))), "")
    said = first.split(": ", 1)[1].rstrip(":") if first else lines[-1] if lines else t("backend.latex.gitFailed")
    return said if len(said) <= 300 else said[:300] + "…"


def why_not_pushed(said: str) -> str:
    """git's reason for a push that was refused: the line about your branch, never its advice."""
    lines = [x.strip() for x in said.splitlines() if not x.startswith("hint:")]
    return next((x.removeprefix("! ") for x in lines if x.startswith("! [")), "") or why("\n".join(lines))


def _blocks(ssh: SshMaster, st: dict, path: str) -> list[dict]:
    try:
        return blocks(remote_fs.read_bytes(ssh, posixpath.join(st["root"], path)).decode("utf-8", "replace"),
                      st["marks"], st["stage"] == "pull" and st["join"])
    except remote_fs.FsError:  # quiet: the file was deleted since, so it has no spots
        return []


def _to_settle(ssh: SshMaster, st: dict) -> dict[str, list[dict]]:
    """{file: its spots}, for the files that still have one."""
    if not st.get("paused"):
        return {}
    pull = st["stage"] == "pull"
    files = {f: s for f, s in unmerged(ssh, st).items() if s["mine"] or s["theirs"]} if pull \
        else {w["path"]: w for w in st.get("whole", [])}
    seen = iter(aside.peek(ssh, st["root"], [s[side] for s in files.values() for side in ("mine", "theirs")]))
    out = {} if pull else {f: _blocks(ssh, st, f) for f in st.get("files", [])}
    for f, s in files.items():
        mine, theirs = next(seen), next(seen)
        if pull and mine["is"] == theirs["is"] == "text":
            out[f] = _blocks(ssh, st, f)
            if out[f] or not s["same"]:
                continue  # its spots, or none left: you settled it in the editor
        out[f] = [{"line": 1, "end": 1, "mine": mine["lines"], "theirs": theirs["lines"], "base": [], "before": [],
                   "after": [], "whole": {"mine": {"is": mine["is"], "size": mine["size"]},
                                          "theirs": {"is": theirs["is"], "size": theirs["size"]}}}]
    return {f: b for f, b in out.items() if b}


def status(ssh: SshMaster, folder: str) -> dict | None:
    """Where a push or Get the latest stands, with the spots to settle; None when none is under way. A spot is some
    lines, or (whole: what each side has) a file that one side deleted or that isn't text. cut: nothing to settle (it
    was cut off, or it still runs), go_on finishes it. push_error: why nothing was pushed."""
    st = load(ssh, folder)
    if not st:
        return None
    G, m = g(st["root"]), marks()
    who_fmt = shlex.quote(m.fmt("%h{FS}%s{FS}%an"))
    mine = run(ssh, f"{G} log -1 --format={who_fmt} REBASE_HEAD 2>/dev/null || true").strip("\n").split(m.fs) \
        if st["stage"] == "pull" else []
    spots = []
    for f, found in _to_settle(ssh, st).items():
        who = run(ssh, f"{G} log -1 --format={who_fmt} {shlex.quote(st['orig'] + '..' + st['upstream'])} -- "
                       f"{quote(':(top,literal)' + f)} 2>/dev/null || true").strip("\n").split(m.fs)
        for k, b in enumerate(found):
            spots.append({"path": f, "index": k, **b,
                          "theirs_commit": dict(zip(("hash", "subject", "author"), who, strict=False))
                          if len(who) == 3 else None,
                          "mine_commit": dict(zip(("hash", "subject", "author"), mine, strict=False))
                          if len(mine) == 3 else None})
    refused = why_not_pushed(st["said"]) if st.get("said") else ""
    return {**{k: v for k, v in st.items() if k != "said"}, "spots": spots, "cut": not spots,
            "push_error": t("backend.latex.sync.nothingPushed", error=refused) if refused else ""}
