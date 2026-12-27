"""The engine's Unix socket: one connection for each command, a JSON object on each line. The first line is the
request, {"do": name, ...}. Back come {"say": state} and {"ask": question} (answered with {"id", "answer"}), and at the
end {"done": result} or {"error": text}, with "not_sent": true where it is certain that nothing went to the cluster. No
end at all: the command was done, or may have been, and its result couldn't be told. What goes over it may be a
password, so no line is ever logged."""

import _thread
import json
import os
import select
import socket
import threading
import time
import traceback
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from ..connect.askpass_server import peer_uid
from ..core import applog
from ..core.text import message, t

LINE = 1024 * 1024  # bytes of a request or an answer
MOST = 64  # commands at once: far fewer than the files a process may have open
ALWAYS = ("stop", "status", "disconnect")  # taken also when there are that many: they end them, or say what goes on
AGAIN = 0.2  # seconds after a command couldn't be taken
BEGINS = 5.0  # seconds for the thread of a command to begin
FIRST = 10.0  # seconds for the request to come


def begin(call: Callable, *args) -> None:
    """call on a thread of its own. An error when it can't start, or doesn't begin in BEGINS seconds: the start() of
    threading.Thread waits for ever for one that had too little memory to begin."""
    began = threading.Event()
    _thread.start_new_thread(_begun, (began, call, args))
    if not began.wait(BEGINS):
        raise RuntimeError("its thread didn't begin")


def _begun(began: threading.Event, call: Callable, args: tuple) -> None:
    began.set()
    call(*args)


