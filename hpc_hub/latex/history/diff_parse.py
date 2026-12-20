"""git diff output as files, hunks and rows."""

import re

from ..git import quoted_end, unquote

# A row: {"k": " " | "-" | "+", "o": old line or None, "n": new line or None, "t": text, "m": [[from, to], ...]
# changed words}. Rows of text that moved carry "mv" (the move's id); "same": True when the line moved unchanged;
# "src": True for a removed line shown inside the block it moved to.
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@ ?(.*)$")


def _name(p: str) -> str:
    """A name from a ---/+++ line: git ends one that holds a space with a TAB (GNU diff's way), quoted or not.
    A name that ends in a TAB of its own is quoted, so one TAB at the end is never part of it."""
    return unquote(p[:-1] if p.endswith("\t") else p)


def header_paths(rest: str) -> tuple[str, str]:
    """`diff --git a/<old> b/<new>` after "diff --git " -> (old, new), each quoted or not. An unquoted pair is
    split where both halves name the same file (git writes the same name twice unless it is a rename or copy, and
    those say their names again on rename/copy lines); otherwise at the first " b/"."""
    if rest.startswith('"'):
        end = quoted_end(rest)
        if end > 0 and rest[end:end + 1] == " ":
            a, b = unquote(rest[:end]), unquote(rest[end + 1:])
            return a.removeprefix("a/"), b.removeprefix("b/")
    if rest.endswith('"'):
        k = rest.find(' "b/')
        if k > 0:
            return rest[:k].removeprefix("a/"), unquote(rest[k + 1:]).removeprefix("b/")
    n = (len(rest) - 5) // 2
    if len(rest) % 2 == 1 and rest.startswith("a/") and rest[2 + n:5 + n] == " b/" and rest[2:2 + n] == rest[5 + n:]:
        return rest[2:2 + n], rest[5 + n:]
    a, _, b = rest.partition(" b/")
    return a.removeprefix("a/"), b


def parse_diff(text: str) -> list[dict]:
    files: list[dict] = []
    cur, hunk, o, n = None, None, 0, 0
    for line in text.split("\n"):
        if line.startswith("diff --git ") or line.startswith("diff --cc "):
            old, new = header_paths(line[11:]) if line.startswith("diff --git ") else ("", "")
            cur = {"path": new, "old_path": old, "status": "M",
                   "binary": False, "added": 0, "removed": 0, "hunks": []}
            files.append(cur)
            hunk = None
        elif cur is None:
            continue
        elif hunk is None and not line.startswith("@@"):
            if line.startswith("new file mode"):
                cur["status"] = "A"
            elif line.startswith("deleted file mode"):
                cur["status"] = "D"
            elif line.startswith("rename from "):
                cur["old_path"], cur["status"] = unquote(line[12:]), "R"
            elif line.startswith("rename to "):
                cur["path"] = unquote(line[10:])
            elif line.startswith("Binary files") or line.startswith("GIT binary patch"):
                cur["binary"] = True
            elif line.startswith("--- "):
                old = _name(line[4:])
                cur["old_path"] = old[2:] if old.startswith("a/") else cur["old_path"]
            elif line.startswith("+++ "):
                new = _name(line[4:])
                if new.startswith("b/"):
                    cur["path"] = new[2:]
        elif line.startswith("@@"):
            m = HUNK_RE.match(line)
            if m:
                o, n = int(m.group(1)), int(m.group(2))
                hunk = {"old": o, "new": n, "header": m.group(3).strip(), "rows": []}
                cur["hunks"].append(hunk)
        elif hunk is not None and line[:1] in (" ", "-", "+"):
            k, t = line[0], line[1:]
            if k == " ":
                hunk["rows"].append({"k": " ", "o": o, "n": n, "t": t, "m": []})
                o, n = o + 1, n + 1
            elif k == "-":
                hunk["rows"].append({"k": "-", "o": o, "n": None, "t": t, "m": []})
                o += 1
                cur["removed"] += 1
            else:
                hunk["rows"].append({"k": "+", "o": None, "n": n, "t": t, "m": []})
                n += 1
                cur["added"] += 1
    return files
