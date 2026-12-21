"""Read settings dataclasses from TOML tables and write them back."""

import errno
import glob
import os
import re
import threading
from contextlib import contextmanager
from dataclasses import fields
from pathlib import Path

from .text import t

# what no setting holds: the settings dialog refuses these in any text (api/methods/cluster_settings.py), and one in
# a value that ends up in a command (an #SBATCH line, an ssh option) would start another line
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def merge(obj, data: dict) -> None:
    """Copy known keys from data onto a dataclass, keeping defaults for the rest: a value of the wrong type (a
    switch written as text, "false"; a number written as true) or text with a control character in it."""
    if isinstance(data.get("hours"), int) and "minutes" not in data:  # older configs kept whole hours
        data = {**data, "minutes": data["hours"] * 60}
    for f in fields(obj):
        if f.name not in data:
            continue
        current = getattr(obj, f.name)
        value = data[f.name]
        if hasattr(current, "__dataclass_fields__") and isinstance(value, dict):
            merge(current, value)
        elif isinstance(current, bool):
            if isinstance(value, int):  # true/false, or 1/0 as written by hand; "false" is text, not a switch
                setattr(obj, f.name, bool(value))
        elif isinstance(current, int) and isinstance(value, int) and not isinstance(value, bool):
            setattr(obj, f.name, value)
        elif isinstance(current, str) and isinstance(value, str) and not CONTROL.search(value):
            setattr(obj, f.name, value)
        elif isinstance(current, list) and isinstance(value, list):  # a list of names (a server's GPUs)
            setattr(obj, f.name, [x for x in value if isinstance(x, str) and not CONTROL.search(x)])


def toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    return toml_string(str(v))


def toml_string(s: str) -> str:
    """s as a TOML basic string. TOML allows no control character as it is, DEL (0x7f) included, which JSON's
    escaping leaves raw (a file with one can't be read at all); a lone surrogate can't be written: U+FFFD."""
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch in '"\\':
            out.append("\\" + ch)
        elif o < 0x20 or o == 0x7F:
            out.append(f"\\u{o:04x}")
        elif 0xD800 <= o < 0xE000:
            out.append("\ufffd")
        else:
            out.append(ch)
    return "".join(out) + '"'


def table(out: list[str], name: str, data: dict) -> None:
    """Append [name] with its plain keys, then each nested dict as [name.key]."""
    if out and out[-1]:
        out.append("")
    out.append(f"[{name}]")
    out += [f"{k} = {toml_value(v)}" for k, v in data.items() if not isinstance(v, dict)]
    for k, v in data.items():
        if isinstance(v, dict):
            table(out, f"{name}.{k}", v)


# held while a file is written and put in place: two saves at once (the projects' sharing in the background and a
# change from the window) take turns, as Windows refuses to replace a file that another replace has open
SAVING = threading.RLock()
# in the saved file's folder, always: every HPC Hub process saving a file takes the same turn, whatever else it can
# use (a lock in the runtime folder would split them when one process can't use that folder)
LOCK_BESIDE = ".hpc-hub-saving.lock"
LOCK_WAIT = 60  # seconds a save waits for another process's before it fails
STALE = 10 * 60  # seconds after which a temporary file is a stopped save's, not one still being written
_held = threading.local()  # this thread's lock files held, by path: a save inside a save already has that turn


def tmp_beside(path: Path) -> Path:
    """A file next to path to write it in first, one for each process and thread, so a save never takes another's
    half-written file or finds it gone."""
    return path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def _try_lock(fd: int) -> bool:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:  # quiet: another process has the turn; the caller waits and says so when it gives up
            return False
        return True
    import fcntl
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:  # quiet: another process has the turn; the caller waits and says so when it gives up
        return False
    return True


def _lock(fd: int, path: Path) -> None:
    import time
    deadline = time.monotonic() + LOCK_WAIT
    while not _try_lock(fd):
        if time.monotonic() > deadline:
            raise TimeoutError(str(t("backend.core.saveWaited", path=str(path), seconds=LOCK_WAIT)))
        time.sleep(0.05)


def _unlock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


def _not_a_link(lock: Path) -> None:
    """Windows: no reparse point (a link or junction) where the lock file is: one would send the lock elsewhere."""
    if os.name == "nt":
        import stat
        try:
            attrs = os.lstat(lock).st_file_attributes
        except FileNotFoundError:
            return
        if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError(str(t("backend.core.lockNotAFile", path=str(lock))))


def _lock_file(lock: Path) -> int:
    """The lock file's descriptor, opened without following a link and only when it is a plain file of yours:
    anything else there (a link to another file, a folder, someone else's file) is refused."""
    import stat
    _not_a_link(lock)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) \
        | getattr(os, "O_NOINHERIT", 0)
    try:
        fd = os.open(lock, flags, 0o600)
    except (IsADirectoryError, PermissionError) as e:
        raise PermissionError(str(t("backend.core.lockNotAFile", path=str(lock)))) from e
    except OSError as e:  # ELOOP: a link where the lock file should be
        if e.errno != errno.ELOOP:
            raise
        raise PermissionError(str(t("backend.core.lockNotAFile", path=str(lock)))) from e
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or (os.name != "nt" and st.st_uid != os.getuid()):
        os.close(fd)
        raise PermissionError(str(t("backend.core.lockNotAFile", path=str(lock))))
    if os.name != "nt":
        os.fchmod(fd, 0o600)
    return fd


def _clear_stopped(path: Path) -> None:
    """Temporary files of path a stopped save left (a process ended halfway), and the single one older versions
    wrote (projects.tmp). Only old ones: a recent one may be a save still going on that doesn't take these turns (an
    older HPC Hub during an update, or another computer sharing the folder)."""
    import time
    old = time.time() - STALE
    for tmp in (*path.parent.glob(f".{glob.escape(path.name)}.*.tmp"), path.with_suffix(".tmp")):
        try:
            if tmp.stat().st_mtime < old:
                tmp.unlink()
        except FileNotFoundError:  # quiet: another save cleared it first
            pass


@contextmanager
def saving(path: Path):
    """Held while path is written and put in place: this process's threads and HPC Hub's other processes take turns
    for path's folder (a lock on LOCK_BESIDE there, which stays there empty), each waiting at most LOCK_WAIT. A save
    inside a save, in the same thread, already has its folder's turn, or takes that other folder's."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.parent.resolve() / LOCK_BESIDE  # the folder however it is spelled; the lock file itself never followed
    with SAVING:
        held = _held.__dict__.setdefault("locks", {})
        if lock in held:
            held[lock] += 1
            try:
                _clear_stopped(path)
                yield
            finally:
                held[lock] -= 1
            return
        fd = _lock_file(lock)
        try:
            _lock(fd, path)
            held[lock] = 1
            try:
                _clear_stopped(path)
                yield
            finally:
                del held[lock]
                _unlock(fd)
        finally:
            os.close(fd)


def write_atomic(path: Path, text: str) -> None:
    with saving(path):
        tmp = tmp_beside(path)
        try:
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)  # one that couldn't be put in place
