"""tmux sessions, and the ssh argv that attaches one in a PTY (app/src-tauri/src/pty.rs).

Where no local ssh rides the login (the closed asyncssh login, on every system) the argv is
[CHANNEL, cluster, command] and the backend runs the terminal: terminals.open_channel opens a PTY channel, its
output comes as "term-data" events {id, data in base64}, its end as "term-exit" {id, code}."""

import base64
import io
import itertools
import queue
import re
import shlex
import subprocess
import threading
import time
import traceback
from dataclasses import asdict
from pathlib import Path

from ...agents import chat_agents
from ...core import applog, downloads, hub_dir, remote
from ...core.ssh import CHANNEL
from ...core.text import t
from ...files import remote_fs
from ...terminals import links, pages, tmux
from ..hub import hub
from ..server import method
from . import agent_keys
from . import chat as chat_methods


def _session_json(x: tmux.Session) -> dict:
    return {**asdict(x), "title": x.title, "agent": x.agent, "job": x.job,
            "color": x.color or tmux.AGENT_COLORS.get(x.agent, "")}


def _target(session: str, node: str = "", kind: str = "tmux") -> tmux.Session:
    """The session as the list gave it: its name, the node its tmux runs on, tmux or screen."""
    if kind not in ("tmux", "screen"):
        raise ValueError(t("backend.terminals.unknownKind", kind=kind))
    return tmux.Session(session, kind=kind, node=node)


_login_of: dict[tuple[str, str], str] = {}  # (cluster, session) -> the login node it was last listed on


@method("terminals.list")
def sessions(cluster: str, node: str = "") -> dict:
    """tmux (and screen) sessions on the cluster and on your running jobs' nodes; node: look there too (a tab whose
    connection ended asks whether its session still runs). read: where sessions were read ("" the login node); a
    session on a node not in it may still run."""
    s = hub().connected(cluster)
    listing = tmux.list_sessions(s.ssh, s.allocation.node if s.allocation else "", node)
    _login_of.update({(cluster, x.name): listing.host for x in listing.sessions if not x.node and listing.host})
    return {"host": listing.host, "has_tmux": listing.has_tmux, "nodes": listing.nodes, "read": listing.read,
            "homes": listing.homes, "sessions": [_session_json(x) for x in listing.sessions]}


@method("terminals.command")
def command(cluster: str, session: str | None = None, node: str = "", kind: str = "tmux",
            new: dict | None = None) -> dict:
    """The local command line (argv) for a PTY: attach to session, or start a new terminal from
    new = {name, node (true: the compute node), folder, color}."""
    s = hub().connected(cluster)
    if session:
        x = _target(session, node, kind)
        return {"argv": s.ssh.argv(tmux.attach(x), tty=True), "name": x.name, "node": x.node}
    new = new or {}
    a = s.allocation
    if new.get("node") and not (a and a.node):
        raise RuntimeError(t("backend.terminals.noNode"))
    where = a.node if new.get("node") and a else ""
    name = f"hpchub-term-{time.strftime('%m%d')}-{tmux.stamp()}"
    label, color = (new.get("name") or "Terminal").strip(), new.get("color") or ""
    cmd = f"bash -c {shlex.quote(remote.cd_part(new.get('folder') or '~') + '; exec bash -l')}"
    line = tmux.open_line(name, cmd, label, color, node=where)
    return {"argv": s.ssh.argv(line, tty=True), "name": name, "node": where, "title": label, "color": color}


CHAT_RENAME = {"claude": "/rename"}  # agents whose chat takes a new name from inside, even while it works


@method("terminals.rename")
def rename(cluster: str, session: str, label: str, node: str = "", kind: str = "tmux", chat: bool = False) -> dict:
    """The session's name in HPC Hub. chat: also the agent's own name for the chat in it (Claude's /rename, which
    its resume list shows), sent to the agent as a message is. {note}: why the chat kept its name, "" when it didn't:
    the session has its new one then all the same."""
    label = " ".join(label.split())  # one line: it is typed into the agent too
    if not label:
        raise ValueError(t("backend.terminals.giveName"))
    ssh = hub().connected(cluster).ssh
    x = _target(session, node, kind)
    tmux.run(ssh, tmux.set_label(x, label))
    if chat and (command := CHAT_RENAME.get(x.agent)) and kind == "tmux":
        try:
            chat_methods.say(cluster, x.name, f"{command} {label}", node)
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:
            return {"note": t("backend.terminals.chatKeptName", why=str(e))}
    return {"note": ""}


