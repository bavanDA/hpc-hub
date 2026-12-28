"""HPC Hub's settings files on this computer (clusters.toml, app.toml, projects.toml). What a file can be:

- missing: nothing saved yet, so the defaults;
- damaged, an empty one too (what a full disk or a crash leaves): it never stops the app. It is kept beside the new
  one as <name>.damaged, the settings go back to the last good copy (<name>.last-good, written with every save) or
  to the defaults, and you are told (notices). A save never writes over it before it is kept;
- not readable just now: Unreadable. Nobody knows what is in it, so nothing is used in its place, or the next save
  would write that over it;
- good: only such a file replaces the last good copy."""

import os
import shutil
import threading
import tomllib
from collections.abc import Callable
from pathlib import Path

from . import applog
from .text import Text, t
from .toml_file import saving, write_atomic

HEADER = "# HPC Hub"  # older versions saved a project list with no project in it as only this line


class Unreadable(OSError):
    """A settings file that is there and can't be read now: whoever asked stops, and the file stays as it is."""


ON_NOTICE: list[Callable[[], None]] = []  # told when there is a new notice (the hub tells the window)
_notices: list[Text] = []
_said: set[str] = set()  # each said once: a file that can't be set right is read many times
_copied: set[Path] = set()  # files whose last good copy this run has looked at
_lock = threading.Lock()


def good_copy(path: Path) -> Path:
    return path.with_name(path.name + ".last-good")


def notices() -> list[Text]:
    """What to tell you about your settings files, until seen()."""
    with _lock:
        return list(_notices)


def seen() -> None:
    with _lock:
        _notices.clear()


def _say(line: Text) -> None:
    with _lock:
        if line in _said:
            return
        _said.add(line)
        _notices.append(line)
    applog.note(f"settings: {line}")
    for told in ON_NOTICE:
        told()


def _bytes(path: Path) -> bytes:
    """What is in path. FileNotFoundError when there is none, Unreadable when it can't be read."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        raise
    except OSError as e:
        applog.note(f"settings: {path} can't be read: {type(e).__name__}: {e}")
        raise Unreadable(t("backend.settingsFile.cantRead", file=str(path), error=str(e.strerror or e))) from e


def _parse(raw: bytes, top: str, kind: type):
    """The file's table (or list) named top; ValueError when the file isn't one HPC Hub wrote or can read."""
    text = raw.decode("utf-8")
    try:
        data = tomllib.loads(text)
    except RecursionError as e:
        raise ValueError("nested too deep") from e
    if not data and kind is list and text.startswith(HEADER):
        return kind()
    if top not in data:
        raise ValueError(f"no {top} in it")
    found = data[top]
    if not isinstance(found, kind):
        raise ValueError(f"{top} isn't a {kind.__name__}")
    return found


def read(path: Path, top: str, kind: type = dict):
    """The table (or list) named top in path; empty when there is no file. Unreadable: see above."""
    try:
        raw = _bytes(path)
    except FileNotFoundError:  # quiet: nothing saved yet
        return kind()
    try:
        found = _parse(raw, top, kind)
    except ValueError as e:
        applog.note(f"settings: {path} is damaged: {type(e).__name__}: {e}")
        return _recover(path, top, kind)
    if path not in _copied:
        _copied.add(path)
        if found or not good_copy(path).exists():  # one with nothing in it says less than the copy there is
            _keep_good(path, raw)
    return found


def _good(path: Path, top: str, kind: type) -> tuple[bytes | None, object]:
    """The last good copy and what it holds; (None, empty) when there is none, or it is damaged too."""
    try:
        raw = _bytes(good_copy(path))
        return raw, _parse(raw, top, kind)
    except FileNotFoundError:  # quiet: never saved by a version that keeps one
        pass
    except ValueError as e:
        applog.note(f"settings: {good_copy(path)} can't be used: {type(e).__name__}: {e}")
    return None, kind()


def _keep_good(path: Path, raw: bytes) -> None:
    good = good_copy(path)
    try:
        if not good.is_file() or good.read_bytes() != raw:
            write_atomic(good, raw)
    except OSError as e:  # the settings themselves are saved: only the spare copy is old
        applog.note(f"settings: {good} couldn't be written: {type(e).__name__}: {e}")


def _keep_damaged(path: Path) -> Path:
    """A copy of path beside it (<name>.damaged, .damaged-2, ...; one that is the same already is used again).
    OSError when it can't be made: then path stays as it is."""
    raw, n = path.read_bytes(), 1
    kept = path.with_name(f"{path.name}.damaged")
    while kept.exists() or kept.is_symlink():
        if kept.is_file() and kept.read_bytes() == raw:
            return kept
        n += 1
        kept = path.with_name(f"{path.name}.damaged-{n}")
    try:
        shutil.copy2(path, kept)
        with open(kept, "rb+") as f:
            os.fsync(f.fileno())
    except OSError:
        kept.unlink(missing_ok=True)  # half a copy is none
        raise
    return kept


def _recover(path: Path, top: str, kind: type):
    raw, found = _good(path, top, kind)
    try:
        with saving(path):
            try:
                return _parse(_bytes(path), top, kind)  # another HPC Hub process has set it right meanwhile
            except FileNotFoundError:  # quiet: it had no good copy to go back to, and said so
                return found
            except ValueError:  # quiet: still damaged; said below
                pass
            kept = _keep_damaged(path)
            if raw is None:
                path.unlink()
            else:
                write_atomic(path, raw)
    except Unreadable:
        raise
    except OSError as e:  # a full disk, a folder you can't write in: start all the same, and leave the file alone
        applog.note(f"settings: {path} couldn't be set right: {type(e).__name__}: {e}")
        _say(t("backend.settingsFile.leftDamaged" if raw is None else "backend.settingsFile.leftDamagedGood",
               file=str(path)))
        return found
    _say(t("backend.settingsFile.defaults" if raw is None else "backend.settingsFile.restored",
           file=path.name, kept=str(kept)))
    return found


def write(path: Path, text: str, top: str, kind: type = dict) -> None:
    """Save text as path, and as its last good copy. A damaged file there is kept first; when that fails, or the file
    can't be read, nothing is written (OSError)."""
    raw = text.encode("utf-8")
    with saving(path):
        try:
            _parse(_bytes(path), top, kind)
        except FileNotFoundError:  # quiet: the first save
            pass
        except ValueError:
            kept = _keep_damaged(path)
            applog.note(f"settings: {path} was damaged; it is kept as {kept.name}")
        write_atomic(path, raw)
        _copied.add(path)
        _keep_good(path, raw)
