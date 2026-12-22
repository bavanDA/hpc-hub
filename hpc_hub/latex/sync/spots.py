"""The spots git could not settle in a file, and the file with each one settled."""

from ...core.text import t
from ..git import GitError


def blocks(text: str, size: int = 7, mine_first: bool = False) -> list[dict]:
    """The spots git could not settle in a file, with conflictStyle diff3. The top side is what came in (theirs),
    the bottom side yours: in a rebase your commit is the one replayed, when your changes come back they are the
    patch. In a merge (mine_first) it is the other way round. size: how long git's marks are. In a file with Windows
    line ends they have them too."""
    rows, out, i = text.split("\n"), [], 0
    top, bottom = ("mine", "theirs") if mine_first else ("theirs", "mine")
    while i < len(rows):
        if rows[i].startswith("<" * size):
            start, side, b = i, top, {"theirs": [], "base": [], "mine": []}
            i += 1
            while i < len(rows) and not rows[i].startswith(">" * size):
                if rows[i].startswith("|" * size):
                    side = "base"
                elif rows[i].rstrip("\r") == "=" * size or rows[i].startswith("=" * size + " "):
                    side = bottom
                else:
                    b[side].append(rows[i])
                i += 1
            out.append({**b, "line": start + 1, "end": i + 1, "before": rows[max(0, start - 2):start],
                        "after": rows[i + 1:i + 3]})
        i += 1
    return out


def resolve(text: str, picks: list[dict], size: int = 7, mine_first: bool = False) -> str:
    """Each spot replaced by what was picked for it: mine, theirs, both (yours first), or edit (its text)."""
    rows, out, i, n = text.split("\n"), [], 0, 0
    found = blocks(text, size, mine_first)
    if len(picks) != len(found):
        raise GitError(t("backend.latex.sync.pickEverySpot"))
    while i < len(rows):
        if rows[i].startswith("<" * size):
            b, p = found[n], picks[n]
            take = p.get("take")
            end = "\r" if rows[i].endswith("\r") else ""
            typed = [x.rstrip("\r") + end for x in str(p.get("text", "")).split("\n")]
            out += (b["mine"] if take == "mine" else b["theirs"] if take == "theirs"
                    else b["mine"] + b["theirs"] if take == "both" else typed)
            i, n = b["end"], n + 1
            continue
        out.append(rows[i])
        i += 1
    return "\n".join(out)
