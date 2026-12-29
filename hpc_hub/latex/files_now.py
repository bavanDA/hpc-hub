"""A paper's files as they are now, as trees in git, and saved versions made of them (bash, run with
git_shell.feed): what a push, Get the latest, Stop or a restore keeps before it changes a file. Unlike an automatic
version (saved.py) these also hold a changed build file that git has, and a new file that is about to be written over.

One rule for each step that writes or removes files: it first lists every name it can touch (writes, coming), and
trees() looks at what stands there now, above it and below it. Each file must be in git's trees or in a copy; anything
that can't be (a repository of its own, a pipe, a file nobody can read) stops the step before it touches a file.

A version can be pushed (saved.py, "backup"), so it never holds a file that git ignores, one a build made (built.py),
or what a git filter leaves out of a file (a notebook's results). Those are copied to <git dir>/hpc-hub/own/<id>, which
no git command sends anywhere, and the version's message says "own: <id>", for the restore."""

import re

from ..core.file_names import shown_name
from ..core.ssh import SshMaster
from ..core.text import t
from . import built
from .git import BUILD_FILES, NO_HOOKS, GitError
from .git_shell import EMPTY_TREE, SKIP, feed
from .saved import BIG, BRANCH, HIDDEN, IDENTITY, IGNORED, NAMED_HOOKS_OFF, OWN, ROOM, SYNC_ASIDE, SYNC_ORIG

BUILD = " ".join(f"':(top)*.{e}'" for e in BUILD_FILES)
WAY_MOST = 200 * 1024 * 1024  # bytes of files in the way that are copied to come back after

# $1 is the repository's top; the script's own arguments follow. Its input goes to $tmp/in, open as 3, so that no
# command in a loop reads it. LC_ALL=C: bytes, and git's own words in English for what reads them.
START = f"""cd -- "$1" || exit 1
shift
export LC_ALL=C {NO_HOOKS}
{NAMED_HOOKS_OFF}
# git reset --hard stays out of submodules, whatever your settings say: no version holds their files
export GIT_CONFIG_PARAMETERS="$GIT_CONFIG_PARAMETERS 'submodule.recurse=false'"
gd=$(git rev-parse --absolute-git-dir) || exit 1
tmp=$(mktemp -d "$gd/hpc-hub-tmp.XXXXXX") || exit 1
trap 'chmod -R -- u+w "$tmp" 2> /dev/null; rm -rf -- "$tmp"' EXIT
cat > "$tmp/in" || exit 1
exec 3< "$tmp/in" < /dev/null
"""

