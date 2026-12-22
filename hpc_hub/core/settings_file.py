"""HPC Hub's settings files on this computer (clusters.toml, app.toml, projects.toml): one that can't be read never
stops the app. The damaged file is kept beside it as <name>.damaged, the settings go back to the last good copy
(<name>.last-good, written with every save) or to the defaults, and you are told (notices). A save
never writes over a damaged file before it is kept."""

import os
import shutil
import threading
import tomllib
from collections.abc import Callable
from pathlib import Path

from . import applog
from .text import Text, t
from .toml_file import saving, write_atomic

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


def _parse(raw: bytes, top: str, kind: type):
    """The file's table (or list) named top; ValueError when the file isn't one HPC Hub can read."""
    try:
        found = tomllib.loads(raw.decode("utf-8")).get(top, kind())
    except RecursionError as e:
        raise ValueError("nested too deep") from e
    if not isinstance(found, kind):
        raise ValueError(f"{top} isn't a {kind.__name__}")
    return found


def read(path: Path, top: str, kind: type = dict):
    """The table (or list) named top in path; empty when there is no file."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:  # quiet: nothing saved yet
        return kind()
    except OSError as e:  # it may be fine again next time, so it stays where it is
        _say(t("backend.settingsFile.cantRead", file=str(path), error=str(e.strerror or e)))
        return _good(path, top, kind)[1]
    try:
        found = _parse(raw, top, kind)
    except ValueError as e:
        applog.note(f"settings: {path} is damaged: {type(e).__name__}: {e}")
        return _recover(path, top, kind)
    if path not in _copied:
        _copied.add(path)
        _keep_good(path, raw)
    return found


def _good(path: Path, top: str, kind: type) -> tuple[bytes | None, object]:
    """The last good copy and what it holds; (None, empty) when there is none that can be read."""
    try:
        raw = good_copy(path).read_bytes()
        return raw, _parse(raw, top, kind)
    except FileNotFoundError:  # quiet: never saved by a version that keeps one
        pass
    except (OSError, ValueError) as e:
        applog.note(f"settings: {good_copy(path)} can't be used: {type(e).__name__}: {e}")
    return None, kind()


def _keep_good(path: Path, raw: bytes) -> None:
    good = good_copy(path)
    try:
        if not good.is_file() or good.read_bytes() != raw:
            write_atomic(good, raw.decode("utf-8"))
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
                return _parse(path.read_bytes(), top, kind)  # another HPC Hub process has set it right meanwhile
            except FileNotFoundError:  # quiet: it had no good copy to go back to, and said so
                return found
            except ValueError:  # quiet: still damaged; said below
                pass
            kept = _keep_damaged(path)
            if raw is None:
                path.unlink()
            else:
                write_atomic(path, raw.decode("utf-8"))
    except OSError as e:  # a full disk, a folder you can't write in: start all the same, and leave the file alone
        applog.note(f"settings: {path} couldn't be set right: {type(e).__name__}: {e}")
        _say(t("backend.settingsFile.leftDamaged" if raw is None else "backend.settingsFile.leftDamagedGood",
               file=str(path)))
        return found
    _say(t("backend.settingsFile.defaults" if raw is None else "backend.settingsFile.restored",
           file=path.name, kept=str(kept)))
    return found


def write(path: Path, text: str, top: str, kind: type = dict) -> None:
    """Save text as path, and as its last good copy. A file there that can't be read is kept first; when that fails,
    nothing is written (OSError)."""
    raw = text.encode("utf-8")
    with saving(path):
        try:
            _parse(path.read_bytes(), top, kind)
        except FileNotFoundError:  # quiet: the first save
            pass
        except ValueError:
            kept = _keep_damaged(path)
            applog.note(f"settings: {path} was damaged; it is kept as {kept.name}")
        write_atomic(path, text)
        _copied.add(path)
        _keep_good(path, raw)
