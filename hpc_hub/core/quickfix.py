"""Quick fixes: a fix to the app's screens or its Python reaches it in about a minute, without a new build. One is a
zip next to the beta's installers (packaging/quick_fix.py) with ui/ (the window's files) and py/hpc_hub/ (this
package), for exactly one version, signed with the update key like every update. A beta reads quick-fix.json, a
release quick-fix-release.json, so each kind of version has its own.

Kept in HPC_HUB_QUICKFIX_DIR (the app's data folder, set by the window, release builds only): <number>/ui, <number>/py,
the signed zip itself (<number>/fix.zip and fix.zip.sig) and current.json naming the one in use. The window checks the
zip's signature again at every start (app/src-tauri/src/quickfix.rs) and serves ui/ from the checked zip; every
backend process (the backend, each --ssh-bridge, the --ssh-keeper) checks it again at its own start and imports the
fix's Python from the bytes it checked, never from the loose py/ (core/fixload.py, packaging/backend.py). A start
that never gets going drops the fix by itself.

The feed (quick-fix.json) isn't signed: only the zip is. So which version and number a fix is for comes from the
signed fix.json inside the zip, never from the feed alone; an old signed zip can't be passed off as a newer fix."""

import io
import json
import os
import secrets
import shutil
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import applog, fixload
from .text import t

FEED = "https://github.com/bavanDA/hpc-hub/releases/download/beta/quick-fix.json"
RELEASE_FEED = "https://github.com/bavanDA/hpc-hub/releases/download/beta/quick-fix-release.json"
# the update key's public half, the same as plugins.updater.pubkey in app/src-tauri/tauri.conf.json
PUBKEY = fixload.PUBKEY
# the only place quick fixes come from: this repository's releases, over https
DOWNLOADS = "https://github.com/bavanDA/hpc-hub/releases/download/"
MAX_ZIP = fixload.MAX_ZIP
MAX_FILES = fixload.MAX_FILES
TIMEOUT = 30
CURRENT = "current.json"
META = "fix.json"  # in the zip: {"base", "number"}, signed with it
KEPT = "fix.zip"  # the signed zip, kept for the window to check at every start


class BadFix(Exception):
    """Not a quick fix this app takes: a bad signature, or a zip that isn't one."""


def folder() -> Path | None:
    """Where quick fixes are kept; None in a build that can't use them (a debug build, a browser)."""
    d = os.environ.get("HPC_HUB_QUICKFIX_DIR", "")
    return Path(d) if d else None


def app_version() -> str:
    """The installed app's own version: a quick fix carries this package, so __version__ can't be trusted for it."""
    from .. import __version__

    return os.environ.get("HPC_HUB_APP_VERSION") or __version__


BUILT_AS = "hpc-hub-build.txt"  # in the frozen backend, beside its own files (packaging/backend.spec)


def built_as() -> str:
    """The version this backend program was built as; "" when it isn't a frozen one (or one from before 0.2.7-beta.62).
    It is a file of the program, outside hpc_hub, so a quick fix can't stand in for it: an update whose installer
    couldn't replace hpc-hub-backend.exe (still running; Ignore pressed) left an older one next to the new window
    (2026-11-23), and the window says so (app/src/components/app/unfinishedUpdate.ts)."""
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return ""
    try:
        return (Path(base) / BUILT_AS).read_text(encoding="utf-8").strip()
    except FileNotFoundError:  # quiet: a build from before 0.2.7-beta.62 has none
        return ""
    except OSError as e:
        applog.note(f"quick fix: {BUILT_AS} can't be read: {type(e).__name__}: {e}")
        return ""


def floor(root: Path, version: str) -> int | None:
    """The highest fix number used with version, 0 for none; None when it can't be read (fixload.FLOOR)."""
    return fixload.floor_of(root, version)


def raise_floor(root: Path, version: str, number: int) -> None:
    """No fix older than number runs with version from now on (quickfix.rs keeps the same file)."""
    try:
        floors = json.loads((root / fixload.FLOOR).read_text(encoding="utf-8"))
    except (OSError, ValueError):  # quiet: none yet, or unreadable: written anew
        floors = {}
    if not isinstance(floors, dict):
        floors = {}
    old = floors.get(version)
    floors[version] = max(number, old) if type(old) is int else number
    tmp = root / (fixload.FLOOR + ".part")
    tmp.write_text(json.dumps(floors), encoding="utf-8")
    os.replace(tmp, root / fixload.FLOOR)


