"""The laptop's side of the hpchub command (the file next to this one): requests are files in ~/.hpc-hub/mailbox on
each cluster, read over the SSH login HPC Hub already has, and answered with a file there. No port is opened and
nothing on the cluster can reach the laptop: only what hpchub writes in your own home folder is read.

Each connected cluster's mailbox is read every 3 s while a Claude or Codex chat is open on it (the app says which,
see Poller.chats) or a request came lately, else every 30 s. handlers.py answers each request."""

import base64
import json
import re
import shlex
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass

from ..core import applog
from ..core.text import message, t

FOLDER = ".hpc-hub/mailbox"
# ~/.hpc-hub holds job logs, a desktop's password and VS Code's device code: whoever makes it first makes it yours only
# (TM-C09: a plain mkdir -p left it as the umask said, 755, readable by others until something else locked it)
PRIVATE_HOME = 'mkdir -p -m 700 "$HOME/.hpc-hub" && chmod 700 "$HOME/.hpc-hub"'
MARK = "@@hpchub-req "
ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
FAST, SLOW = 3.0, 30.0  # seconds between reads: a chat is open there, or not
LIVELY = 600.0  # after a request, read fast this long: its agent is likely to send the next one soon
STALE = 15 * 60  # seconds: hpchub stops waiting after 10 minutes, so an older request has nobody waiting for it
BIGGEST = 200_000  # bytes of one request read: plans are a few KB


@dataclass
class Request:
    id: str
    op: str = ""
    args: dict | None = None
    cwd: str = ""  # where hpchub ran: the project's folder
    created: float = 0.0
    home: str = ""  # the cluster's home folder
    error: str = ""  # the file couldn't be read as a request: answered with this
    since: float = 0.0  # time.monotonic() here when hpchub wrote it (by the cluster's clock); 0: not known


def list_command() -> str:
    """The cluster's clock, then every waiting request: its file name after MARK, then its JSON. Only yours: the
    mailbox and the folder it is in are made yours only (as workspace.py does), a mailbox that is a link or someone
    else's is not read, and neither is a request that isn't a plain file of yours, so nobody else on the cluster can
    put one there (their umask of 002 and a shared group, a link in an open folder). Each request's text comes in
    base64, which has no '@': a request that mentions MARK (an agent's prompt, a folder) is never split at it
    (PB-10: it was answered "could not read this request" every time)."""
    top = FOLDER.split("/")[0]
    return (f'date +%s; h="$HOME"/{top}; d="$HOME"/{FOLDER}; [ -d "$d" ] || exit 0; '
            '[ -O "$h" ] && [ ! -L "$d" ] && [ -O "$d" ] && chmod 700 "$h" "$d" && cd "$d" || exit 0; '
            'for f in req-*.json; do [ -f "$f" ] && [ ! -L "$f" ] && [ -O "$f" ] || continue; '
            f'printf "%s%s\\n" {shlex.quote(MARK)} "$f"; head -c {BIGGEST} "$f" | base64 | tr -d "\\n"; echo; done')


def parse(text: str) -> tuple[float, list[Request]]:
    """(the cluster's time, its requests) from list_command's output. A file that isn't a request becomes one
    with an error, so hpchub hears why instead of waiting."""
    first, _, rest = text.partition("\n")
    try:
        now = float(first.strip())
    except ValueError:
        return time.time(), []
    out = []
    for part in rest.split(MARK)[1:]:
        name, _, body = part.partition("\n")
        rid = name.strip().removeprefix("req-").removesuffix(".json")
        if not ID.fullmatch(rid):
            continue  # not hpchub's: an answer could not be named after it
        try:
            got = json.loads(base64.b64decode(body.strip(), validate=True))
        except ValueError:  # binascii.Error, JSON's and UTF-8's errors are ValueErrors
            out.append(Request(rid, error=t("backend.multirun.mailbox.unreadable")))
            continue
        if not isinstance(got, dict):
            out.append(Request(rid, error=t("backend.multirun.mailbox.unreadable")))
            continue
        args = got.get("args")
        created = got.get("created")
        out.append(Request(rid, str(got.get("op", "")), args if isinstance(args, dict) else {},
                           str(got.get("cwd", "")), float(created) if isinstance(created, (int, float)) else 0.0,
                           str(got.get("home", ""))))
    return now, out


def answer_command(rid: str, answer: dict) -> str:
    """Writes the answer under another name first, then puts it in place and takes the request away. That name is
    this shell's own: two answers to one request at once (HPC Hub open on two computers) each put a whole one in
    place; with one name for both, an answer cut short could (hpchub failed, 2026-12-13 test run)."""
    if not ID.fullmatch(rid):
        raise ValueError(f"Not a request id: {rid!r}")
    data = base64.b64encode(json.dumps({"id": rid, **answer}, default=str).encode()).decode()
    return (f'{PRIVATE_HOME} && d="$HOME"/{FOLDER} && mkdir -p "$d" && cd "$d" && '
            f'echo {data} | base64 -d > .res-{rid}.$$.tmp && '
            f'chmod 600 .res-{rid}.$$.tmp && mv -f .res-{rid}.$$.tmp res-{rid}.json && rm -f req-{rid}.json')


def waiting_command(rid: str) -> str:
    """Exit code 0 while hpchub still waits for this answer (it takes its request back when it gives up)."""
    if not ID.fullmatch(rid):
        raise ValueError(f"Not a request id: {rid!r}")
    return f'test -f "$HOME"/{FOLDER}/req-{rid}.json'


def stale(req: Request, now: float) -> bool:
    return not req.created or now - req.created > STALE


