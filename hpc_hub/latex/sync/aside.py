"""Your changes not committed yet, around a pull: put aside before it, back in the files after it. A saved version
holds all of them first, and nothing written since is written over: a file that can't take its change stays as it is,
and the change stays in the saved version."""

import hashlib
import re
from collections.abc import Callable

from ...core.ssh import SshMaster
from ...core.text import t
from ...files.remote_fs import REPLACE_SH
from ..files_now import HEAD, said
from ..git import GitError
from ..git_shell import EMPTY_TREE, feed
from .record import ASIDE, ORIG

BY = "pull (HPC Hub)"  # who moved a branch, in git's own log of it: what the app did is told from what you did

# stands COMMIT BRANCH IN AT: how git stands next to what the sync made of it, in $is, and the branch's last commit in
# $tip. COMMIT: the one the branch was on when the sync began; IN: the one that came in; AT: where the sync's last
# rebase left HEAD, since git before 2.26 names every rebase alike in its log ("" when not known).
# ours: on the branch, and only the sync moved it; rebase: in the sync's own rebase or merge; added: as either of
# them, with commits the sync didn't make; other: another branch, or another rebase or merge. Only from the first two
# can the branch go back to COMMIT without losing a commit.
STANDS = r"""
export GIT_REFLOG_ACTION="BY"
by_us() { case $(git log -g -1 --format=%gs "$1" -- 2> /dev/null) in "BY"*) ;; *) return 1 ;; esac; }
stands() {
  is=other ref=refs/heads/$2 going=
  tip=$(git rev-parse -q --verify "$ref") || return 0
  kept_tip=
  if [ "$tip" = "$1" ] || [ "$tip" = "$4" ] ||
      { by_us "$ref" && [ "$(git rev-parse -q --verify "$ref@{1}")" = "$1" ]; } ||
      # nothing in that log any more: what came in is on the remote, so no commit of yours is lost with it
      { [ "$tip" = "$3" ] && [ -z "$(git log -g -1 --format=%H "$ref" -- 2> /dev/null)" ]; }; then
    kept_tip=yes
  fi
  on=$(git symbolic-ref -q HEAD)
  head=$(git rev-parse -q --verify HEAD)
  for d in "$gd/rebase-merge" "$gd/rebase-apply"; do [ ! -d "$d" ] || going=$d; done
  if [ -n "$going" ]; then
    if [ -s "$going/head-name" ]; then  # not there yet when git was killed as it began
      [ "$(cat "$going/head-name")" = "$ref" ] || return 0
      [ ! -s "$going/orig-head" ] || [ "$(cat "$going/orig-head")" = "$1" ] || return 0
      [ -z "$3" ] || [ ! -s "$going/onto" ] || [ "$(cat "$going/onto")" = "$3" ] || return 0
    fi
    is=added
    if [ -n "$kept_tip" ] && { [ "$on" = "$ref" ] || [ "$head" = "$1" ] || [ "$head" = "$3" ] ||
        [ "$head" = "$4" ] || by_us HEAD; }; then
      is=rebase
    fi
    return 0
  fi
  merging=$(cat "$gd/MERGE_HEAD" 2> /dev/null)
  if [ -n "$kept_tip" ] && [ "$on" = "$ref" ] && [ -n "$merging" ] && [ "$merging" = "$3" ]; then
    is=rebase  # the merge a sync makes in its place
    return 0
  fi
  for f in MERGE_HEAD CHERRY_PICK_HEAD REVERT_HEAD; do [ ! -e "$gd/$f" ] || return 0; done
  if [ "$on" != "$ref" ]; then  # on no branch: only where the sync's own rebase was cut off as it ended
    [ -n "$on" ] || [ -z "$kept_tip" ] || ! by_us HEAD || is=ours
    return 0
  fi
  is=added
  [ -z "$kept_tip" ] || is=ours
}
moved() { printf 'moved\0'; exit 0; }
""".replace("BY", BY)

# How git stands, and the branch's last commit. Args: as stands
LOOK = HEAD + STANDS + r"""
stands "$@"
printf '%s\0%s\0' "$is" "$tip"
"""

