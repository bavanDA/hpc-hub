"""Saving is compare and swap on the sha the file was opened with; bytes that are not UTF-8 open read-only."""

import base64
import hashlib
import re
import sys
from dataclasses import dataclass

from ..core.file_names import unpack
from ..core.ssh import SshMaster
from ..core.sums import SUM, TOOLS
from ..core.text import t
from ..files import remote_fs
from ..files.remote_fs import FsError, q, q_start

MB = 1024 * 1024
LIMIT = 2 * MB if sys.platform == "android" else 8 * MB  # bigger files open read-only, showing their end
MAX_FOUND = 5000
SKIP_DIRS = (".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache",
             ".ipynb_checkpoints", ".tox", "build", "dist")

SHA = 'hpchub_sum < "$1"'  # after SUM; nothing when it can't be told

# $1 path, $2 limit: "META size mtime writable sha", then the bytes (the end of a big file) as base64. On stderr
# "CUT path" when a save of the file was killed while it wrote: where the text from before it is
OPEN_SH = remote_fs.LOCK_SH + remote_fs.CUT_SH + rf"""
set -o pipefail
[ -e "$1" ] || {{ echo "No such file" >&2; exit 1; }}
[ -d "$1" ] && {{ echo "That's a folder" >&2; exit 1; }}
at=$(readlink -f -- "$1" && printf x) && cut_save "${{at%?x}}" 2> /dev/null | sed 's/^/CUT /' >&2
[ -r "$1" ] || {{ echo "No read permission" >&2; exit 1; }}
st=$(stat -L -c '%s %Y' -- "$1") || exit 1
set -- "$1" "$2" $st
w=0; [ -w "$1" ] && w=1
sum=$({SHA})
[ -n "$sum" ] || {{ echo "HPC Hub can't check the file: it can't be read, or there is no {TOOLS} here" >&2; exit 1; }}
echo "META $3 $4 $w $sum"
if [ "$3" -gt "$2" ]; then tail -c "$2" -- "$1"; else cat -- "$1"; fi | base64 -w0
"""

# $1 path, $2 base sha ("" = a new file), $3 force (1/0), $4 how many bytes, $5 their sha; stdin is the new bytes.
# "CONFLICT sha mtime" when the file isn't what was opened, else "SAVED sha mtime". The bytes come first and the
# check last, under the lock: a slow upload would else go over what someone saved meanwhile. SAVED names the bytes
# sent, not the ones there now: the next save may have come in already. still() looks once more right before the swap,
# for a program that doesn't lock and a disk that can't. A sum that can't be made now is no CONFLICT: nobody has
# changed the file for all we know. Our own bytes go before the look at a name that someone else just made: a link to
# them would else count as the same text, saved already (save_bytes). The time at the end is one word, also when stat
# fails after it said it.
SAVE_SH = remote_fs.SAVE_STEPS_SH + rf"""
state() {{ if [ -e "$1" ]; then sum=$({SHA}); echo "${{sum:-?}} $(stat -L -c %Y -- "$1")"; else echo "- 0"; fi; }}
want=$2; force=$3; changed=
receive "$1" "$4" "$5" || exit 1
lock_file || exit 1
still() {{ [ "$force" = 1 ] || [ "$(sha_of "$1")" = "$want" ] || {{ changed=1; return 1; }}; }}
swap() {{ put_in_place || {{ [ -z "$changed" ] || conflict "$(state "$at")"; exit 1; }}; }}
conflict() {{
case $1 in "? "*|"$want "*) echo "HPC Hub couldn't check the file, so nothing was saved. Try again" >&2; exit 1;; esac
echo "CONFLICT $1"; exit 0; }}
if [ "$3" = 1 ]; then swap
else
  now=$(state "$at"); sha=${{now%% *}}; [ "$sha" = - ] && sha=
  if [ "$sha" != "$2" ]; then conflict "$now"; fi
  if [ -n "$2" ]; then swap
  else
    put_if_new; got=$?
    [ $got = 2 ] && {{ gone "$sent"; conflict "$(state "$at")"; }}
    [ $got = 0 ] || exit 1
  fi
fi
mtime=$(stat -L -c %Y -- "$at" 2>/dev/null)
echo "SAVED $5 ${{mtime:-0}}"
"""