class Poller:
    """Reads each connected cluster's mailbox, and answers each request once, on a thread of its own (an answer
    may wait minutes for you to say yes). sessions(): cluster id -> session (with .ssh) for the connected ones.
    handle(request, cluster id) -> the answer: {"ok": True, "result": ...} or {"ok": False, "error": ...}."""

    def __init__(self, sessions: Callable[[], dict], handle: Callable[[Request, str], dict], tick: float = 1.0):
        self.sessions, self.handle, self.tick = sessions, handle, tick
        self.stop = threading.Event()
        self._chats: set[str] = set()
        self._lively: dict[str, float] = {}  # cluster -> monotonic time of its last request
        self._due: dict[str, float] = {}
        self._reading: set[str] = set()
        # request ids taken: each is answered once, also with two clusters sharing a home folder, and a yes is
        # never asked for (or acted on) twice. An answer that couldn't be written is sent again on the next read.
        self._taken: set[str] = set()
        self._unsent: dict[str, dict] = {}
        self._said: dict[str, str] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self.run, name="mailbox", daemon=True)
            self._thread.start()

    def chats(self, clusters: list[str]) -> None:
        """The clusters with a Claude or Codex chat open in the app: read fast from now on."""
        with self._lock:
            new = set(clusters) - self._chats
            self._chats = set(clusters)
            for c in new:
                self._due[c] = 0.0

    def lively(self, cluster: str) -> None:
        """A request is coming soon (a run's chat just started there): read fast, and at once."""
        with self._lock:
            self._lively[cluster] = time.monotonic()
            self._due[cluster] = 0.0

    def every(self, cluster: str, now: float) -> float:
        lively = now - self._lively.get(cluster, -LIVELY) < LIVELY
        return FAST if cluster in self._chats or lively else SLOW

    def run(self) -> None:
        while not self.stop.wait(self.tick):
            try:
                self.pass_once()
            except Exception as e:  # noqa: BLE001 - the reader must outlive one bad pass; the log says why
                applog.note(f"Mailbox: a pass broke: {type(e).__name__}: {e}")

    def pass_once(self, wait: bool = False) -> None:
        """Read every mailbox that is due (each on a thread of its own). wait: until they are read, for tests."""
        now = time.monotonic()
        threads = []
        for cid, s in list(self.sessions().items()):
            with self._lock:
                if cid in self._reading or now < self._due.get(cid, 0.0):
                    continue
                self._reading.add(cid)
                self._due[cid] = now + self.every(cid, now)
            th = threading.Thread(target=self._read, args=(cid, s), name=f"mailbox-{cid}", daemon=True)
            th.start()
            threads.append(th)
        if wait:
            for th in threads:
                th.join()

    def _read(self, cid: str, s) -> None:
        try:
            res = s.ssh.read(list_command(), timeout=20, fast=True)
            if res.returncode != 0:
                self._say_once(cid, f"Mailbox: reading it failed (exit code {res.returncode}): "
                                    f"{res.stderr.strip()[-200:]}")
                return
            self._said.pop(cid, None)
            clock, found = parse(res.stdout)
            for req in found:
                self._take(cid, s, req, clock)
        except Exception as e:  # noqa: BLE001 - the next pass reads again; the log says why this one broke
            self._say_once(cid, f"Mailbox: reading it broke: {type(e).__name__}: {e}")
        finally:
            with self._lock:
                self._reading.discard(cid)

    def _take(self, cid: str, s, req: Request, clock: float) -> None:
        with self._lock:
            again = self._unsent.pop(req.id, None)
            if req.id in self._taken and again is None:
                return
            self._taken.add(req.id)
            self._lively[cid] = time.monotonic()
            self._due[cid] = min(self._due.get(cid, 0.0), time.monotonic() + FAST)
        if again is not None:
            threading.Thread(target=self._send, args=(cid, s, req, again), daemon=True).start()
            return
        if req.error or stale(req, clock):
            error = req.error or t("backend.multirun.mailbox.stale")
            threading.Thread(target=self._send, args=(cid, s, req, {"ok": False, "error": error}), daemon=True).start()
            return
        req.since = time.monotonic() - max(0.0, clock - req.created)  # hpchub's wait counts from then
        threading.Thread(target=self._answer, args=(cid, s, req), name=f"hpchub-{req.op}", daemon=True).start()

    def _answer(self, cid: str, s, req: Request) -> None:
        try:
            got = self.handle(req, cid)
        except Exception as e:  # noqa: BLE001 - hpchub hears why instead of waiting 10 minutes
            applog.note(f"Mailbox: the {req.op} request from {cid} broke:\n{traceback.format_exc().rstrip()}")
            got = {"ok": False, "error": str(message(e))}
        self._send(cid, s, req, got)

    def _send(self, cid: str, s, req: Request, answer: dict) -> None:
        try:
            res = s.ssh.run(answer_command(req.id, answer), timeout=60)
            why = "" if res.returncode == 0 else f"exit code {res.returncode}: {res.stderr.strip()[-200:]}"
        except Exception as e:  # noqa: BLE001 - sent again on the next read; the log says why
            why = f"{type(e).__name__}: {e}"
        if why:
            applog.note(f"Mailbox: the answer to {req.op or 'a request'} on {cid} wasn't written ({why}): "
                        "it is sent again on the next read")
            with self._lock:
                self._unsent[req.id] = answer

    def _say_once(self, cid: str, line: str) -> None:
        """Every 3 s the same failure would fill the log: each kind once until a read works again."""
        if self._said.get(cid) != line:
            self._said[cid] = line
            applog.note(line)


def still_waiting(ssh, rid: str) -> bool:
    """hpchub is still waiting for this answer: a yes that came after it gave up must not run anything."""
    return ssh.read(waiting_command(rid), timeout=20, fast=True).returncode == 0
