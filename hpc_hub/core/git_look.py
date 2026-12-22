"""git for the looks HPC Hub takes at a repository by itself (the project list, a paper as it opens): it starts no
program that a setting names. To compare a changed file git runs the file's filter (nbstripout, Git LFS) or its text
converter, and what that is may lie in the project, where an agent worked. With them off a file that such a program
changes, and that was written since the last commit, counts as changed; the others are told apart by size and time.
What a diff or blame shows is the files' own text."""

import shlex

# <folder> <git's arguments>. Settings are listed with NUL and newline swapped, so that a value can't pass for a name.
# A name with = in it can't be switched off with -c: then there is no answer (exit 1).
# Hooks: status and diff write git's list of files again when a time changed, and start post-index-change then.
# core.hooksPath turns off those in a folder; those named in the settings (git 2.54 and later) go off by name.
# A text converter or diff program goes off by option: git doesn't take an empty one as none, it stops there.
# A fetch starts the ssh and sign-in programs of your settings. There is none (exit 1) while git reads settings from a
# file among the project's own (an include.path): an agent can write those
_SCRIPT = r"""d=$1; shift; sep=$(printf '\001')
export GIT_OPTIONAL_LOCKS=0
names=$(git -c safe.bareRepository=explicit -C "$d" config -l -z 2>/dev/null |
  LC_ALL=C tr '\n\000' '\001\n' | LC_ALL=C cut -d "$sep" -f 1 |
  LC_ALL=C grep -aE '^(filter\..*\.(clean|smudge|process|required)|hook\..*\.(command|event))$' | LC_ALL=C sort -u)
set -f; IFS='
'
case $1 in
  diff) shift; set -- diff --no-ext-diff --no-textconv "$@" ;;
  blame) shift; set -- blame --no-textconv "$@" ;;
  fetch)
    cd "$d" && d=. && own=$(git rev-parse --git-common-dir) && own=$(cd -P -- "$own" && pwd -P) || exit 1
    top=$(git rev-parse --show-toplevel) && top=$(cd -P -- "$top" && pwd -P) || exit 1
    files=$(git config -l -z --show-origin | LC_ALL=C tr '\n\000' '\001\n' | LC_ALL=C awk 'NR % 2' | LC_ALL=C sort -u)
    for f in $files; do
      case $f in file:*) f=$(readlink -f -- "${f#file:}") || exit 1 ;; *) continue ;; esac
      case $f in
        "$own"/*|"$HOME"/.gitconfig|"$HOME"/.config/git/*) ;;
        "$top"/*|"${own%/.git}"/*) exit 1 ;;
      esac
    done ;;
esac
for n in $names; do
  case $n in *=*) exit 1 ;; hook.*) set -- -c "${n%.*}.enabled=false" "$@" ;; *) set -- -c "$n=" "$@" ;; esac
done
exec git -C "$d" -c core.fsmonitor= -c core.hooksPath=/dev/null -c safe.bareRepository=explicit "$@"
"""
LOOK = f"sh -c {shlex.quote(_SCRIPT)} hpchub-look"  # then a folder and git's arguments, as shell words
# for its status and diff: git would start another git in each submodule, which goes by the submodule's own settings
NOT_IN_SUBMODULES = "--ignore-submodules=dirty"