NOW = r"""
for f in priv raw plain cand later; do : > "$tmp/$f"; done
token=
IGNORED
hb_hidden=$gd/hpc-hub/hidden
lines() { LINES; }  # names that end with a NUL -> one a line, as built.py has them
unlines() { UNLINES; }
was_hidden() { HIDDEN || : > "$tmp/bad"; }  # a list that was not read hides nothing: said, not passed over
lit() { git --literal-pathspecs "$@"; }
exists() { [ -e "$1" ] || [ -L "$1" ]; }
only() { comm -z -23 -- "$1" "$2"; }  # the names in the first sorted list that the second doesn't have
both() { comm -z -12 -- "$1" "$2"; }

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
  local p f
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
free() { [ -z "$(inway "$1" | tr -d '\0')" ] && ! exists "$1"; }  # nothing stands there

# A git repository of its own (a clone, a submodule) that the file $1 would go in, or take the place of: its folder in
# $tmp/repo. git puts nothing of it in a tree, so no version can hold its files and none may be touched.
nested() {
  local p=$1
  while case $p in */*) p=${p%/*} ;; *) false ;; esac; do
    if [ -e "$p/.git" ]; then printf '%s\0' "$p" > "$tmp/repo"; return 0; fi
  done
  if [ -d "$1" ] && [ ! -L "$1" ] && [ -n "$(find "./$1" -name .git -print -quit | tr '\n' ' ')" ]; then
    printf '%s\0' "$1" > "$tmp/repo"
  fi
}
repo() { [ ! -s "$tmp/repo" ] || { printf 'repo\0'; cat -- "$tmp/repo"; exit 0; }; }

# git diff --raw -z -> the names it says a step writes or removes. Not a submodule that goes, stays, or comes where
# only its folder is: git leaves that folder alone. A file that became one, or the other way round, is written.
writes() {
  local e f
  while IFS= read -r -d '' e && IFS= read -r -d '' f; do
    case $e in
      ":160000 160000 "* | ":160000 000000 "*) continue ;;
      ":000000 160000 "*) [ ! -d "$f" ] || [ -L "$f" ] || continue ;;
    esac
    printf '%s\0' "$f"
  done
}
RAW="--raw -z --no-renames --no-abbrev"
# what git reset --hard writes: all that isn't as in the last commit, in the files or only in git's index
unlike_head() { git diff $RAW --ignore-submodules=dirty HEAD && git diff $RAW --ignore-submodules=dirty --cached HEAD; }

# Which of the names that come in must stay out of a version. hidden: git ignores them, or did by the rules or the list
# of names kept before HPC Hub changed .gitignore; made: a build made them, by its own list.
hidden() (
  set -o pipefail  # a tool that fails must not pass for an empty list, here and below
  cat > "$tmp/asked"
  # ./ first: git takes a name that starts with : for more than a name
  sed -z 's#^#./#' "$tmp/asked" > "$tmp/rel" && hb_before "$tmp/rel" > "$tmp/ignored" || return 1
  if ! hb_now "$tmp/rel" > "$tmp/ignored_now"; then
    # git has no answer when one name is behind a link, and adds no such file either: without those
    while IFS= read -r -d '' f; do behind "$f" || printf './%s\0' "$f"; done < "$tmp/asked" > "$tmp/rel"
    hb_now "$tmp/rel" > "$tmp/ignored_now" || return 1
  fi
  { cat -- "$tmp/ignored" "$tmp/ignored_now" | unlines &&
    { [ ! -s "$hb_hidden" ] || lines < "$tmp/asked" | was_hidden | unlines; }
  } | sort -zu && [ ! -e "$tmp/bad" ]
)
made() (
  set -o pipefail
  hb_rec=$gd/hpc-hub/built hb_pdf=
  { MADE || : > "$tmp/bad"; } | unlines | sort -zu && [ ! -e "$tmp/bad" ]
)
private() {
  cat > "$tmp/names"
  { hidden < "$tmp/names" && made < "$tmp/names"; } > "$tmp/found" && sort -zu "$tmp/found"
}

# The names in the index that are not as in the commit $1 and were not in git as the sync began, if one runs
fresh() (
  set -o pipefail
  start=$(git rev-parse -q --verify SYNC_ORIG) || start=$1
  { git diff-index -z --cached --no-renames --name-only --diff-filter=A "$start" &&
    git diff-index -z --cached --no-renames --name-only --diff-filter=d "$1"; } > "$tmp/twice" &&
    sort -z "$tmp/twice" | uniq -zd
)
find_z() { grep -z "$@" || [ $? = 1 ]; }  # none found is no failure

# Before a step can change .gitignore: a file git ignores now stays out of versions after it too, until git has it, and
# so does one made while the step runs: the .gitignore files there are now are kept for that.
hide() (
  set -o pipefail
  mkdir -p "$gd/hpc-hub" && git ls-files -z -o -i --exclude-standard --directory > "$tmp/dirs" || return 1
  # a folder is listed too when all that is in it is ignored; only one that is ignored itself hides what comes in it
  find_z '/$' "$tmp/dirs" | sort -zu > "$tmp/folders" || return 1
  sed -z 's#^#./#' "$tmp/folders" | { git check-ignore --no-index -z --stdin || [ $? = 1 ]; } |
    sed -z 's#^\./##' | sort -zu > "$tmp/whole" || return 1
  { { [ ! -s "$hb_hidden" ] || cat -- "$hb_hidden"; } &&
    find_z -v '/$' "$tmp/dirs" && cat -- "$tmp/whole" && only "$tmp/folders" "$tmp/whole" > "$tmp/open" &&
    { [ ! -s "$tmp/open" ] || xargs -0 git --literal-pathspecs ls-files -z -o -i --exclude-standard -- < "$tmp/open"; }
  } | sort -zu > "$tmp/hidden" || return 1
  { cat -- "$tmp/hidden" && git ls-files -z -c -o --exclude-standard; } |
    find_z -E '(^|/)[.]gitignore$' | sort -zu > "$tmp/rule_files" || return 1
  rm -rf -- "$tmp/rules" && mkdir -- "$tmp/rules" || return 1
  while IFS= read -r -d '' f; do
    [ -f "$f" ] && ! behind "$f" || continue
    case $f in */*) mkdir -p -- "$tmp/rules/${f%/*}" || return 1 ;; esac
    cat -- "$f" > "$tmp/rules/$f" || return 1
  done < "$tmp/rule_files"
  if [ -s "$tmp/rule_files" ]; then
    id=$(cd -- "$tmp/rules" && find . -type f -print0 | sort -z | xargs -0 -r sha256sum -- | sha256sum | cut -c 1-16)
    mkdir -p "$gd/hpc-hub/rules" || return 1
    [ -d "$gd/hpc-hub/rules/$id" ] || mv -- "$tmp/rules" "$gd/hpc-hub/rules/$id" || return 1
  fi
  mv -f -- "$tmp/hidden" "$hb_hidden"
)
# After it: only those that show as new files now are still noted. Not while a sync waits: it needs them all. The list
# comes first, then the rules go: a version made meanwhile looks at them the other way round.
unhide() {
  [ -s "$hb_hidden" ] || [ -d "$gd/hpc-hub/rules" ] || return 0
  ! git rev-parse -q --verify SYNC_ORIG > /dev/null || return 0
  git ls-files -z -o --exclude-standard > "$tmp/untracked" && hidden < "$tmp/untracked" > "$tmp/hidden" &&
    mv -f -- "$tmp/hidden" "$hb_hidden" || return 1
  [ ! -d "$gd/hpc-hub/rules" ] || mv -- "$gd/hpc-hub/rules" "$tmp/old_rules"
}

# sums LIST FOLDER: what each of the files is there, to compare with the same files later or elsewhere
sums() (
  local f
  cd -- "$2" && : > "$tmp/regular" || exit 1
  while IFS= read -r -d '' f; do
    if [ -L "$f" ]; then printf 'link\0%s\0' "$f"; readlink -- "$f"; else printf '%s\0' "$f" >> "$tmp/regular"; fi
  done < "$1"
  xargs -0 -r sha256sum -- < "$tmp/regular"
)

# Files marked "assume unchanged" are compared too: no such marks in the index $GIT_INDEX_FILE, a copy of yours
unmark() {
  local f
  if git ls-files -v | grep -q '^[a-z] '; then
    git ls-files -v -z | while IFS= read -r -d '' f; do
      case $f in [a-z]\ *) printf '%s\0' "${f#??}" ;; esac
    done
  fi > "$tmp/unseen"
  [ ! -s "$tmp/unseen" ] || git update-index -z --no-assume-unchanged --stdin < "$tmp/unseen"
}

# The trees of the files now. $tmp/cand: the names the step can write or remove. Sets $now (the files git has), $mine
# (those, and what is in the way) and $all (new files too). $tmp/way: what is in the way and has to go first;
# $tmp/priv: those of it that no tree may hold; $tmp/raw: files that hold more than git would write in them. The index
# is a copy with its own times (cp -p: git trusts a file older than the index), your index stays as it is. It fails
# when a file can't be read: a version without it must not pass for a copy of it.
trees() {
  local c e f
  GIT_INDEX_FILE=$tmp/index; export GIT_INDEX_FILE
  rm -f -- "$GIT_INDEX_FILE"
  h=$(git rev-parse -q --verify HEAD) || h=EMPTY  # no commit yet
  if [ -f "$gd/index" ]; then cp -p -- "$gd/index" "$GIT_INDEX_FILE"; else git read-tree "$h"; fi || return 1
  unmark || return 1
  set -- # no git runs in a submodule, by the submodule's own settings
  while IFS= read -r -d '' e; do
    f=${e#*$'\t'}
    if [ -d "$f" ] && [ ! -L "$f" ]; then set -- "$@" ":(exclude,literal)$f"; fi
  done < <(git ls-files -s -z | grep -z '^160000 ')
  git diff-files -z --name-only --ignore-submodules=all > "$tmp/dirty"
  git -c core.safecrlf=false add -u -- . "$@" || return 1
  # what git's index has of an ignored file is no reason to put it in a version: only the last commit is
  fresh "$h" > "$tmp/fresh" && private < "$tmp/fresh" > "$tmp/forced" && taken > "$tmp/out" || return 1
  cat -- "$tmp/out" >> "$tmp/forced"
  [ ! -s "$tmp/forced" ] || git update-index -z --force-remove --stdin < "$tmp/forced" || return 1
  now=$(git write-tree) || return 1
  git ls-files -s -z | grep -zv '^160000 ' | sed -z 's/^[^\t]*\t//' | sort -zu > "$tmp/held"
  sort -zu "$tmp/cand" > "$tmp/touched"
  : > "$tmp/repo"
  { only "$tmp/touched" "$tmp/held" | while IFS= read -r -d '' c; do [ -z "$c" ] || { nested "$c"; inway "$c"; }; done
    # one that is only staged is a new file to the step
    both "$tmp/touched" "$tmp/held" > "$tmp/there"
    [ ! -s "$tmp/there" ] || git ls-tree -r -z --name-only "$h" | sort -zu | comm -z -23 "$tmp/there" -
  } | sort -zu > "$tmp/way"
  repo
  only "$tmp/way" "$tmp/held" > "$tmp/loose"
  while IFS= read -r -d '' f; do
    [ -f "$f" ] || [ -L "$f" ] || { printf 'odd\0%s\0' "$f"; exit 0; }
  done < "$tmp/loose"
  private < "$tmp/loose" > "$tmp/priv" || return 1
  both "$tmp/loose" "$tmp/out" | sort -zu - "$tmp/priv" > "$tmp/priv2" && mv -f -- "$tmp/priv2" "$tmp/priv" || return 1
  small "$tmp/loose"
  only "$tmp/loose" "$tmp/priv" > "$tmp/plain"
  if [ -s "$tmp/plain" ]; then
    xargs -0 git --literal-pathspecs -c core.safecrlf=false add -f -- < "$tmp/plain" || return 1
    # git adds some files without a word that it didn't: what the tree doesn't hold is never taken off the disk
    xargs -0 git --literal-pathspecs ls-files -z -- < "$tmp/plain" | sort -zu | cmp -s -- - "$tmp/plain" ||
      { echo "git could not keep a copy of every file in the way" >&2; return 1; }
  fi
  mine=$(git write-tree) || return 1
  more || return 1
  small "$tmp/raw"
  git ls-files -z -o --exclude-standard -- . SKIP | sort -zu > "$tmp/new"
  private < "$tmp/new" > "$tmp/not" || return 1
  only "$tmp/new" "$tmp/not" | xargs -0 -r sh -c \
    'for f; do set -- "$@" "./$f"; shift; done
     find "$@" -maxdepth 0 ! -type d \( ! -type f -o ! -size +BIG \) -print0' sh |
    xargs -0 -r git --literal-pathspecs -c core.safecrlf=false add --ignore-errors -- 2> /dev/null
  all=$(git write-tree) || return 1
  unset GIT_INDEX_FILE
}

# The files are still what trees() saw, and those that no tree holds what the copy $1 has: asked just before a step
# writes over them, as someone may write in one at any time. git add passes over a file outside a sparse checkout, so
# git calls such a file changed all the time: it is what trees() saw when the copy has it as it is
still() {
  GIT_INDEX_FILE=$tmp/index git diff-files --quiet --ignore-submodules=all || {
    [ -n "$1" ] &&
      GIT_INDEX_FILE=$tmp/index git diff-files -z --name-only --ignore-submodules=all > "$tmp/other" &&
      sort -zu "$tmp/raw" > "$tmp/whole" && sort -zu "$tmp/other" | comm -z -23 - "$tmp/whole" > "$tmp/other2" &&
      [ ! -s "$tmp/other2" ]
  } || return 1
  [ -z "$1" ] || own_holds "$1"
}

# "big" when the files in the list $1 are too much to copy
small() {
  local size
  [ -s "$1" ] || return 0
  size=$(xargs -0 stat -c %s -- < "$1" | awk '{ s += $1 } END { printf "%.0f", s }')
  [ "$size" -le WAY_MOST ] || { printf 'big\0'; head -z -n 1 -- "$1"; exit 0; }
}

# In $tmp/raw, of the files the step can write and those written since git last looked: the ones that hold more than
# git would write in them (what a filter leaves out, other line ends). The index is the copy in trees().
# git calls such a file unchanged once any git looked at it (git add, a newer git's status), and then writes over it
# without a word. So a name that a step can write must be in $tmp/cand, or in $tmp/later when it is written later on
# and nothing else about it matters yet; git's word that a file is unchanged is not enough.
more() {
  local a b f
  sort -zu "$tmp/held" "$tmp/plain" > "$tmp/known"
  { cat -- "$tmp/there" "$tmp/dirty" "$tmp/plain" "$tmp/later"
    git diff-tree -r -z --name-only --no-renames "$h" "$now"
  } |
    sort -zu |
    comm -z -12 - "$tmp/known" | while IFS= read -r -d '' f; do
      [ ! -f "$f" ] || [ -L "$f" ] || printf '%s\0' "$f"
    done > "$tmp/look"
  : > "$tmp/raw"
  [ -s "$tmp/look" ] || return 0
  xargs -0 git --literal-pathspecs ls-files -s -z -- < "$tmp/look" | tr '\n\0' ' \n' | cut -d ' ' -f 2 > "$tmp/clean"
  xargs -0 git hash-object --no-filters -- < "$tmp/look" > "$tmp/asis" || return 1
  while IFS= read -r -d '' f <&4 && read -r a <&5 && read -r b <&6; do
    [ "$a" = "$b" ] || git cat-file --filters ":0:$f" 2> /dev/null | cmp -s - "./$f" || printf '%s\0' "$f"
  done 4< "$tmp/look" 5< "$tmp/clean" 6< "$tmp/asis" > "$tmp/raw"
}

# A copy of the files in $tmp/priv and $tmp/raw in a folder of your own (nobody else can open it), its name in $token
# ("" for none). The same files as in an earlier copy: that one. "from TREE": as that tree has them, not the disk.
own_dir() { own=$(cd -- "$(git rev-parse --git-common-dir)" && pwd)/hpc-hub/own; }
own_copy() {
  local d f
  token=
  [ -s "$tmp/priv" ] || [ -s "$tmp/raw" ] || return 0
  own_dir
  mkdir -p -- "${own%/own}"
  umask 077
  rm -rf -- "$tmp/own"
  mkdir -p -- "$own" "$tmp/own/files" && cp -- "$tmp/priv" "$tmp/raw" "$tmp/own/" &&
    sort -zu "$tmp/priv" "$tmp/raw" > "$tmp/own/list" || return 1
  if [ "$1" = from ]; then
    while IFS= read -r -d '' f; do
      case $f in */*) mkdir -p -- "$tmp/own/files/${f%/*}" || return 1 ;; esac
      git cat-file blob "$2:$f" > "$tmp/own/files/$f" || return 1
    done < "$tmp/own/list"
    sums "$tmp/own/list" "$tmp/own/files" > "$tmp/own/sums" || return 1
  else
    sums "$tmp/own/list" . > "$tmp/own/sums" &&
      xargs -0 cp --parents --no-dereference --preserve=mode,timestamps -t "$tmp/own/files" -- < "$tmp/own/list" &&
      sums "$tmp/own/list" "$tmp/own/files" | cmp -s - "$tmp/own/sums" ||
      { echo "HPC Hub could not keep a copy of every file in the way" >&2; return 1; }
  fi
  for d in "$own"/*; do
    if [ -f "$d/sums" ] && cmp -s "$d/sums" "$tmp/own/sums" && cmp -s "$d/raw" "$tmp/own/raw"; then
      token=${d##*/}; break
    fi
  done
  if [ -z "$token" ]; then
    token=$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')
    mv -- "$tmp/own" "$own/$token" || return 1
  fi
  umask "$old_umask"
}
old_umask=$(umask)
# The files in $tmp/priv and $tmp/raw are those of the copy $1, and no others
own_same() {
  own_dir
  sort -zu "$tmp/priv" "$tmp/raw" > "$tmp/list"
  if [ -z "$1" ]; then [ ! -s "$tmp/list" ]; else sums "$tmp/list" . | cmp -s - "$own/$1/sums"; fi
}
# Each of them is in the copy $1 as it is now
own_holds() {
  local f
  own_dir
  while IFS= read -r -d '' f; do
    [ -n "$1" ] || return 1
    if [ -L "$f" ]; then [ -L "$own/$1/files/$f" ] && [ "$(readlink -- "$f")" = "$(readlink -- "$own/$1/files/$f")" ]
    else [ ! -L "$own/$1/files/$f" ] && cmp -s -- "$f" "$own/$1/files/$f"; fi || return 1
  done < <(cat -- "$tmp/priv" "$tmp/raw")
}
# Those that own_back can write from the copy $1, for $tmp/later
own_raw() { own_dir; [ -z "$1" ] || [ ! -f "$own/$1/raw" ] || cat -- "$own/$1/raw"; }
# The names that differ between the last commit and each of the commits given, for $tmp/later
apart() { local c; for c; do git diff-tree -r -z --name-only --no-renames HEAD "$c" || return 1; done; }
# The copy that a commit's message names
own_of() { [ -z "$1" ] || git log -1 --format=%b "$1" -- | OWN; }

# own_back TOKEN FOLDER COMMIT: the copies back in place, those in FOLDER ("" for all); COMMIT has what git saw in them.
# One goes only where nothing is; more than git would write in a file only where git sees the same text in it. "kept"
# and "cut", each with a name: a file that stays as it is, and one that is gone or without what a filter left out
# (other line ends alone are not said).
own_back() {
  local d f
  own_dir
  d=$own/$1/files
  [ -n "$1" ] && [ -d "$d" ] || return 0
  while IFS= read -r -d '' f; do
    case $f in "$2"*) ;; *) continue ;; esac
    if [ -L "$d/$f" ] || [ -L "$f" ]; then
      if [ -L "$d/$f" ] && [ -L "$f" ] && [ "$(readlink -- "$d/$f")" = "$(readlink -- "$f")" ]; then continue; fi
    elif [ -f "$f" ] && ! behind "$f" && cmp -s -- "$d/$f" "$f"; then continue; fi
    if free "$f"; then
      case $f in */*) mkdir -p -- "${f%/*}" || return 1 ;; esac
      cp --no-dereference --preserve=mode,timestamps -- "$d/$f" "$f" || return 1
    else printf 'kept\0%s\0' "$f"; fi
  done < "$own/$1/priv"
  while IFS= read -r -d '' f; do
    case $f in "$2"*) ;; *) continue ;; esac
    if [ -f "$f" ] && [ ! -L "$f" ] && ! behind "$f"; then
      ! cmp -s -- "$d/$f" "$f" || continue
      if [ "$(git hash-object --path="$f" -- "$d/$f")" = "$(git hash-object --path="$f" -- "$f")" ]; then
        cp --preserve=timestamps -- "$d/$f" "$tmp/x" && chmod --reference="$f" -- "$tmp/x" &&
          mv -f -- "$tmp/x" "$f" || return 1
        continue
      fi
    fi
    [ -f "$f" ] && [ ! -L "$f" ] && ! behind "$f" &&
      cmp -s <(git cat-file blob "$3:$f" 2> /dev/null | tr -d '\r') <(tr -d '\r' < "$d/$f") || printf 'cut\0%s\0' "$f"
  done < "$own/$1/raw"
}

# A file you took out of git (git rm --cached) and ignore is in the index again after a reset, as the last commit has
# it still: out of the index once more. $1: the copy that has it
untrack() {
  own_dir
  [ -n "$1" ] && [ -s "$own/$1/priv" ] || return 0
  hidden < "$own/$1/priv" > "$tmp/taken" || return 1
  [ ! -s "$tmp/taken" ] || xargs -0 git --literal-pathspecs ls-tree -r -z --name-only HEAD -- < "$tmp/taken" |
    git update-index -z --force-remove --stdin
}
# Those a sync has in its copy, when they are in the index and not as in the last commit: no version may have that text
taken() {
  local a
  a=$(own_of "$(git rev-parse -q --verify SYNC_ASIDE)")
  own_dir
  [ -n "$a" ] && [ -s "$own/$a/priv" ] || return 0
  git diff-index -z --cached --no-renames --name-only --diff-filter=d "$h" | sort -zu > "$tmp/wrote"
  both "$own/$a/priv" "$tmp/wrote"
}

# keep TREE KIND BRANCH BASE: a saved version of the tree, whatever the setting says; its id in $kept, and in $token
# the copy of what it may not hold. Under "also:" its message names the files an automatic version would not hold, for
# the restore. BASE: the commit it is shown next to.
keep() {
  own_copy || return 1
  version "$@"
}
version() {
  local b=$3 last p
  ROOM
  ref="refs/hpc-hub/saved/${3:-detached}"
  last=$(git rev-parse -q --verify "$ref")
  { printf '%s\n\nfiles:\n' "$2"
    git -c core.quotePath=false diff --name-only "$4" "$1" | head -n 20
    { git -c core.quotePath=false diff --name-only "$4" "$1" -- BUILD
      [ ! -s "$tmp/plain" ] || xargs -0 git --literal-pathspecs -c core.quotePath=false diff --name-only "$4" "$1" \
        -- < "$tmp/plain"
    } | sort -u > "$tmp/also"
    [ ! -s "$tmp/also" ] || { printf '\nalso:\n'; cat "$tmp/also"; }
    [ -z "$token" ] || printf '\nown: %s\n' "$token"
  } > "$tmp/message"
  p=$(git rev-parse -q --verify "$4^{commit}")
  kept=$(git commit-tree "$1" ${last:+-p "$last"} ${p:+-p "$p"} -F "$tmp/message") &&
    git update-ref -m "$2" "$ref" "$kept"
}

# staged NAME BRANCH: text that is only staged, in no file (staged, then changed again or deleted), as a version of its
# own; its id in $held. A file git has yet to settle counts as it came in. It fails when git can't write that tree.
staged() {
  local s twice
  held=
  [ -f "$gd/index" ] || return 0
  cp -p -- "$gd/index" "$tmp/staged" || return 1
  export GIT_INDEX_FILE=$tmp/staged
  git ls-files -u -z | sed -z 's/^[^\t]*\t//' | sort -zu > "$tmp/unsettled"
  if [ -s "$tmp/unsettled" ]; then
    git update-index -z --force-remove --stdin < "$tmp/unsettled" &&
      xargs -0 git --literal-pathspecs ls-tree -z HEAD -- < "$tmp/unsettled" > "$tmp/came" &&
      git update-index -z --index-info < "$tmp/came" || return 1
  fi
  git update-index -q --refresh > /dev/null 2>&1
  twice=$({ git diff-index -z --cached --no-renames --name-only HEAD
            git diff-files -z --no-renames --name-only --ignore-submodules=dirty; } | sort -z | uniq -zd | tr '\0' '\n')
  s=$(git write-tree) || return 1
  [ -n "$twice" ] || { unset GIT_INDEX_FILE; return 0; }
  # an ignored file goes in a copy here too, with the text that was staged
  cp -- "$tmp/priv" "$tmp/priv.was" && cp -- "$tmp/raw" "$tmp/raw.was" && : > "$tmp/raw" || return 1
  fresh HEAD > "$tmp/fresh" && private < "$tmp/fresh" > "$tmp/priv" && h=HEAD taken > "$tmp/out" &&
    sort -zu "$tmp/priv" "$tmp/out" > "$tmp/priv2" && mv -f -- "$tmp/priv2" "$tmp/priv" || return 1
  own_copy from "$s" || return 1
  if [ -s "$tmp/priv" ]; then
    git update-index -z --force-remove --stdin < "$tmp/priv" && s=$(git write-tree) || return 1
  fi
  unset GIT_INDEX_FILE
  mv -f -- "$tmp/priv.was" "$tmp/priv" && mv -f -- "$tmp/raw.was" "$tmp/raw" || return 1
  version "$s" "$1 (staged)" "$2" "$(git rev-parse HEAD)" && held=$kept
}

up_empty() {
  local d=$1
  while case $d in */*) d=${d%/*} ;; *) false ;; esac; do rmdir -- "$d" 2> /dev/null || return 0; done
}

# The files in $tmp/way off the disk, once a tree or a copy holds them, with the folders that leaves empty. One that is
# a folder by now (git made it, going back) isn't the file any more.
clear_way() {
  local f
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
"""
WORDS = {"LINES": built.LINES, "UNLINES": built.UNLINES, "MADE": built.made("lines"), "HIDDEN": HIDDEN, "ROOM": ROOM,
         "WAY_MOST": str(WAY_MOST), "EMPTY": EMPTY_TREE, "SKIP": SKIP, "BIG": BIG, "BUILD": BUILD,
         "SYNC_ASIDE": SYNC_ASIDE, "SYNC_ORIG": SYNC_ORIG, "IGNORED": IGNORED, "OWN": OWN}
