"""An ask's answer and the files it proposes, fetched back as one tar."""

import base64
import hashlib
import io
import json
import posixpath
import re
import tarfile
from dataclasses import dataclass

from ...core import file_names
from ...core.text import t
from .model import ROOT, UNKEPT, check_id

MAX_RESULT = 64 * 1024 * 1024  # bytes fetched back: answers.py keeps 20 MB of new texts, 20 MB of those from before
# as an older ask's too
KEPT = ("state", "root", "log", "answer.md", "put_back", "left", "notes", "snapshot", "proposed")


def fetch_command(ask_id: str) -> str:
    """Everything an answer needs, as a base64 tar of what HPC Hub keeps of the ask (not the agent's own folder)."""
    out = f'"$HOME"/{ROOT}/{check_id(ask_id)}'
    return (f"cd {out} && set -- && for f in {' '.join(KEPT)}; do [ ! -e $f ] || set -- \"$@\" $f; done && "
            f"tar -cz \"$@\" 2>/dev/null | head -c {MAX_RESULT} | base64 | tr -d '\\n'")


@dataclass
class Proposed:
    path: str
    base_sha: str
    original: str
    proposed: str
    is_new: bool


@dataclass
class Result:
    id: str
    answer: str
    files: list[Proposed]
    chat_id: str
    put_back: list[str]  # files the agent changed in place, put back as they were (shown as proposals)
    state: str
    left: list[str]  # changed after the agent was asked to stop, while it still ran: they stay as they are
    notes: list[str]


def _text(data: bytes) -> str | None:
    try:
        return data.decode()
    except UnicodeDecodeError:  # quiet: not text: None says so to the caller
        return None


def chat_id_from_log(log: str) -> tuple[str, str]:
    """(session id, result text) from `claude -p --output-format json`'s output, else ('', '')."""
    for chunk in (log.strip(), log.strip().splitlines()[-1] if log.strip() else ""):
        try:
            data = json.loads(chunk)
        except ValueError:  # quiet: the whole log, then its last line: either may not be the JSON
            continue
        if isinstance(data, dict):
            sid = str(data.get("session_id", ""))
            return (sid if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", sid) else ""), str(data.get("result", ""))
    return "", ""


def parse_result(ask_id: str, b64: str) -> Result:
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(b64 or "")), mode="r:gz") as tar:
        for m in tar.getmembers():
            if m.isfile():
                f = tar.extractfile(m)
                if f:
                    files[posixpath.normpath(m.name).lstrip("./")] = f.read()
    root = file_names.text(files.get("root", b"")).strip()
    log = _text(files.get("log", b"")) or ""
    chat_id, result_text = chat_id_from_log(log)
    answer = (_text(files.get("answer.md", b"")) or "").strip()
    if result_text and (not answer or log.strip().endswith(answer)):
        answer = result_text.strip()  # Claude printed JSON and wrote no answer.md: its result is the answer
    notes = [f"- {x}" for x in files.get("notes", b"").decode(errors="replace").splitlines() if x]
    if notes:  # what HPC Hub left out, or could not put back
        answer = "\n\n".join(x for x in (answer, "---", "\n".join(notes)) if x)
    proposed = []
    for name, data in sorted(files.items()):
        if not name.startswith("proposed/"):
            continue
        rel = name[len("proposed/"):]
        new_text = _text(data)
        if new_text is None or not rel or ".." in rel.split("/"):
            continue
        base = files.get("snapshot/" + rel)
        old = _text(base) if base is not None else ""
        if old is None or old == new_text:
            continue
        proposed.append(Proposed(posixpath.join(root, rel) if root else rel,
                                 hashlib.sha256(base).hexdigest() if base is not None else "",
                                 old, new_text, base is None))
    put_back, left = ([x for x in file_names.text(files.get(name, b"")).splitlines() if x]
                      for name in ("put_back", "left"))
    state = (_text(files.get("state", b"")) or "").strip()
    if state == UNKEPT:
        state, answer = "failed", "\n\n".join(x for x in (answer, t("backend.code.ask.unkept")) if x)
    return Result(check_id(ask_id), answer, proposed, chat_id, put_back, state, left,
                  [x[2:] for x in notes])