# Every name that git can write or remove as COMMIT and BRANCH'S REMOTE are joined and your changes come back: what
# differs in what comes in, in each commit of yours, and in your files. $1: the commit you are on, $2: what comes in
COMING = r"""
{ git diff-tree -r $RAW "$1" "$2" &&
  git rev-list "$2..$1" | git diff-tree --stdin -r -m --root --no-commit-id $RAW && unlike_head
} | writes > "$tmp/cand" && hide && trees || exit 1
"""

# A file you have that git ignores, and that is new in what comes in: git would write over it without a word, and with
# both texts in one file yours would be in the next version. Only the same text can come. Args: as COMING
ASKED = r"""
hidden < "$tmp/priv" > "$tmp/secret" || exit 1
if [ -s "$tmp/secret" ]; then
  was=$(git merge-base "$1" "$2") || was=EMPTY
  git diff-tree -r -z --name-only --no-renames --diff-filter=A "$was" "$2" > "$tmp/comes"
  while IFS= read -r -d '' c; do
    ! git cat-file -e "$1:$c" 2> /dev/null || continue
    inway "$c" > "$tmp/there"
    while IFS= read -r -d '' f; do
      grep -zqxF -e "$f" "$tmp/secret" || continue
      [ "$f" = "$c" ] && [ ! -L "$f" ] && git cat-file --filters "$2:$c" | cmp -s - "./$f" && continue
      printf 'ignored\0%s\0' "$f"
      exit 0
    done < "$tmp/there"
  done < "$tmp/comes"
fi
""".replace("EMPTY", EMPTY_TREE)

# Still where the sync began: on the branch $1, on the commit $2, with no other git at work
STILL = r"""
unlock
[ "$(git symbolic-ref -q HEAD)" = "refs/heads/$1" ] && [ "$(git rev-parse HEAD)" = "$2" ] || moved
"""

# Args: the commit you are on, the one that comes in, the version's name, your branch
PUT = HEAD + STANDS + STILL.replace("$1", "$4").replace("$2", "$1") + COMING + ASKED + r"""
staged "$3" "$4" && git update-ref ORIG "$1" || exit 1
if [ "$mine" = "$(git rev-parse "$1^{tree}")" ] && [ -z "$held" ] && [ ! -s "$tmp/priv" ] && [ ! -s "$tmp/raw" ]
then git update-ref -d ASIDE; printf 'clean\0'; exit 0; fi
keep "$all" "$3" "$4" "$1" || exit 1
aside=$(git commit-tree "$mine" -p "$1" -m "Put aside" ${token:+-m "own: $token"}) &&
  git update-ref ASIDE "$aside" || exit 1
n=$({ git diff -z --no-renames --name-only "$1" "$aside"; cat -- "$tmp/priv"; } | tr -dc '\0' | wc -c)
printf 'put\0%s\0%s\0%s\0' "$aside" "$n" "$held"
""".replace("ORIG", ORIG).replace("ASIDE", ASIDE)

# git writes a file anew for everyone to read: those that only you could open are closed again
CLOSED = r"""
closed() {
  local f
  [ -f "$gd/hpc-hub/closed" ] || return 0
  while IFS= read -r -d '' f; do
    [ ! -f "$f" ] || [ -L "$f" ] || behind "${f#./}" || chmod -- go-rwx "$f" || return 1
  done < "$gd/hpc-hub/closed"
}
"""

# The files as the last commit has them, if they still are what was put aside. Args: the commit you are on, the one
# that comes in, what was put aside, your branch
CLEAR = HEAD + CLOSED + STANDS + STILL.replace("$1", "$4").replace("$2", "$1") + COMING + r"""
[ "$mine" = "$(git rev-parse "$3^{tree}")" ] && own_same "$(own_of "$3")" || { printf 'changed\0'; exit 0; }
# the files that only you may open, for closed()
sed -z 's#^#./#' "$tmp/touched" | xargs -0 -r sh -c 'find "$@" -maxdepth 0 -type f ! -perm /077 -print0' sh \
  2> /dev/null > "$tmp/closed"
mv -f -- "$tmp/closed" "$gd/hpc-hub/closed" || exit 1
still "$(own_of "$3")" || { printf 'changed\0'; exit 0; }
git reset -q  # unstaged first: a file only staged stays, as a new file
clear_way && git reset -q --hard && closed || exit 1
printf 'clear\0'
"""