NOW = re.sub(rf"\b({'|'.join(WORDS)})\b", lambda m: WORDS[m[0]], NOW)

HEAD = START + NOW + IDENTITY + "\n"
KEEP = HEAD + r"""
cp -- "$tmp/in" "$tmp/cand" && trees || exit 1
BRANCH
keep "$all" "$1" "$b" "$h" || exit 1
printf 'kept\0%s\0' "$kept"
""".replace("BRANCH", BRANCH)

# The files as they are in a version, once a new version holds them as they are now. Args: the version, the folder to
# stay in ("" for all), the version's copy of what it doesn't hold; the input names build files to bring back too.
# "changed": a file was written just now, and none is touched. Then the new version, and what own_back says.
RESTORE = HEAD + r"""
BRANCH
unlike() {  # the version's files that aren't as in the tree $1
  git diff-tree -r $RAW "$1" "$v" -- "$at" SKIP &&
    { [ ! -s "$tmp/in" ] || xargs -0 git --literal-pathspecs diff-tree -r $RAW "$1" "$v" -- < "$tmp/in"; }
}
v=$(git rev-parse "$1^{commit}") && folder=$2 && trees || exit 1
at=.
[ -z "$folder" ] || at=":(top,literal)$folder"
own_dir
from=$own/$3/list
{ unlike "$all" | writes
  [ -z "$3" ] || [ ! -f "$from" ] || while IFS= read -r -d '' f; do
    case $f in "$folder"*) printf '%s\0' "$f" ;; esac
  done < "$from"
} > "$tmp/cand" && trees || exit 1
last=$(git rev-parse -q --verify "refs/hpc-hub/saved/${b:-detached}")
if [ -n "$last" ] && [ "$(git rev-parse "$last^{tree}")" = "$all" ] && own_same "$(own_of "$last")"; then kept=$last
else keep "$all" "Before restoring" "$b" "$h" || exit 1; fi
hide || exit 1
unlike "$all" | writes | sort -zu > "$tmp/files"
GIT_INDEX_FILE=$tmp/was git read-tree "$all" && GIT_INDEX_FILE=$tmp/then git read-tree "$v" || exit 1
GIT_INDEX_FILE=$tmp/was git update-index -q --refresh > /dev/null 2>&1
changed() { unhide; printf 'changed\0'; exit 0; }
own_same "$(own_of "$kept")" || changed
# one in the way that is as the version has it already stays
git ls-tree -r -z --name-only "$v" | sort -zu > "$tmp/has"
only "$tmp/has" "$tmp/files" > "$tmp/as_is"
only "$tmp/way" "$tmp/as_is" > "$tmp/go" && mv -f -- "$tmp/go" "$tmp/way" || exit 1
if [ -s "$tmp/files" ]; then
  xargs -0 git --literal-pathspecs ls-tree -r -z --name-only "$all" -- < "$tmp/files" > "$tmp/had"
  [ ! -s "$tmp/had" ] || GIT_INDEX_FILE=$tmp/was xargs -0 git --literal-pathspecs diff-files --quiet -- < "$tmp/had" ||
    changed
  xargs -0 git --literal-pathspecs ls-tree -r -z --name-only "$v" -- < "$tmp/files" > "$tmp/set"
  sort -zu "$tmp/set" | comm -z -23 "$tmp/files" - | sort -zu - "$tmp/way" > "$tmp/gone"
  mv -f -- "$tmp/gone" "$tmp/way" && clear_way || exit 1
  [ ! -s "$tmp/set" ] || GIT_INDEX_FILE=$tmp/then git checkout-index -f -z --stdin < "$tmp/set" || exit 1
else clear_way || exit 1; fi
printf 'restored\0%s\0' "$kept"
own_back "$3" "$folder" "$v" && unhide
""".replace("SKIP", SKIP).replace("BRANCH", BRANCH)