@method("terminals.stop")
def stop(cluster: str, session: str, node: str = "", kind: str = "tmux") -> dict:
    """Ends the session and everything running in it. One that has ended already is what you wanted: no error. {note}:
    what to say about it all the same (its job had ended), "" for nothing."""
    x = _target(session, node, kind)
    s = hub().connected(cluster)
    note = tmux.stop(s.ssh, x, "" if node else _login_of.get((cluster, session), ""))
    _login_of.pop((cluster, session), None)
    agent_keys.ended(s, cluster, session)
    return {"note": note}


@method("terminals.send")
def send(cluster: str, session: str, text: str, node: str = "") -> None:
    """A message to the agent of a running tab (the code editor's Ask), as the Chat view sends one. Only to an agent's
    tab."""
    if not text.strip():
        raise ValueError(t("backend.terminals.nothingToSend"))
    x = _target(session, node)
    if not any(x.name.startswith(a.prefix) for a in chat_agents.AGENTS):
        raise ValueError(t("backend.terminals.noAgentThere"))
    try:
        chat_methods.say(cluster, x.name, text, node)
    except chat_methods.ProgramEnded:  # there is no Continue where this was asked
        raise RuntimeError(t("backend.terminals.agentEnded", agent=chat_agents.agent(x.name).name)) from None


PASTE_MAX = 20 * 1024 * 1024  # bytes of one pasted image
PASTE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
# Saves stdin as a new file in ~/.hpc-hub/pastes (only you can read it), forgets pastes over 7 days old, prints its path
PASTE_SH = remote_fs.WHOLE_SH + r"""
set -e
""" + hub_dir.PRIVATE + r"""
dir="$HOME/.hpc-hub/pastes"
mkdir -p -- "$dir"
chmod -- 700 "$dir"
find "$dir" -maxdepth 1 -type f -mtime +7 -delete 2>/dev/null || true
umask 077
file=$(mktemp -- "$dir/paste-$(date +%Y%m%d-%H%M%S)-XXXXXX")
trap 'rm -f -- "$file"' EXIT
whole "$file" "$2" "$3"
mv -f -- "$file" "$file.$1"
printf '%s' "$file.$1"
"""


