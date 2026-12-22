"""A paper's files as they are now, as trees in git, and saved versions made of them (bash, run with
git_shell.feed): what a push, Get the latest, Stop or a restore keeps before it changes a file. Unlike an automatic
version (saved.py) these also hold a changed build file that git has, and a file git ignores that is about to be
written over."""

from ..core.ssh import SshMaster
from ..core.text import t
from .git import BUILD_FILES, ENV, GitError
from .git_shell import SKIP, feed
from .saved import BIG, BRANCH, IDENTITY, ROOM

BUILD = " ".join(f"':(top)*.{e}'" for e in BUILD_FILES)
WAY_MOST = 200 * 1024 * 1024  # bytes of files in the way that are put in git to come back after

# $1 is the repository's top; the script's own arguments follow. Its input goes to $tmp/in, open as 3, so that no
# command in a loop reads it. LC_ALL=C: bytes, and git's own words in English for what reads them.
START = f"""cd -- "$1" || exit 1
shift
export LC_ALL=C {ENV}
# git reset --hard stays out of submodules, whatever your settings say: no version holds their files
export GIT_CONFIG_PARAMETERS="$GIT_CONFIG_PARAMETERS 'submodule.recurse=false'"
gd=$(git rev-parse --absolute-git-dir) || exit 1
tmp=$(mktemp -d "$gd/hpc-hub-tmp.XXXXXX") || exit 1
trap 'rm -rf -- "$tmp"' EXIT
cat > "$tmp/in" || exit 1
exec 3< "$tmp/in" < /dev/null
"""

