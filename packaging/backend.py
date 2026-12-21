"""Entry point of the frozen backend: the same as python -m hpc_hub.api.

With --ssh-bridge it is the bridge instead (hpc_hub/core/ssh_bridge.py): the asyncssh login runs local ssh
command lines through it, since a frozen app has no python to start that file with.

A quick fix (hpc_hub/core/quickfix.py) runs from its signed zip: every process started here (the backend, each bridge,
the keeper) checks <number>/fix.zip again and imports the fix's hpc_hub from the bytes it checked, not from the
unpacked py/ folder (hpc_hub/core/fixload.py). If the fix doesn't check out or doesn't import, the built-in package
runs."""

import os
import sys

from hpc_hub.core import bundled  # the build's own, and nothing else of hpc_hub yet

# Every file the program unpacked is used only as the build made it: extension modules and libraries load from
# checked copies, and on Linux the program's modules are read from the running program (core/bundled.py).
bundled.start()

if sys.argv[1:2] == ["--check-files"]:  # the build's check of its record (build_backend.py)
    bad = bundled.check_all()
    print("\n".join(bad) or "all files as recorded", file=sys.stderr)
    sys.exit(1 if bad else 0)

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

if sys.platform == "win32":  # the UI's JSON is UTF-8 (passwords, file names), not the console's code page
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")

import hpc_hub.api.__main__  # noqa: E402, F401
