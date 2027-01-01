"""How an agent on a cluster reaches HPC Hub on this computer, so that the API key never leaves it (key_proxy.py adds
the key here). Two small programs run on the agent's node, both with the node's own Python and nothing else:

HOLDER belongs to the agent's tab. It listens on 127.0.0.1 for as long as the tab lives, so no other program can take
that address while this computer is away. It lets in only programs of your own account, and passes each connection on
to LINK's socket file. Nobody there: it answers 503, which the agent tries again by itself. When the tab ends, it gives
the pass back.

LINK is the other end of one SSH stream (SshMaster.open_stream). It listens on a socket file in your private folder
and carries every connection made there over the stream, in frames: 4 bytes connection, 1 byte kind, 4 bytes length.

Files, in ~/.hpc-hub/agent-keys (0700): <tab> holds the tab's pass, the name of the link and when the pass ends,
<link>.sock is the link's socket, holder.py is HOLDER."""

import base64
import queue
import re
import shlex
import socket
import struct
import threading
from collections.abc import Callable

from ..core.hub_dir import PRIVATE
from ..core.ssh import NODE_SSH
from ..core.text import t

DIR = ".hpc-hub/agent-keys"  # under $HOME
HOLDER_FILE = "holder.py"
HEAD = struct.Struct("!IBI")
READY, OPEN, DATA, END = 0, 1, 2, 3
CHUNK = 65536
MAX_FRAME = 1024 * 1024
NODE_ALIVE = "-o ServerAliveInterval=15 -o ServerAliveCountMax=4"
SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
STOPPED = "stopped"  # in a tab's file instead of a link's name: you took its pass back
STUCK = 20  # seconds a reader here may take no byte before its connection is closed

HOLDER = r"""import json, os, socket, sys, threading, time
folder, tab, shell = sys.argv[1], sys.argv[2], int(sys.argv[3])
away, words = sys.argv[4], {"stopped": sys.argv[5], "time": sys.argv[6]}
os.chdir(os.path.expanduser(folder))
with open(tab) as f:
    token = f.readline().strip()
ears = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
ears.bind(("127.0.0.1", 0))
ears.listen(64)
port = ears.getsockname()[1]
if os.fork():
    print(port, flush=True)
    os._exit(0)
os.setsid()  # Ctrl-C in the tab is for the agent, not for this
null = os.open(os.devnull, os.O_RDWR)
for fd in (0, 1, 2):
    os.dup2(null, fd)


def mine(peer):
    want = "0100007F:%04X" % peer, "0100007F:%04X" % port
    try:
        with open("/proc/net/tcp") as f:
            for line in f:
                part = line.split()
                if (part[1], part[2]) == want:
                    return int(part[7]) == os.getuid()
    except (OSError, IndexError, ValueError):
        pass
    return False


def link():
    try:
        with open(tab) as f:
            _, name, ends = f.read().split("\n")[:3]
        if name == "stopped":
            return name
        if time.time() >= int(ends):
            return "time"
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(name + ".sock")
        return s
    except (OSError, ValueError):
        return None


def refuse(c, status, kind, words):
    c.settimeout(10)
    got = b""
    while b"\r\n\r\n" not in got and len(got) < 65536:
        more = c.recv(65536)
        if not more:
            return
        got += more
    head, _, rest = got.partition(b"\r\n\r\n")
    left = 0
    for line in head.split(b"\r\n"):
        if line.lower().startswith(b"content-length:"):
            left = min(int(line.split(b":")[1]), 1 << 26) - len(rest)
    while left > 0:
        more = c.recv(65536)
        if not more:
            return
        left -= len(more)
    body = json.dumps({"type": "error", "error": {"type": kind, "message": words}}).encode()
    c.sendall(b"HTTP/1.1 " + status + b"\r\nContent-Type: application/json\r\nConnection: close\r\n"
              b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)


def copy(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    for s in (a, b):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def serve(c, peer):
    try:
        if mine(peer):
            s = link()
            if s is None:
                refuse(c, b"503 Service Unavailable", "api_error", away)
            elif isinstance(s, str):
                refuse(c, b"403 Forbidden", "permission_error", words[s])
            else:
                with s:
                    t = threading.Thread(target=copy, args=(s, c), daemon=True)
                    t.start()
                    copy(c, s)
                    t.join()
    except (OSError, ValueError):
        pass
    finally:
        c.close()


def watch():
    while True:
        time.sleep(3)
        try:
            os.kill(shell, 0)
        except OSError:
            goodbye()
            os._exit(0)


def goodbye():
    # the tab ended: its pass isn't needed any more. HPC Hub away: again, until the pass is over or not this tab's
    while True:
        try:
            with open(tab) as f:
                if f.readline().strip() != token:
                    return
        except OSError:
            return
        s = link()
        if isinstance(s, str):
            return
        if s is not None:
            try:
                s.settimeout(10)
                s.sendall(b"DELETE /tab HTTP/1.1\r\nAuthorization: Bearer " + token.encode() +
                          b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                if s.recv(1000):
                    return
            except OSError:
                pass
            finally:
                s.close()
        time.sleep(20)


threading.Thread(target=watch, daemon=True).start()
while True:
    try:
        c, (host, peer) = ears.accept()
        threading.Thread(target=serve, args=(c, peer), daemon=True).start()
    except OSError:
        time.sleep(0.2)
"""