# What is to come back, next to what came in. First the versions with text only staged since, and with more than git
# would write in a file (a notebook that ran since), or "" for each. Args: the commit
# you were on, what was put aside, your branch, the version's name
LIST = HEAD + STANDS + r"""
unlock
stands "$1" "$3" "" ""
[ "$is" = ours ] || [ "$is" = added ] || moved
{ git diff-tree -r -z --name-only --no-renames "$1" "$2" && own_raw "$(own_of "$2")"; } > "$tmp/later" || exit 1
trees && staged "$4" "$3" || exit 1
printf '%s\0' "$held"
kept=
if ! own_holds "$(own_of "$2")"; then keep "$all" "$4 (whole files)" "$3" "$h" || exit 1; fi
printf '%s\0' "$kept"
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
# left as it is. With $1 "plain" no file gets a spot. $2: how long the marks of a spot are.
BRING = HEAD + WRITE + r"""
lfs() { head -c 200 "$1" | grep -aq '^version https://git-lfs[.]github[.]com/spec/'; }  # what git has of a big file
GIT_INDEX_FILE=$tmp/seen
export GIT_INDEX_FILE
cp -p -- "$gd/index" "$GIT_INDEX_FILE" && unmark || exit 1
git update-index -q --refresh > /dev/null 2>&1
while IFS= read -r -d '' kind <&3; do
  for v in p tm tb m b yours; do IFS= read -r -d '' "$v" <&3 || exit 1; done
  how=ok
  if [ "$kind" = merge ]; then
    how=whole
    case $(lit check-attr merge -- "$p") in *": unset") ;; *)
      git cat-file blob "$tb" > "$tmp/t" && git cat-file blob "$yours" > "$tmp/m" || exit 1
      if lfs "$tmp/t" || lfs "$tmp/m"; then printf '%s\0whole\0' "$p"; continue; fi
      if [ -n "$b" ]; then git cat-file blob "$b" > "$tmp/b" || exit 1; else : > "$tmp/b"; fi
      git merge-file -p --diff3 --marker-size="$2" -L "came in" -L before -L yours \
        "$tmp/t" "$tmp/b" "$tmp/m" > "$tmp/out" 2> /dev/null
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
# were on, your branch, what was put aside ("" for none), the tree of the files when it paused ("" if it didn't), the
# commit that came in, where the sync's last rebase left HEAD, and "yes" when the sync went on from a commit of yours
UNDO = HEAD + STANDS + r"""
unlock
going_back() { stands "$1" "$2" "$5" "$6"; [ -z "$7" ] && { [ "$is" = ours ] || [ "$is" = rebase ]; } || moved; }
going_back "$@"
own_raw "$(own_of "$3")" > "$tmp/later"
{ git diff-tree -r $RAW HEAD "$1" && unlike_head; } | writes > "$tmp/cand" && hide && trees || exit 1
kept= put=
if [ -n "$3" ]; then put=$(git rev-parse "$3^{tree}") || exit 1; fi
if ! own_holds "$(own_of "$3")"; then
  keep "$all" "Before stopping" "$2" "$1" || exit 1
elif [ "$mine" != "$put" ] && { [ "$mine" != "$now" ] || { [ "$now" != "$put" ] && [ "$now" != "$4" ] &&
    [ "$now" != "$(git rev-parse "HEAD^{tree}")" ]; }; }; then
  keep "$all" "Before stopping" "$2" "$1" || exit 1
fi
wrote=$kept copy=$token
[ -n "$wrote" ] || copy=$(own_of "$3")
staged "Before stopping" "$2" || exit 1
going_back "$@"  # a commit made just now
still "$copy" || { printf 'changed\0'; exit 0; }
if [ -d "$gd/rebase-merge" ] || [ -d "$gd/rebase-apply" ]; then
  git rebase --abort > /dev/null 2>&1 || git rebase --quit > /dev/null 2>&1
fi
[ -z "$2" ] || [ "$(git symbolic-ref -q HEAD)" = "refs/heads/$2" ] || git symbolic-ref HEAD "refs/heads/$2" || exit 1
clear_way && git reset -q --hard "$1" || exit 1
printf 'undone\0%s\0%s\0' "$wrote" "$held"
"""

