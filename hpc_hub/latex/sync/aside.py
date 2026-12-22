"""Your changes not committed yet, around a pull: put aside before it, back in the files after it. A saved version
holds all of them first, and nothing written since is written over: a file that can't take its change stays as it is,
and the change stays in the saved version."""

from ...core.ssh import SshMaster
from ...core.text import t
from ..files_now import HEAD
from ..git import GitError
from ..git_shell import feed
from .record import ASIDE, ORIG

# The names git may write that it doesn't have now: files that are new in what comes in, files your own commits had
# for a while, and files you took out of git or replaced by a folder. $1: the commit you are on, $2: what comes in
COMING = r"""
{ git diff -z --no-renames --name-only --diff-filter=A "$1" "$2" &&
  git log -z -m --format= --no-renames --name-only --diff-filter=D "$2..$1" &&
  git diff -z --no-renames --name-only --diff-filter=DT "$1"
} > "$tmp/cand" && trees || exit 1
"""

# Args: the commit you are on, the ref with what comes in, the version's name, your branch
PUT = HEAD + COMING + r"""
if [ "$mine" = "$(git rev-parse "$1^{tree}")" ]; then printf 'clean\0'; exit 0; fi
# text only staged, in no file (staged, then changed again or deleted): a version of its own
if [ -n "$({ git diff-index -z --cached --no-renames --name-only "$1"; git diff-files -z --no-renames --name-only
    } | sort -z | uniq -zd | tr '\0' '\n')" ] && staged=$(git write-tree 2> /dev/null); then
  keep "$staged" "$3 (staged)" "$4" "$1" || exit 1
fi
keep "$all" "$3" "$4" "$1" || exit 1
aside=$(git commit-tree "$mine" -p "$1" -m "Put aside") &&
  git update-ref ORIG "$1" && git update-ref ASIDE "$aside" || exit 1
printf 'put\0%s\0%s\0' "$aside" "$(git diff -z --no-renames --name-only "$1" "$aside" | tr -dc '\0' | wc -c)"
""".replace("ORIG", ORIG).replace("ASIDE", ASIDE)

# The files as the last commit has them, if they still are what was put aside. Args: the commit you are on, the ref
# with what comes in, what was put aside
CLEAR = HEAD + COMING + r"""
[ "$mine" = "$(git rev-parse "$3^{tree}")" ] || { printf 'changed\0'; exit 0; }
git reset -q  # unstaged first: a file only staged stays, as a new file
clear_way && git reset -q --hard || exit 1
printf 'clear\0'
"""

LIST = HEAD + r"""
unlock
git reset -q
git diff-tree -r -z --no-renames --no-abbrev "$1" "$2" || exit 1
printf '\0'
git diff-tree -r -z --no-renames --no-abbrev "$1" HEAD || exit 1
printf '\0'
git diff-tree -r -z -M --name-status --diff-filter=R "$1" HEAD || exit 1
"""

WRITE = r"""
# one MODE BLOB FILE: an index with only that file as git has it ("" for none)
one() {
  rm -f -- "$tmp/one"
  [ -z "$2" ] || GIT_INDEX_FILE=$tmp/one git update-index --add --cacheinfo "$1" "$2" "$3"
}
# as_one FILE: it is on the disk what that index says
as_one() {
  if [ -f "$tmp/one" ]; then
    GIT_INDEX_FILE=$tmp/one git update-index -q --refresh > /dev/null 2>&1
    GIT_INDEX_FILE=$tmp/one lit diff-files --quiet -- "$1"
  else ! exists "$1"; fi
}
# put_one FILE: make it so
put_one() {
  if [ -f "$tmp/one" ]; then GIT_INDEX_FILE=$tmp/one git checkout-index -q -f -- "$1"
  else rm -f -- "$1" && up_empty "$1"; fi && as_one "$1"
}
"""

