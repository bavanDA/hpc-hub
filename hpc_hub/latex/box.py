"""Keeps a build inside the paper's folder, wherever the links in it lead.

TeX's own rule (openout_any=p) looks at names only, not at where a symbolic link leads, and Lua code in LuaTeX is not
always held to it. So a build has two guards:

1. LINKS (Perl, which latexmk and git need too) follows each link in the paper's folder as opening it would, before
   the build. A link into git's own folder stops the build: no paper needs one, and what is written there can change
   what git runs.
2. BOX runs the build in a mount namespace of its own (util-linux's unshare, which needs no root), where everything
   is read-only but the paper's folder, TeX's font folder and a temporary folder. It holds for links that come or
   move during the build too. What links lead to outside the folder can be read as before.

Where there is no such namespace (a Mac, a cluster that turned them off) a link that leads outside to something you
can write stops the build as well, and LuaTeX's build says what Lua could do.

A link that git has in the paper's repository may lead to other parts of that repository, for example
paper/figures -> ../figures: the build may write there too, but never in a .git or a hidden file.

The scripts hold no single quote: they are quoted several times on their way (login shell, srun, ssh), and each time
makes every single quote inside four. They run in bash 3.2 too."""

import re
import shlex

from ..core.text import Text, t

REFUSED = 9  # the build's exit code when a link stops it

# Arguments: the paper's folder, its repository's top (or ""), git's folders. Input: git ls-files -s -z of the top.
# Prints one line each, a newline in a path as \001: W path (the build may write there too), R path (nor there),
# G or N and then T: a link into git's folder or to another place not to write, and where it leads.
LINKS = r"""
use strict;
my ($p, $top, @git) = @ARGV;
my (%ours, %seen);
if ($top ne "") { local $/ = "\0"; while (<STDIN>) { chomp; $ours{"$top/$1"} = 1 if /\A120000 \S+ \d\t(.*)\z/s } }
sub out { my ($k, $v) = @_; die "name\n" if $v =~ /\x01/; $v =~ s/\n/\x01/g; print "$k$v\n" }
sub under { my ($x, $d) = @_; return $d eq "/" || $x eq $d || index($x, "$d/") == 0 }
# where opening a path ends, how many of its last parts are missing, and the part that is there; () for a loop
sub leads {
  my @todo = split m{/+}, $_[0]; my ($at, $links, @gone) = ("", 0);
  while (@todo) {
    my $x = shift @todo;
    next if $x eq "" || $x eq ".";
    if ($x eq "..") { if (@gone) { pop @gone } else { $at =~ s{/[^/]*\z}{} } next }
    if (@gone) { push @gone, $x; next }
    if (-l "$at/$x") {
      return if ++$links > 64;
      my $to = readlink "$at/$x"; $at = "" if $to =~ m{^/};
      unshift @todo, split m{/+}, $to; next }
    if (-e _) { $at = "$at/$x" } else { push @gone, $x } }
  return (join("/", $at, @gone) || "/", scalar @gone, $at || "/") }
my @dirs = ($p);
sub link_ {
  my ($q) = @_; my ($to, $gone, $have) = leads($q);
  return unless defined $to;
  my $in = under($to, $p) ? substr($to, length $p) : $top ne "" && under($to, $top) ? substr($to, length $top) : undef;
  my $rest = defined $in ? $in : $to;
  if ($rest =~ m{/\.git(/|\z)}i || grep { under($to, $_) && !(defined $in && under($p, $_)) } @git) {
    out("G", $q); out("T", $to); return }
  my $hidden = defined $in && $in =~ m{/\.};
  if (defined $in && !$hidden) {
    return if under($to, $p);
    if ($ours{$q}) { return if $gone; out("W", $to); push @dirs, $to if -d $to; return } }
  out("R", $to) if $hidden && !$gone;
  # nothing to write there: a file you have no right to change, or a folder that is missing too
  return if !$hidden && ($gone > 1 || ($gone ? !-w $have : !-d $to && !-w $to));
  out($hidden && $gone ? "H" : "N", $q); out("T", $to) }
while (defined(my $d = shift @dirs)) {
  next if $seen{$d}++;
  opendir(my $h, $d) or next;
  for my $f (sort readdir $h) {
    next if $f eq "." || $f eq "..";
    my $q = $d eq "/" ? "/$f" : "$d/$f";
    if (-l $q) { link_($q) unless $f eq ".git" }
    elsif ($f eq ".git") { out("R", $q) }
    elsif (-d _) { push @dirs, $q } } }
"""

