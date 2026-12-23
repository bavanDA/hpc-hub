"""python -m hpc_hub.api: the backend the Tauri app starts."""

import atexit
import os
import sys

from ..core import applog, desktop_icon, hostenv, single

hostenv.apply()  # before anything starts a program or opens TLS: as on this computer, not as in the bundle
from ..core.quickfix import app_version  # noqa: E402

applog.start(app_version())  # stderr (every error's traceback) also into hpc-hub.log, which a bug report sends
desktop_icon.refresh()  # Linux: the app menu gets the icon this version brought

from . import health, hub, methods  # noqa: E402
from .server import Server, server_input, server_output  # noqa: E402

protocol = server_output()
sys.stdout = sys.stderr  # a stray print must never land in the protocol stream
window = server_input()  # and no program started here may share the window's pipe
methods.load_all()
from .methods.reset import window_gone  # noqa: E402

server = Server(out=protocol)
server.on_close.append(single.release)
server.on_close.append(window_gone)  # the last step of a Reset or Uninstall
hub.start(server.emit)
health.start()
server.serve(window)
applog.let_go_if_stuck()
atexit._run_exitfuncs()  # what quitting does anyway (vpn_android stops the tunnels it started)
applog.flush()
os._exit(0)  # the window is gone: nothing left behind (health checks, reconnects) may sign in after it
