"""What the backend says to you comes from the same file as the app's words, hpc_hub/locales/en.json, by key, so
another language later means translating that one file (2026-12-02, owner: "so you should do same to that as well").

    raise VpnError(t("backend.vpn.rejectedPassword"))
    raise VpnError(t("backend.vpn.loginFailed", reason=line))      {reason} in the text is filled in
    tn("backend.files.copied", n)                                    { "one": "{n} file copied", "other": ... }

A Text is the English sentence (a str: logs, tests and the old GTK app see plain English) that also knows its key
and values. Sent to the app (api/server.py), each Text becomes {"$t": key, "v": values, "en": English}, and the
app's rpc.ts puts it into the language the app is in. A Text glued into another string ("x: " + text, an f-string)
is plain English from then on: put it in as a value instead, t("backend.x", error=text).

Only words people see go through t(): errors, a card's line, a notice. Log lines and what goes to a cluster stay
plain."""

import errno
import json
import re
from functools import cache
from pathlib import Path

FILE = Path(__file__).resolve().parents[1] / "locales" / "en.json"


@cache
def _english() -> dict:
    return json.loads(FILE.read_text(encoding="utf-8"))


def lookup(key: str) -> str | dict | None:
    at: object = _english()
    for part in key.split("."):
        if not isinstance(at, dict):
            return None
        at = at.get(part)
    return at if isinstance(at, (str, dict)) else None


SLOT = re.compile(r"\{(\w+)\}")


def _fill(text: str, values: dict) -> str:
    """Each {name} slot of the text filled in one pass, as the app's i18n fill does: a value that holds another
    slot's name ("~/notes/{error}.md") is put in as it is, never filled again."""
    return SLOT.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)


class Text(str):
    """An English sentence for people, with its key and values (see the module's notes)."""

    key: str
    values: dict
    n: int | None

    def __new__(cls, key: str, values: dict, n: int | None = None):
        found = lookup(key)
        if n is not None:
            found = found.get("one" if n == 1 else "other") if isinstance(found, dict) else None
            values = {"n": n, **values}
        if not isinstance(found, str):
            raise KeyError(f"no text {key!r} in {FILE.name}")
        self = super().__new__(cls, _fill(found, values))
        self.key, self.values, self.n = key, values, n
        return self

    def __reduce__(self):  # copies and pickles keep the key
        return (_remake, (self.key, self.values, self.n))

    def wire(self) -> dict:
        out: dict = {"$t": self.key, "en": str(self)}
        if self.values:
            out["v"] = {k: wire(v) for k, v in self.values.items() if k != "n" or self.n is None}
        if self.n is not None:
            out["n"] = self.n
        return out


def _remake(key: str, values: dict, n: int | None) -> Text:
    return Text(key, {k: v for k, v in values.items() if k != "n" or n is None}, n)


def t(key: str, **values) -> Text:
    """The text for key, with {name} filled in from values."""
    return Text(key, values)


def tn(key: str, n: int, **values) -> Text:
    """The text for key in the form n needs ("1 file", "3 files"); {n} is n."""
    return Text(key, values, n)


def disk_full(error: BaseException) -> bool:
    """This computer's disk is full, or your quota on it is used up."""
    return isinstance(error, OSError) and error.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}


def message(error: BaseException) -> str:
    """What an error says: its Text when it was raised with one (so the app can translate it), else its words."""
    if len(error.args) == 1 and isinstance(error.args[0], Text):
        return error.args[0]
    if disk_full(error):  # "[Errno 28] No space left on device" doesn't say whose, or what to do
        return t("backend.core.diskFull")
    return str(error) or type(error).__name__


def _has(o) -> bool:
    # seen: a structure that holds itself went round for ever, growing, on every answer sent (2026-12-06). json
    # then refuses it with "Circular reference detected", which goes to the window as the error
    todo, seen = [o], set()
    while todo:
        x = todo.pop()
        kind = type(x)
        if kind in (dict, list, tuple):
            if id(x) in seen:
                continue
            seen.add(id(x))
        if kind is dict:
            todo.extend(x.values())
        elif kind is list or kind is tuple:
            todo.extend(x)
        elif kind is Text:
            return True
    return False


def _swap(o):
    kind = type(o)
    if kind is Text:
        return o.wire()
    if kind is dict:
        return {k: _swap(v) for k, v in o.items()}
    if kind is list or kind is tuple:
        return [_swap(v) for v in o]
    return o


def wire(o):
    """o for the app: each Text in it as {"$t", "v", "n", "en"}. Most messages have none, and are given back as
    they are, untouched (one look, no copy)."""
    return _swap(o) if _has(o) else o
