"""Where the engine's socket is, and whether it is still there once you log out of the server."""

import os
import pwd
from pathlib import Path

from ..core.paths import runtime_dir

NAME = "engine.sock"
LINGER = Path("/var/lib/systemd/linger")  # a file for each user whose programs go on without a login
SYSTEMD = Path("/run/systemd/system")  # there when systemd runs this computer
UNIT = "hpc-hub-engine.service"


def settle() -> None:
    """The folder of a usual login, also for a shell that wasn't told of it (su, cron, an agent): the engine, its
    commands and the app must all look in one place, for the socket and for the lock."""
    if os.environ.get("XDG_RUNTIME_DIR"):
        return
    usual = Path(f"/run/user/{os.getuid()}")
    if usual.is_dir() and usual.stat().st_uid == os.getuid():
        os.environ["XDG_RUNTIME_DIR"] = str(usual)


def socket_path() -> Path:
    """In a folder only you can enter: runtime_dir() makes it so, and refuses one that isn't yours."""
    return runtime_dir() / NAME


def ends_at_logout() -> bool:
    """systemd removes your runtime folder, and stops your services, when your last login ends, unless you linger."""
    return SYSTEMD.is_dir() and not (LINGER / pwd.getpwuid(os.getuid()).pw_name).exists()


def service() -> bool:
    """The installer put the systemd user service there."""
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return SYSTEMD.is_dir() and (base / "systemd" / "user" / UNIT).is_file()
