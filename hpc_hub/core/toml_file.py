"""Read settings dataclasses from TOML tables and write them back."""

import json
import re
from dataclasses import fields
from pathlib import Path

from .text import t


def merge(obj, data: dict) -> None:
    """Copy known keys from data onto a dataclass, keeping defaults for the rest."""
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
            setattr(obj, f.name, bool(value))
        elif isinstance(current, int) and isinstance(value, int):
            setattr(obj, f.name, value)
        elif isinstance(current, str) and isinstance(value, str):
            setattr(obj, f.name, value)
        elif isinstance(current, list) and isinstance(value, list):  # a list of names (a server's GPUs)
            setattr(obj, f.name, [x for x in value if isinstance(x, str)])


def toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    # json.dumps escapes the controls below U+0020 as TOML wants, but not DEL, which TOML 1.0 forbids raw in a
    # string (the whole file is then refused). A lone surrogate (a JSON \ud800, an odd byte in a file name) is no
    # character, so TOML has no way to hold it: refused, never saved as another character.
    s = str(v)
    if LONE_SURROGATE.search(s):
        raise ValueError(t("backend.core.notText", text=s.encode("utf-8", "backslashreplace").decode()))
    return json.dumps(s, ensure_ascii=False).replace("\x7f", "\\u007f")


LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def is_text(v: str) -> bool:
    """v holds only characters TOML can save (no lone surrogate)."""
    return not LONE_SURROGATE.search(v)


def table(out: list[str], name: str, data: dict) -> None:
    """Append [name] with its plain keys, then each nested dict as [name.key]."""
    if out and out[-1]:
        out.append("")
    out.append(f"[{name}]")
    out += [f"{k} = {toml_value(v)}" for k, v in data.items() if not isinstance(v, dict)]
    for k, v in data.items():
        if isinstance(v, dict):
            table(out, f"{name}.{k}", v)


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