NOW = r"""
lit() { git --literal-pathspecs "$@"; }
exists() { [ -e "$1" ] || [ -L "$1" ]; }

# The first of the file $1's folders that is a link, in $link; it fails when none is
behind() {
  case $1 in */*) ;; *) return 1 ;; esac
  link= rest=${1%/*}/
  while [ -n "$rest" ]; do
    link=$link${rest%%/*} rest=${rest#*/}
    [ ! -L "$link" ] || return 0
    link=$link/
  done
  return 1
}

# What stands on the disk where git would write the file $1: that file itself, a file or a link where one of its
# folders goes, or all the files in a folder with its name. Each ends with a NUL.
inway() {
  if behind "$1"; then printf '%s\0' "$link"; return 0; fi
  p=$1
  while :; do
    if [ -L "$p" ] || { [ -e "$p" ] && [ ! -d "$p" ]; }; then printf '%s\0' "$p"; return 0; fi
    if [ -d "$p" ]; then
      [ "$p" != "$1" ] || find "./$p" ! -type d -print0 | while IFS= read -r -d '' f; do printf '%s\0' "${f#./}"; done
      return 0
    fi
    case $p in */*) p=${p%/*} ;; *) return 0 ;; esac
  done
}

# A git repository of its own (a clone, a submodule) that the file $1 would go in, or take the place of: its folder in
# $tmp/repo. git puts nothing of it in a tree, so no version can hold its files and none may be touched.
nested() {
  p=$1
  while case $p in */*) p=${p%/*} ;; *) false ;; esac; do
    if [ -e "$p/.git" ]; then printf '%s\0' "$p" > "$tmp/repo"; return 0; fi
  done
  if [ -d "$1" ] && [ ! -L "$1" ] && [ -n "$(find "./$1" -name .git -print -quit | tr '\n' ' ')" ]; then
    printf '%s\0' "$1" > "$tmp/repo"
  fi
}
repo() { [ ! -s "$tmp/repo" ] || { printf 'repo\0'; cat -- "$tmp/repo"; exit 0; }; }

# The trees of the files now. $tmp/cand: the names git is about to write that it doesn't have now. Sets $now (the
# files git has), $mine (those, and what is in the way, listed in $tmp/way) and $all (new files too). The index is a
# copy with its own times (cp -p: git trusts a file older than the index), your index stays as it is. It fails when a
# file can't be read: a version without it must not pass for a copy of it.
trees() {
  GIT_INDEX_FILE=$tmp/index; export GIT_INDEX_FILE
  rm -f -- "$GIT_INDEX_FILE"
  if [ -f "$gd/index" ]; then cp -p -- "$gd/index" "$GIT_INDEX_FILE"; else git read-tree HEAD; fi || return 1
  # files marked "assume unchanged" are compared too
  if git ls-files -v | grep -q '^[a-z] '; then
    git ls-files -v -z | while IFS= read -r -d '' f; do
      case $f in [a-z]\ *) printf '%s\0' "${f#??}" ;; esac
    done
  fi > "$tmp/unseen"
  if [ -s "$tmp/unseen" ]; then git update-index -z --no-assume-unchanged --stdin < "$tmp/unseen" || return 1; fi
  git -c core.safecrlf=false add -u || return 1
  now=$(git write-tree) || return 1
  while IFS= read -r -d '' c; do [ -z "$c" ] || { nested "$c"; inway "$c"; }; done < "$tmp/cand" | sort -zu > "$tmp/way"
  repo
  if [ -s "$tmp/way" ]; then
    size=$(xargs -0 stat -c %s -- < "$tmp/way" | awk '{ s += $1 } END { printf "%.0f", s }')
    [ "$size" -le WAY_MOST ] || { IFS= read -r -d '' f < "$tmp/way"; printf 'big\0%s\0' "$f"; exit 0; }
    xargs -0 git --literal-pathspecs -c core.safecrlf=false add -f -- < "$tmp/way" || return 1
    # git adds some files without a word that it didn't: what the tree doesn't hold is never taken off the disk
    xargs -0 git --literal-pathspecs ls-files -z -- < "$tmp/way" | sort -zu | cmp -s -- - "$tmp/way" ||
      { echo "git could not keep a copy of every file in the way" >&2; return 1; }
  fi
  mine=$(git write-tree) || return 1
  git ls-files -z -o --exclude-standard -- . SKIP | xargs -0 -r sh -c \
    'for f; do set -- "$@" "./$f"; shift; done
     find "$@" -maxdepth 0 ! -type d \( ! -type f -o ! -size +BIG \) -print0' sh |
    xargs -0 -r git --literal-pathspecs -c core.safecrlf=false add --ignore-errors -- 2> /dev/null
  all=$(git write-tree) || return 1
  unset GIT_INDEX_FILE
}

# keep TREE KIND BRANCH BASE: a saved version of the tree, whatever the setting says; its id in $kept. Under "also:"
# its message names the files an automatic version would not hold, for the restore.
keep() {
  b=$3
  ROOM
  ref="refs/hpc-hub/saved/${3:-detached}"
  last=$(git rev-parse -q --verify "$ref")
  { printf '%s\n\nfiles:\n' "$2"
    git -c core.quotePath=false diff --name-only "$4" "$1" | head -n 20
    { git -c core.quotePath=false diff --name-only "$4" "$1" -- BUILD
      [ ! -s "$tmp/way" ] || xargs -0 git --literal-pathspecs -c core.quotePath=false diff --name-only "$4" "$1" -- \
        < "$tmp/way"
    } | sort -u > "$tmp/also"
    [ ! -s "$tmp/also" ] || { printf '\nalso:\n'; cat "$tmp/also"; }
  } > "$tmp/message"
  kept=$(git commit-tree "$1" ${last:+-p "$last"} -p "$4" -F "$tmp/message") &&
    git update-ref -m "$2" "$ref" "$kept"
}

# staged NAME BRANCH: text that is only staged, in no file (staged, then changed again or deleted), as a version of its
# own; its id in $held
staged() {
  held=
  if [ -n "$({ git diff-index -z --cached --no-renames --name-only HEAD; git diff-files -z --no-renames --name-only
      } | sort -z | uniq -zd | tr '\0' '\n')" ] && s=$(git write-tree 2> /dev/null); then
    keep "$s" "$1 (staged)" "$2" "$(git rev-parse HEAD)" && held=$kept
  fi
}

# whole NAME BRANCH REF: changed files, and files that REF changes, that lose text in a git filter (a notebook without
# its output), as they are on the disk: a version of its own, its id in $uncut
whole() {
  uncut=
  GIT_INDEX_FILE=$tmp/index; export GIT_INDEX_FILE
  { git diff -z --no-renames --name-only HEAD "$mine" && git diff -z --no-renames --name-only HEAD "$3"; } |
    git check-attr -z --stdin filter > "$tmp/filters" || return 1
  while IFS= read -r -d '' f && IFS= read -r -d '' a && IFS= read -r -d '' a; do
    case $a in unspecified | unset) continue ;; esac
    [ -f "$f" ] && [ ! -L "$f" ] && m=$(lit ls-files -s -- "$f") && [ -n "$m" ] || continue
    ! git cat-file --filters ":$f" 2> /dev/null | cmp -s - "./$f" || continue
    s=$(git hash-object -w --no-filters -- "$f") && git update-index --cacheinfo "${m%% *}" "$s" "$f" || return 1
    uncut=yes
  done < "$tmp/filters"
  [ -z "$uncut" ] || s=$(git write-tree) || return 1
  unset GIT_INDEX_FILE
  [ -z "$uncut" ] || { keep "$s" "$1 (whole files)" "$2" "$(git rev-parse HEAD)" && uncut=$kept; }
}

up_empty() {
  d=$1
  while case $d in */*) d=${d%/*} ;; *) false ;; esac; do rmdir -- "$d" 2> /dev/null || return 0; done
}

# The files in $tmp/way off the disk, once a tree holds them, with the folders that leaves empty. One that is a folder
# by now (git made it, going back) isn't the file any more.
clear_way() {
  while IFS= read -r -d '' f; do
    [ ! -d "$f" ] || [ -L "$f" ] || continue
    rm -f -- "$f" || return 1
    up_empty "$f"
  done < "$tmp/way"
}

# A lock left by a git that was killed blocks every later one. It goes only when that git is surely gone: it was yours,
# the disk is this computer's own (on a shared one another computer's git may hold it), and no git of yours runs here
# (one that waits for its editor holds the lock for hours). Otherwise "busy", with the lock's name.
unlock() {
  l=$gd/index.lock
  [ -e "$l" ] || return 0
  if [ -O "$l" ] && [ $(($(date +%s) - $(stat -c %Y -- "$l"))) -gt 120 ] && own_disk && no_git; then
    rm -f -- "$l"
  else printf 'busy\0%s\0' "$l"; exit 0; fi
}
own_disk() {
  case $(stat -f -c %T -- "$gd") in ext2/ext3 | ext4 | xfs | btrfs | tmpfs | zfs | f2fs) ;; *) return 1 ;; esac
  case $(ps -p 1 -o comm= 2> /dev/null) in systemd | init) ;; *) return 1 ;; esac  # a container sees only its own
}
no_git() { runs=$(ps -u "$(id -u)" -o comm= 2> /dev/null) && [ -n "$runs" ] && ! grep -Eq '(^|/)git' <<< "$runs"; }
""".replace("WAY_MOST", str(WAY_MOST)).replace("SKIP", SKIP).replace("BIG", BIG).replace("BUILD", BUILD) \
    .replace("ROOM", ROOM)