# Bring changes back, one at a time: KIND FILE, its mode and blob now ("" for none), then what it should become (its
# mode and blob), or for KIND merge the mode, the blob you both started from and yours. Said for each: FILE, how it
# went. ok: it is in the file; spots: so are both sides of what clashes; whole: not lines of text; kept: the file was
# left as it is. With $1 "plain" no file gets a spot.
BRING = HEAD + WRITE + r"""
git update-index -q --refresh > /dev/null 2>&1
while IFS= read -r -d '' kind <&3; do
  for v in p tm tb m b yours; do IFS= read -r -d '' "$v" <&3 || exit 1; done
  how=ok
  if [ "$kind" = merge ]; then
    how=whole
    case $(lit check-attr merge -- "$p") in *": unset") ;; *)
      git cat-file blob "$tb" > "$tmp/t" && git cat-file blob "$yours" > "$tmp/m" || exit 1
      if [ -n "$b" ]; then git cat-file blob "$b" > "$tmp/b" || exit 1; else : > "$tmp/b"; fi
      git merge-file -p --diff3 -L "came in" -L before -L yours "$tmp/t" "$tmp/b" "$tmp/m" > "$tmp/out" 2> /dev/null
      c=$?
      if [ "$c" = 0 ]; then how=ok; elif [ "$c" -lt 128 ]; then how=spots; fi
      [ "$how" = whole ] || b=$(git hash-object -w --stdin < "$tmp/out") || exit 1 ;;
    esac
    [ "$how" = ok ] || [ "$1" != plain ] || how=kept
  fi
  if [ "$how" = ok ] || [ "$how" = spots ]; then
    if [ -n "$tb" ]; then lit diff-files --quiet -- "$p" && exists "$p"
    else [ -z "$(inway "$p" | tr -d '\0')" ] && ! exists "$p"; fi
    as_was=$?
    one "$m" "$b" "$p" || exit 1
    if [ "$as_was" = 0 ]; then put_one "$p" || { echo "$p could not be written" >&2; exit 1; }
    elif ! as_one "$p"; then how=kept; fi
  fi
  printf '%s\0%s\0' "$p" "$how"
done
"""

# Everything back as it was before the pull. What was written since is kept as a version first. Args: the commit you
# were on, your branch, what was put aside ("" for none), the tree of the files when it paused ("" if it didn't)
UNDO = HEAD + r"""
unlock
git diff -z --no-renames --name-only --diff-filter=A HEAD "$1" > "$tmp/cand" && trees || exit 1
kept= put=
if [ -n "$3" ]; then put=$(git rev-parse "$3^{tree}") || exit 1; fi
if [ "$mine" != "$put" ] && { [ -s "$tmp/way" ] || { [ "$now" != "$put" ] && [ "$now" != "$4" ] &&
    [ "$now" != "$(git rev-parse "HEAD^{tree}")" ]; }; }; then
  keep "$all" "Before stopping" "$2" "$1" || exit 1
fi
if [ -d "$gd/rebase-merge" ] || [ -d "$gd/rebase-apply" ]; then
  git rebase --abort > /dev/null 2>&1 || git rebase --quit > /dev/null 2>&1
fi
[ -z "$2" ] || [ "$(git symbolic-ref -q HEAD)" = "refs/heads/$2" ] || git symbolic-ref HEAD "refs/heads/$2" || exit 1
clear_way && git reset -q --hard "$1" || exit 1
printf 'undone\0%s\0' "$kept"
"""

# Stop once the pull is done: the files with a spot (the names given) as they came in, what was written since kept as
# a version first. Args: your branch, the tree of the files when it paused
LEAVE = HEAD + r"""
unlock
: > "$tmp/cand"
trees || exit 1
kept=
if [ "$now" != "$2" ]; then keep "$all" "Before stopping" "$1" "$(git rev-parse HEAD)" || exit 1; fi
[ ! -s "$tmp/in" ] || xargs -0 git --literal-pathspecs checkout -q HEAD -- < "$tmp/in" || exit 1
printf 'left\0%s\0' "$kept"
"""