# Stop once the pull is done: the files with a spot (the names given) as they came in, what was written since kept as
# a version first. Args: your branch, the tree of the files when it paused, the commit you were on
LEAVE = HEAD + STANDS + r"""
unlock
stands "$3" "$1" "" ""
[ "$is" = ours ] || [ "$is" = added ] || moved
cp -- "$tmp/in" "$tmp/cand" && hide && trees || exit 1
kept=
if [ "$now" != "$2" ] || [ -s "$tmp/loose" ] || [ -s "$tmp/raw" ]; then
  keep "$all" "Before stopping" "$1" "$h" || exit 1
fi
still "$token" || { printf 'changed\0'; exit 0; }
clear_way || exit 1
[ ! -s "$tmp/in" ] || xargs -0 git --literal-pathspecs checkout -q HEAD -- < "$tmp/in" || exit 1
printf 'left\0%s\0' "$kept"
"""

# Before the rebase goes on: a file git ignores that a commit still to come has too stops it. What ran since in one it
# writes is a version. Args: what came in, your commit, the version's name, your branch
READY = HEAD + r"""
git rev-list "$1..$2" | git diff-tree --stdin -r -m --root --no-commit-id $RAW | writes > "$tmp/cand" && trees || exit 1
[ ! -s "$tmp/priv" ] || { printf 'ignored\0'; head -z -n 1 "$tmp/priv"; exit 0; }
kept=
if [ -s "$tmp/raw" ]; then keep "$all" "$3" "$4" "$h" || exit 1; fi
printf 'ready\0%s\0' "$kept"
"""

# The files of yours that no tree holds, back in place. Arg: what was put aside
OWN = HEAD + CLOSED + "token=$(own_of \"$1\")\nown_back \"$token\" '' \"$1\" && untrack \"$token\" && closed\n"

TREE = HEAD + r"""
trees && printf '%s\0' "$now"
"""

# The files git has yet to settle, each with the sum of its bytes ("" when it isn't there)
SUMS = HEAD + r"""
git ls-files -u -z | sed -z 's/^[^\t]*\t//' | sort -zu | while IFS= read -r -d '' f; do
  s=
  if [ -f "$f" ] && [ ! -L "$f" ]; then s=$(sha256sum < "$f"); fi
  printf '%s\0%s\0' "$f" "${s%% *}"
done
"""

# The marks around a spot are longer than any line of the text that looks like one (a title underlined with =). Prints
# their length, and leaves it for the rebase or merge in an attributes file, on top of yours. Args: what came in, the
# commit you were on, what was put aside
MARKS = HEAD + r"""
n=$({ printf '%s\n' "$1" ${3:+"$3"}; git rev-list "$1..$2"; } | xargs git grep -a -h -o -E \
  -e '^<{7,}' -e '^={7,}' -e '^>{7,}' -e '^[|]{7,}' | awk '{ if (length > n) n = length } END { print n ? n + 1 : 7 }')
mine=$(git config --path core.attributesFile) || mine=${XDG_CONFIG_HOME:-$HOME/.config}/git/attributes
mkdir -p "$gd/hpc-hub" && { printf '* conflict-marker-size=%s\n' "$n"; [ ! -r "$mine" ] || cat -- "$mine"; } \
  > "$gd/hpc-hub/attributes" || exit 1
printf '%s\0' "$n"
"""

