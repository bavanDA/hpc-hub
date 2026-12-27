"""The commands' side of the engine's socket (listen.py), and starting the engine when it isn't there."""

import fcntl
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from ..connect.askpass_server import peer_uid
from ..core import single
from ..core.paths import ROOT, no_window, runtime_dir
from ..core.text import message, t
from . import place
from .listen import Conn

REACH = 10.0  # seconds for a running engine to take a command
LEAVES = 3.0  # seconds for an engine that has just stopped to let go of the lock
START = 30.0  # seconds for a new engine to answer: a small server unpacks it slowly
STOP = 40.0


class EngineError(Exception):
    """What the engine said no to, or why it can't be reached."""


class NotSent(EngineError):
    """Nothing went to the cluster: the engine never got the command, or says so itself."""


class NotRunning(NotSent):
    pass


class Unanswered(EngineError):
    """It got the command, or may have, and no answer came."""


def open_socket() -> socket.socket:
    try:
        return _open_socket()
    except (RuntimeError, OSError) as e:
        raise NotSent(message(e)) from e


def _open_socket() -> socket.socket:
    deadline = time.monotonic() + REACH
    while True:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(REACH)
            sock.connect(str(place.socket_path()))
            break
        except (FileNotFoundError, ConnectionRefusedError) as e:
            sock.close()
            raise NotRunning(t("backend.engine.notRunning")) from e
        except (TimeoutError, BlockingIOError) as e:  # its queue is full: it is busy, or stuck
            sock.close()
            if time.monotonic() >= deadline:
                raise NotSent(t("backend.engine.noAnswer")) from e
            time.sleep(0.1)
    if peer_uid(sock) != os.getuid():  # a password may go over it
        sock.close()
        raise NotSent(t("backend.engine.notYours"))
    sock.settimeout(None)
    return sock


def running() -> bool:
    try:
        open_socket().close()
        return True
    except NotRunning:  # quiet: that is the answer
        return False


def call(do: str, req: dict | None = None, say: Callable[[dict], None] = lambda _: None,
         ask: Callable[[dict], str | None] = lambda _: None, wait: float | None = None) -> dict:
    """One command: its result. say gets the steps, ask the questions. wait: seconds the engine has to answer."""
    with open_socket() as sock:
        sock.settimeout(wait)
        conn = Conn(sock)
        conn.send({"do": do, **(req or {})})
        while (got := conn.read(-1)) is not None:
            if "say" in got:
                say(got["say"])
            elif "ask" in got:
                conn.send({"id": got["ask"]["id"], "answer": ask(got["ask"])})
            elif "error" in got:
                raise (NotSent if got.get("not_sent") is True else EngineError)(got["error"])
            elif "done" in got:
                return got["done"]
    raise Unanswered(t("backend.engine.noAnswer" if wait and running() else "backend.engine.wentAway"))


def myself() -> list[str]:
    """This program again: the backend the release ships, or this Python with the package."""
    return [sys.executable, "--engine"] if getattr(sys, "frozen", False) else [sys.executable, "-m", "hpc_hub.engine"]


@contextmanager
def _one_at_a_time() -> Iterator[None]:
    """One command starts or stops the engine at a time: the next one finds it as that left it."""
    with open(runtime_dir() / "engine-start.lock", "a") as f:
        deadline = time.monotonic() + START + STOP
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as e:
                if time.monotonic() >= deadline:
                    raise EngineError(t("backend.engine.notStarted")) from e
                time.sleep(0.1)
        yield


def start() -> None:
    """The engine, unless it runs already: by its systemd service where the installer put one, else on its own."""
    if running():
        return
    with _one_at_a_time():
        if not running():
            _start()


def _start() -> None:
    if not single.take(LEAVES):  # no engine is starting now, so the app holds it
        raise EngineError(t("backend.engine.appOpen"))
    single.release()
    proc = None
    if place.service():
        try:
            res = subprocess.run(["systemctl", "--user", "start", place.UNIT], capture_output=True, text=True,
                                 timeout=START, **no_window())
        except (OSError, subprocess.TimeoutExpired) as e:
            raise EngineError(t("backend.engine.serviceFailed", why=type(e).__name__)) from e
        if res.returncode:
            raise EngineError(t("backend.engine.serviceFailed", why=res.stderr.strip()[:300]))
    else:
        # PyInstaller: a program of its own, not a part of this one that shares its unpacked files
        env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        proc = subprocess.Popen([*myself(), "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True, env=env,
                                cwd="/" if getattr(sys, "frozen", False) else ROOT, **no_window())
    deadline = time.monotonic() + START
    while time.monotonic() < deadline and (proc is None or proc.poll() is None):
        if running():
            return
        time.sleep(0.1)
    raise EngineError(t("backend.engine.notStarted"))


def stop() -> None:
    """Ask it to end, and wait until it has: the VPN logs out first."""
    with _one_at_a_time():
        call("stop", wait=REACH)
        deadline = time.monotonic() + STOP
        while time.monotonic() < deadline:
            if not running():
                return
            time.sleep(0.1)
    raise EngineError(t("backend.engine.notStopped"))
