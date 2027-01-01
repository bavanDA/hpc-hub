import os
import stat
import sys
from pathlib import Path

from .text import t

# A test build of a branch is an app of its own, "HPC Hub Test", beside the installed one: other folders for its
# settings, logs and connections (app/src-tauri/src/testapp.rs sets this; docs/releasing.md)
TEST_APP = os.environ.get("HPC_HUB_TEST_APP") == "1"
FOLDER = "hpc-hub-test" if TEST_APP else "hpc-hub"
WINDOWS_FOLDER = "HPC Hub Test" if TEST_APP else "HPC Hub"
ROOT = Path(__file__).resolve().parents[2]


def helper(name: str, root: Path = ROOT, bundle: str | None = None) -> Path:
    """A program in bin/ that ssh and openconnect start by path. A quick fix (core/quickfix.py) carries only the
    hpc_hub package, so there they are the frozen bundle's own."""
    own = root / "bin" / name
    bundle = getattr(sys, "_MEIPASS", "") if bundle is None else bundle
    return Path(bundle) / "bin" / name if bundle and not own.exists() else own


ASKPASS_BIN = helper("hpc-hub-askpass")
SSO_BIN = helper("hpc-hub-sso")
WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x0800_0000


def no_window(flags: int = 0) -> dict[str, int]:
    """Subprocess kwargs preventing Windows from opening a blank console window for background child processes."""
    return {"creationflags": flags | CREATE_NO_WINDOW} if WINDOWS else {}


def resources_dir() -> Path | None:
    """The installed app's resources folder (openconnect and the VPN helper live in <it>/vpn); the Tauri app
    passes it as HPC_HUB_RESOURCES. None when run from the repository."""
    value = os.environ.get("HPC_HUB_RESOURCES")
    return Path(value) if value else None


def _windows_dir(var: str, fallback: str, *parts: str) -> Path:
    """%LOCALAPPDATA% or %APPDATA%: already private to you, so no owner or mode checks."""
    path = Path(os.environ.get(var) or Path.home() / "AppData" / fallback).joinpath(WINDOWS_FOLDER, *parts)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _owner(uid: int) -> str:
    try:
        import pwd
        return pwd.getpwuid(uid).pw_name
    except (ImportError, KeyError):  # quiet: no name for it; the number says who
        return f"user {uid}"


def safe_above(folder: Path) -> str:
    """"" when no one else can rename or replace what is in folder or any folder above it, else why not, for the
    log. Each must be yours or root's, and one that others may write to sticky (as /tmp), so they can't move what is
    yours in it. A folder owned by another user is refused whatever its mode: its owner can always change its mode,
    then rename what is in it (a shared project folder, say). Windows: always "" (%LOCALAPPDATA% is private to
    you). A link above is followed: what counts is the folder the path reaches."""
    if WINDOWS or not hasattr(os, "getuid"):  # (a test playing Linux on Windows: no user ids there)
        return ""
    for d in (folder, *folder.parents):
        st = d.stat()
        if st.st_uid not in (os.getuid(), 0):
            return (f"{d} belongs to {_owner(st.st_uid)}, and a folder's owner can rename what is in it, so "
                    "nothing of yours under it is safe from them")
        if st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX:
            return (f"{d} can be changed by others (its group or anyone may write to it), so they can rename what "
                    "is in it")
    return ""


def runtime_dir() -> Path:
    """SSH sockets, the askpass socket, VPN cookies: a folder only you can enter. Checked, because the
    fallback is in /tmp, where another user could make it first. Windows: %LOCALAPPDATA%\\HPC Hub."""
    if WINDOWS:
        if os.environ.get("XDG_RUNTIME_DIR"):  # set by hand (tests)
            path = Path(os.environ["XDG_RUNTIME_DIR"]) / FOLDER
            path.mkdir(parents=True, exist_ok=True)
            return path
        return _windows_dir("LOCALAPPDATA", "Local")
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/hpc-hub-{os.getuid()}")
    path = base / FOLDER
    for d in (base, path):
        d.mkdir(mode=0o700, exist_ok=True)
        st = os.lstat(d)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise RuntimeError(t("backend.core.notYourFolder", path=str(d)))
        os.chmod(d, 0o700)
    return path


def log_dir() -> Path:
    if WINDOWS and not os.environ.get("XDG_CACHE_HOME"):
        return _windows_dir("APPDATA", "Roaming", "logs")
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    path = Path(base) / FOLDER
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


# app/src-tauri/tauri.conf.json: the app window's browser data is kept under it
WINDOW_ID = "local.hpchub.HpcHubTest" if TEST_APP else "local.hpchub.HpcHub"


def private_window_data() -> None:
    """Linux: the app window's browser data, with the sign-in window's cookies in it (app/src-tauri/src/sso.rs:
    app_local_data_dir/sign-in), only you may read. WebKit makes it readable by everyone. Windows keeps
    %LOCALAPPDATA% private already, and macOS's WebKit its own store."""
    if WINDOWS or sys.platform == "darwin":
        return
    path = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / WINDOW_ID
    for folder in (path, path / "sign-in"):
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(folder, 0o700)
        except OSError as e:  # the window still opens, but its sign-in cookies may be readable by others: say so
            from . import applog  # here: applog imports this module
            applog.note(f"couldn't make {folder} private: {type(e).__name__}: {e}")


def web_dir() -> Path:
    """Cookies of the in-app sign-in pages, so Okta/Microsoft can remember you like a browser does."""
    if WINDOWS and not os.environ.get("XDG_DATA_HOME"):
        return _windows_dir("APPDATA", "Roaming", "web")
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    path = Path(base) / FOLDER / "web"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path