# One file as one side has it: FILE MODE BLOB ("" for none), with $1 "git" also in git's index (a pull's clash). Then
# the other side's MODE BLOB and your branch: a file that is neither (you wrote in it since) is kept as a version.
SETTLE = HEAD + WRITE + r"""
kept=
if ! behind "$2"; then
  link=
  IFS= read -r -d '' link < <(inway "$2")  # a file where one of its folders goes: theirs, or with your text in it
  case $2 in "$link"/*) ;; *) link= ;; esac
fi
if [ -n "$link" ]; then  # nothing of this file is on the disk, only what the link leads to, or that other file
  [ -L "$link" ] && what=link || what=parent
  [ -z "$4" ] || { printf '%s\0%s\0' "$what" "$link"; exit 0; }
  printf 'settled\0\0'
  [ "$1" != git ] || git update-index --force-remove -- "$2"
  exit
fi
yours=
one "$5" "$6" "$2" || exit 1
if exists "$2" && ! as_one "$2"; then
  one "$3" "$4" "$2" || exit 1
  as_one "$2" || yours=yes
fi
printf '%s\0' "$2" > "$tmp/cand" && trees || exit 1
if [ -n "$yours" ] || [ -s "$tmp/raw" ]; then keep "$all" "Before settling" "$7" "$h" || exit 1; fi
still "$token" || { printf 'changed\0'; exit 0; }
clear_way || exit 1
one "$3" "$4" "$2" && put_one "$2" || exit 1
if [ "$1" = git ]; then
  git update-index --force-remove -- "$2" || exit 1
  [ -z "$4" ] || git update-index --add --cacheinfo "$3" "$4" "$2" || exit 1
fi
printf 'settled\0%s\0' "$kept"
"""

# A file with new text (the one field given), when it still is the one the text was made from. Args: the file, the
# sha256 of that one, "git" to put it in git's index too
TEXT = HEAD + REPLACE_SH + r"""
IFS= read -r -d '' new <&3 || { echo "Only part of the text arrived" >&2; exit 1; }
[ "$(sha256sum < "$1")" = "$2  -" ] || { printf 'changed\0'; exit 0; }
printf %s "$new" | replace_file "$1" || exit 1
[ "$3" != git ] || lit add -f -- "$1" || exit 1
printf 'written\0'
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
LFS = re.compile(r"version https://git-lfs\.github\.com/spec/[^\0]*?^size (\d+)$", re.M)
Entry = tuple[str, str] | None  # a file in a commit: its mode and blob


def _while_changing(run: Callable[[], list[str]]) -> list[str]:
    """What a script answered, again when someone wrote in a file as it was about to write there: it kept a version of
    the files first, and touched none."""
    for _ in range(5):
        out = said(run())
        if out[0] != "changed":
            return out
    raise GitError(t("backend.latex.saved.keepsChanging"))


def look(ssh: SshMaster, st: dict) -> tuple[str, str]:
    """How git stands (see STANDS), and the last commit of the sync's branch."""
    how, tip = feed(ssh, LOOK, [st["root"], st["orig"], st["branch"], st["came"], st["at"]])
    return how, tip


def put(ssh: SshMaster, st: dict) -> int:
    """Keep the changes as a saved version and in st["aside"]; no file is touched yet. How many there are. st["held"]:
    the name of the version with text that was only staged."""
    st.update(aside="", changes=0, held=[])
    out = said(feed(ssh, PUT, [st["root"], st["orig"], st["came"], st["version"], st["branch"]]))
    if out[0] == "clean":
        return 0
    st.update(aside=out[1], changes=int(out[2]), held=[f"{st['version']} (staged)"] if out[3] else [])
    return st["changes"]


def clear(ssh: SshMaster, st: dict) -> bool:
    """Take the changes put aside out of the files; False when the files changed since."""
    return said(feed(ssh, CLEAR, [st["root"], st["orig"], st["came"], st["aside"], st["branch"]]))[0] == "clear"


def marks(ssh: SshMaster, st: dict) -> int:
    return int(feed(ssh, MARKS, [st["root"], st["came"], st["orig"], st["aside"]])[0])


def ready(ssh: SshMaster, st: dict) -> str:
    """Refused when git would write over a file it ignores as the rebase goes on. The version with what ran since in a
    file the rebase writes (a notebook's results), or ""."""
    return said(feed(ssh, READY, [st["root"], st["came"], st["orig"], "Before going on", st["branch"]]))[1]


