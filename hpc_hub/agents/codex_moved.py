"""Which chat each ChatGPT tab went on with (/new, /resume, /fork), kept on this computer: once Codex has ended there is
no screen left to tell it by, and nothing in Codex's own files says it. Ids and folders only, none of your words."""

import json
import os
import re

from ..core import applog
from ..core.paths import log_dir
from ..core.toml_file import saving, tmp_beside

KEPT = 300  # tabs, the last ones changed


def _path():
    return log_dir() / "codex-tabs.json"


def _all() -> dict:
    try:
        got = json.loads(_path().read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):  # quiet: none kept yet, or damaged: a tab that runs is found by its screen
        return {}


def recall(session: str) -> dict:
    """{file, chat_id, folder, base, unsure} as remember() had it; {} when the tab still has its first chat."""
    got = _all().get(session)
    if not isinstance(got, dict) or not all(isinstance(got.get(k), str) for k in ("file", "chat_id", "folder")):
        return {}
    if got["chat_id"] and not re.fullmatch(r"[0-9a-fA-F-]{36}", got["chat_id"]):
        return {}
    return {**got, "base": got.get("base") is True, "unsure": got.get("unsure") is True}


def remember(session: str, got: dict) -> None:
    """Readable only by you. One that can't be kept (a full disk) is said in the log; the chat itself goes on."""
    try:
        path = _path()
        with saving(path):
            tabs = _all()
            tabs.pop(session, None)
            tabs = {**tabs, session: got}
            tmp = tmp_beside(path)
            try:
                with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                    json.dump(dict(list(tabs.items())[-KEPT:]), f)
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
    except OSError as e:
        applog.note(f"Chats: a ChatGPT tab's chat couldn't be kept for next time: {type(e).__name__}: {e}")
