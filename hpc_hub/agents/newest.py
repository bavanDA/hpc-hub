"""The newest version of each tool the Tools sheet can update, read where the tool's own installer reads it (one
small public file each). This computer asks, while the cluster check runs: compute nodes often have no internet,
and these answers are the same for every cluster. An answer is kept an hour. Any failure gives "": no Update shows.

Sources, from each installer (2026-12-16):
- Claude: claude.ai/install.sh reads downloads.claude.ai/claude-code-releases/latest (a bare version); `stable` is
  the other channel, picked in ~/.claude/settings.json (autoUpdatesChannel).
- Codex: chatgpt.com/codex/install.sh reads releases.openai.com/codex/channels/latest (GitHub's release JSON,
  tag_name rust-v<version>).
- Antigravity: antigravity.google/cli/install.sh names its server (DOWNLOAD_BASE_URL) and reads
  manifests/<platform>.json there ({"version": ...}). The server is read from the script each time, so a move of it
  is followed.
- Cursor: cursor.com/install has the newest version written in it (downloads.cursor.com/lab/<version>-<build>/).
- gh and uv: GitHub's latest release (tag_name)."""

import json
import re
import threading
import time
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait

from ..core import applog

TIMEOUT = 4  # seconds for one file
KEEP, KEEP_FAILED = 3600, 600  # how long an answer, or a failure, is kept
VERSION = re.compile(r"(?<!\d)\d+(?:\.\d+)+")

CLAUDE = "https://downloads.claude.ai/claude-code-releases/"
CODEX = "https://releases.openai.com/codex/channels/latest"
AGY_INSTALL = "https://antigravity.google/cli/install.sh"
CURSOR_INSTALL = "https://cursor.com/install"
GH = "https://api.github.com/repos/cli/cli/releases/latest"
UV = "https://api.github.com/repos/astral-sh/uv/releases/latest"


def get(url: str) -> str:
    """One public file's text. Replaced in tests."""
    from ..core.quickfix import app_version
    req = urllib.request.Request(url, headers={"User-Agent": f"HPC Hub/{app_version()}"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read(512 * 1024).decode("utf-8", "replace")


def _plain(text: str) -> str:
    """A plain release version (2.1.348), or "" for anything else (an error page, a prerelease)."""
    text = text.strip().removeprefix("rust-v").removeprefix("v")
    return text if re.fullmatch(r"\d+(\.\d+)+", text) else ""


def _tag(text: str) -> str:
    return _plain(str(json.loads(text).get("tag_name", "")))


def claude(channel: str) -> str:
    return _plain(get(CLAUDE + ("stable" if channel == "stable" else "latest"))[:40])


def codex() -> str:
    return _tag(get(CODEX))


def agy() -> str:
    m = re.search(r'DOWNLOAD_BASE_URL="(https://[^"\s$]+)"', get(AGY_INSTALL))
    if not m:
        return ""
    return _plain(str(json.loads(get(m.group(1).rstrip("/") + "/manifests/linux_amd64.json")).get("version", "")))


def cursor() -> str:
    m = re.search(r"downloads\.cursor\.com/[a-z]+/(\d+\.\d+\.\d+)-[0-9a-f]+/", get(CURSOR_INSTALL))
    return m.group(1) if m else ""


SOURCES: dict[str, Callable[[], str]] = {
    "claude": lambda: claude("latest"), "claude.stable": lambda: claude("stable"), "codex": codex, "agy": agy,
    "cursor": cursor, "gh": lambda: _tag(get(GH)), "uv": lambda: _tag(get(UV)),
}

_kept: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()


def one(key: str) -> str:
    """The newest version of key (a SOURCES key), or "" when it couldn't be read."""
    now = time.monotonic()
    with _lock:
        at, version = _kept.get(key, (0.0, ""))
        if at and now - at < (KEEP if version else KEEP_FAILED):
            return version
    try:
        version = SOURCES[key]()
    except Exception as e:  # noqa: BLE001 - any failure (network, a changed page) only means no Update
        applog.note(f"Tools: the newest {key} couldn't be read: {type(e).__name__}: {e}")
        version = ""
    with _lock:
        _kept[key] = (time.monotonic(), version)
    return version


def forget() -> None:
    with _lock:
        _kept.clear()


class Lookup:
    """Every source at once, in the background. found() waits until `until` (time.monotonic()) at the most: what
    isn't there by then is "" this time (it is still kept for the next check)."""

    def __init__(self, keys=None):
        self._pool = ThreadPoolExecutor(max_workers=len(SOURCES), thread_name_prefix="newest")
        self._jobs = {k: self._pool.submit(one, k) for k in (keys or SOURCES)}
        self._pool.shutdown(wait=False)

    def found(self, until: float) -> dict[str, str]:
        wait(self._jobs.values(), timeout=max(0.0, until - time.monotonic()))
        return {k: (f.result() if f.done() else "") for k, f in self._jobs.items()}


def newer(newest: str, have: str) -> bool:
    """newest is a later release than have (both like 2.1.348 or 2026.12.15). Unreadable: False."""
    a, b = VERSION.match(newest or ""), VERSION.search(have or "")
    if not a or not b:
        return False
    return tuple(int(x) for x in a.group(0).split(".")) > tuple(int(x) for x in b.group(0).split("."))