TREE = HEAD + r"""
: > "$tmp/cand"
trees && printf '%s\0' "$now"
"""

# One file as one side has it: FILE MODE BLOB ("" for none), with $1 "git" also in git's index (a pull's clash). Then
# the other side's MODE BLOB and your branch: a file that is neither (you wrote in it since) is kept as a version.
SETTLE = HEAD + WRITE + r"""
one "$5" "$6" "$2" || exit 1
if exists "$2" && ! as_one "$2"; then
  one "$3" "$4" "$2" || exit 1
  if ! as_one "$2"; then
    printf '%s\0' "$2" > "$tmp/cand" && trees && keep "$all" "Before settling" "$7" "$(git rev-parse HEAD)" || exit 1
  fi
fi
one "$3" "$4" "$2" && put_one "$2" || exit 1
if [ "$1" = git ]; then
  git update-index --force-remove -- "$2" || exit 1
  [ -z "$4" ] || git update-index --add --cacheinfo "$3" "$4" "$2" || exit 1
fi
"""

# For each blob given: "binary" or "text", its size, and the start of a text
PEEK = HEAD + r"""
while IFS= read -r -d '' b <&3; do
  git cat-file blob "$b" > "$tmp/b" || exit 1
  what=binary
  [ "$(head -c 8000 "$tmp/b" | tr -d '\0' | wc -c)" != "$(head -c 8000 "$tmp/b" | wc -c)" ] || what=text
  printf '%s\0%s\0' "$what" "$(wc -c < "$tmp/b")"
  [ "$what" = binary ] || head -c 20000 "$tmp/b" | tr -d '\0'
  printf '\0'
done
"""

LINK, REPOSITORY = "120000", "160000"
Entry = tuple[str, str] | None  # a file in a commit: its mode and blob


def said(out: list[str]) -> list[str]:
    """What a script answered; the error for a lock another git holds, or for too much in the way."""
    if out and out[0] == "busy":
        raise GitError(t("backend.latex.sync.gitBusy"))
    if out and out[0] == "big":
        raise GitError(t("backend.latex.sync.inTheWay", file=out[1]))
    return out


def put(ssh: SshMaster, st: dict) -> int:
    """Keep the changes as a saved version and in st["aside"]; no file is touched yet. How many there are."""
    st.update(aside="", changes=0)
    out = said(feed(ssh, PUT, [st["root"], st["orig"], st["up"], st["version"], st["branch"]]))
    if out[0] == "clean":
        return 0
    st.update(aside=out[1], changes=int(out[2]))
    return st["changes"]


def clear(ssh: SshMaster, st: dict) -> bool:
    """Take the changes put aside out of the files; False when the files changed since."""
    return said(feed(ssh, CLEAR, [st["root"], st["orig"], st["up"], st["aside"]]))[0] == "clear"


def tree(ssh: SshMaster, st: dict) -> str:
    return feed(ssh, TREE, [st["root"]])[0]


def _raw(fields: list[str]) -> dict[str, tuple[Entry, Entry]]:
    """git diff-tree -z -> {file: (before, after)}."""
    out = {}
    for head, path in zip(fields[::2], fields[1::2], strict=True):
        old, new, was, now, _ = head[1:].split(" ")
        out[path] = ((old, was) if was.strip("0") else None, (new, now) if now.strip("0") else None)
    return out