def current(root: Path) -> dict | None:
    """The fix in use: {"base", "number", "notes"}, when it is for this version, no older than one already used
    with it, and its files are there."""
    try:
        cur = json.loads((root / CURRENT).read_text(encoding="utf-8"))
        number = int(cur["number"])
    except FileNotFoundError:  # quiet: no quick fix in use
        return None
    except (OSError, ValueError, KeyError, TypeError) as e:
        applog.note(f"quick fix: {root / CURRENT} can't be read, so no fix counts as in use: {type(e).__name__}: {e}")
        return None
    low = floor(root, app_version())
    if cur.get("base") != app_version() or low is None or number < low or not (root / str(number)).is_dir():
        return None
    return {"base": cur["base"], "number": number, "notes": str(cur.get("notes", ""))}


def label() -> str:
    """The version for bug reports: "0.2.6-beta.46 fix 3" with a quick fix in use."""
    n = running()
    return f"{app_version()} fix {n}" if n else app_version()


def failed(root: Path) -> set[int]:
    """Fixes the app dropped because a start with them never got going (quickfix.rs): never offered again."""
    try:
        return {int(n) for n in (root / "failed").read_text().split() if n.isdigit()}
    except FileNotFoundError:  # quiet: no fix has failed
        return set()
    except OSError as e:
        applog.note(f"quick fix: the list of failed fixes can't be read: {type(e).__name__}: {e}")
        return set()


def running() -> int | None:
    """The fix this start runs with (it may be older than current(): a newer one waits for the next start)."""
    n = os.environ.get("HPC_HUB_QUICKFIX_NUMBER", "")
    return int(n) if n.isdigit() else None


_WHY = {"unreadable": "backend.core.fixSignatureUnreadable", "other_key": "backend.core.fixOtherKey",
        "wrong": "backend.core.fixSignatureWrong"}


def verify(data: bytes, signature: str, pubkey: str = "") -> None:
    """Raises BadFix unless data is signed with the update key (the check is fixload's, which every backend process
    makes again at its start)."""
    try:
        fixload.verify(data, signature, pubkey or PUBKEY)
    except fixload.Unsigned as e:
        raise BadFix(t(_WHY[e.why])) from None


