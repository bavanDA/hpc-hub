"""Entry point of the frozen backend: the same as python -m hpc_hub.api.

With --ssh-bridge it is the bridge instead (hpc_hub/core/ssh_bridge.py): the asyncssh login runs local ssh
command lines through it, since a frozen app has no python to start that file with.

A quick fix (hpc_hub/core/quickfix.py) runs from its signed zip: every process started here (the backend, each bridge,
the keeper) checks <number>/fix.zip again and imports the fix's hpc_hub from the bytes it checked, not from the
unpacked py/ folder (hpc_hub/core/fixload.py). If the fix doesn't check out or doesn't import, the built-in package
runs. What the build pinned (backend_pins, beside this file, frozen into this program's archive) is imported first,
so no fix can stand in for it."""

import os
import sys

# before any quick fix goes on the path: the pins frozen into this program are the ones in sys.modules from now on,
# and hpc_hub reads them only from there (connect/vpn_helper.py built_in_sha256)
import backend_pins  # noqa: F401

FIX = None
if os.environ.get("HPC_HUB_QUICKFIX_PY"):
    from hpc_hub.core import fixload  # the build's own: nothing of the fix is importable yet

    FIX = fixload.start()

if FIX is not None:
    try:
        from hpc_hub.core import hostenv

        hostenv.apply()  # first, as python -m hpc_hub.api does; it does the same again there
        import hpc_hub.api.hub  # noqa: F401  # with the methods, nearly the whole package
        import hpc_hub.api.methods
        import hpc_hub.api.server  # noqa: F401

        hpc_hub.api.methods.load_all()
    except Exception as e:  # noqa: BLE001  # e.g. it needs a library this build doesn't have
        print(f"hpc-hub: the quick fix didn't load ({e!r}); running the built-in version", file=sys.stderr)
        fixload.stop(FIX)

if sys.argv[1:2] == ["--ssh-bridge"]:
    from hpc_hub.core import ssh_bridge

    sys.exit(ssh_bridge.main(sys.argv[2:]))

if sys.argv[1:2] == ["--ssh-keeper"]:
    from hpc_hub.core import ssh_keeper

    sys.exit(ssh_keeper.main(sys.argv[2:]))

if sys.argv[1:2] == ["--engine"]:  # hpc-hub-engine, on a server (packaging/install-engine.sh)
    from hpc_hub.engine import cli

    sys.exit(cli.main(sys.argv[2:]))

if sys.platform == "win32":  # the UI's JSON is UTF-8 (passwords, file names), not the console's code page
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")

import hpc_hub.api.__main__  # noqa: E402, F401
