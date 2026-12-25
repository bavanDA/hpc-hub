"""The engine's process: it takes the app's lock, holds the connections, and closes them when it ends."""

import atexit
import ctypes
import os
import resource
import signal
import sys
import threading
import time

from ..core import applog, hostenv, single
from ..core.quickfix import app_version
from ..core.text import t
from . import place

LOCK_WAIT = 5.0  # seconds for an engine or an app that just ended to let go of the lock
END = 25.0  # seconds for all connections to close (the service's TimeoutStopSec is longer)
REFUSED = 3  # exit code: something else holds the connections, or the socket can't be made
PR_SET_DUMPABLE = 4


def closed_to_others() -> None:
    """No program of yours may trace this one or read its memory, and it leaves no core file: it gets passwords."""
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        applog.note(f"engine: couldn't close its memory to other programs of yours (errno {ctypes.get_errno()})")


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
    from ..api import health, hub  # after hostenv: they load what opens TLS
    from ..core import ssh_async
    from .calls import Calls, let_go
    from .hub import EngineHub
    from .listen import Listener
    ssh_async.BRIDGE = False
    h = hub.start(None, EngineHub)
    if h.blocked:  # the folder for its sockets has a name that is too long
        print(h.why, file=sys.stderr)
        return REFUSED
    health.start()
    ended = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: ended.set())
    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # the terminal it was started from closed
    listener = Listener(place.socket_path(), Calls(h, ended.set).table())
    listener.open()
    ended.wait()

    applog.note("engine: stopping")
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
