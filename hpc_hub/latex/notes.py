"""Notes live in <git dir>/hpc-hub/notes.json: next to the paper, never committed or pushed."""

import base64
import binascii
import hashlib
import json
import posixpath
import secrets
import shlex
import subprocess
import time

from ..core import applog
from ..core.ssh import SshMaster
from ..core.text import t
from ..files import remote_fs
from .git_shell import g, marks, run

MAX_TEXT = 4000
MAX_NOTES = 2000


def _where(ssh: SshMaster, folder: str) -> tuple[str, str, str]:
    """(notes.json's path, git's user name, the repository's top)."""
    m = marks()
    p = m.parts(run(ssh, f"{g(folder)} rev-parse --absolute-git-dir; echo {m.sep}; {g(folder)} config user.name; "
                       f"id -un; echo {m.sep}; {g(folder)} rev-parse --show-toplevel; true"), 3)
    who = [x for x in p[1].splitlines() if x.strip()]
    return posixpath.join(p[0].strip(), "hpc-hub", "notes.json"), (who[0] if who else ""), p[2].strip()


VERSION = 1  # notes.json's format


def _notes(raw: bytes) -> list:
    """The notes in the file's bytes; ValueError when the file isn't this HPC Hub's notes file: not JSON, not an
    object, "notes" not a list, or a newer format (an older HPC Hub would lose what it adds)."""
    if not raw.strip():
        return []  # empty: no notes, nothing to lose
    data = json.loads(raw.decode("utf-8"))
    if data == {}:
        return []
    version = data.get("version", VERSION) if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("notes"), list):
        raise ValueError(f'a {type(data).__name__} without a list of "notes"')
    if not isinstance(version, int) or isinstance(version, bool) or version > VERSION:
        raise ValueError(f"version {version!r}, newer than this HPC Hub's ({VERSION})")
    return data["notes"]


def _read(ssh: SshMaster, path: str) -> tuple[list[dict], str]:
    """The notes and the hash of the file's bytes ("" when there is none; WRITE_SH compares the same hash). A file
    that isn't HPC Hub's notes is kept as a copy first, as the next note written replaces it: no copy, RuntimeError
    (the file is left as it is). 2026-12-07: a damaged file showed no notes and the next note wrote over it (the
    hash check passed: it was the damaged file's hash). Read as base64: the bytes, so the hash is of what is there
    (text mode turned CRLF into LF, and an empty file read as no file, whose hash never matched)."""
    p = shlex.quote(path)
    res = ssh.run(f"if [ -e {p} ]; then echo HAVE && base64 -w0 < {p}; else echo NONE; fi", timeout=30)
    head, _, body = res.stdout.partition("\n")
    if res.returncode != 0 or head.strip() not in ("HAVE", "NONE"):
        raise RuntimeError(t("backend.latex.notes.cantRead", path=path,
                             error=res.stderr.strip() or f"exit code {res.returncode}"))
    if head.strip() == "NONE":
        return [], ""
    try:
        raw = base64.b64decode(body.strip(), validate=True)
    except (binascii.Error, ValueError) as e:
        raise RuntimeError(t("backend.latex.notes.cantRead", path=path, error=str(e))) from e
    digest = hashlib.sha1(raw).hexdigest()
    say = getattr(ssh, "log", applog.note)
    try:
        notes = _notes(raw)
    except ValueError as e:  # UnicodeDecodeError and json's errors are ValueErrors
        say(f"Notes: {path} isn't HPC Hub's notes file ({type(e).__name__}: {e}): it shows none")
        try:
            kept = remote_fs.keep_bad_copy(ssh, path)
        except (remote_fs.FsError, OSError, subprocess.SubprocessError) as why:
            raise RuntimeError(t("backend.latex.notes.notesNoCopy", path=path, error=str(why))) from why
        say(t("backend.latex.notes.notesKept", path=kept))
        notes = []
    return [n for n in notes if isinstance(n, dict) and isinstance(n.get("id"), str) and n["id"]], digest