class Conn:
    """One command's connection."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self._file = sock.makefile("rb")
        self._lock = threading.Lock()

    def send(self, said: dict) -> bool:
        """False: the command is gone."""
        data = json.dumps(said).encode() + b"\n"
        try:
            with self._lock:
                self.sock.sendall(data)
            return True
        except OSError:  # quiet: the answer says it; whoever reads from it sees its end too
            return False

    def read(self, limit: int = LINE) -> dict | None:
        """The next line (limit -1: however long). None: the other end is gone, or said something else."""
        try:
            line = self._file.readline(limit)
            got = json.loads(line) if line.endswith(b"\n") else None
        except (OSError, ValueError, RecursionError):  # quiet: None is the answer
            return None
        return got if isinstance(got, dict) else None


class Listener:
    def __init__(self, path: Path, calls: dict[str, Callable]):
        self.path, self.calls = path, calls
        self._sock: socket.socket | None = None
        self._room = threading.Semaphore(MOST)
        self._unread: dict[socket.socket, None] = {}  # callers whose request hasn't come, the oldest first
        self._hanging_up: socket.socket | None = None  # on this caller: _hang_up tells it so and closes it, nobody else
        self._said = False  # in the log, that no command can be taken
        self._spare: int | None = None  # an open file, for _spared
        self._no_room = {"error": t("backend.engine.noRoom"), "not_sent": True}  # now: t may have to read a file
        self._lock = threading.Lock()

    def open(self) -> None:
        """Only after the lock is taken: a socket that is there then is a dead engine's."""
        self.path.unlink(missing_ok=True)
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self._sock.listen(16)
        self._keep_spare()
        threading.Thread(target=self._accept, name="engine-socket", daemon=True).start()

    def close(self) -> None:
        sock, self._sock = self._sock, None
        if sock:
            sock.close()
            self.path.unlink(missing_ok=True)
        spare, self._spare = self._spare, None
        if spare is not None:
            os.close(spare)

    def _accept(self) -> None:
        while self._sock:
            try:
                self._take(self._sock)
            except Exception:  # noqa: BLE001 - _take said it if it could. It goes on once there is room again
                time.sleep(AGAIN)

    def _take(self, sock: socket.socket) -> None:
        """The next caller, on a thread of its own."""
        conn, waits = None, False
        try:
            conn, _ = sock.accept()
            self._wait_for(conn)
            waits = True
            begin(self._serve, conn)
            self._said = False
        except Exception as e:  # no memory, thread or file to spare
            if not self._sock:  # close()
                return
            if not waits or self._not_read(conn):
                try:
                    self._hang_up(conn or self._spared(sock))
                finally:  # it does so itself, unless there was no memory even to begin it
                    self._hanging_up = None
                    if conn:
                        try:
                            conn.shutdown(socket.SHUT_RDWR)
                        except OSError:  # quiet: it is closed, or gone
                            pass
                        conn.close()
            if not self._said:
                self._said = True
                applog.note(f"engine: its socket couldn't take a command: {type(e).__name__}: {e}")
            raise

    def _not_read(self, conn: socket.socket) -> bool:
        """Whether the request wasn't read yet, and now never is: a start that failed can have started its thread."""
        with self._lock:
            mine = self._unread.pop(conn, True) is None
            if mine:
                self._hanging_up = conn
            return mine

    def _keep_spare(self) -> None:
        with suppress(OSError):  # none to spare: tried again at the next caller that can't be taken
            self._spare = os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC)

    def _spared(self, sock: socket.socket) -> socket.socket | None:
        """The caller that waits while there are too many open files: one is kept to be given up for it."""
        waits = select.poll()
        waits.register(sock, select.POLLIN)
        if not waits.poll(0):
            return None
        spare, self._spare = self._spare, None
        if spare is not None:
            os.close(spare)
        try:
            return sock.accept()[0]
        except OSError:  # quiet: another thread took that file, so the caller waits for the next try
            self._keep_spare()
            return None

    def _hang_up(self, conn: socket.socket | None) -> None:
        """On a caller that can't be served. Its command was not taken, and is told so."""
        if conn is None:
            return
        try:
            if peer_uid(conn) == os.getuid():
                conn.settimeout(AGAIN)
                Conn(conn).send(self._no_room)
        finally:
            with suppress(OSError):  # it is gone already
                conn.shutdown(socket.SHUT_RDWR)
            conn.close()
            if self._spare is None and self._sock:
                self._keep_spare()

    def _wait_for(self, conn: socket.socket) -> None:
        """No caller waits because others say nothing: with MOST of them there, the oldest is hung up on."""
        with self._lock:
            self._unread[conn] = None
            if len(self._unread) > MOST:
                silent = next(iter(self._unread))
                del self._unread[silent]
                with suppress(OSError):  # it has just gone by itself
                    silent.shutdown(socket.SHUT_RDWR)

    def _first(self, sock: socket.socket) -> tuple[Conn, dict | None] | None:
        """The request, of the same user only. None too when the caller was hung up on meanwhile."""
        try:
            if peer_uid(sock) != os.getuid():
                applog.note("engine: refused a command from a program of another user")
                return None
            sock.settimeout(FIRST)
            conn = Conn(sock)
            req = conn.read()
            with self._lock:  # looks and removes in one step: between two, _not_read could still find it there
                return (conn, req) if self._unread.pop(sock, True) is None else None
        finally:
            with self._lock:
                self._unread.pop(sock, None)

    def _serve(self, sock: socket.socket) -> None:
        if sock.fileno() < 0:  # it began too late: hung up on
            return
        try:
            self._do(sock)
        finally:  # whatever broke: a sign-in's reading thread holds it open, and its caller would wait for ever
            with self._lock:
                mine = self._hanging_up is not sock
            if mine:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:  # quiet: the caller is gone already
                    pass
                sock.close()

    def _do(self, sock: socket.socket) -> None:
        conn, req = self._first(sock) or (None, None)
        if conn is None or req is None:
            return
        sock.settimeout(None)
        name = req.pop("do", "")
        call = self.calls.get(name) if isinstance(name, str) else None
        if call is None:  # a command from a newer version than the engine that runs
            self._end(conn, {"error": t("backend.engine.unknownCall"), "not_sent": True})
            return
        counts = name not in ALWAYS
        if counts and not self._room.acquire(blocking=False):
            self._end(conn, {"error": t("backend.engine.tooMany"), "not_sent": True})
            return
        try:
            self._end(conn, self._answer(name, call, conn, req))
        finally:
            if counts:
                self._room.release()

    @staticmethod
    def _answer(name: str, call: Callable, conn: Conn, req: dict) -> dict:
        try:
            return {"done": call(conn, req)}
        except Exception as e:  # noqa: BLE001 - one command that breaks never ends the engine
            if not isinstance(e, (ValueError, RuntimeError)):  # those are said to a person by the command
                applog.note(f"engine: {name} failed:\n{traceback.format_exc().rstrip()}")
            return {"error": message(e), **({"not_sent": True} if getattr(e, "not_sent", False) else {})}

    @staticmethod
    def _end(conn: Conn, said: dict) -> None:
        """The last line. When it can't be made (a big output and too little memory), none: an error here would read as
        one of the command's, which was done."""
        try:
            conn.send(said)
        except Exception as e:  # noqa: BLE001 - whatever broke, _serve hangs up
            applog.note(f"engine: an answer couldn't be sent: {type(e).__name__}")
