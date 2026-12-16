"""When you last added your SSH key on a cluster's key page (Yale's): opened the page, or pressed I pasted it.

Yale takes up to 10 minutes to pick a new key up, and until then signing in says Permission denied (publickey...).
2026-12-16, reported twice from Windows: Connect showed that raw error right after the key was added; the owner:
"maybe it just said that you still need to wait". A refused key within WINDOW of adding it says so (messages.py)."""

import json
import time

from ..core.paths import log_dir

WINDOW = 15 * 60.0  # Yale's 10 minutes, and some to spare


def _path(cluster: str):
    return log_dir() / f"key-added-{cluster}.json"


def added(cluster: str, now: float | None = None) -> None:
    """You added your key on the cluster's key page just now (or said you did)."""
    now = time.time() if now is None else now
    try:
        _path(cluster).write_text(json.dumps({"at": now}), encoding="utf-8")
    except OSError:  # quiet: a full disk only means a refused key says the cluster's own words
        pass


def lately(cluster: str, now: float | None = None) -> bool:
    """The key was added within WINDOW: a refused key may only not be picked up yet."""
    now = time.time() if now is None else now
    try:
        at = float(json.loads(_path(cluster).read_text(encoding="utf-8")).get("at", 0))
    except (OSError, ValueError, AttributeError, TypeError):  # quiet: never added, or unreadable: not lately
        return False
    return 0 <= now - at < WINDOW
