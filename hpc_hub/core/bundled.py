"""The frozen program's own files, read, loaded and run only as the build made them.

The frozen backend (PyInstaller onefile, packaging/backend.spec) unpacks its libraries and data files into a folder of
its own at each start (sys._MEIPASS), and a quick fix writes its data files into one inside it (core/fixload.py).
Both are yours to write, so another program of yours could change a file there after it was unpacked and before it
is read, loaded or run. So:

- the build records the sha256 of every file it unpacks in a module of the program's archive, which is read from the
  program file itself and never unpacked (hpc_hub_bundle_files, written by packaging/bundle_files.py); a quick fix's
  files are the checked bytes fixload holds;
- read_bytes, read_text: what the backend reads as data (its words, the scripts it copies to the clusters) is read
  once and checked, and the bytes checked are the ones used;
- pinned: what another program runs or reads by path (ssh's askpass, openconnect's sign-in helper, the read-aloud
  workers) gets the path of a copy that can't change while this process runs: on Linux a sealed memfd
  (/proc/<pid>/fd/<n>); on Windows the file itself, held open so no one may write, rename or remove it, checked
  through that handle; on macOS, which has neither, the file checked just before;
- start(): extension modules (.so, .pyd), the libraries they need and the stdlib's zip load the same checked way, and
  on Linux the program's archive is read from the running program itself (/proc/self/exe), not by its path.

What the bootloader loads before any Python runs (the Python library itself) is outside this: it is checked
(check_all, the build's smoke test) but loaded by path. Outside the frozen program (python -m hpc_hub.api, the tests)
nothing is checked: the files are the repository's own. Stdlib only, and nothing else of hpc_hub's: it runs first
(packaging/backend.py)."""

import hashlib
import importlib.machinery
import os
import stat
import struct
import sys
import threading
from pathlib import Path

try:
    from hpc_hub_bundle_files import FILES as BUILT  # {path inside _MEIPASS: sha256}, in the program's own archive
except ImportError:  # not the frozen program: nothing to check
    BUILT: dict[str, str] | None = None

WINDOWS = sys.platform == "win32"
LINUX = sys.platform.startswith("linux")
ASKPASS_PY_ENV, SSO_PY_ENV = "HPC_HUB_ASKPASS_PY", "HPC_HUB_SSO_PY"  # bin/hpc-hub-askpass, bin/hpc-hub-sso run these


class Changed(OSError):
    """A file of the program isn't the one the build (or the quick fix) made."""


def home() -> str | None:
    """The frozen program's unpacked folder; None outside it."""
    return getattr(sys, "_MEIPASS", None) if getattr(sys, "frozen", False) else None


def _fix():
    """The quick fix this process runs (core/fixload.py Fix), if one: the loader of its hpc_hub holds it."""
    fix = getattr(getattr(sys.modules.get("hpc_hub"), "__loader__", None), "fix", None)
    return fix if getattr(fix, "home", None) is not None else None


def _inside(path, folder) -> str | None:
    """path's place inside folder, with /; None when it isn't inside."""
    full, top = os.path.abspath(path), os.path.abspath(folder)
    if not full.startswith(top.rstrip(os.sep) + os.sep):
        return None
    return full[len(top.rstrip(os.sep)) + 1:].replace(os.sep, "/")


def expected(path) -> str | None:
    """The sha256 the file at path must have, when it is one of the quick fix's or the program's unpacked files;
    None for any other file. Changed for a file in their folders that neither made."""
    fix = _fix()
    if fix is not None and (rel := _inside(path, fix.home)) is not None:
        if rel not in fix.files:
            raise Changed(f"not a file of the quick fix: {path}")
        return hashlib.sha256(fix.files[rel]).hexdigest()
    top = home()
    if top is None or (rel := _inside(path, top)) is None:
        return None
    if BUILT is None or rel not in BUILT:
        raise Changed(f"not a file of the program: {path}")
    return BUILT[rel]


def _check(path, data: bytes, want: str | None) -> bytes:
    if want is not None and hashlib.sha256(data).hexdigest() != want:
        raise Changed(f"{path} isn't the file the program was built with: it changed after it was unpacked")
    return data


def read_bytes(path) -> bytes:
    """path's bytes, checked when it is one of the program's own files: these are the bytes to use."""
    want = expected(path)
    with open(path, "rb") as f:
        return _check(path, f.read(), want)


def read_text(path, encoding: str = "utf-8", errors: str = "strict") -> str:
    """As Path.read_text (with its newlines: \\r\\n and \\r read as \\n), from read_bytes."""
    return read_bytes(path).decode(encoding, errors).replace("\r\n", "\n").replace("\r", "\n")


