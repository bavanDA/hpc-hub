# PyInstaller: the Python backend (python -m hpc_hub.api) as one executable, hpc-hub-backend.
# Build with packaging/build_backend.py, which also puts it where Tauri looks for its sidecar.
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
PKG = ROOT / "hpc_hub"


def files(folder: Path) -> list[tuple[str, str]]:
    """Every file under folder, at the same place inside the bundle."""
    return [(str(f), str(f.parent.relative_to(ROOT))) for f in folder.rglob("*")
            if f.is_file() and "__pycache__" not in f.parts]


def one(path: Path) -> tuple[str, str]:
    return str(path), str(path.parent.relative_to(ROOT))


datas = [
    *files(PKG / "agents" / "guard_files"),  # copied to the clusters
    *files(PKG / "compute" / "sizing"),  # hpchub-size, copied to the clusters
    *files(PKG / "agents" / "skill_catalog"),
    *files(PKG / "multirun" / "bin"),  # a run on several clusters: its scripts, put in the project's repo
    one(PKG / "multirun" / "hpchub"),  # the command, and its skill, copied to the clusters
    *files(PKG / "multirun" / "skill"),
    one(PKG / "locales" / "en.json"),  # the words the backend says to people (core/text.py)
    # pasted into the scripts a backup runs on the cluster (backup/scan.py)
    *[one(PKG / "backup" / f"{name}.py") for name in ("context", "classify", "summarize", "listfilter")],
    # run as scripts in their own Python, so they ship as source
    one(PKG / "pdf" / "readaloud" / "worker.py"),
    one(PKG / "pdf" / "readaloud" / "words_worker.py"),
    # ssh and openconnect start these by path (core/paths.py)
    one(ROOT / "bin" / "hpc-hub-askpass"),
    one(ROOT / "bin" / "hpc-hub-sso"),
    one(PKG / "connect" / "askpass.py"),
    one(PKG / "connect" / "sso.py"),
    # sso.py loads psl.py by path; both it and vpn_sso.py read the Public Suffix List next to it (connect/psl.py)
    one(PKG / "connect" / "psl.py"),
    one(PKG / "connect" / "public_suffix_list.dat"),
]

# The version this program is built as, at the bundle's top and not in hpc_hub, so a quick fix can't stand in for it
# (core/quickfix.py built_as): the window tells when an update left an older program in place.
BUILT_AS = ROOT / "build" / "pyinstaller" / "hpc-hub-build.txt"
BUILT_AS.parent.mkdir(parents=True, exist_ok=True)
BUILT_AS.write_text(re.search(r'^__version__ = "([^"]+)"', (PKG / "__init__.py").read_text(), re.M).group(1),
                    encoding="utf-8")
datas.append((str(BUILT_AS), "."))

a = Analysis(
    [str(Path(SPECPATH) / "backend.py")],
    pathex=[str(ROOT), str(Path(SPECPATH))],  # packaging/: backend_pins, beside backend.py
    datas=datas,
    # methods.load_all() finds these at run time, so the analysis can't see them, and multirun's handlers import
    # its plan and ops by name (2026-12-14: the built backend had no hpc_hub.multirun.ops, and the Runs section
    # couldn't read a run); ssh_async is imported only when a login starts, and asyncssh picks some of
    # its parts at run time
    hiddenimports=[*collect_submodules("hpc_hub.api.methods"), *collect_submodules("hpc_hub.multirun"),
                   "hpc_hub.core.ssh_async", "hpc_hub.core.ssh_bridge", "hpc_hub.core.ssh_keeper",
                   # what the build pinned (the VPN helper's SHA-256): in the archive, not a data file under
                   # _MEIPASS, which a onefile program unpacks into the user's %TEMP%
                   "backend_pins",
                   *collect_submodules("asyncssh")],
    excludes=["gi", "tkinter"],  # no GTK in the backend: credentials falls back to keyring
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="hpc-hub-backend",
    console=True,  # stdin/stdout carry the JSON-RPC; the Tauri app hides the window on Windows
    upx=False,
    strip=False,
)
