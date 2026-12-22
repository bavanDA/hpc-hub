"""git for the looks HPC Hub takes at a repository by itself (the project list, a paper as it opens): it starts no
program that a setting names. To compare a changed file git runs the file's filter (nbstripout, Git LFS) or its text
converter, and what that is may lie in the project, where an agent worked. With them off a file that such a program
changes, and that was written since the last commit, counts as changed; the others are told apart by size and time."""

import shlex

# <folder> <git's arguments>. Settings are listed with NUL and newline swapped, so that a value can't pass for a name.
# A name with = in it can't be switched off with -c: then there is no answer (exit 1)
_SCRIPT = r"""d=$1; shift; sep=$(printf '\001')
names=$(git -c safe.bareRepository=explicit -C "$d" config -l -z 2>/dev/null |
  tr '\n\000' '\001\n' | cut -d "$sep" -f 1 |
  grep -E '^(filter\..*\.(clean|smudge|process|required)|diff\..*\.(textconv|command)|diff\.external)$' | sort -u)
set -f; IFS='
'
for n in $names; do
  case $n in *=*) exit 1 ;; esac
  set -- -c "$n=" "$@"
done
exec git -C "$d" -c core.fsmonitor= -c safe.bareRepository=explicit "$@"
"""
LOOK = f"sh -c {shlex.quote(_SCRIPT)} hpchub-look"  # then a folder and git's arguments, as shell words
# for its status and diff: git would start another git in each submodule, which goes by the submodule's own settings
NOT_IN_SUBMODULES = "--ignore-submodules=dirty"
