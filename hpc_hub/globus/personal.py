"""Your own Globus collection: Globus Connect Personal started on a login node."""

import shlex

# Globus Connect Personal (unpacked in ~) on a login node, sharing home read-only and the given storage folders
# (project, scratch) read-write. Its
# -restrict-paths rules: R/W/N before each path, the longest matching path wins, and a rule covers all inside it.
#
# HOME_RULE: how home itself is shared: "r", read-only (copied from, never written to; "rw" would be read-write).
# Never shared, by ~ and by home's real
# path: home's dot files and folders (.ssh, .bashrc, .profile, .config, .local...: settings, not data), and
# RUNS_CODE, the folders in home that programs run from: Globus Connect Personal's own (HPC Hub runs it), ~/bin,
# the VS Code command line HPC Hub installs (compute/vscode_job.py) and the conda installs a login shell starts;
# one that is a link is kept out by what it leads to too.
HOME_RULE = "r"
RUNS_CODE = ("globusconnectpersonal-*", "bin", "vscode_cli", "micromamba", "miniconda*", "anaconda*", "miniforge*",
             "mambaforge*")
# A storage folder is shared read-write only when it is a folder of yours itself (not a link, which may lead
# anywhere) and not inside home (home's own rules cover that).
# A name is given exactly: a comma is %2C and a % is %25, and * ? [ ] (globs to it) are escaped with a backslash.
# Running already with other rules, or RESTART=1: stopped, and the newest install started with these. Other rules:
# you joined a group since, an older HPC Hub shared more, or you started it yourself (with no -restrict-paths its
# rules are NONE, so HPC Hub's Start applies its own). The rules it runs with are read from the command line in /proc
# of the gc.py running from any globusconnectpersonal-* folder in home, older installs too (NUL-separated, so a
# space in a folder's name is kept). One running that can't be found there is left as it is.
_START = r"""
gcp=$(ls -d "$HOME"/globusconnectpersonal-*/ 2>/dev/null | sort -V | tail -1)
[ -n "$gcp" ] || { echo "Globus Connect Personal is not installed in your home folder there" >&2; exit 2; }
exact() { local s=${1//\\/\\\\}; s=${s//%/%25}; s=${s//,/%2C}; s=${s//\*/\\*}; s=${s//\?/\\?}; s=${s//\[/\\[}
  s=${s//]/\\]}; printf %s "$s"; }
real_home=$(cd && pwd -P)
allow="@HOME_RULE@~/,N~/.*"
add() { case ",$allow," in *",$1,"*) ;; *) allow="$allow,$1";; esac; }  # once
for n in @RUNS@; do add "N~/$n"; done
for h in "$HOME" "$real_home"; do
  [ -n "$h" ] || continue
  e=$(exact "${h%/}"); add "N$e/.*"
  for n in @RUNS@; do add "N$e/$n"; done
done
for n in @RUNS@; do  # one that is a link (to a bigger disk): what it leads to as well
  for f in "$HOME"/$n; do [ -e "$f" ] && r=$(cd -- "$f" 2>/dev/null && pwd -P) && add "N$(exact "$r")"; done
done
in_home() { case "$1/" in "${HOME%/}"/*|"${real_home%/}"/*) return 0;; esac; return 1; }
for p in "$@"; do
  [ ! -L "$p" ] && [ -d "$p" ] && [ -O "$p" ] || continue
  r=$(cd -- "$p" 2>/dev/null && pwd -P) || continue
  in_home "$p" || in_home "$r" && continue
  for q in "$p" "$r"; do add "rw$(exact "$q")"; done
done
found= now= run= pid=
for d in /proc/[0-9]*; do
  [ -O "$d" ] || continue
  run=
  for g in "$HOME"/globusconnectpersonal-*/; do [ "$d/cwd" -ef "$g" ] && { run=$g; break; }; done
  [ -n "$run" ] || continue
  { IFS= read -r -d '' a0 && IFS= read -r -d '' a1 && IFS= read -r -d '' a2 && IFS= read -r -d '' a3; } \
    < "$d/cmdline" 2>/dev/null || continue
  case $a1 in ./gc.py|*/gc.py) found=1 now=$a3 pid=${d#/proc/}; break;; esac
done
[ -n "$found" ] || run=
if [ -n "$found" ] || "$gcp/globusconnectpersonal" -status >/dev/null 2>&1; then
  [ "${RESTART:-}" != 1 ] && { [ -z "$found" ] || [ -z "$now" ] || [ "$now" = "$allow" ]; } && exit 0
  "${run:-$gcp}/globusconnectpersonal" -stop >/dev/null 2>&1  # by the install it runs from
  for _ in $(seq 10); do
    if [ -n "$pid" ]; then kill -0 "$pid" 2>/dev/null || break
    else "$gcp/globusconnectpersonal" -status >/dev/null 2>&1 || break; fi
    sleep 1
  done
fi
(cd "$gcp" && exec setsid nohup ./globusconnectpersonal -start -restrict-paths "$allow") >/dev/null 2>&1 </dev/null &
for _ in $(seq 20); do sleep 2; "$gcp/globusconnectpersonal" -status >/dev/null 2>&1 && exit 0; done
echo "Globus Connect Personal started but did not connect to Globus" >&2; exit 1
"""
START = _START.replace("@HOME_RULE@", HOME_RULE).replace("@RUNS@", " ".join(map(shlex.quote, RUNS_CODE)))


def start_command(paths: list[str], restart: bool = False) -> str:
    run = ["bash", "-c", shlex.quote(START), "_", *map(shlex.quote, paths)]
    return " ".join(["RESTART=1"] * restart + run)


def denied(err: str) -> bool:
    """A folder your own collection doesn't share (yet)."""
    low = err.lower()
    return "permission denied" in low or "permissiondenied" in low or "not allowed" in low


def offline(err: str) -> bool:
    return "Globus Connect Personal" in err and "not currently connected" in err