def sums(ssh: SshMaster, st: dict) -> dict[str, str]:
    """{file: its sum now}, for the files that git could not settle."""
    got = feed(ssh, SUMS, [st["root"]])
    return dict(zip(got[::2], got[1::2], strict=True))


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
    version only, bare: the ones without what a git filter leaves out of them, which that version has too, held: names
    of versions with what was only staged since, or left out by a filter since}. It can run again after it was cut off.
    plain: nothing is left to settle, it is kept instead."""
    held, ran, *got = said(feed(ssh, LIST, [st["root"], st["orig"], st["aside"], st["branch"], st["version"]]))
    first = got.index("")
    second = got.index("", first + 1)
    mine, came, moved = _raw(got[:first]), _raw(got[first + 1:second]), got[second + 1:]
    renamed = dict(zip(moved[1::3], moved[2::3], strict=True))
    files: list[str] = []
    kept: list[str] = []
    todo: list[list[str]] = []
    whole: list[dict] = []
    sides: dict[str, dict] = {}
    for path, (base, yours) in mine.items():
        theirs = came[path][1] if path in came else base
        if REPOSITORY in [e[0] for e in (base, yours, theirs) if e] or theirs == yours:
            # a repository inside this one isn't touched by a pull; the same change on both sides is in
            if theirs != yours and yours and yours[0] != REPOSITORY:
                kept.append(path)  # your file where a submodule goes
            continue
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
    todo.sort(key=lambda x: x[4] != "")  # the deleted ones first: a file may take the place of their folder
    out = feed(ssh, BRING, [st["root"], "plain" if plain else "", str(st["marks"])], [f for x in todo for f in x],
               timeout=900) if todo else []
    for path, how in zip(out[::2], out[1::2], strict=True):
        if how == "whole":
            whole.append(sides[path])
        elif how != "ok":
            (files if how == "spots" else kept).append(path)
    if plain:
        whole, kept = [], kept + [w["path"] for w in whole]
    own = feed(ssh, OWN, [st["root"], st["aside"]])
    ends = list(zip(own[::2], own[1::2], strict=True))
    made = {"staged": held, "whole files": ran}
    return {"files": files, "whole": whole, "kept": kept + [f for how, f in ends if how == "kept"],
            "bare": [f for how, f in ends if how == "cut"],
            "held": [f"{st['version']} ({k})" for k, v in made.items() if v]}


def undo(ssh: SshMaster, st: dict) -> dict:
    """Your commits and your changes as they were. {written: the names of the versions with text that is in no file now;
    kept: files whose change is only in the saved version, or part of it}."""
    out = _while_changing(lambda: feed(ssh, UNDO, [
        st["root"], st["orig"], st["branch"], st["aside"], st.get("left", ""), st.get("came", ""), st.get("at", ""),
        "yes" if st.get("yours") else ""]))
    written = [name for name, made in (("Before stopping", out[1]), ("Before stopping (staged)", out[2])) if made]
    if not st["aside"]:
        return {"written": written, "kept": []}
    end = bring(ssh, st, plain=True)
    return {"written": written + end["held"], "kept": end["kept"] + end["bare"]}


def leave(ssh: SshMaster, st: dict) -> str:
    """The files with spots as they came in; the version with what was written since the pause, or ""."""
    return _while_changing(lambda: feed(ssh, LEAVE, [st["root"], st["branch"], st.get("left", ""), st["orig"]],
                                        st.get("files", [])))[1]


def settle(ssh: SshMaster, st: dict, path: str, side: Entry, other: Entry, staged: bool) -> bool:
    """The file as one side has it. True when it held text of neither, now in a version "Before settling"."""
    return bool(_while_changing(lambda: feed(ssh, SETTLE, [
        st["root"], "git" if staged else "", path, *(side or ("", "")), *(other or ("", "")), st["branch"]]))[1])


def write(ssh: SshMaster, st: dict, path: str, was: bytes, new: bytes, staged: bool) -> bool:
    """The file with new text; False, and nothing written, when it is no longer what was read."""
    return feed(ssh, TEXT, [st["root"], path, hashlib.sha256(was).hexdigest(), "git" if staged else ""],
                [new.decode("utf-8", "surrogateescape")])[0] == "written"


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
        if big := LFS.match(text):  # Git LFS: git has only a note with the size, no text to settle
            out.append({"is": "binary", "size": int(big[1]), "lines": []})
            continue
        text = text.encode("utf-8", "surrogateescape").decode("utf-8", "replace").removesuffix("\n")
        out.append({"is": "link" if e[0] == LINK else what, "size": int(size),
                    "lines": text.split("\n")[:200] if what == "text" else []})
    return out
