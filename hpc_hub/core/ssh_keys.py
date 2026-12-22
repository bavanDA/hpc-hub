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


# The cluster's half of _rewrite, in POSIX sh. new prints the new file and ok says whether "$f" has what it should;
# both are put in front, with f.
_REWRITE = r"""
same='~/.ssh/authorized_keys was left as it was'
fail() { echo "$1" >&2; exit 1; }
for c in cat cksum cp dd find grep id mktemp mv readlink rm sed tail wc; do
  command -v "$c" >/dev/null 2>&1 || fail "$same: there is no $c here"
done
umask 077
f=$(readlink -f "$f") && [ -f "$f" ] && [ -w "$f" ] || fail "~/.ssh/authorized_keys can't be written"
t=; o=; l=
trap 'rm -f "$t" "$o"; [ -z "$l" ] || rmdir "$l" 2>/dev/null' EXIT
t=$(mktemp "$f.hpchub.XXXXXX") || exit 1
# one file to the disk: an old sync takes no file and writes out every disk, so only where dd can't do it
if dd if=/dev/null of="$t" conv=notrunc,fsync 2>/dev/null
then flush() { dd if=/dev/null of="$1" conv=notrunc,fsync 2>/dev/null; }
else flush() { sync; }
fi
sum() { cksum < "$1"; }
# in place, never emptied first: it still has the room it had, so what was there can be put back
put() {
  dd if="$1" of="$f" conv=notrunc 2>/dev/null && dd if=/dev/null of="$f" bs=1 seek=$(($(wc -c < "$1"))) 2>/dev/null &&
    flush "$f" && [ "$(sum "$f")" = "$(sum "$1")" ]
}
# another HPC Hub's command at the same file: it takes a moment, so a lock 5 s old was left by one that was stopped
lock() { mkdir "$f.hpchub.lock" 2>/dev/null && l=$f.hpchub.lock; }
i=0
until lock; do
  [ $i -lt 50 ] || { rmdir "$f.hpchub.lock" 2>/dev/null; lock; break; }
  if sleep 0.1 2>/dev/null; then i=$((i+1)); else sleep 1; i=$((i+10)); fi
done
n=0
while [ $n -lt 5 ]; do
  n=$((n+1)); w=
  s=$(sum "$f") && cp -p "$f" "$t" && { chcon --reference="$f" "$t" 2>/dev/null || :; } && new > "$t" && flush "$t" &&
    w=$(sum "$t")
  v=$(new | cksum)
  p=$(find "$f" -links 1 -user "$(id -u)")
  [ "$(sum "$f")" = "$s" ] || continue
  [ -n "$s" ] && [ -n "$w" ] && [ "$v" = "$w" ] ||
    fail "$same: the new one couldn't be written (is your home folder full?)"
  if [ -n "$p" ]; then mv -f "$t" "$f" || fail "$same"
  else
    o=$(mktemp "$f.hpchub.XXXXXX") && cat "$f" > "$o" && [ "$(sum "$o")" = "$s" ] ||
      fail "$same: no room for a copy of it (is your home folder full?)"
    if put "$t"; then :
    elif put "$o"; then fail "$same: the new one couldn't be written (is your home folder full?)"
    else k=$t; t=
      fail "$k has all of your keys: authorized_keys itself couldn't be written whole, so copy that file over it"
    fi
    rm -f "$o"
  fi
  if ok; then exit 0; fi
done
fail "~/.ssh/authorized_keys keeps changing, so the phone's key wasn't set there. Try again."
"""


def _rewrite(new: str, ok: str) -> str:
    """Shell for the cluster: authorized_keys ($f) becomes what new (a command) prints, and ok (a command) finds what
    it should in it. The new file is written beside it, brought to the disk, read back and only then renamed over it,
    so a full home folder or a dropped connection leaves every key as it was. A file that changed meanwhile (another
    program added a key) is read again first, and one of these commands waits for another. A link stays a link (the
    file it leads to is replaced) and the file keeps its permissions and label. A file with a second name (a hard link)
    or another owner is written in place, or it would lose them, and put back when that fails; only when that fails
    too, the whole new file is kept beside it, and named first in the message."""
    script = "\n".join(line for line in _REWRITE.splitlines() if line and not line.startswith("#"))
    return f"new() {{ {new}; }}\nok() {{ {ok}; }}\n{script}"


def restrict_command() -> str:
    """Shell for the cluster: a phone key added without OPTIONS (by an HPC Hub before them) gets them; no other line
    changes, and a file without such a key isn't written."""
    return (f"export LC_ALL=C; f=~/.ssh/authorized_keys; [ -f \"$f\" ] || exit 0; grep -q '{_BARE}' \"$f\" || exit 0\n"
            + _rewrite(f"sed 's|{_BARE}|{OPTIONS} &|' \"$f\"", f"! grep -q '{_BARE}' \"$f\""))


def authorize_command(line: str) -> str:
    """Shell for the cluster: drop the last phone key from authorized_keys, add this one with OPTIONS."""
    whole = f"[ -z \"$(tail -c1 \"$f\")\" ] || tail -n1 \"$f\" | grep -q '{_ANY}' || echo"  # the last line's end
    line = shlex.quote(f"{OPTIONS} {line}")
    return ("export LC_ALL=C; umask 077; mkdir -p ~/.ssh; f=~/.ssh/authorized_keys; [ -e \"$f\" ] || : >> \"$f\"\n"
            + _rewrite(f"sed '/{_ANY}/d' \"$f\" && {{ {whole}; }} && echo {line}", f"grep -qxF -- {line} \"$f\""))
