"""Read settings dataclasses from TOML tables and write them back."""

import glob
import os
import re
import threading
from contextlib import contextmanager
from dataclasses import fields
from pathlib import Path

from .paths import runtime_dir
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
        elif isinstance(current, str) and isinstance(value, str) and _settable(value):
            setattr(obj, f.name, value)
        elif isinstance(current, list) and isinstance(value, list):  # a list of names (a server's GPUs)
            setattr(obj, f.name, [x for x in value if isinstance(x, str) and _settable(x)])


def toml_value(v) -> str:
    """v as a TOML value: true/false, a number, a list of values, or else a string."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    return toml_string(str(v))


def toml_string(s: str) -> str:
    """s as a TOML basic string. TOML allows no control character as it is, DEL (0x7f) included, which JSON's
    escaping leaves raw (a file with one can't be read at all). A lone surrogate (a JSON \\ud800, an odd byte in a
    file name) is no character, so TOML has no way to hold it: refused, never saved as another character."""
    if LONE_SURROGATE.search(s):
        raise ValueError(t("backend.core.notText", text=s.encode("utf-8", "backslashreplace").decode()))
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch in '"\\':
            out.append("\\" + ch)
        elif o < 0x20 or o == 0x7F:
            out.append(f"\\u{o:04x}")
        else:
            out.append(ch)
    return "".join(out) + '"'


LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def is_text(v: str) -> bool:
    """v holds only characters TOML can save (no lone surrogate)."""
    return not LONE_SURROGATE.search(v)


def _settable(v: str) -> bool:
    """Text a setting may take from a file: no control character (CONTROL) and nothing TOML can't save again (a
    lone surrogate, which only JSON, as in a settings backup, can hold)."""
    return not CONTROL.search(v) and is_text(v)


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
LOCK_FILE = "saving.lock"  # in the runtime folder (yours only): the same turns between HPC Hub's processes
LOCK_BESIDE = ".hpc-hub-saving.lock"  # in the saved file's folder, when the runtime folder can't be used
LOCK_WAIT = 60  # seconds a save waits for another process's before it fails
STALE = 10 * 60  # seconds after which a temporary file is a stopped save's, not one still being written
_held = threading.local()  # this thread's depth of saving(): a save inside a save already has the turn


def tmp_beside(path: Path) -> Path:
    """A file next to path to write it in first, one for each process and thread, so a save never takes another's
    half-written file or finds it gone."""
    return path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def try_lock(fd: int) -> bool:
    """Whether this open file has its lock now (one holder among all processes and threads)."""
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
    while not try_lock(fd):
        if time.monotonic() > deadline:
            raise TimeoutError(str(t("backend.core.saveWaited", path=str(path), seconds=LOCK_WAIT)))
        time.sleep(0.05)


def unlock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


def _lock_file(path: Path) -> int:
    """The lock file's descriptor: the runtime folder's, or one beside path when that folder can't be used (another
    user made /tmp/hpc-hub-<uid> first), so settings still save."""
    try:
        return os.open(runtime_dir() / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except (RuntimeError, OSError):
        beside = path.parent / LOCK_BESIDE
        fd = os.open(beside, os.O_RDWR | os.O_CREAT, 0o600)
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
    (a lock on LOCK_FILE, which stays there empty), each waiting at most LOCK_WAIT. A save inside a save, in the same
    thread, already has the turn."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with SAVING:
        depth = getattr(_held, "depth", 0)
        if depth:
            _held.depth = depth + 1
            try:
                _clear_stopped(path)
                yield
            finally:
                _held.depth = depth
            return
        fd = _lock_file(path)
        try:
            _lock(fd, path)
            _held.depth = 1
            try:
                _clear_stopped(path)
                yield
            finally:
                _held.depth = 0
                unlock(fd)
        finally:
            os.close(fd)


def write_atomic(path: Path, text: str | bytes) -> None:
    """Save text whole or not at all, byte for byte the same on every system (Windows' text mode adds \\r)."""
    raw = text if isinstance(text, bytes) else text.encode("utf-8")
    with saving(path):
        tmp = tmp_beside(path)
        try:
            with open(tmp, "wb") as f:
                f.write(raw)
                f.flush()
                # on the disk before it takes the old file's place: a power cut right after left a file of NULs
                os.fsync(f.fileno())
            tmp.replace(path)
            _sync_folder(path.parent)
        finally:
            tmp.unlink(missing_ok=True)  # one that couldn't be put in place


def _sync_folder(folder: Path) -> None:
    """The new name on the disk too. The file is saved either way, so a folder that can't do this is no error."""
    if os.name == "nt":  # Windows opens no folder
        return
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:  # quiet: a folder you can write in but not read
        return
    try:
        os.fsync(fd)
    except OSError:  # quiet: some network folders can't
        pass
    finally:
        os.close(fd)