# each path, by its place in the arguments (a name can hold a tab or a newline):
# "index<TAB>exists<TAB>size<TAB>mtime<TAB>sha"
STAT_SH = SUM + rf"""
i=0
for p in "$@"; do
  set -- "$p"
  if [ -f "$1" ]; then printf '%s\t1\t%s\t%s\n' "$i" "$(stat -L -c '%s	%Y' -- "$1")" "$({SHA})"
  else printf '%s\t0\t0\t0\t\n' "$i"; fi
  i=$((i + 1))
done
"""

# $1 path, $2 how many bytes, on stdin, $3 their sha
NEW_SH = remote_fs.SAVE_STEPS_SH + r"""
taken() { echo "A file with that name exists" >&2; exit 1; }
if [ -e "$1" ] || [ -L "$1" ]; then taken; fi
receive "$1" "$2" "$3" || exit 1
put_if_new; got=$?
[ $got = 2 ] && taken
exit $got
"""


@dataclass
class Opened:
    path: str
    text: str
    sha: str
    mtime: float
    size: int
    eol: str  # lf or crlf
    writable: bool
    readonly_reason: str
    lossy: bool
    cut: str = ""  # a save of it was killed halfway: where the text from before that save is
    cut_on: str = ""  # the node, when only that one has the text


@dataclass
class FileState:
    path: str
    exists: bool
    sha: str
    mtime: float
    size: int


def _mb(n: int) -> str:
    return f"{n / MB:g} MB"


def decode(data: bytes, size: int, limit: int, can_write: bool) -> tuple[str, str, bool, str]:
    """(text, eol, lossy, readonly_reason) for the bytes read; text keeps only \n (eol says what to write back)."""
    lossy, reason = False, ""
    if b"\0" in data[:8192]:
        return "", "lf", True, t("backend.code.notText")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        if size <= limit:
            return "", "lf", True, t("backend.code.notUtf8")
        text = data.decode("utf-8", "replace")  # the end of a big file may start mid character
    if size > limit:
        text = text.split("\n", 1)[1] if "\n" in text else text  # drop the cut first line
        reason = t("backend.code.tooBig", size=_mb(limit))
    elif not can_write:
        reason = t("backend.code.noWrite")
    # crlf only when every line ends in CRLF; a file with mixed line ends stays as it is (eol lf, its CRs kept in
    # the text), so saving it unchanged writes the same bytes
    lf = text.count("\n")
    eol = "crlf" if lf and text.count("\r\n") == lf else "lf"
    return (text.replace("\r\n", "\n") if eol == "crlf" else text), eol, lossy, reason


def encode(text: str, eol: str) -> bytes:
    """decode's text back to bytes: each \n as CRLF for a CRLF file (a CR already before it is the file's own)."""
    return (text.replace("\n", "\r\n") if eol == "crlf" else text).encode("utf-8")


def open_file(ssh: SshMaster, path: str, limit: int = LIMIT) -> Opened:
    res = ssh.run(f"bash -c {q(OPEN_SH)} _ {q(path)} {int(limit)}", timeout=300, fast=True)
    if res.returncode != 0:
        err = res.stderr.strip().splitlines()
        raise FsError(err[-1] if err else t("backend.code.openFailed"))
    meta, _, body = res.stdout.partition("\n")
    parts = meta.split()
    if len(parts) != 5 or parts[0] != "META":
        raise FsError(t("backend.code.openFailed"))
    size, mtime, can_write, sha = int(parts[1]), float(parts[2]), parts[3] == "1", parts[4]
    data = base64.b64decode(body.strip())
    if size <= limit and hashlib.sha256(data).hexdigest() != sha:
        raise FsError(t("backend.code.changedWhileRead"))
    text, eol, lossy, reason = decode(data, size, limit, can_write)
    cut = [line[4:].partition("\t") for line in res.stderr.splitlines() if line.startswith("CUT ")]
    return Opened(path, text, sha, mtime, size, eol, not reason and not lossy, reason, lossy,
                  "\n".join(c[0] for c in cut), next((c[2] for c in cut if c[2]), ""))


