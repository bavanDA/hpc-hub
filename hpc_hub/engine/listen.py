"""The engine's Unix socket: one connection for each command, a JSON object on each line. The first line is the
request, {"do": name, ...}. Back come {"say": state} and {"ask": question} (answered with {"id", "answer"}), and at the
end {"done": result} or {"error": text}, with "not_sent": true where it is certain that nothing went to the cluster. No
end at all: the command was done, or may have been, and its result couldn't be told. What goes over it may be a
password, so no line is ever logged."""

import json
import os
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
FIRST = 10.0  # seconds for the request to come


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
        self._lock = threading.Lock()

    def open(self) -> None:
        """Only after the lock is taken: a socket that is there then is a dead engine's."""
        self.path.unlink(missing_ok=True)
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self._sock.listen(16)
        threading.Thread(target=self._accept, name="engine-socket", daemon=True).start()

    def close(self) -> None:
        sock, self._sock = self._sock, None
        if sock:
            sock.close()
            self.path.unlink(missing_ok=True)

    def _accept(self) -> None:
        said = False
        while sock := self._sock:
            try:
                conn, _ = sock.accept()
            except OSError as e:
                if not self._sock:  # close()
                    return
                if not said:  # too many open files, say: it goes on once some are closed
                    said = True
                    applog.note(f"engine: its socket couldn't take a command: {e}")
                time.sleep(AGAIN)
                continue
            said = False
            self._wait_for(conn)
            threading.Thread(target=self._serve, args=(conn,), name="engine-command", daemon=True).start()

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
        """The request, of the same user only."""
        try:
            if peer_uid(sock) != os.getuid():
                applog.note("engine: refused a command from a program of another user")
                return None
            sock.settimeout(FIRST)
            conn = Conn(sock)
            return conn, conn.read()
        finally:
            with self._lock:
                self._unread.pop(sock, None)

    def _serve(self, sock: socket.socket) -> None:
        with sock:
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
        except Exception as e:  # noqa: BLE001 - whatever broke, the caller must not wait for ever
            with suppress(OSError):  # it is gone already
                conn.sock.shutdown(socket.SHUT_RDWR)
            applog.note(f"engine: an answer couldn't be sent: {type(e).__name__}")