# In the namespace. Arguments: the paper's folder, the build, a font cache and where to show it (or "" and ""), how
# many folders the build may write in, those, and what in them stays read-only. Says "in" on descriptor 9 once all is
# in place, and only then runs the build. Each mount is
# made read-only with its own flags kept (a namespace may not drop them); "none" and -c keep mount(8) from looking
# in /etc/fstab. A mount that can be reached and can't be made read-only ends it, but for the kernel's own.
BOX = r"""
p=$1 build=$2 cache=$3 at_=$4 n=$5; shift 5
rw=("${@:1:n}"); shift "$n"
for d in "${rw[@]}"; do mount -n -i -c --bind -- "$d" "$d" || exit 1; done
[ -z "$cache" ] || { mount -n -i -c --bind -- "$cache" "$at_" || exit 1; rw+=("$at_"); }
for d in "$@"; do [ ! -e "$d" ] || mount -n -i -c --bind -- "$d" "$d" || exit 1; done
mounts=(); while IFS= read -r l; do mounts+=("$l"); done < /proc/self/mountinfo
i=0
for l in "${mounts[@]}"; do
  i=$((i+1)); read -r _ _ _ _ raw flags _ <<< "$l"; at=$raw
  printf -v at %b "${at//\\/\\0}"
  case $flags in ro|ro,*) continue;; esac
  for d in "${rw[@]}"; do [ "$d" != "$at" ] || continue 2; done
  mount -n -i -c -o "remount,bind,ro${flags#rw}" none "$at" && continue
  mountpoint -q -- "$at" || continue
  for m in "${mounts[@]:i}"; do read -r _ _ _ _ d _ <<< "$m"; [ "$d" != "$raw" ] || continue 2; done # one on top
  case ${l#* - } in autofs\ *|binfmt_misc\ *|cgroup*|proc\ *|sysfs\ *|tracefs\ *|debugfs\ *) ;; *) exit 1;; esac
done
cd "$p" || exit 1
drop=(); ! setpriv --bounding-set=-all --inh-caps=-all --securebits=+noroot true || \
  drop=(setpriv --bounding-set=-all --inh-caps=-all --securebits=+noroot)
echo in >&9
exec "${drop[@]}" bash -c "exec 2>&8 8>&- 9>&-; $build"
"""