def own(path) -> bool:
    """Whether path is in the frozen program's unpacked folder or the quick fix's: files there are its own."""
    fix = _fix()
    return any(top is not None and (_inside(path, top) is not None or os.path.abspath(path) == os.path.abspath(top))
               for top in (fix.home if fix is not None else None, home()))


def files(folder) -> list[Path]:
    """The files in folder and below: for the program's own folders, the ones the build (or the fix) made, whatever
    the folder holds now; for any other, what it holds."""
    fix = _fix()
    if fix is not None and (rel := _inside(folder, fix.home)) is not None:
        names = [n for n in fix.files if n.startswith(rel + "/") and fix._on_disk(n)]
        return sorted(Path(fix.home, *n.split("/")) for n in names)
    top = home()
    if top is not None and (rel := _inside(folder, top)) is not None:
        return sorted(Path(top, *n.split("/")) for n in (BUILT or {}) if n.startswith(rel + "/"))
    return sorted(p for p in Path(folder).rglob("*") if p.is_file())


# -- copies that can't change ---------------------------------------------------------------------------------------

_pins: dict[str, tuple[str, int]] = {}  # the file's path: (the path to give, the open memfd or handle)
_pins_lock = threading.RLock()
MFD_EXEC = 0x10  # Linux 6.3+: a memfd that may be run, where memfds default to not (vm.memfd_noexec)


def _sealed(data: bytes, name: str, mode: int) -> int:
    """A memfd holding data that no one can change any more (sealed against writing, growing and shrinking)."""
    import fcntl

    flags = os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING
    try:
        fd = os.memfd_create(f"hpc-hub-{name}", flags | MFD_EXEC)
    except OSError:  # an older Linux, which doesn't know the flag (and runs memfds anyway)
        fd = os.memfd_create(f"hpc-hub-{name}", flags)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fchmod(fd, mode)
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS,
                    fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_WRITE | fcntl.F_SEAL_SEAL)
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_sharing_only_reads(path) -> int:
    """Windows: path open for reading through a handle that shares only reading, so that while it is open no one can
    write, rename or remove the file (and one already open for writing makes this fail); as a C file descriptor."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.restype = wintypes.HANDLE
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                       wintypes.DWORD, wintypes.HANDLE]
    generic_read, share_read, open_existing, normal = 0x80000000, 0x1, 3, 0x80
    handle = create(str(path), generic_read, share_read, None, open_existing, normal, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    return msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))


def _read_fd(fd: int) -> bytes:
    os.lseek(fd, 0, os.SEEK_SET)
    chunks = []
    while chunk := os.read(fd, 1024 * 1024):
        chunks.append(chunk)
    return b"".join(chunks)


def pinned(path) -> str:
    """A path to path's contents, checked, that stay the same while this process runs, for another program to run
    or read: path itself when it isn't one of the program's files (see the module's doc). Raises Changed."""
    want = expected(path)
    if want is None:
        return str(path)
    key = os.path.abspath(path)
    with _pins_lock:
        if key in _pins:
            return _pins[key][0]
        if LINUX and hasattr(os, "memfd_create") and os.path.isdir(f"/proc/{os.getpid()}/fd"):
            mode = stat.S_IMODE(os.stat(path).st_mode) & 0o500 or 0o400
            fd = _sealed(read_bytes(path), os.path.basename(key), mode)
            _pins[key] = (f"/proc/{os.getpid()}/fd/{fd}", fd)
        elif WINDOWS:
            fd = open_sharing_only_reads(path)
            try:
                _check(path, _read_fd(fd), want)
            except BaseException:
                os.close(fd)
                raise
            _pins[key] = (str(path), fd)
        else:  # macOS: nothing can hold it; checked each time it is handed out
            read_bytes(path)
            return str(path)
        return _pins[key][0]


def helper(program: Path, script_env: str, script: Path) -> tuple[str, dict[str, str]]:
    """bin/hpc-hub-askpass or bin/hpc-hub-sso, which run their Python script with the system's python3: the program
    to name and the environment that tells it which script to run, both pinned."""
    return pinned(program), {script_env: pinned(script)}


# -- at the program's start -----------------------------------------------------------------------------------------

def _elf_needed(data: bytes) -> list[str]:
    """The libraries an ELF (64-bit, little-endian: x86_64, aarch64) file names as needed (DT_NEEDED)."""
    if data[:6] != b"\x7fELF\x02\x01":
        return []
    phoff, = struct.unpack_from("<Q", data, 0x20)
    phentsize, phnum = struct.unpack_from("<HH", data, 0x36)
    loads, dynamic = [], None
    for i in range(phnum):
        kind, _, offset, vaddr, _, size = struct.unpack_from("<IIQQQQ", data, phoff + i * phentsize)
        if kind == 1:  # PT_LOAD
            loads.append((vaddr, offset, size))
        elif kind == 2:  # PT_DYNAMIC
            dynamic = (offset, size)
    if dynamic is None:
        return []
    tags = [struct.unpack_from("<qQ", data, dynamic[0] + at) for at in range(0, dynamic[1] - 15, 16)]
    strtab = next((value for tag, value in tags if tag == 5), None)  # DT_STRTAB, an address
    base = next((offset + strtab - vaddr for vaddr, offset, size in loads if strtab is not None
                 and vaddr <= strtab < vaddr + size), None)
    if base is None:
        return []
    names = []
    for tag, value in tags:
        if tag == 0:  # DT_NULL
            break
        if tag == 1:  # DT_NEEDED
            names.append(data[base + value:data.index(b"\0", base + value)].decode())
    return names


_loaded: set[str] = set()  # the program's libraries loaded from a checked copy, by their path inside _MEIPASS


def _maps() -> list[tuple[str, int, str]]:
    """The files this process has mapped (/proc/self/maps): (device as major:minor, inode, path)."""
    try:
        with open("/proc/self/maps", encoding="utf-8", errors="replace") as f:
            rows = [line.split(None, 5) for line in f]
    except OSError as e:
        raise SystemExit(f"hpc-hub: the program can't see what it has loaded (/proc/self/maps: {e})") from None
    return [(row[3], int(row[4]), row[5].strip()) for row in rows if len(row) == 6 and row[5].startswith("/")]


def _check_loaded() -> None:
    """Linux: the program's libraries loaded before this ran (by the bootloader: the Python library, and those of
    the modules this needs), checked now: the file they were loaded from must still be there and be the build's."""
    top = home() or ""
    for device, inode, path in {row for row in _maps()}:
        rel = _inside(path.removesuffix(" (deleted)"), top)
        if rel is None:
            continue
        try:
            st = os.stat(path)
        except OSError:  # removed or renamed since (the kernel says "<path> (deleted)")
            raise SystemExit(f"hpc-hub: {rel} changed after it was loaded") from None
        if st.st_ino != inode or f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}" != device:
            raise SystemExit(f"hpc-hub: {rel} changed after it was loaded")
        if expected(path) != _digest_of(path):
            raise SystemExit(f"hpc-hub: {rel} isn't the file the program was built with")
        _loaded.add(rel)