# Before a switch to another branch, whose .gitignore can be another one, and once it or a sync is over
HIDE, UNHIDE = HEAD + "hide\n", HEAD + "unhide\n"

# Before a switch: files that the switch writes and that hold more than git has of them, as a saved version. Those that
# are as committed but for that are then noted as unchanged, as a newer git does by itself: an older one stops at them.
# Says how many there are. Args: the version's name, the commits the files will be as
WHOLE = HEAD + r"""
kind=$1
shift
apart "$@" > "$tmp/later" && trees || exit 1
sort -zu "$tmp/later" > "$tmp/writes" && both "$tmp/raw" "$tmp/writes" > "$tmp/more" || exit 1
if [ -s "$tmp/more" ]; then
  BRANCH
  keep "$all" "$kind" "$b" "$h" || exit 1
  { git diff-tree -r -z --name-only --no-renames "$h" "$now"; git diff-index -z --cached --name-only --no-renames "$h"
  } | sort -zu > "$tmp/edited"
  only "$tmp/more" "$tmp/edited" > "$tmp/same"
  [ ! -s "$tmp/same" ] || xargs -0 git --literal-pathspecs -c core.safecrlf=false add -- < "$tmp/same" || exit 1
fi
printf 'whole\0%s\0' "$(tr -dc '\0' < "$tmp/more" | wc -c)"
""".replace("BRANCH", BRANCH)

