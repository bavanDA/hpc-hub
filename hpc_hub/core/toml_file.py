"""Read settings dataclasses from TOML tables and write them back."""

import glob
import os
import re
import threading
from contextlib import contextmanager
from dataclasses import fields
from pathlib import Path

from .paths import runtime_dir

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
SAVING = threading.Lock()
LOCK_FILE = "saving.lock"  # in the runtime folder (yours only): the same turns between HPC Hub's processes
LOCK_WAIT = 60  # seconds a save waits for another process's before it fails


def tmp_beside(path: Path) -> Path:
    """A file next to path to write it in first, one for each process and thread, so a save never takes another's
    half-written file or finds it gone."""
    return path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def _lock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        import time
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_EX)


def _unlock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def saving(path: Path):
    """Held while path is written and put in place: this process's threads and HPC Hub's other processes take turns
    (a lock on LOCK_FILE, which stays there empty). Every temporary file of path still there is then a stopped save's (a
    process ended halfway), so it goes; so does the single one older versions wrote (projects.tmp)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with SAVING:
        fd = os.open(runtime_dir() / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            _lock(fd)
            try:
                for old in (*path.parent.glob(f".{glob.escape(path.name)}.*.tmp"), path.with_suffix(".tmp")):
                    old.unlink(missing_ok=True)
                yield
            finally:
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
