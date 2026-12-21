"""Read settings dataclasses from TOML tables and write them back."""

import os
import re
import threading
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
SAVING = threading.Lock()


def tmp_beside(path: Path) -> Path:
    """A file next to path to write it in first, one for each process and thread, so a save never takes another's
    half-written file or finds it gone."""
    return path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_beside(path)
    with SAVING:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