def _digest_of(path) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _mapped() -> set[str]:
    """The files this process has mapped (/proc/self/maps): libraries already loaded, by their own path."""
    paths = {path for _, _, path in _maps()}
    return paths | {os.path.realpath(p) for p in paths}


def _load_library(path: str) -> None:
    """Loads the shared library at path (a pinned copy) into the process: through the extension loader, whose
    dlopen keeps the library loaded when it then finds no module in it (CPython's dynload_shlib), so that
    the extension modules needing it get this copy (ld.so matches it by its soname), not the one by path."""
    import _imp

    spec = importlib.machinery.ModuleSpec("_hpc_hub_checked_library", None, origin=path)
    try:
        _imp.create_dynamic(spec)
    except ImportError:  # quiet: no module in a library, which is what was expected: it is loaded all the same
        pass


def _with_libraries(rel: str, data: bytes, seen: set[str]) -> None:
    """Linux: the program's libraries the file needs (rel inside _MEIPASS, its checked bytes), loaded from checked
    copies first, those they need before them."""
    top = home() or ""
    by_name = {n.rsplit("/", 1)[-1]: n for n in (BUILT or {}) if ".so" in n.rsplit("/", 1)[-1]}
    mapped = None
    for name in _elf_needed(data):
        lib = by_name.get(name)
        if lib is None or lib in _loaded or lib in seen or name.startswith("libpython"):
            continue  # the system's, or loaded already (the Python library, always: by the bootloader)
        seen.add(lib)
        mapped = _mapped() if mapped is None else mapped
        path = os.path.join(top, *lib.split("/"))
        if path in mapped or os.path.realpath(path) in mapped:  # loaded before this ran, by its path
            continue
        if any(os.path.basename(p) == name for p in mapped):  # one of that name is loaded: ld.so takes that one
            continue
        lib_data = read_bytes(path)
        _with_libraries(lib, lib_data, seen)
        _load_library(pinned(path))
        _loaded.add(lib)