@method("terminals.paste_image")
def paste_image(cluster: str, data: str, kind: str) -> str:
    """An image pasted into a terminal: agents on the cluster can't see your clipboard, so it goes into a file on
    the cluster and the terminal gets the file's path (Claude and Codex attach an image from its path)."""
    ext = PASTE_TYPES.get(kind)
    if not ext:
        raise ValueError(t("backend.terminals.notAnImage"))
    if not data:
        raise ValueError(t("backend.terminals.nothingToPaste"))
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError as e:
        raise ValueError(t("backend.terminals.imageUnread")) from e
    if len(raw) > PASTE_MAX:
        raise ValueError(t("backend.terminals.imageTooBig", mb=PASTE_MAX // 1024 // 1024))
    return remote_fs.pipe(hub().connected(cluster).ssh, PASTE_SH, [ext, *remote_fs.sizes(raw)], raw, timeout=120)


PASTE_FILE_MAX = 500 * 1024 * 1024  # bytes of one copied file
BAD_IN_PASTED = re.compile(r"[^\w.+@%-]+")  # the path goes into a message: no spaces, quotes or shell characters
# Saves stdin ($3 bytes) as $2 in $1/tmp/pasted, which git leaves alone (its own .gitignore), or in
# ~/.hpc-hub/pasted when that folder is missing, read-only or someone else's. A taken name gets -2, -3...: nothing is
# written over. Prints the path
PASTE_FILE_SH = remote_fs.WHOLE_SH + r"""
set -e
want=$1; name=$2; dir=
if [ -n "$want" ] && [ -d "$want" ] && mkdir -p -- "$want/tmp/pasted" 2>/dev/null \
    && [ -O "$want/tmp/pasted" ] && [ -w "$want/tmp/pasted" ]; then
  dir=$(cd -- "$want" && pwd)/tmp/pasted
  [ -e "$dir/.gitignore" ] || printf '*\n' > "$dir/.gitignore"
else
  """ + hub_dir.PRIVATE + r"""
  dir="$HOME/.hpc-hub/pasted"
  mkdir -p -- "$dir"
  chmod 700 "$dir"
fi
umask 077
part=$(mktemp -- "$dir/.part-XXXXXX")
trap 'rm -f -- "$part"' EXIT
whole "$part" "$3"
stem=$name; ext=
case $name in ?*.*) stem=${name%.*}; ext=.${name##*.};; esac
file=$dir/$name; n=1
until (set -C; : > "$file") 2>/dev/null; do
  [ -e "$file" ] || [ -L "$file" ] || { echo "Could not write $file" >&2; exit 1; }
  n=$((n + 1)); file=$dir/$stem-$n$ext
done
mv -f -- "$part" "$file"
trap - EXIT
printf '%s' "$file"
"""


def pasted_name(name: str) -> str:
    """A file's name as it is kept on the cluster: one word, so its path stays whole inside a message."""
    stem, dot, ext = re.split(r"[\\/]", name)[-1].rpartition(".")
    stem, ext = (stem, ext) if stem else (dot + ext if dot else ext, "")
    clean = lambda x: BAD_IN_PASTED.sub("_", x).strip("_.-")  # noqa: E731
    stem, ext = clean(stem), clean(ext)[:20]
    while len(stem.encode()) > 180:
        stem = stem[:-1]
    return (stem or "file") + (f".{ext}" if ext else "")


@method("terminals.paste_file", slow=True)
def paste_file(cluster: str, folder: str, name: str = "", data: str = "", path: str = "", id: str = "") -> str:
    """A file pasted into an agent's chat (a PDF, a table): it goes into tmp/pasted in the chat's folder, where the
    agent may read without asking, and the message gets its path. path: a file copied on this computer; else data,
    its bytes as base64, with its name. id: names it in the "paste-progress" events ({id, percent}) meanwhile."""
    ssh = hub().connected(cluster).ssh
    if path:
        here = Path(path)
        if here.is_dir():
            raise ValueError(t("backend.terminals.pastedFolder", name=here.name))
        size = here.stat().st_size
        if size > PASTE_FILE_MAX:
            raise ValueError(t("backend.terminals.fileTooBig", name=here.name, mb=PASTE_FILE_MAX // 1024 // 1024))
        with here.open("rb") as f:
            return remote_fs.pipe_file(ssh, PASTE_FILE_SH, [folder, pasted_name(here.name), str(size)], f,
                                       _percent(id, size))
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError as e:
        raise ValueError(t("backend.terminals.fileUnread", name=name)) from e
    if len(raw) > PASTE_MAX:
        raise ValueError(t("backend.terminals.fileTooBig", name=name, mb=PASTE_MAX // 1024 // 1024))
    return remote_fs.pipe_file(ssh, PASTE_FILE_SH, [folder, pasted_name(name), str(len(raw))], io.BytesIO(raw),
                               _percent(id, len(raw)), timeout=300)


def _percent(id: str, size: int):
    """Says each new percent of a pasted file that went out; 99 at most, as the cluster still has to save it."""
    last = -1

    def sent(n: int) -> None:
        nonlocal last
        now = min(99, n * 100 // max(size, 1))
        if id and now != last:
            last = now
            hub().emit("paste-progress", {"id": id, "percent": now})
    return sent


@method("terminals.buffer")
def buffer(cluster: str, node: str = "") -> str:
    """tmux's copy buffer: what a mouse drag inside tmux copied."""
    return hub().connected(cluster).ssh.run(tmux.save_buffer(node), timeout=15).stdout.rstrip("\n")


@method("terminals.links")
def links_in(text: str, node: str = "") -> list[dict]:
    """Useful links in terminal output: VS Code tunnels, device sign-ins, remote control, pairing codes, pages."""
    out = []
    for link in links.find_links(text, node):
        item = asdict(link)
        if link.kind == links.TUNNEL:
            item["tunnel"] = links.tunnel_name(link.url)
        out.append(item)
    return out


@method("terminals.page", slow=True)
def page(cluster: str, path: str, local_dir: str = "", session: str = "", node: str = "") -> str:
    """A web page a terminal made: path as the terminal printed it (relative ones are in the session's folder). It and
    the files it uses from its folder come to local_dir; answers the page's path here, to open in the browser."""
    ssh = hub().connected(cluster).ssh

    def run(line: str) -> str:
        res = ssh.on_login(tmux.on(node, line), timeout=120)
        if res.returncode != 0 and not res.stdout:
            err = res.stderr.strip()
            raise pages.PageError(err.splitlines()[-1] if err else t("backend.terminals.couldNotGet", path=path))
        return res.stdout

    return str(pages.fetch(run, path, local_dir or str(downloads.cluster_folder(cluster) / "pages"), session=session))


# terminals the backend runs itself (the closed login)
_channels: dict[int, object | None] = {}  # id -> its Channel; None while it opens
_lock = threading.Lock()
_ids = itertools.count(1)

MERGE_MAX = 256 * 1024  # bytes of one terminal's output sent as one event at most


class _Outbox:
    """Terminal output on its way to the window, written by a thread of its own. The output arrives on the SSH
    loop's thread, which carries every key you type and every other terminal too: writing it to the window
    there made the loop wait whenever the pipe to the window was busy (a big answer going out, the window
    drawing), and Claude lagged on Windows (2026-11-30 report). Chunks that come while one is written go out
    together: one event, not one per piece of Claude's screen. A terminal's end comes after its last output."""

    def __init__(self, emit):
        self.emit, self.q = emit, queue.Queue()
        threading.Thread(target=self._run, daemon=True, name="term-out").start()

    def data(self, cid: int, chunk: bytes) -> None:
        self.q.put((cid, chunk, None))

    def exit(self, cid: int, code: int) -> None:
        self.q.put((cid, None, code))

    def _run(self) -> None:
        while True:
            items = [self.q.get()]
            while True:  # what came meanwhile goes in the same pass
                try:
                    items.append(self.q.get_nowait())
                except queue.Empty:  # quiet: nothing more came, which ends the pass
                    break
            try:  # 2026-12-06: an error here ended the thread, and no terminal showed output any more
                merged = self.merge(items)
            except Exception:  # noqa: BLE001 - last resort: this pass's output is lost, the next ones still go
                applog.note(f"terminals: output couldn't be sent:\n{traceback.format_exc().rstrip()}")
                continue
            for kind, cid, payload in merged:
                try:
                    if kind == "data":
                        self.emit("term-data", {"id": cid, "data": base64.b64encode(payload).decode()})
                    else:
                        self.emit("term-exit", {"id": cid, "code": payload})
                except Exception:  # noqa: BLE001 # quiet: a closed window, so nothing to tell
                    pass

    @staticmethod
    def merge(items: list[tuple[int, bytes | None, int | None]]) -> list[tuple[str, int, object]]:
        """[(cid, chunk, None) | (cid, None, exit code)] as events in order: a terminal's chunks next to each
        other joined (up to MERGE_MAX), its end after them."""
        out: list[tuple[str, int, object]] = []
        for cid, chunk, code in items:
            last = out[-1] if out else None
            if chunk is None:
                out.append(("exit", cid, code))
            elif last and last[0] == "data" and last[1] == cid and len(last[2]) + len(chunk) <= MERGE_MAX:
                last[2].extend(chunk)
            else:
                out.append(("data", cid, bytearray(chunk)))
        return [(k, c, bytes(p) if k == "data" else p) for k, c, p in out]


_outbox: _Outbox | None = None


def _out(emit) -> _Outbox:
    global _outbox
    with _lock:
        if _outbox is None:
            _outbox = _Outbox(emit)
        _outbox.emit = emit  # the hub's, which a test may swap
        return _outbox


@method("terminals.open_channel")
def open_channel(argv: list[str], cols: int = 80, rows: int = 24) -> int:
    """Start a terminal's argv from terminals.command ([CHANNEL, cluster, command]) on the cluster's connection.
    Answers its id."""
    if len(argv) != 3 or argv[0] != CHANNEL:
        raise ValueError(t("backend.terminals.notOurs"))
    s, h = hub().connected(argv[1]), hub()
    if not hasattr(s.ssh, "open_channel"):
        raise RuntimeError(t("backend.terminals.localPty"))
    cid = next(_ids)
    out = _out(h.emit)

    def data(chunk: bytes) -> None:  # on the SSH loop's thread: hand it over, never write here
        out.data(cid, chunk)

    def ended(code: int) -> None:
        with _lock:
            _channels.pop(cid, None)
        with _keys_lock:
            _keys.pop(cid, None)
        out.exit(cid, code)

    with _lock:
        _channels[cid] = None
    try:
        channel = s.ssh.open_channel(argv[2], int(cols), int(rows), data, ended)
    except Exception:
        with _lock:
            _channels.pop(cid, None)
        raise
    with _lock:
        if cid in _channels:  # not ended already
            _channels[cid] = channel
    return cid


def _channel(cid: int):
    with _lock:
        return _channels.get(int(cid))


_keys: dict[int, list] = {}  # terminal -> [the number of the next keys to write, {number: keys that came early}]
_keys_lock = threading.Lock()


@method("terminals.write")
def write(id: int, data: str, seq: int | None = None) -> None:
    """Keys typed into a terminal. With seq (1, 2, 3... per terminal) they come as notifications that nothing
    waits for, handled on several threads: they are written in that order, the early ones held until the ones
    before them are here (app/src/components/terminals/pty.ts channelWrite)."""
    channel = _channel(id)
    if seq is None:
        if channel:
            channel.write(data)
        return
    with _keys_lock:  # one at a time, so the order they're handed to the SSH loop is the typed order
        state = _keys.setdefault(int(id), [1, {}])
        if int(seq) < state[0]:
            return  # already written
        state[1][int(seq)] = data
        while state[0] in state[1]:
            keys = state[1].pop(state[0])
            state[0] += 1
            if channel:
                channel.write(keys)


@method("terminals.resize")
def resize(id: int, cols: int, rows: int) -> None:
    if channel := _channel(id):
        channel.resize(int(cols), int(rows))


@method("terminals.close")
def close(id: int) -> None:
    """Detach: the channel closes (tmux keeps the session); term-exit follows."""
    if channel := _channel(id):
        channel.close(wait=0.5)