# Changes that stay with a branch as you leave it: a commit of the files git has on the ref $1, and those files as they
# were committed. Changes that waited there already are a saved version from now on. Args: the ref, the branch, the
# name, the commits the files will be as
LAY_BY = HEAD + r"""
apart "${@:4}" > "$tmp/later" || exit 1
unlike_head | writes > "$tmp/cand" && hide && trees || exit 1
if was=$(git rev-parse -q --verify "$1"); then
  token=$(own_of "$was")
  version "$was^{tree}" "$3" "$2" "$was^" || exit 1
fi
staged "$3" "$2" || exit 1
own_copy || exit 1
c=$(git commit-tree "$mine" -p "$h" -m "$3" ${token:+-m "own: $token"}) || exit 1
trees || exit 1
if [ "$mine" != "$(git rev-parse "$c^{tree}")" ] || ! own_same "$token" || ! still "$token"; then
  unhide; printf 'changed\0'; exit 0
fi
git update-ref "$1" "$c" && git reset -q || exit 1
clear_way && git reset -q --hard || exit 1
printf 'laid by\0'
"""

# What no tree holds of them, once the rest is back, with the files there now kept first. What can't go back is a saved
# version. Args: as LAY_BY
LAID_BY = HEAD + r"""
was=$(git rev-parse "$1") && token=$(own_of "$was") && own_raw "$token" > "$tmp/later" && trees || exit 1
if ! own_holds "$token"; then keep "$all" "Before switching to $2" "$2" "$h" || exit 1; fi
token=$(own_of "$was")
own_back "$token" "" "$was" > "$tmp/stays" && untrack "$token" || exit 1
[ ! -s "$tmp/stays" ] || version "$was^{tree}" "$3" "$2" "$was^" || exit 1
"""