def bring(ssh: SshMaster, st: dict, plain: bool = False) -> dict:
    """Your changes back in the files, on top of what came in. {files: the ones with spots to settle, whole: [{path,
    mine, theirs}] to settle as a whole (deleted on one side, or not text), kept: the ones that stay in the saved
    version only}. It can run again after it was cut off. plain: nothing is left to settle, it is kept instead."""
    got = said(feed(ssh, LIST, [st["root"], st["orig"], st["aside"]]))
    first = got.index("")
    second = got.index("", first + 1)
    mine, came, moved = _raw(got[:first]), _raw(got[first + 1:second]), got[second + 1:]
    renamed = dict(zip(moved[1::3], moved[2::3], strict=True))
    todo: list[list[str]] = []
    whole: list[dict] = []
    sides: dict[str, dict] = {}
    for path, (base, yours) in mine.items():
        theirs = came[path][1] if path in came else base
        if REPOSITORY in [e[0] for e in (base, yours, theirs) if e] or theirs == yours:
            continue  # a repository inside this one isn't touched by a pull; the same change on both sides is in
        if theirs == base:
            todo.append(["set", path, *(theirs or ("", "")), *(yours or ("", "")), ""])
            continue
        at = path
        if theirs is None and path in renamed and renamed[path] not in mine:
            at = renamed[path]  # they gave the file another name: your change goes there
            theirs = came[at][1]
        sides[at] = {"path": at, "mine": yours, "theirs": theirs}
        if yours is None or theirs is None or LINK in (yours[0], theirs[0]):
            whole.append(sides[at])
            continue
        mode = yours[0] if base and yours[0] != base[0] else theirs[0]
        if yours[1] == theirs[1] or (base and yours[1] == base[1]):
            todo.append(["set", at, *theirs, mode, theirs[1], ""])
        elif base and theirs[1] == base[1]:
            todo.append(["set", at, *theirs, mode, yours[1], ""])
        else:
            todo.append(["merge", at, *theirs, mode, base[1] if base else "", yours[1]])
    files, kept = [], []
    todo.sort(key=lambda x: x[4] != "")  # the deleted ones first: a file may take the place of their folder
    out = feed(ssh, BRING, [st["root"], "plain" if plain else ""], [f for x in todo for f in x], timeout=900) \
        if todo else []
    for path, how in zip(out[::2], out[1::2], strict=True):
        if how == "whole":
            whole.append(sides[path])
        elif how != "ok":
            (files if how == "spots" else kept).append(path)
    if plain:
        whole, kept = [], kept + [w["path"] for w in whole]
    return {"files": files, "whole": whole, "kept": kept}


def undo(ssh: SshMaster, st: dict) -> dict:
    """Your commits and your changes as they were. {written: the version with what was written since, or "";
    kept: files whose change is only in the saved version}."""
    out = said(feed(ssh, UNDO, [st["root"], st["orig"], st.get("branch", ""), st["aside"], st.get("left", "")]))
    return {"written": out[1], "kept": bring(ssh, st, plain=True)["kept"] if st["aside"] else []}


def leave(ssh: SshMaster, st: dict) -> str:
    """The files with spots as they came in; the version with what was written since the pause, or ""."""
    return said(feed(ssh, LEAVE, [st["root"], st["branch"], st.get("left", "")], st.get("files", [])))[1]


def settle(ssh: SshMaster, st: dict, path: str, side: Entry, other: Entry, staged: bool) -> None:
    feed(ssh, SETTLE, [st["root"], "git" if staged else "", path, *(side or ("", "")), *(other or ("", "")),
                       st["branch"]])


def peek(ssh: SshMaster, root: str, sides: list[Entry]) -> list[dict]:
    """Each side for the app: {is: text, binary, link or deleted; size; lines}."""
    blobs = [e[1] for e in sides if e]
    got = iter(feed(ssh, PEEK, [root], blobs) if blobs else [])
    out = []
    for e in sides:
        if e is None:
            out.append({"is": "deleted", "size": 0, "lines": []})
            continue
        what, size, text = next(got), next(got), next(got)
        text = text.encode("utf-8", "surrogateescape").decode("utf-8", "replace").removesuffix("\n")
        out.append({"is": "link" if e[0] == LINK else what, "size": int(size),
                    "lines": text.split("\n")[:200] if what == "text" else []})
    return out
