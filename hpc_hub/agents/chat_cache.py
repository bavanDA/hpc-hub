"""The last chat list per picker, kept on this computer: reading the chats can take seconds on a cold cluster
file system (7 s on Wulver), so the picker shows this at once and swaps in the fresh list."""

import hashlib
import json
import os
from dataclasses import asdict

from ..core import applog
from ..core.paths import log_dir
from ..core.toml_file import saving, tmp_beside
from .chats import Chat


def _folder():
    return log_dir() / "chats"


def _file(key: str):
    folder = _folder()
    folder.mkdir(mode=0o700, exist_ok=True)
    return folder / (hashlib.sha256(key.encode()).hexdigest()[:24] + ".json")


def remember(key: str, chats: list[Chat], extra: dict | None = None) -> None:
    """Readable only by you: it holds titles and first lines of your chats. One that can't be kept (a full disk) is
    said in the log: 2026-12-06, it failed the chat list itself, which had come."""
    try:
        path = _file(key)
        with saving(path):
            tmp = tmp_beside(path)
            try:
                with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                    json.dump({"chats": [asdict(c) for c in chats], **(extra or {})}, f)
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
    except OSError as e:
        applog.note(f"Chats: the chat list couldn't be kept for next time: {type(e).__name__}: {e}")


def recall(key: str) -> tuple[list[Chat], dict] | None:
    try:
        data = json.loads(_file(key).read_text())
        return [Chat(**c) for c in data.pop("chats")], data
    except (OSError, ValueError, TypeError, KeyError):  # quiet: none kept yet (or damaged): the fresh list comes
        return None


def forget_all() -> int:
    """Settings > Clear chat previews and drafts: every kept chat list goes (titles and first and last lines), and
    nothing else in the cache folder. The agents' own chats (~/.claude, ~/.codex, on the clusters) stay. Returns how
    many lists went; one that can't be removed raises, so the window says so."""
    folder = _folder()
    if not folder.is_dir() or folder.is_symlink():
        return 0
    gone = 0
    for f in folder.iterdir():
        if f.suffix in (".json", ".tmp") and f.is_file() and not f.is_symlink():
            f.unlink()
            gone += f.suffix == ".json"
    return gone