# The $3 bytes of stdin (sha256 $4), put in place under a lock, only when the file still has the hash it was read with
WRITE_SH = remote_fs.SAVE_STEPS_SH + r"""
mkdir -p -- "$(dirname -- "$1")" || exit 1
receive "$1" "$3" "$4" || exit 1
exec 9>"$1.lock"
lock_9; [ $? != 75 ] || exit 75
want=$2
still() {  # looked at again before the swap
  [ -e "$1" ] || { [ -z "$want" ]; return; }
  now=$(hpchub_sum 1 < "$1")
  [ -n "$now" ] || { echo "HPC Hub can't tell whether the notes changed meanwhile, so nothing was saved" >&2; exit 1; }
  [ "$now" = "$want" ]
}
still "$1" || exit 75
put_in_place
"""


def _write(ssh: SshMaster, path: str, notes: list[dict], expect: str) -> bool:
    """False when someone wrote the file since it was read."""
    data = json.dumps({"version": VERSION, "notes": notes}, indent=1).encode()
    try:
        remote_fs.pipe(ssh, WRITE_SH, [path, expect, *remote_fs.sizes(data)], data)
    except remote_fs.FsError:
        if _read(ssh, path)[1] != expect:
            return False
        raise
    return True


def load(ssh: SshMaster, folder: str) -> dict:
    """{notes, user, root}: oldest first."""
    path, user, root = _where(ssh, folder)
    return {"notes": _read(ssh, path)[0], "user": user, "root": root}


def _change(ssh: SshMaster, folder: str, fn) -> dict:
    """Read, fn(notes, user) changes them in place and answers the note it touched, write; again if it clashed."""
    path, user, _ = _where(ssh, folder)
    for _ in range(5):
        notes, expect = _read(ssh, path)
        out = fn(notes, user)
        if _write(ssh, path, notes, expect):
            return out
        time.sleep(0.2)
    raise RuntimeError(t("backend.latex.notes.keptChanging"))


def clean_place(place: dict | None) -> dict | None:
    """A line {path, line}, a spot on the PDF {page, x, y}, or a commit {hash}; anything else is no place."""
    if not isinstance(place, dict):
        return None
    if isinstance(place.get("path"), str) and place["path"].strip():
        p = place["path"].strip()
        if p.startswith("/") or ".." in p.split("/"):
            raise ValueError(t("backend.latex.badPath"))
        return {"path": p, "line": max(1, int(place.get("line") or 1))}
    if place.get("page"):
        return {"page": max(1, int(place["page"])), "x": float(place.get("x") or 0), "y": float(place.get("y") or 0)}
    if isinstance(place.get("hash"), str) and place["hash"].strip():
        h = place["hash"].strip()
        if not all(c in "0123456789abcdef" for c in h):
            raise ValueError(t("backend.latex.badCommitId"))
        return {"hash": h}
    return None


def _text(text: str) -> str:
    s = (text or "").strip()
    if not s:
        raise ValueError(t("backend.latex.notes.writeSomething"))
    return s[:MAX_TEXT]


def add(ssh: SshMaster, folder: str, text: str, place: dict | None = None) -> dict:
    note = {"id": secrets.token_hex(4), "text": _text(text), "place": clean_place(place), "author": "",
            "time": int(time.time()), "done": False, "done_by": "", "done_at": 0}

    def fn(notes, user):
        if len(notes) >= MAX_NOTES:
            raise RuntimeError(t("backend.latex.notes.tooMany"))
        note["author"] = user
        note["n"] = max((int(n.get("n") or 0) for n in notes), default=0) + 1  # its pin's number
        notes.append(note)
        return note
    return _change(ssh, folder, fn)


def update(ssh: SshMaster, folder: str, note_id: str, text: str | None = None, done: bool | None = None) -> dict:
    def fn(notes, user):
        n = next((x for x in notes if x["id"] == note_id), None)
        if not n:
            raise ValueError(t("backend.latex.notes.gone"))
        if text is not None:
            n["text"] = _text(text)
        if done is not None and bool(done) != bool(n.get("done")):
            n.update(done=bool(done), done_by=user if done else "", done_at=int(time.time()) if done else 0)
        return n
    return _change(ssh, folder, fn)


def remove(ssh: SshMaster, folder: str, note_id: str) -> None:
    def fn(notes, _user):
        notes[:] = [x for x in notes if x["id"] != note_id]
    _change(ssh, folder, fn)