def told(ssh: SshMaster, cut: str) -> None:
    """The person knows where the texts of Opened.cut are: the next open doesn't say it again."""
    places = " ".join(q(f.rsplit("/", 1)[0] + "/told") for f in cut.split("\n"))
    ssh.run(f"touch -- {places}", timeout=30)


def _state(words: list[str]) -> tuple[str, float]:
    sha = "" if words[0] == "-" else words[0]
    return sha, float(words[1])


def save(ssh: SshMaster, path: str, text: str, base_sha: str, eol: str = "lf", force: bool = False) -> dict:
    """{saved: True, sha, mtime}, or {saved: False, conflict: True, sha, mtime} (sha "" = the file is gone)."""
    return save_bytes(ssh, path, encode(text, eol), base_sha, force)


def save_bytes(ssh: SshMaster, path: str, data: bytes, base_sha: str, force: bool = False) -> dict:
    out = remote_fs.pipe(ssh, SAVE_SH, [path, base_sha, "1" if force else "0", *remote_fs.sizes(data)], data).split()
    if len(out) != 3 or out[0] not in ("SAVED", "CONFLICT"):
        raise FsError(t("backend.code.saveFailed"))
    sha, mtime = _state(out[1:])
    # the same text is there already: an earlier save arrived, but the connection broke before its answer
    if out[0] == "CONFLICT" and sha != hashlib.sha256(data).hexdigest():
        return {"saved": False, "conflict": True, "sha": sha, "mtime": mtime}
    return {"saved": True, "sha": sha, "mtime": mtime}


def stat(ssh: SshMaster, paths: list[str]) -> list[FileState]:
    if not paths:
        return []
    res = ssh.run(f"bash -c {q(STAT_SH)} _ " + " ".join(q(p) for p in paths), timeout=120, fast=True)
    out = []
    for line in res.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 5 and parts[0].isdigit() and int(parts[0]) < len(paths):
            i, exists, size, mtime, sha = parts
            out.append(FileState(paths[int(i)], exists == "1", sha, float(mtime or 0), int(size or 0)))
    return out


def new_file(ssh: SshMaster, path: str, text: str = "") -> None:
    data = text.encode("utf-8")
    remote_fs.pipe(ssh, NEW_SH, [path, *remote_fs.sizes(data)], data)


def _glob(text: str) -> str:
    return re.sub(r"([*?\[\]\\])", r"\\\1", text)


def find_command(root: str, query: str, cap: int = MAX_FOUND) -> str:
    prune = " -o ".join(f"-name {q(d)}" for d in SKIP_DIRS)
    name = f"-iname {q('*' + _glob(query.strip()) + '*')} " if query.strip() else ""
    # -H and -mindepth: the open folder itself may be a link, or be called build
    return (f"timeout 30 find -H {q_start(root)} -mindepth 1 -type d \\( {prune} \\) -prune -o -type f {name}-print0 "
            # NUL and newline change places for head, which counts lines (a Mac's has no -z)
            f"2>/dev/null | tr '\\0\\n' '\\n\\0' | head -n {int(cap)} | tr '\\0\\n' '\\n\\0' | base64")


def find_files(ssh: SshMaster, root: str, query: str = "", cap: int = MAX_FOUND) -> list[dict]:
    """Files under root whose name has query in it (any case), shortest names first."""
    paths = unpack(ssh.read(find_command(root, query, cap), timeout=60).stdout).split("\0")
    found = [{"path": p, "name": p.rsplit("/", 1)[-1]} for p in paths if p]
    return sorted(found, key=lambda f: (len(f["name"]), f["path"]))