HEAD = START + NOW + IDENTITY + "\n"

KEEP = HEAD + r"""
cp -- "$tmp/in" "$tmp/cand" && trees || exit 1
BRANCH
keep "$all" "$1" "$b" "$(git rev-parse HEAD)" || exit 1
printf 'kept\0%s\0' "$kept"
""".replace("BRANCH", BRANCH)

# Files on the disk where a version has one that git doesn't have now, and that an automatic version leaves out
# (ignored, a build file, too big): the version of the files now must hold them. "files", then each. Arg: the version
THERE = HEAD + r"""
git diff -z --no-renames --name-only --diff-filter=A HEAD "$1" > "$tmp/new" || exit 1
while IFS= read -r -d '' f; do nested "$f"; inway "$f"; done < "$tmp/new" | sort -zu > "$tmp/way"
repo
printf 'files\0'
export GIT_INDEX_FILE="$tmp/index"  # an automatic version starts from the last commit, not from what is staged
git read-tree HEAD || exit 1
while IFS= read -r -d '' f; do
  [ -n "$(git ls-files -o --exclude-standard -- ":(top,literal)$f" SKIP)" ] &&
    [ -z "$(find "./$f" -maxdepth 0 -type f -size +BIG)" ] || printf '%s\0' "$f"
done < "$tmp/way"
""".replace("SKIP", SKIP).replace("BIG", BIG)

# The files as they are in a version. Args: a version of them now, that version, the folder to stay in ("" for all);
# the input names build files to bring back too. "changed": a file isn't as the first says any more, none is touched.
RESTORE = HEAD + r"""
{ git diff -z --no-renames --name-only "$1" "$2" -- "${3:-.}" SKIP &&
  { [ ! -s "$tmp/in" ] || xargs -0 git --literal-pathspecs diff -z --no-renames --name-only "$1" "$2" -- < "$tmp/in"; }
} > "$tmp/files" && GIT_INDEX_FILE=$tmp/was git read-tree "$1" && GIT_INDEX_FILE=$tmp/new git read-tree "$2" || exit 1
GIT_INDEX_FILE=$tmp/was git update-index -q --refresh > /dev/null 2>&1
if [ -s "$tmp/files" ]; then
  GIT_INDEX_FILE=$tmp/was xargs -0 git --literal-pathspecs diff-files --quiet -- < "$tmp/files" ||
    { printf 'changed\0'; exit 0; }
  xargs -0 git --literal-pathspecs ls-tree -r -z --name-only "$2" -- < "$tmp/files" > "$tmp/set"
  xargs -0 git --literal-pathspecs diff -z --no-renames --name-only --diff-filter=D "$1" "$2" -- < "$tmp/files" \
    > "$tmp/way" && clear_way && GIT_INDEX_FILE=$tmp/new git checkout-index -f -z --stdin < "$tmp/set" || exit 1
fi
printf 'restored\0'
""".replace("SKIP", SKIP)


class Refused(GitError):
    """A script looked, and stopped before it touched a file or git."""


class Moved(Refused):
    """The branch, its commits or a rebase are no longer what the sync made of them."""


def said(out: list[str]) -> list[str]:
    """What a script answered, or why it stopped before it touched anything."""
    what = out[0] if out else ""
    if what == "busy":
        raise Refused(t("backend.latex.sync.gitBusy", file=out[1]))
    if what == "big":
        raise Refused(t("backend.latex.sync.inTheWay", file=out[1]))
    if what == "link":
        raise Refused(t("backend.latex.sync.linkedFolder", folder=out[1]))
    if what == "repo":
        raise Refused(t("backend.latex.sync.nestedRepo", folder=out[1]))
    if what == "moved":
        raise Moved(t("backend.latex.sync.movedOnClean"))
    return out


def keep(ssh: SshMaster, root: str, kind: str, also: list[str]) -> str:
    """A saved version of the files now, with the files `also` in it whatever git ignores. Its id."""
    return said(feed(ssh, KEEP, [root, kind], also))[1]
