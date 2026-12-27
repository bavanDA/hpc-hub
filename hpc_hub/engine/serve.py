"""The engine's process: it takes the app's lock, holds the connections, and closes them when it ends."""

import atexit
import ctypes
import os
import resource
import shutil
import signal
import sys
import threading
import time
from pathlib import Path

from ..core import applog, hostenv, single
from ..core.quickfix import app_version
from ..core.text import t
from . import place

LOCK_WAIT = 5.0  # seconds for an engine or an app that just ended to let go of the lock
GATE = 5.0  # seconds a sign-in may take to begin: it reads the keyring, which can hang
SIGN_IN = 7.0  # seconds a sign-in that is cut off then gets to end by itself, before its VPN is logged out
END = 28.0  # seconds for all connections to close, SIGN_IN with it (the service's TimeoutStopSec is longer than both)
REFUSED = 3  # exit code: something else holds the connections, or the socket can't be made
LEFT_BEHIND = 2 * 24 * 3600.0  # seconds: longer than any command runs (calls.LONGEST)
PR_SET_DUMPABLE = 4


def closed_to_others() -> None:
    """No program of yours may trace this one or read its memory, and it leaves no core file: it gets passwords."""
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        applog.note(f"engine: couldn't close its memory to other programs of yours (errno {ctypes.get_errno()})")


def tidy() -> None:
    """The installed program unpacks itself for each command, into a folder of the engine's own
    (packaging/install-engine.sh). One whose terminal was closed under it left its files there."""
    mine = Path(getattr(sys, "_MEIPASS", ""))
    if mine.parent.parent.name != "hpc-hub-engine":
        return
    for left in mine.parent.glob("_MEI*"):
        try:
            if left != mine and time.time() - left.stat().st_mtime > LEFT_BEHIND:
                shutil.rmtree(left)
        except OSError as e:
            applog.note(f"engine: couldn't remove {left.name}: {e}")


def main() -> int:
    closed_to_others()
    place.settle()
    hostenv.apply()
    # the login that no other program can ride, held here: when the engine ends, it ends
    os.environ.pop("HPC_HUB_SSH", None)
    os.environ["HPC_HUB_SSH_PERSIST"] = "0"
    if not single.take(LOCK_WAIT):
        print(t("backend.engine.appOpen"), file=sys.stderr)
        return REFUSED
    applog.start(app_version())
    applog.note("engine: started")
    tidy()
    from ..api import health, hub  # after hostenv: they load what opens TLS
    from ..connect import session
    from ..core import ssh_async
    from .calls import Calls, Ended, let_go
    from .hub import EngineHub
    from .listen import Listener
    ssh_async.BRIDGE = False
    h = hub.start(None, EngineHub)
    if h.blocked:  # the folder for its sockets has a name that is too long
        print(h.why, file=sys.stderr)
        return REFUSED
    health.start()
    ended = Ended()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: ended.set())
    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # the terminal it was started from closed
    calls = Calls(h, ended)
    listener = Listener(place.socket_path(), calls.table())
    listener.open()
    ended.wait()

    applog.note("engine: stopping")
    if calls.gate.acquire(timeout=GATE):  # a sign-in that had just begun is among those that end now, and none begins
        calls.gate.release()
    session.END_WAIT = SIGN_IN
    deadline = time.monotonic() + END
    closing = [threading.Thread(target=let_go, args=(s, END), daemon=True) for s in h.sessions.values()]
    for thread in closing:
        thread.start()
    for thread in closing:
        thread.join(max(0.0, deadline - time.monotonic()))
    listener.close()
    single.release()
    applog.bye()
    applog.let_go_if_stuck()
    atexit._run_exitfuncs()
    applog.flush()
    os._exit(0)  # as the app's backend: a thread that still waits must not keep it