_held_all = False


def _hold_libraries() -> None:
    """Windows, macOS: every library of the program checked once (and held, on Windows), before the first extension
    module loads them by path. Windows keeps a library that is loaded from being written anyway."""
    global _held_all
    with _pins_lock:
        if _held_all:
            return
        top = home() or ""
        for rel in BUILT or {}:
            if rel.lower().endswith((".dll", ".pyd", ".dylib", ".so")):
                path = os.path.join(top, *rel.split("/"))
                if os.path.isfile(path):
                    pinned(path)
        _held_all = True


class _CheckedExtension(importlib.machinery.ExtensionFileLoader):
    """An extension module of the program, loaded from its checked copy (pinned) after the libraries it needs."""

    def create_module(self, spec):
        real = spec.origin
        with _pins_lock:
            if LINUX:
                _with_libraries(_inside(real, home()) or "", read_bytes(real), set())
            else:
                _hold_libraries()
            spec.origin = pinned(real)
            try:
                return super().create_module(spec)
            finally:
                spec.origin = real


class _Finder:
    """In PathFinder's place in sys.meta_path: the same answers, but the program's extension modules load checked."""

    def __init__(self, inner):
        self.inner = inner

    def find_spec(self, fullname, path=None, target=None):
        spec = self.inner.find_spec(fullname, path, target)
        loader = getattr(spec, "loader", None)
        if type(loader) is importlib.machinery.ExtensionFileLoader and expected(spec.origin) is not None:
            spec.loader = _CheckedExtension(loader.name, loader.path)
        return spec

    def invalidate_caches(self):
        return self.inner.invalidate_caches()

    def __getattr__(self, name):
        return getattr(self.inner, name)


def _own_archive() -> None:
    """Linux: the program's Python modules are read from the running program (/proc/self/exe), not from its path,
    which can name another file by then; the archive the start read must be that very file."""
    importers = sys.modules.get("pyimod02_importers")
    archive = getattr(importers, "pyz_archive", None)
    name = getattr(archive, "_filename", None)
    if not LINUX or not name or not os.path.exists("/proc/self/exe"):
        return
    a, b = os.stat(name), os.stat("/proc/self/exe")
    if (a.st_dev, a.st_ino) != (b.st_dev, b.st_ino):
        raise SystemExit("hpc-hub: the program's file changed while it started")
    archive._filename = "/proc/self/exe"


def _stdlib_zip() -> None:
    """The stdlib modules PyInstaller keeps in base_library.zip, read from a checked copy."""
    top = home()
    path = os.path.join(top or "", "base_library.zip")
    if top is None or BUILT is None or "base_library.zip" not in BUILT or path not in sys.path:
        return
    at = pinned(path)
    if at != path:
        import zipimport

        def checked_copy(entry: str):
            """The importer of the zip, or of one of its packages (base_library.zip/encodings), in the copy."""
            if entry == path or entry.startswith(path + os.sep):
                return zipimport.zipimporter(at + entry[len(path):])
            raise ImportError("not the stdlib's zip")

        sys.path_hooks.insert(0, checked_copy)
        for key in [k for k in sys.path_importer_cache if k == path or k.startswith(path + os.sep)]:
            sys.path_importer_cache[key] = checked_copy(key)  # those made before this ran
        sys.path_importer_cache[path] = checked_copy(path)


def start() -> None:
    """At the frozen program's start, before anything else of it is imported (packaging/backend.py)."""
    if home() is None or BUILT is None:
        return
    _own_archive()
    if LINUX:
        _check_loaded()
    elif WINDOWS:
        # what holding a file needs (ctypes, its _ctypes.pyd) loads first, by path, then every library is held and
        # checked, those loaded already too: a library in use can't be written, and held, it can't be swapped
        import ctypes.wintypes  # noqa: F401
        import msvcrt  # noqa: F401

        _hold_libraries()
    _stdlib_zip()
    for i, finder in enumerate(sys.meta_path):
        if finder is importlib.machinery.PathFinder:
            sys.meta_path[i] = _Finder(finder)
            break


def check_all() -> list[str]:
    """Every file the build recorded, checked now: the ones that don't match (the build's smoke test runs this, so a
    build whose record is wrong never ships)."""
    top = home()
    bad = []
    for rel, want in sorted((BUILT or {}).items()):
        path = os.path.join(top or "", *rel.split("/"))
        try:
            with open(path, "rb") as f:
                if hashlib.sha256(f.read()).hexdigest() != want:
                    bad.append(rel)
        except OSError as e:
            bad.append(f"{rel} ({type(e).__name__})")
    return bad