LINK = r"""import os, queue, socket, struct, sys, threading
folder, name = sys.argv[1], sys.argv[2] + ".sock"
head = struct.Struct("!IBI")
os.umask(0o077)
os.chdir(os.path.expanduser(folder))
try:
    os.unlink(name)
except OSError:
    pass
ears = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
ears.bind(name)
ears.listen(64)
made = os.stat(name).st_ino
out, conns, ids = threading.Lock(), {}, threading.Lock()


def say(n, kind, data=b""):
    view = memoryview(head.pack(n, kind, len(data)) + data)
    with out:
        while view:
            view = view[os.write(1, view):]


def leave():
    try:
        if os.stat(name).st_ino == made:
            os.unlink(name)
    except OSError:
        pass
    os._exit(0)


def read(n, c):
    try:
        while True:
            data = c.recv(65536)
            if not data:
                break
            say(n, 2, data)
    except OSError:
        pass
    with ids:
        q = conns.pop(n, None)
    if q:
        q.put(None)
    try:
        say(n, 3)
    except OSError:
        leave()


def write(c, q):
    while True:
        data = q.get()
        if data is None:
            break
        try:
            c.sendall(data)
        except OSError:
            break
    try:
        c.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    c.close()


def accept():
    n = 0
    while True:
        try:
            c, _ = ears.accept()
        except OSError:
            continue
        n += 1
        q = queue.Queue()
        with ids:
            conns[n] = q
        try:
            say(n, 1)
        except OSError:
            leave()
        threading.Thread(target=read, args=(n, c), daemon=True).start()
        threading.Thread(target=write, args=(c, q), daemon=True).start()


def take(size):
    got = b""
    while len(got) < size:
        more = os.read(0, size - len(got))
        if not more:
            leave()
        got += more
    return got


try:
    say(0, 0)
    threading.Thread(target=accept, daemon=True).start()
    while True:
        n, kind, size = head.unpack(take(head.size))
        data = take(size)
        with ids:
            q = conns.get(n) if kind == 2 else conns.pop(n, None)
        if q:
            q.put(data if kind == 2 else None)
except OSError:
    pass
leave()
"""

PYTHON = 'py=$(command -v python3 || echo /usr/libexec/platform-python); '


def _code(script: str) -> str:
    """One line a shell of any kind passes on whole."""
    return f"import base64; exec(base64.b64decode('{base64.b64encode(script.encode()).decode()}'))"


def _safe(name: str) -> str:
    if not SAFE.fullmatch(name):
        raise ValueError(f"Not a name for a file: {name!r}")
    return name


def link_command(link: str, node: str = "") -> str:
    """The command of the SSH stream: LINK on the agent's node ("" = the server itself)."""
    script = f'{PRIVATE} && mkdir -p -m 700 "$HOME/{DIR}" && {PYTHON}' \
             f'exec "$py" -I -c "{_code(LINK)}" "$HOME/{DIR}" {_safe(link)}'
    line = f"exec sh -c {shlex.quote(script)}"
    return f"exec {NODE_SSH} {NODE_ALIVE} -- {shlex.quote(_safe(node))} {shlex.quote(line)}" if node else line


# A tab's file, from stdin: its pass is never on a command line. After its three lines comes HOLDER, into a file too, as
# tmux takes no command over about 16 kB. Files of tabs a month old go.
WRITE = (f'umask 077 && {PRIVATE} && mkdir -p -m 700 "$HOME/{DIR}" && cd "$HOME/{DIR}" && '
         f'{{ find . -type f -mtime +30 -delete 2>/dev/null; true; }} && IFS= read -r a && IFS= read -r b && '
         f'IFS= read -r c && printf "%s\\n" "$a" "$b" "$(($(date +%s) + c))" > "$1.new" && mv "$1.new" "$1" && '
         f'cat > "$1.py.new" && '
         f'if [ -s "$1.py.new" ]; then mv "$1.py.new" {HOLDER_FILE}; else rm -f "$1.py.new"; fi')


def tab_file(token: str, link: str, seconds: int = 0) -> bytes:
    """seconds: how long the pass is good, counted there, whatever that clock says."""
    return f"{token}\n{_safe(link)}\n{int(seconds)}\n{'' if link == STOPPED else HOLDER}".encode()


def has_file(tab: str) -> str:
    """Says "here" when the tab was started with the key that stays here."""
    return f'test -f "$HOME/{DIR}/{_safe(tab)}" && echo here; true'


def had_file(tag: str) -> str:
    """The same for a chat (the start of its id, which its tabs' names end in), also when its tab has ended."""
    return f'ls "$HOME/{DIR}/" 2>/dev/null | grep -q -- {shlex.quote("-" + _safe(tag) + "$")} && echo here; true'


