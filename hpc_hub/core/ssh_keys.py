"""The phone's SSH key. The desktop makes it, adds its public half to the clusters that take keys, and puts it in
the QR code (pairing.py); the phone keeps it in ~/.ssh, where the asyncssh login finds it by itself.
One phone at a time: a new key replaces the last one on the cluster (they share COMMENT)."""

import os
import shlex
from pathlib import Path

COMMENT = "hpc-hub-phone"
# what the phone's key may do on the cluster: terminals, commands and the forwards VS Code and links use; no agent or
# X11 forwarding, no ~/.ssh/rc, and nothing a later OpenSSH adds (restrict, OpenSSH 7.2). No from=: the
# phone's address changes with every network it's on.
OPTIONS = "restrict,pty,port-forwarding"
SEED = 32  # bytes of an Ed25519 private key


def key_path() -> Path:
    return Path.home() / ".ssh" / "id_ed25519"


def new() -> bytes:
    return os.urandom(SEED)


def _key(seed: bytes):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    return Ed25519PrivateKey.from_private_bytes(seed)


def public_line(seed: bytes) -> str:
    from cryptography.hazmat.primitives import serialization as s
    return _key(seed).public_key().public_bytes(s.Encoding.OpenSSH, s.PublicFormat.OpenSSH).decode() + " " + COMMENT


