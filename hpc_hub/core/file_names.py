"""File names as the cluster has them. A name there is bytes, most often UTF-8. Bytes that aren't (résumé.txt from an
old Windows archive) are kept in Python's text as surrogates (os.fsdecode does the same), so the name goes back to the
cluster as it is instead of as another one that isn't there."""

import base64
import json
import re
import shlex
import sys

WINDOWS = sys.platform == "win32"
BAD_IN_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')  # not allowed in a file name on Windows, or a folder step
WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def text(raw: bytes) -> str:
    return raw.decode("utf-8", "surrogateescape")


def raw(name: str) -> bytes:
    return name.encode("utf-8", "surrogateescape")


def unpack(sent: str) -> str:
    """What a command piped through base64: names in a command's own answer lose the bytes that aren't UTF-8."""
    return text(base64.b64decode(sent))


# control characters, and those that turn the direction of the text after them
UNSEEN = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]")


def shown_name(name: str) -> str:
    """A file's name for a message: as it is, or, when it holds a control or direction character, quoted with that
    character escaped (a\\nb), so it can't read as another name."""
    if not UNSEEN.search(name):
        return name
    return UNSEEN.sub(lambda m: f"\\u{ord(m[0]):04x}", json.dumps(name, ensure_ascii=False))


def quote(path: str) -> str:
    """shlex.quote for the cluster's bash, also for a name that isn't UTF-8: its bytes as $'...\\xe9...', since a
    command goes there as UTF-8."""
    if not re.search("[\udc80-\udcff]", path):
        return shlex.quote(path)
    return "$'" + "".join(f"\\x{ord(c) - 0xdc00:02x}" if "\udc80" <= c <= "\udcff"
                          else f"\\x{ord(c):02x}" if c < " " or c in "\\'\x7f" else c for c in path) + "'"


def own_name(name: str, windows: bool | None = None) -> str:
    """A file's name on the cluster as its name here, "" when it can't be one. On Windows a backslash, a colon or a
    device name in it would make the name a path out of the folder ("..\\..\\Startup\\x.bat", "C:x.bat"): anyone who
    can name a file in a shared folder chooses it, so there they become "_" (as files_local.safe_name does). Elsewhere a
    name from the cluster has no "/" and stays as it is (run_12:30.log), but never "." or ".."."""
    if WINDOWS if windows is None else windows:
        name = BAD_IN_NAME.sub("_", name).rstrip(". ")  # Windows cuts dots and spaces at the end itself
        if name.split(".")[0].upper() in WINDOWS_DEVICES:
            name = "_" + name
        return "" if name.strip(". ") == "" else name
    return "" if name in ("", ".", "..") or "/" in name or "\0" in name else name


def here(name: str) -> str:
    """own_name, and on Windows and macOS, whose names are always text, � for bytes that aren't UTF-8."""
    if sys.platform in ("win32", "darwin"):
        name = raw(name).decode("utf-8", "replace")
    return own_name(name)