def _get(url: str, limit: int) -> bytes:
    if url.endswith(".json"):
        # the list of fixes changes in place, and GitHub's download servers hand out the one before for a minute or
        # two after a new fix: the offer read the new list and Install the old one, "There is no newer quick fix"
        # (2026-12-06). A new query each time asks past their copy. The zips carry their number in their name.
        # Random, not the clock: Windows' clock gave two reads in a row the same time, so the same query
        url += f"?fresh={secrets.token_hex(8)}"
    req = urllib.request.Request(url, headers={"User-Agent": f"HPC Hub/{app_version()}"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise BadFix(t("backend.core.fixTooBig"))
    return data


def from_releases(url) -> bool:
    """Only this repository's release downloads, over https."""
    return isinstance(url, str) and url.startswith(DOWNLOADS) and "/.." not in url and "\\" not in url


def offered(feed: dict, root: Path) -> dict | None:
    """The fix the feed offers, when it's for this version and newer than the one in use."""
    try:
        number = int(feed["number"])
    except (KeyError, TypeError, ValueError) as e:
        applog.note(f"quick fix: the feed names no fix number ({type(e).__name__}: {e}): none offered")
        return None
    if feed.get("base") != app_version() or not from_releases(feed.get("url")) or not feed.get("signature"):
        return None
    cur, low = current(root), floor(root, app_version())
    if cur and cur["number"] >= number or number in failed(root) or low is not None and number < low:
        return None
    return {"number": number, "notes": str(feed.get("notes", "")), "url": feed["url"],
            "signature": feed["signature"], "base": feed["base"]}


def feed_url() -> str:
    """A beta (1.2.3-beta.4) reads the beta's fixes, a release (1.2.3) the release's."""
    return FEED if "-" in app_version() else RELEASE_FEED


def check(fetch=_get) -> dict | None:
    """The newer quick fix for this version, if there is one. None when there's none (or no feed yet)."""
    root = folder()
    if root is None:
        return None
    try:
        feed = json.loads(fetch(feed_url(), 256 * 1024))
    except urllib.error.HTTPError as e:
        if e.code == 404:  # no quick fixes for this kind of version yet
            return None
        raise
    return offered(feed, root) if isinstance(feed, dict) else None


def unpack(data: bytes, into: Path) -> None:
    """The zip's ui/ and py/ into into/, which must not exist yet. Nothing outside it is ever written."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise BadFix(t("backend.core.fixNotZip")) from None
    try:
        names = [info.filename for info in fixload.entries(z)]  # the loader's and the window's rules
    except fixload.NotUsable as e:
        if e.name is None:
            raise BadFix(t("backend.core.fixTooManyFiles")) from None
        raise BadFix(t("backend.core.fixBadFile", name=e.name)) from None
    if "ui/index.html" not in names and "py/hpc_hub/__init__.py" not in names:
        raise BadFix(t("backend.core.fixEmpty"))
    tmp = into.with_name(into.name + ".part")
    shutil.rmtree(tmp, ignore_errors=True)
    z.extractall(tmp)
    tmp.rename(into)


def signed_for(data: bytes) -> tuple[str, int]:
    """The version and number a verified zip is for, from its own fix.json."""
    try:
        return fixload.signed_for(zipfile.ZipFile(io.BytesIO(data)))
    except (fixload.NotUsable, zipfile.BadZipFile):
        raise BadFix(t("backend.core.fixNoVersion")) from None


def install(fix: dict, fetch=_get, version: str = "") -> dict:
    """Download, check the signature, unpack and make it the one in use from the next start. Returns current(). With
    version: the fix for that version instead, an update about to be installed (stage)."""
    root = folder()
    if root is None:
        raise BadFix(t("backend.core.fixNotTaken"))
    if not from_releases(fix.get("url")):
        raise BadFix(t("backend.core.fixNotOurs"))
    data = fetch(fix["url"], MAX_ZIP)
    verify(data, fix["signature"])
    base, number = signed_for(data)
    if base != (version or app_version()) or number != int(fix["number"]) or base != fix.get("base"):
        raise BadFix(t("backend.core.fixOtherVersion", version=base, number=number))
    low = floor(root, base)
    if low is not None and number < low:
        raise BadFix(t("backend.core.fixOlder", number=number, floor=low))
    root.mkdir(parents=True, exist_ok=True)
    into = root / str(number)
    shutil.rmtree(into, ignore_errors=True)
    unpack(data, into)
    (into / KEPT).write_bytes(data)
    (into / (KEPT + ".sig")).write_text(fix["signature"], encoding="ascii")
    tmp = root / (CURRENT + ".part")
    tmp.write_text(json.dumps({"base": base, "number": number, "notes": fix.get("notes", "")}),
                   encoding="utf-8")
    os.replace(tmp, root / CURRENT)
    raise_floor(root, base, number)
    if version:  # for the version about to start: it tidies when it installs a fix of its own
        return {"base": base, "number": number, "notes": str(fix.get("notes", ""))}
    tidy(root)
    return current(root) or {}


def stage(version: str, fetch=_get) -> dict | None:
    """The quick fix for version, an update about to be installed, downloaded, checked and put in place for its
    first start: one update and one restart, not an update and then its quick fix after the restart (2026-11-22:
    "why sometimes I have to update multiple times to reach the latest version?"). None when that version has no
    fix yet, or this build takes none. The window checks it again at that start, like any fix."""
    root = folder()
    if root is None or not version:
        return None
    try:
        feed = json.loads(fetch(FEED if "-" in version else RELEASE_FEED, 256 * 1024))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    if not isinstance(feed, dict) or feed.get("base") != version or not from_releases(feed.get("url")) \
            or not feed.get("signature"):
        return None
    try:
        number = int(feed["number"])
    except (KeyError, TypeError, ValueError) as e:
        applog.note(f"quick fix: the feed names no fix number ({type(e).__name__}: {e}): none staged")
        return None
    if number in failed(root):
        return None
    return install({**feed, "number": number}, fetch, version=version)


def tidy(root: Path) -> None:
    """Older fixes go; the one in use stays (and the one running now, until the next start)."""
    cur = current(root)
    keep = {str(cur["number"])} if cur else set()
    now = str(running())
    for d in root.iterdir():
        if d.is_dir() and d.name not in keep and d.name != now:
            shutil.rmtree(d, ignore_errors=True)