def save(seed: bytes) -> None:
    """On the phone: the key from the code, in place of the one there was."""
    from cryptography.hazmat.primitives import serialization as s
    key = key_path()
    key.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = key.with_name(key.name + ".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
        f.write(_key(seed).private_bytes(s.Encoding.PEM, s.PrivateFormat.OpenSSH, s.NoEncryption()))
    os.replace(tmp, key)
    key.with_name(key.name + ".pub").write_text(public_line(seed) + "\n")


# a phone key's line with no options in front. Spaces, a tab or a carriage return (a file edited on Windows) around its
# parts change nothing for sshd, so they don't here either.
_S = "[[:space:]]"
_BARE = f"^{_S}*ssh-ed25519{_S}{_S}*[A-Za-z0-9+/=]*{_S}{_S}*{COMMENT}{_S}*$"
_ANY = f"{_S}{COMMENT}{_S}*$"  # a phone key's line, with options or without


# Copies that a command of _rewrite left when it was killed outright. One is removed only when every line of it is in
# the file as it is now, and only a plain file of yours, over a day old, with exactly such a name.
_TIDY = r"""
tidy() {
  r=$(readlink -f "$f" 2>/dev/null) && [ -f "$r" ] || return 0
  find "${r%/*}/." ! -name . -prune -type f -links 1 -user "$(id -u)" -mtime +0 \
    -name '*.hpchub.[A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9]' 2>/dev/null |
  while IFS= read -r c; do
    case $c in "${r%/*}/./${r##*/}.hpchub."??????) ;; *) continue ;; esac
    grep -qvxF -f "$r" "$c" 2>/dev/null
    [ $? -ne 1 ] || rm -f "$c"
  done
}
tidy
"""

# The cluster's half of _rewrite, in POSIX sh. new prints the new file made from "$b", and ok says whether "$f" has
# what it should; both are put in front, with f.
_REWRITE = r"""
same='~/.ssh/authorized_keys was left as it was'
kept='your keys in ~/.ssh/authorized_keys are as they were'
fail() { echo "$1" >&2; exit 1; }
for c in cat cksum cp dd find grep id ls mkdir mktemp mv readlink rm rmdir sed tail wc; do
  command -v "$c" >/dev/null 2>&1 || fail "$same: there is no $c here"
done
umask 077
f=$(readlink -f "$f") && [ -f "$f" ] && [ -w "$f" ] || fail "~/.ssh/authorized_keys can't be written"
t=; o=; q=; l=
host=$(uname -n 2>/dev/null) || host=
me=${host:-unknown}.$$
trap 'rm -f "$t" "$o" "$q"; [ -z "$l" ] || { rmdir "$l/$me" && rmdir "$l"; } 2>/dev/null' EXIT
trap 'exit 1' HUP INT TERM
t=$(mktemp "$f.hpchub.XXXXXX") || exit 1
# one file to the disk: an old sync takes no file and writes out every disk, so only where dd can't do it
if dd if=/dev/null of="$t" conv=notrunc,fsync 2>/dev/null
then flush() { dd if=/dev/null of="$1" conv=notrunc,fsync 2>/dev/null; }
else flush() { sync; }
fi
sum() { cksum < "$1"; }
size() { echo $(($(wc -c < "$1"))); }
blank() { m=$1; while [ "$m" -gt 0 ]; do echo || return 1; m=$((m-1)); done; }
# without the blank lines at its end
trimmed() { sed -e :a -e '/^\n*$/{$d;N;ba' -e '}' "$1"; }
# in place: the first z bytes, in one write. The file's length stays, so what is added at its end meanwhile stays too
put() { dd if="$1" of="$f" bs="$z" count=1 conv=notrunc 2>/dev/null && flush "$f"; }
first() { dd if="$f" bs="$z" count=1 2>/dev/null | cksum; }
# Another HPC Hub's command at the same file: its lock holds a folder named computer.process. On this computer it can
# be told whether that one still runs. Elsewhere it can't: a command takes a moment, so after 10 s it was stopped. A
# lock over a minute old was left behind in any case: another program may have that number by now.
lock() {
  mkdir "$f.hpchub.lock" 2>/dev/null || return 1
  mkdir "$f.hpchub.lock/$me" 2>/dev/null || { rmdir "$f.hpchub.lock"; return 1; }
  l=$f.hpchub.lock
}
mtime() { stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null; }
# over a minute older than what is written now: both times are the file server's, whose clock may not be this computer's
old() {
  { echo > "$t"; } 2>/dev/null
  now=$(mtime "$t"); was=$(mtime "$f.hpchub.lock")
  case $now:$was in :*|*:|*[!0-9:]*) return 1 ;; esac
  [ $((now-was)) -gt 60 ]
}
# still ours: a command that stood still for over a minute lost it, and another one may have written since
mine() { [ -z "$l" ] || [ -d "$l/$me" ]; }
began=$(date +%s 2>/dev/null)
# a second wait gets what is left of 15 s in all, as the sign-in waits 20: it takes no lock early, it gives up
turn() {
l=; i=0; late=; since=$(date +%s 2>/dev/null)
until lock; do
# not a folder, so no lock of ours, and nothing would ever take it away: go on without one
  if [ -h "$f.hpchub.lock" ] || { [ -e "$f.hpchub.lock" ] && [ ! -d "$f.hpchub.lock" ]; }; then break; fi
  h=$(ls "$f.hpchub.lock" 2>/dev/null); at=
  if [ -n "$host" ] && [ -n "$h" ] && [ "${h%.*}" = "$host" ]; then
    if kill -0 "${h##*.}" 2>/dev/null; then at=1; else i=100; fi
  fi
  if [ $i -ge 10 ] && old; then at=; i=100; fi
  if [ -n "$late" ] && [ $i -lt 100 ]; then at=1; i=100; fi
  if [ $i -ge 100 ]; then
    [ -z "$at" ] || fail "$same: another HPC Hub is still at work on it. Try again in a moment."
    printf '%s\n' "$h" | while IFS= read -r x; do [ -z "$x" ] || rmdir "$f.hpchub.lock/$x" 2>/dev/null; done
    rmdir "$f.hpchub.lock" 2>/dev/null
    lock || :
    break
  fi
  if sleep 0.1 2>/dev/null; then i=$((i+1)); else sleep 1; i=$((i+10)); fi
  # by the clock too: on a busy computer a hundred rounds take longer than a sign-in waits
  now=$(date +%s 2>/dev/null)
  if [ $i -ge 10 ] && [ $((${now:-0}-${since:-0})) -ge 10 ]; then i=100
  elif [ $i -ge 10 ] && [ $((${now:-0}-${began:-0})) -ge 15 ]; then late=1; fi
done
}
turn
n=0
while [ $n -lt 5 ]; do
  n=$((n+1)); w=; b=$f
  p=$(find "$f" -links 1 -user "$(id -u)")
  s=$(sum "$f")
  if [ -z "$p" ]; then
    [ -n "$q" ] || { o=$(mktemp "$f.hpchub.XXXXXX") && q=$(mktemp "$f.hpchub.XXXXXX"); } ||
      fail "$same: no room for a copy of it (is your home folder full?)"
    cat "$f" > "$o"; trimmed "$o" > "$q"; b=$q
    [ "$(sum "$f")" = "$s" ] || continue
    [ "$(sum "$o")" = "$s" ] && [ "$(trimmed "$o" | cksum)" = "$(sum "$q")" ] ||
      fail "$same: no room for a copy of it (is your home folder full?)"
  fi
  [ -n "$s" ] && cp -p "$f" "$t" && { chcon --reference="$f" "$t" 2>/dev/null || :; } && new > "$t" && flush "$t" &&
    w=$(sum "$t")
  v=$(new | cksum)
  [ "$(sum "$f")" = "$s" ] || continue
  [ -n "$s" ] && [ -n "$w" ] && [ "$v" = "$w" ] ||
    fail "$same: the new one couldn't be written (is your home folder full?)"
  if [ -n "$p" ]; then
    mine || { turn; continue; }
    mv -f "$t" "$f" || fail "$same"
  else
    z=$(size "$o"); e=$(size "$t")
    if [ "$e" -gt "$z" ]; then
      blank $((e-z)) >> "$f" 2>/dev/null || fail "$kept: there's no room for more (is your home folder full?)"
      continue
    fi
    blank $((z-e)) >> "$t" && flush "$t" && [ "$(size "$t")" = "$z" ] ||
      fail "$same: the new one couldn't be written (is your home folder full?)"
    [ "$(sum "$f")" = "$s" ] || continue
    mine || { turn; continue; }
    if put "$t"; then :
    elif [ "$(first)" = "$s" ] || { put "$o" && [ "$(first)" = "$s" ]; }; then
      fail "$kept: the new one couldn't be written"
    else
      tail -c +$((z+1)) "$f" >> "$t"
      k=$t; t=
      fail "$k has all of your keys: authorized_keys itself couldn't be written whole, so copy that file over it"
    fi
  fi
  if ok; then exit 0; fi
done
fail "~/.ssh/authorized_keys keeps changing, so the phone's key wasn't set there. Try again."
"""


def _script(text: str) -> str:
    """The script without its comments."""
    return "\n".join(line for line in text.splitlines() if line and not line.startswith("#"))


def _rewrite(new: str, ok: str) -> str:
    """Shell for the cluster: authorized_keys ($f) becomes what new (a command) makes of "$b", and ok (a command) finds
    what it should in it. The new file is written beside it, brought to the disk, read back and only then renamed over
    it, so a full home folder or a dropped connection leaves every key as it was. A file that changed meanwhile
    (another program added a key) is read again first, and one of these commands waits for another. A link stays a link
    (the file it leads to is replaced) and the file keeps its permissions and label.

    A file with a second name (a hard link) or another owner is written in place, or it would lose them: in one write
    of exactly the length it has, after blank lines were added when it must grow, and blank lines fill what it no
    longer needs. So a key another program adds at its end meanwhile is never written over or cut off. When that write
    fails the old lines are put back; only when that fails too, the whole new file is kept beside it, and named first
    in the message."""
    return f"new() {{ {new}; }}\nok() {{ {ok}; }}\n{_script(_REWRITE)}"


def restrict_command() -> str:
    """Shell for the cluster: a phone key added without OPTIONS (by an HPC Hub before them) gets them; no other line
    changes, and a file without such a key isn't written."""
    return (f"export LC_ALL=C; f=~/.ssh/authorized_keys; [ -f \"$f\" ] || exit 0\n{_script(_TIDY)}\n"
            f"grep -q '{_BARE}' \"$f\" || exit 0\n"
            + _rewrite(f"sed 's|{_BARE}|{OPTIONS} &|' \"$b\"", f"! grep -q '{_BARE}' \"$f\""))


def authorize_command(line: str) -> str:
    """Shell for the cluster: drop the last phone key from authorized_keys, add this one with OPTIONS."""
    whole = f"[ -z \"$(tail -c1 \"$b\")\" ] || tail -n1 \"$b\" | grep -q '{_ANY}' || echo"  # the last line's end
    line = shlex.quote(f"{OPTIONS} {line}")
    return ("export LC_ALL=C; umask 077; mkdir -p ~/.ssh; f=~/.ssh/authorized_keys; [ -e \"$f\" ] || : >> \"$f\"\n"
            f"{_script(_TIDY)}\n"
            + _rewrite(f"sed '/{_ANY}/d' \"$b\" && {{ {whole}; }} && echo {line}", f"grep -qxF -- {line} \"$f\""))
