"""The commands' side of the engine's socket (listen.py), and starting the engine when it isn't there."""

import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable

from ..connect.askpass_server import peer_uid
from ..core import single
from ..core.paths import ROOT, no_window
from ..core.text import t
from . import place
from .listen import Conn

START = 30.0  # seconds for a new engine to answer: a small server unpacks it slowly
STOP = 40.0


class EngineError(Exception):
    """What the engine said no to, or why it can't be reached."""


class NotRunning(EngineError):
    pass


def open_socket() -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(str(place.socket_path()))
    except (FileNotFoundError, ConnectionRefusedError) as e:
        sock.close()
        raise NotRunning(t("backend.engine.notRunning")) from e
    if peer_uid(sock) != os.getuid():  # a password may go over it
        sock.close()
        raise EngineError(t("backend.engine.notYours"))
    return sock


def running() -> bool:
    try:
        open_socket().close()
        return True
    except NotRunning:  # quiet: that is the answer
        return False


def call(do: str, req: dict | None = None, say: Callable[[dict], None] = lambda _: None,
         ask: Callable[[dict], str | None] = lambda _: None) -> dict:
    """One command: its result. say gets the steps, ask the questions."""
    with open_socket() as sock:
        conn = Conn(sock)
        conn.send({"do": do, **(req or {})})
        while (got := conn.read(-1)) is not None:
            if "say" in got:
                say(got["say"])
            elif "ask" in got:
                conn.send({"id": got["ask"]["id"], "answer": ask(got["ask"])})
            elif "error" in got:
                raise EngineError(got["error"])
            elif "done" in got:
                return got["done"]
    raise EngineError(t("backend.engine.wentAway"))


def myself() -> list[str]:
    """This program again: the backend the release ships, or this Python with the package."""
    return [sys.executable, "--engine"] if getattr(sys, "frozen", False) else [sys.executable, "-m", __package__]


def start() -> None:
    """The engine, unless it runs already: by its systemd service where the installer put one, else on its own."""
    if running():
        return
    if not single.take():
        raise EngineError(t("backend.engine.appOpen"))
    single.release()
    proc = None
    if place.service():
        res = subprocess.run(["systemctl", "--user", "start", place.UNIT], capture_output=True, text=True, timeout=60,
                             **no_window())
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
    call("stop")
    deadline = time.monotonic() + STOP
    while time.monotonic() < deadline:
        if not running():
            return
        time.sleep(0.1)
    raise EngineError(t("backend.engine.notStopped"))