# Around the build, in the paper's folder. Arguments: the build, LINKS, BOX, shell that prints the output folders of
# the user's latexmkrc, shell for a build with no box, "lua" for LuaTeX, "keep" to keep its font cache, the messages.
GUARD = r"""
build=$1 links=$2 box=$3 dirs=$4 nobox=$5 lua=$6 keep=$7 m_git=$8 m_out=$9 m_un=${10} m_hid=${11}
shopt -u patsub_replacement 2>/dev/null
p=$(pwd -P) || exit 1
one=$(printf "\001") nl="
"
top=$(git rev-parse --show-toplevel 2>/dev/null) && top=$(cd "$top" && pwd -P) || top=
gits=()
if [ -n "$top" ]; then
  for d in "$(git rev-parse --absolute-git-dir)" "$(git rev-parse --git-common-dir)"; do
    d=$(cd "$d" 2>/dev/null && pwd -P) && gits+=("$d")
  done
fi
under() { case "$1/" in "${2%/}"/*) return 0;; esac; return 1; }
say() { # a message, then links and where each leads
  m=$1; shift; n=0
  while [ $# -gt 0 ] && [ $n -lt 5 ]; do
    from=${1//$nl/ } to=${2//$nl/ }; l=${m//@LINK@/$from}; l=${l//@TARGET@/$to}
    printf "%s\n" "$l"; shift 2; n=$((n+1))
  done
  [ $# -eq 0 ] || echo "(and $(($#/2)) more)"
}
rw=("$p") ro=() bad=() hid=() out=()
if found=$({ [ -z "$top" ] || git -C "$top" ls-files -s -z; } 2>/dev/null |
    perl -e "$links" -- "$p" "$top" "${gits[@]}" 2>/dev/null); then
  while IFS= read -r l; do
    v=${l#?} k=${l%"${l#?}"}; v=${v//$one/$nl}
    case $k in
      W) rw+=("$v");;
      R) ro+=("$v");;
      G|H|N) link=${v#"$p"/}; [ -z "$top" ] || link=${link#"$top"/}; kind=$k;;
      T) case $kind in G) bad+=("$link" "$v");; H) hid+=("$link" "$v");; *) out+=("$link" "$v");; esac;;
    esac
  done <<< "$found"
else
  link=$(find . -type l 2>/dev/null | head -n 1)
  [ -z "$link" ] || { say "$m_un" "${link#./}" ""; exit 9; }
  [ ! -e .git ] || ro+=("$p/.git")
fi
[ ${#bad[@]} -eq 0 ] || { say "$m_git" "${bad[@]}"; exit 9; }
[ ${#hid[@]} -eq 0 ] || { say "$m_hid" "${hid[@]}"; exit 9; }
for d in "${gits[@]}"; do
  for w in "${rw[@]}"; do if under "$d" "$w" && ! under "$p" "$d"; then ro+=("$d"); fi; done
done

tmp= cache=; trap "[ -z \"\$tmp\" ] || rm -rf -- \"\$tmp\"" EXIT; trap "exit 143" HUP INT TERM
may() { d=$(mkdir -p -- "$1" 2>/dev/null; cd "$1" 2>/dev/null && pwd -P) && [ "$d" != / ] && rw+=("$d"); }
in=
if [ -r /proc/self/mountinfo ] && command -v unshare >/dev/null 2>&1 &&
    unshare -rm true 2>/dev/null && tmp=$(mktemp -d "${TMPDIR:-/tmp}/hpc-hub-build.XXXXXX" 2>/dev/null); then
  tmp=$(cd "$tmp" && pwd -P); rw+=("$tmp")
  IFS=: read -r -a more <<< "$HPCHUB_BUILD_DIRS"
  for d in "${more[@]}"; do case $d in /*) may "$d";; esac; done
  # the output folders of your own latexmkrc, when they are outside and no link of the repository leads there
  while IFS= read -r d; do
    case $d in ""|.|"$p"|"$p"/*) continue;; /*) ;; *) d="$p/$d";; esac
    d=$(perl -e "my @a; for (split m{/+}, shift) { next if \$_ eq q() || \$_ eq q(.);
      if (\$_ eq q(..)) { pop @a } else { push @a, \$_ } } print q(/) . join q(/), @a" -- "$d")
    ! under "$d" "$p" || continue
    if [ -n "$top" ] && under "$d" "$top" && [ "$(cd "$d" 2>/dev/null && pwd -P)" != "$d" ]; then continue; fi
    may "$d"
  done <<< "$(eval "$dirs")"
  var=$(kpsewhich -var-value=TEXMFVAR 2>/dev/null) fonts=$(kpsewhich -var-value=VARTEXFONTS 2>/dev/null)
  extra=(TMPDIR="$tmp" TMP="$tmp" TEMP="$tmp")
  if [ -n "$lua" ]; then
    # TeX writes no hidden file, but Lua code could: a paper right in the home folder has .bashrc there
    for d in "$p"/.[!.]*; do [ ! -e "$d" ] || [ -L "$d" ] || ro+=("$d"); done
    # a cache of its own for this paper: Lua code in a document could change what other papers read from a shared one
    mkdir -p "$tmp/tex"; cache=
    if [ -n "$keep" ]; then
      cache="${XDG_CACHE_HOME:-$HOME/.cache}/hpc-hub/tex/$(printf %s "$p" | cksum | tr -cd 0-9)"
      cache=$(mkdir -p "$cache" 2>/dev/null; cd "$cache" 2>/dev/null && pwd -P) && [ -w "$cache" ] || cache=
    fi
    # TEXMFVAR is where LuaTeX lets itself write outside the paper; the one of the user is still searched
    texhome=$(kpsewhich -var-value=TEXMFHOME 2>/dev/null)
    extra+=(TEXMFVAR="$tmp/tex" TEXMFCACHE="$tmp/tex${var:+:$var}" VARTEXFONTS="$tmp/tex/fonts")
    [ -z "$var" ] || extra+=(TEXMFHOME="{$var${texhome:+,$texhome}}")
    for d in "$var"/luatex-cache/*/names; do
      to="${cache:-$tmp/tex}${d#"$var"}"
      [ ! -d "$d" ] || [ -e "$to" ] || { mkdir -p "${to%/names}" && cp -R "$d" "$to"; } 2>/dev/null
    done
  elif [ -n "$fonts" ]; then may "$fonts"; fi
  { in=$(env "${extra[@]}" unshare -rm --propagation slave bash -c "$box" hpc-hub-box "$p" "$build" \
      "$cache" "${cache:+$tmp/tex}" ${#rw[@]} "${rw[@]}" "${ro[@]}" 9>&1 1>&7 7>&- 8>&2 2>/dev/null); code=$?; } 7>&1
fi
if [ -z "$in" ]; then
  [ ${#out[@]} -eq 0 ] || { say "$m_out" "${out[@]}"; exit 9; }
  eval "$nobox"
  bash -c "$build"; code=$?
elif [ $code -ne 0 ] && [ ${#out[@]} -gt 0 ]; then
  echo "note: a build reads what these links lead to, but does not write there, outside the paper:"
  say "  @LINK@ -> @TARGET@" "${out[@]}"
fi
if [ -n "$lua" ]; then # a .git file would point git at settings the document chose
  while IFS= read -r d; do
    [ -n "$d" ] && [ -f "$d" ] && [ ! -L "$d" ] || continue
    for r in "${ro[@]}"; do [ "$r" != "$p/${d#./}" ] || continue 2; done
    # git worktree add and git submodule add make one too, which names a place in a .git folder
    says=$(head -c 4096 "$d")
    case $says in */.git/*) case "/${says##*/.git/}/" in */../*) ;; *) continue;; esac;; esac
    mv -f -- "$d" "${d%.git}git-file-from-the-build" &&
      echo "note: the build made $d, which changes what git does here. It is now ${d%.git}git-file-from-the-build."
  done <<< "$(find . -name .git -type f 2>/dev/null)"
fi
exit $code
"""