class Refused(GitError):
    """A script looked, and stopped before it touched a file or git."""


class Moved(Refused):
    """The branch, its commits or a rebase are no longer what the sync made of them."""


REASONS = {"busy": lambda x: t("backend.latex.sync.gitBusy", file=x),
           "big": lambda x: t("backend.latex.sync.inTheWay", file=x),
           "odd": lambda x: t("backend.latex.sync.notAFile", file=x),
           "ignored": lambda x: t("backend.latex.sync.ignoredComes", file=x),
           "parent": lambda x: t("backend.latex.sync.fileForFolder", file=x),
           "link": lambda x: t("backend.latex.sync.linkedFolder", folder=x),
           "repo": lambda x: t("backend.latex.sync.nestedRepo", folder=x)}


def said(out: list[str]) -> list[str]:
    """What a script answered, or why it stopped before it touched anything."""
    what = out[0] if out else ""
    if what in REASONS:
        raise Refused(REASONS[what](shown_name(out[1])))
    if what == "moved":
        raise Moved(t("backend.latex.sync.movedOnClean"))
    return out


def keep(ssh: SshMaster, root: str, kind: str, also: list[str]) -> str:
    """A saved version of the files now, with the files `also` in it, or in its copy. Its id."""
    return said(feed(ssh, KEEP, [root, kind], also))[1]


def own_id(body: str) -> str:
    """The copy that a version's message names ("" for none): any commit can be restored, so only an id counts."""
    found = re.findall(r"(?:\A|\n\n)own: ([0-9a-f]{16})(?=\n|\Z)", body)  # not a file with such a name in its list
    return found[-1] if found else ""
