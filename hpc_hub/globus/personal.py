"""Your own Globus collection: Globus Connect Personal started on a login node."""

import shlex

# Globus Connect Personal (unpacked in ~) on a login node, sharing home and the given folders read-write, but never
# home's dot files and folders (.ssh/authorized_keys, .bashrc, .profile, .config...), by ~ and by home's real path:
# a stolen Globus session could otherwise write a key or a line that runs at your next login (threat model C06).
# Its -restrict-paths rules: the longest matching path wins, so N~/.* beats rw~/ for ~/.ssh and all in it. A name
# is given exactly: a comma is %2C and a % is %25, and * ? [ ] (globs to it) are escaped with a backslash.
# Running already with other rules (you joined a group since, or an older HPC Hub shared all of home), or RESTART=1:
# start it again with these.
START = r"""
gcp=$(ls -d "$HOME"/globusconnectpersonal-*/ 2>/dev/null | sort -V | tail -1)
[ -n "$gcp" ] || { echo "Globus Connect Personal is not installed in your home folder there" >&2; exit 2; }
exact() { local s=${1//\\/\\\\}; s=${s//%/%25}; s=${s//,/%2C}; s=${s//\*/\\*}; s=${s//\?/\\?}; s=${s//\[/\\[}
  s=${s//]/\\]}; printf %s "$s"; }
allow="rw~/,N~/.*"
add() { case ",$allow," in *",$1,"*) ;; *) allow="$allow,$1";; esac; }  # once
for h in "$HOME" "$(cd && pwd -P)"; do [ -n "$h" ] && add "N$(exact "$h")/.*"; done
for p in "$@"; do
  r=$(readlink -f -- "$p" 2>/dev/null) || r=  # its real path, when there is one
  for q in "$p" "$r"; do [ -n "$q" ] && add "rw$(exact "$q")"; done
done
if "$gcp/globusconnectpersonal" -status >/dev/null 2>&1; then
  # what it runs with: the rest of its command line, as -restrict-paths comes last (a folder may have a space)
  now=$(ps -u "$USER" -o args= | sed -n 's/.*globusconnectpersonal -start -restrict-paths \(.*\)$/\1/p' | head -1)
  [ "${RESTART:-}" != 1 ] && { [ -z "$now" ] || [ "$now" = "$allow" ]; } && exit 0
  "$gcp/globusconnectpersonal" -stop >/dev/null 2>&1
  for _ in $(seq 10); do "$gcp/globusconnectpersonal" -status >/dev/null 2>&1 || break; sleep 1; done
fi
(cd "$gcp" && exec setsid nohup ./globusconnectpersonal -start -restrict-paths "$allow") >/dev/null 2>&1 </dev/null &
for _ in $(seq 20); do sleep 2; "$gcp/globusconnectpersonal" -status >/dev/null 2>&1 && exit 0; done
echo "Globus Connect Personal started but did not connect to Globus" >&2; exit 1
"""


def start_command(paths: list[str], restart: bool = False) -> str:
    run = ["bash", "-c", shlex.quote(START), "_", *map(shlex.quote, paths)]
    return " ".join(["RESTART=1"] * restart + run)


def denied(err: str) -> bool:
    """A folder your own collection doesn't share (yet)."""
    low = err.lower()
    return "permission denied" in low or "permissiondenied" in low or "not allowed" in low


def offline(err: str) -> bool:
    return "Globus Connect Personal" in err and "not currently connected" in err