SAYS = ("backend.latex.build.linkToGit", "backend.latex.build.linkOutside", "backend.latex.build.linkNotChecked",
        "backend.latex.build.linkToHidden")


def _says(key: str) -> str:
    return str(t(key, link="@LINK@", target="@TARGET@"))


def _pattern(key: str) -> re.Pattern:
    said = re.escape(_says(key)).replace("@LINK@", "(?P<link>.*)").replace("@TARGET@", "(?P<target>.*)")
    return re.compile(f"^{said}$")


def keep_inside(script: str, dirs: str = "", nobox: str = "", lua: bool = False, keep: bool = True) -> str:
    """Shell that runs the build script in the folder it is in, kept inside it. dirs: shell that prints the output
    folders your own latexmkrc sets, one a line. nobox: shell for a build that has no box. lua: LuaTeX runs, whose
    font cache is kept for the paper's next build with keep."""
    args = (script, LINKS, BOX, dirs, nobox, "lua" if lua else "", "keep" if keep else "", *map(_says, SAYS))
    return f"bash -c {shlex.quote(GUARD)} hpc-hub-build " + " ".join(map(shlex.quote, args))


def folder_in(top: str, sub: str) -> str:
    """Shell that goes to the folder sub of top, a repository's files, or says which link leads out of top."""
    before, _, after = _says("backend.latex.build.linkOutside").replace("@LINK@", sub).partition("@TARGET@")
    return (f'cd {shlex.quote(top)} && hb_top=$(pwd -P) && cd {shlex.quote(sub or ".")} && hb_at=$(pwd -P) && '
            '{ [ "$hb_at" = "$hb_top" ] || [ "${hb_at#"$hb_top"/}" != "$hb_at" ] || { '
            f'printf "%s%s%s\\n" {shlex.quote(before)} "$hb_at" {shlex.quote(after)}; exit {REFUSED}; }}; }}')


def refused(log: str) -> list[tuple[str, Text]]:
    """What stopped the build, from its log: (the link, the message)."""
    out = []
    for key in SAYS:
        rx = _pattern(key)
        for line in log.splitlines():
            m = rx.match(line)
            if m:
                out.append((m["link"], t(key, **m.groupdict())))
    return out
