"""git for the looks HPC Hub takes at a repository by itself (the project list, a paper as it opens): it starts no
program that a setting names. To compare a changed file git runs the file's filter (nbstripout, Git LFS) or its text
converter, and what that is may lie in the project, where an agent worked. With them off a file that such a program
changes, and that was written since the last commit, counts as changed; the others are told apart by size and time."""

import shlex

# <folder> <git's arguments>. Settings are listed with NUL and newline swapped, so that a value can't pass for a name.
# A name with = in it can't be switched off with -c: then there is no answer (exit 1).
# Hooks: status and diff write git's list of files again when a time changed, and start post-index-change then.
# core.hooksPath turns off those in a folder; those named in the settings (git 2.54 and later) go off by name
_SCRIPT = r"""d=$1; shift; sep=$(printf '\001')
export GIT_OPTIONAL_LOCKS=0
names=$(git -c safe.bareRepository=explicit -C "$d" config -l -z 2>/dev/null |
  LC_ALL=C tr '\n\000' '\001\n' | LC_ALL=C cut -d "$sep" -f 1 |
  LC_ALL=C grep -aE '^(filter\..*\.(clean|smudge|process|required)|diff\..*\.(textconv|command)|diff\.external|'\
'hook\..*\.(command|event))$' | LC_ALL=C sort -u)
set -f; IFS='
'
for n in $names; do
  case $n in *=*) exit 1 ;; hook.*) set -- -c "${n%.*}.enabled=false" "$@" ;; *) set -- -c "$n=" "$@" ;; esac
done
exec git -C "$d" -c core.fsmonitor= -c core.hooksPath=/dev/null -c safe.bareRepository=explicit "$@"
"""
LOOK = f"sh -c {shlex.quote(_SCRIPT)} hpchub-look"  # then a folder and git's arguments, as shell words
# for its status and diff: git would start another git in each submodule, which goes by the submodule's own settings
NOT_IN_SUBMODULES = "--ignore-submodules=dirty"