def remove(tab: str) -> str:
    return f'rm -f "$HOME/{DIR}/{_safe(tab)}"'


def forget(tag: str) -> str:
    """Removes what had_file looks for: the files of all of a chat's tabs, those of jobs that have ended too."""
    return f'rm -f "$HOME/{DIR}/"*-{_safe(tag)}'


def claude_env(tab: str) -> str:
    """Shell in front of Claude's line: starts HOLDER for this tab and points Claude at it, with the tab's pass
    instead of a key. It fails aloud, and Claude doesn't start: it must not use another sign-in without a word."""
    file = f'"$HOME/{DIR}/{_safe(tab)}"'
    said = " ".join(shlex.quote(str(t(f"backend.agentKey.{k}"))) for k in ("away", "over.stopped", "over.time"))
    return (f'{{ {PYTHON}hpchub_port=$("$py" -I "$HOME/{DIR}/{HOLDER_FILE}" "$HOME/{DIR}" {tab} $$ {said}); }} && '
            f'[ -n "$hpchub_port" ] && unset ANTHROPIC_API_KEY && '
            f'export NO_PROXY="127.0.0.1${{NO_PROXY:+,$NO_PROXY}}" && '
            f'export no_proxy="127.0.0.1${{no_proxy:+,$no_proxy}}" && '
            f'export ANTHROPIC_BASE_URL="http://127.0.0.1:$hpchub_port" '
            f'ANTHROPIC_AUTH_TOKEN="$(head -n 1 {file})" CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 && ')


class Mux:
    """This computer's end of one link: serve(conn) runs on a thread of its own for each connection made there."""

    def __init__(self, stream: socket.socket, serve: Callable[[socket.socket], None]):
        self.stream, self.serve = stream, serve
        self._out = threading.Lock()
        self._lock = threading.Lock()
        self._conns: dict[int, queue.Queue] = {}

    def ready(self, wait: float) -> bool:
        """The link's first frame: it listens there."""
        self.stream.settimeout(wait)
        try:
            frame = self._take()
        except OSError:  # quiet: the caller says that it did not answer
            return False
        self.stream.settimeout(None)
        return frame is not None and frame[1] == READY

    def run(self) -> None:
        """Carries frames until the stream ends."""
        try:
            while (frame := self._take()) is not None:
                n, kind, data = frame
                if kind == OPEN:
                    self._open(n)
                    continue
                with self._lock:
                    q = self._conns.get(n) if kind == DATA else self._conns.pop(n, None)
                if q:
                    q.put(data if kind == DATA else None)
        except OSError:  # quiet: the stream is gone, as when it ends
            pass
        finally:
            self.close()

    def close(self) -> None:
        with self._lock:
            conns, self._conns = list(self._conns.values()), {}
        for q in conns:
            q.put(None)
        try:
            self.stream.shutdown(socket.SHUT_RDWR)
        except OSError:  # quiet: closed already
            pass
        self.stream.close()

    def _take(self) -> tuple[int, int, bytes] | None:
        head = self._exactly(HEAD.size)
        if head is None:
            return None
        n, kind, size = HEAD.unpack(head)
        if size > MAX_FRAME or kind > END:  # not our link: a login message, or a broken stream
            return None
        data = self._exactly(size)
        return None if data is None else (n, kind, data)

    def _exactly(self, size: int) -> bytes | None:
        got = bytearray()
        while len(got) < size:
            more = self.stream.recv(size - len(got))
            if not more:
                return None
            got += more
        return bytes(got)

    def _say(self, n: int, kind: int, data: bytes = b"") -> None:
        with self._out:
            self.stream.sendall(HEAD.pack(n, kind, len(data)) + data)

    def _open(self, n: int) -> None:
        ours, theirs = socket.socketpair()
        q: queue.Queue = queue.Queue()
        with self._lock:
            self._conns[n] = q
        theirs.settimeout(STUCK)
        for target, args in ((self._serve, (ours,)), (self._feed, (theirs, q)), (self._back, (n, theirs))):
            threading.Thread(target=target, args=args, daemon=True, name="agent-key").start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            self.serve(conn)

    @staticmethod
    def _feed(conn: socket.socket, q: queue.Queue) -> None:
        """What the agent sends, to the server here."""
        try:
            while (data := q.get()) is not None:
                conn.sendall(data)
        except OSError:  # quiet: the server here closed that connection
            pass
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:  # quiet: closed already
            pass

    def _back(self, n: int, conn: socket.socket) -> None:
        """What the server here answers, to the agent."""
        try:
            while True:
                try:
                    data = conn.recv(CHUNK)
                except TimeoutError:  # quiet: a long answer has pauses
                    continue
                if not data:
                    break
                self._say(n, DATA, data)
        except OSError:  # quiet: either end is gone
            pass
        with self._lock:
            q = self._conns.pop(n, None)
        if q:
            q.put(None)
        try:
            self._say(n, END)
        except OSError:  # quiet: the stream is gone, and the connection with it
            pass
        conn.close()
