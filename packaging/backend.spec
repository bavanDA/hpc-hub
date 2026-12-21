# PyInstaller: the Python backend (python -m hpc_hub.api) as one executable, hpc-hub-backend.
# Build with packaging/build_backend.py, which also puts it where Tauri looks for its sidecar.
import importlib.util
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
    pathex=[str(ROOT)],
    datas=datas,
    # methods.load_all() finds these at run time, so the analysis can't see them, and multirun's handlers import
    # its plan and ops by name (2026-12-14: the built backend had no hpc_hub.multirun.ops, and the Runs section
    # couldn't read a run); ssh_async is imported only when a login starts, and asyncssh picks some of
    # its parts at run time
    hiddenimports=[*collect_submodules("hpc_hub.api.methods"), *collect_submodules("hpc_hub.multirun"),
                   "hpc_hub.core.ssh_async", "hpc_hub.core.ssh_bridge", "hpc_hub.core.ssh_keeper",
                   *collect_submodules("asyncssh")],
    excludes=["gi", "tkinter"],  # no GTK in the backend: credentials falls back to keyring
    noarchive=False,
)
# What the program unpacks at each start, recorded as it is packed (packaging/bundle_files.py), in a module of the
# program's own archive, which is never unpacked: the backend checks each file against it (hpc_hub/core/bundled.py),
# and build_backend.py checks the record against what the built program unpacks.
_spec = importlib.util.spec_from_file_location("bundle_files", Path(SPECPATH) / "bundle_files.py")
bundle_files = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bundle_files)
RECORD = bundle_files.write(bundle_files.digests([*a.datas, *a.binaries], bundle_files.processed_by_pyinstaller),
                            ROOT / "build" / "pyinstaller" / "record")
pyz = PYZ(a.pure + [(bundle_files.MODULE, str(RECORD), "PYMODULE")])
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
