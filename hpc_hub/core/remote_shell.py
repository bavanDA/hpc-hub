"""How a command line reaches a cluster or a server, whatever its login shell is and whatever that shell prints.

sshd hands every command to your login shell there. That broke two ways: tcsh and fish can't read the bash that HPC
Hub writes, and a start file that prints something (a greeting in ~/.bashrc) puts it in front of the command's own
output, where it was read as data. So each command goes as one plain call every shell reads the same way, which
prints a mark and then runs the command in bash; what came before the mark is dropped (Output). macOS and the BSDs
have their own stat and base64: TOOLS gives them the two GNU options HPC Hub uses."""

import secrets

LIMIT = 1 << 20  # bytes held while waiting for the mark; past it the output is handed on as it is

LONGEST = 120_000  # bytes Linux takes as one word of a program's arguments (128 KiB), which sshd makes of the line

# bash functions, made only on a system without GNU tools; exported, so a "bash -c" inside a command has them too
TOOLS = (
    'case ${OSTYPE-} in darwin*|*bsd*|dragonfly*) '
    'stat() { local l= f=; while [ $# -gt 0 ]; do case $1 in -L) l=-L;; -c) f=$2; shift;; -c*) f=${1#-c};; '
    '--) shift; break;; *) break;; esac; shift; done; [ -n "$f" ] || { command stat $l "$@"; return; }; '
    'f=${f//%s/%z}; f=${f//%Y/%m}; f=${f//%a/%Lp}; f=${f//%G/%Sg}; f=${f//%U/%Su}; f=${f//%y/%Sm}; '
    'command stat $l -f "$f" -- "$@"; }; '
    'base64() { if [ "${1-}" = -w0 ]; then shift; ( set -o pipefail; command base64 "$@" | tr -d "\\n" ); '
    'else command base64 "$@"; fi; }; '
    'export -f stat base64;; esac'
)

# sh, which every system has: the mark ($0) on both outputs, the command put together from its lines, then bash
_RUN = ('[ -z "$0" ] || { printf "%s:" "$0"; printf "%s:" "$0" >&2; }; n=$(printf "\\012x"); n=${n%x}; c=$1; shift; '
        'for l; do c=$c$n$l; done; '
        'if command -v bash >/dev/null 2>&1; then exec bash --norc --noprofile -c "$c"; fi; exec sh -c "$c"')


def word(text: str) -> str:
    """text as one word for sh, bash, zsh, ksh, csh, tcsh and fish alike. shlex.quote is for sh only: inside single
    quotes csh still reads "!" and fish still reads a backslash, so those go outside them. No newline: csh has no
    way to quote one that sh reads the same (line sends a command's lines as words)."""
    if "\n" in text:
        raise ValueError("a newline can't be quoted for every shell")
    out, plain = [], ""
    for ch in text:
        if ch in "'\\!":
            if plain:
                out.append(f"'{plain}'")
                plain = ""
            out.append("\\" + ch)
        else:
            plain += ch
    if plain or not out:
        out.append(f"'{plain}'")
    return "".join(out)


def new_mark() -> str:
    return f"HPCHUB_OUT_{secrets.token_hex(8)}"


def line(command: str, mark: str = "") -> str:
    """The command line to send for command (bash text). mark: printed before its output, for Output to find; ""
    where nothing reads the output (a terminal). A command so long that only its own text fits goes as it is."""
    lines = f"{TOOLS}\n{command}".split("\n")
    sent = " ".join(["exec", "sh", "-c", word(_RUN), word(mark), *(word(x) for x in lines)])
    return sent if len(sent.encode("utf-8", "surrogatepass")) < LONGEST else command


class Output:
    """One output of a line(command, mark): feed gives the command's own bytes, without what a start file printed
    before them. end gives what is left: everything, when the mark never came (the shell didn't get that far, and
    what it said is the reason)."""

    def __init__(self, mark: str):
        # with the colon only _RUN prints: a shell that echoes its command lines shows the mark without it
        self._mark = f"{mark}:".encode()
        self._held: bytearray | None = bytearray()

    def feed(self, data: bytes) -> bytes:
        if self._held is None:
            return data
        start = max(0, len(self._held) - len(self._mark))
        self._held += data
        at = self._held.find(self._mark, start)
        if at >= 0:
            out = bytes(self._held[at + len(self._mark):])
        elif len(self._held) > LIMIT:
            out = bytes(self._held)
        else:
            return b""
        self._held = None
        return out

    def end(self) -> bytes:
        held, self._held = self._held, None
        return bytes(held or b"")

    def whole(self, data: bytes) -> bytes:
        return self.feed(data) + self.end()
