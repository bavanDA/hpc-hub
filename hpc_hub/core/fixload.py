"""A quick fix's Python, run from the signed zip's own bytes. Used by the build's backend program
(packaging/backend.py) at the start of every process (the backend, each --ssh-bridge, the --ssh-keeper), before
anything of the fix is imported; it is always the build's copy that runs, so a fix that changes this file needs a
new build (packaging/quick_fix.py NEEDS_BUILD).

The window checks the kept zip at its start and puts py/ back the way the zip has it
(app/src-tauri/src/quickfix.rs); the processes started after that load the fix the same checked way themselves, so
what they run is always what was signed. Each process reads <number>/fix.zip once, checks that very data against the
update key and that its signed fix.json is for this version and number, and imports the fix's modules from those
bytes, held in memory: nothing it imports is read from disk again. A fix that doesn't check out isn't used; the
process runs the build's own code and says why on stderr.

What the package reads as files (hpc_hub/locales/en.json, the scripts copied to the clusters, the read-aloud workers
run by path) is the zip's, written at start to a new folder only you can enter, which goes when the process ends
(in the frozen app, inside the program's own unpacked folder, sys._MEIPASS, as the build's own copies of those
files are). The modules' __file__ is in that folder, so those reads find them. Only files that aren't modules go
there, and the .py files the build itself keeps on disk (in a folder without __init__.py, or beside the build's
own package): writing a few hundred files at each --ssh-bridge would slow every copy and command.

Stdlib and cryptography only, nothing else of hpc_hub's: it runs before the fix replaces the package."""

import atexit
import base64
import hashlib
import importlib.abc
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

# the update key's public half, the same as plugins.updater.pubkey in app/src-tauri/tauri.conf.json
PUBKEY = ("dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDlDOEU3QkFCQzNGMDgxMzQKUldRMGdmRERxM3VPbkw2d3BJY2xpenRu"
          "VFFmZjNhZW9xbTdYb1BpYSsrR1BlalBxWVA5ZURsQncK")
KEPT = "fix.zip"  # in <number>/, beside its .sig (core/quickfix.py install)
META = "fix.json"
MAX_ZIP = 60 * 1024 * 1024  # as core/quickfix.py downloads
PY_ENV, NUMBER_ENV, VERSION_ENV = "HPC_HUB_QUICKFIX_PY", "HPC_HUB_QUICKFIX_NUMBER", "HPC_HUB_APP_VERSION"
PINS = "backend_pins"  # imported by packaging/backend.py before any fix: a fix may not carry one


class Unsigned(Exception):
    """Not signed with the key. why: "unreadable", "other_key" or "wrong" (core/quickfix.py says each in words)."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


class NotUsable(Exception):
    """The kept fix can't be used: the message says why."""


def _lines(b64: str) -> list[str]:
    try:
        return base64.b64decode(b64).decode().splitlines()
    except (ValueError, UnicodeDecodeError):
        raise Unsigned("unreadable") from None


# minisign, as `tauri signer sign` writes it (the format the updater checks): the public key is "Ed" + 8 bytes key id
# + 32 bytes key; a signature is "ED" (the file's BLAKE2b-512 signed) or "Ed" (the file itself) + key id + 64 bytes,
# then a trusted comment and a second signature over the first one and that comment.
def verify(data: bytes, signature: str, pubkey: str) -> None:
    """Raises Unsigned unless data is signed with pubkey."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    key = base64.b64decode(_lines(pubkey)[1])
    lines = _lines(signature)
    if len(lines) < 4 or not lines[2].startswith("trusted comment: "):
        raise Unsigned("unreadable")
    try:
        sig, glob = base64.b64decode(lines[1]), base64.b64decode(lines[3])
    except ValueError:
        raise Unsigned("unreadable") from None
    if len(key) != 42 or len(sig) != 74 or sig[2:10] != key[2:10]:
        raise Unsigned("other_key")
    alg = sig[:2]
    if alg not in (b"ED", b"Ed"):
        raise Unsigned("unreadable")
    signed = hashlib.blake2b(data, digest_size=64).digest() if alg == b"ED" else data
    pk = Ed25519PublicKey.from_public_bytes(key[10:])
    try:
        pk.verify(sig[10:], signed)
        pk.verify(glob, sig[10:] + lines[2][len("trusted comment: "):].encode())
    except InvalidSignature:
        raise Unsigned("wrong") from None


def _safe(rel: str) -> bool:
    """A plain path inside the folder, on every system (quickfix.rs safe)."""
    if not rel or "\\" in rel or ":" in rel or rel.startswith("/"):
        return False
    return all(part not in ("", ".", "..") for part in rel.split("/"))


def read_checked(folder: Path, version: str, number: int, pubkey: str) -> dict[str, bytes]:
    """The py/ files of the zip kept in folder, by their path inside py/, when the zip is signed with pubkey and is
    for this version and number. The zip is read once; everything after works on the bytes that were checked."""
    try:
        with open(folder / KEPT, "rb") as f:
            data = f.read(MAX_ZIP + 1)
        signature = (folder / (KEPT + ".sig")).read_text(encoding="ascii")
    except (OSError, ValueError) as e:
        raise NotUsable(f"its zip can't be read ({type(e).__name__}: {e})") from None
    if len(data) > MAX_ZIP:
        raise NotUsable("its zip is too big")
    try:
        verify(data, signature, pubkey)
    except Unsigned as e:
        raise NotUsable(f"its zip isn't signed with the update key ({e.why})") from None
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        meta = json.loads(z.read(META))
        base, n = meta.get("base"), meta.get("number")
    except (KeyError, ValueError, AttributeError, zipfile.BadZipFile) as e:
        raise NotUsable(f"its zip doesn't say what it is for ({type(e).__name__}: {e})") from None
    if base != version or n != number:
        raise NotUsable(f"signed for {base} fix {n}, not {version} fix {number}")
    files: dict[str, bytes] = {}
    try:
        for info in z.infolist():
            name = info.filename
            if info.is_dir() or name == META:
                continue
            kind, _, rel = name.partition("/")
            if kind not in ("ui", "py") or not _safe(rel):
                raise NotUsable(f"a file it shouldn't have: {name}")
            # what the build pinned (packaging/backend_pins.py) is the build's own, never a fix's
            if kind == "py" and rel.split("/")[0].split(".")[0] == PINS:
                raise NotUsable(f"a file it shouldn't have: {name}")
            if kind == "py":
                files[rel] = z.read(info)  # read now: a CRC that doesn't match fails here, not at an import
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError) as e:  # zlib.error is an OSError's sibling
        raise NotUsable(f"its zip can't be read ({type(e).__name__}: {e})") from None
    return files


class Fix:
    """A checked fix's py/ files (path inside py/ -> bytes), importable from memory once installed."""

    def __init__(self, files: dict[str, bytes], built_in: Path):
        self.files = files
        self.built_in = built_in  # the folder the build's own package is in: which .py files it keeps on disk
        self.home: Path | None = None
        self.folders = {str(p) for rel in files for p in PurePosixPath(rel).parents if str(p) != "."}

    def _on_disk(self, rel: str) -> bool:
        """Read as a file or run by path, not imported: written to home (see the module's doc)."""
        if not rel.endswith(".py"):
            return True
        parent = str(PurePosixPath(rel).parent)
        return f"{parent}/__init__.py" not in self.files or (self.built_in / rel).is_file()

    def install(self) -> None:
        """Its files that aren't modules into a new private folder; its modules importable from it."""
        meipass = getattr(sys, "_MEIPASS", None)
        self.home = Path(tempfile.mkdtemp(prefix="hpc-hub-fix-", dir=meipass))  # 0700: yours only
        atexit.register(self.remove)
        root = os.path.realpath(self.home)
        for rel, data in self.files.items():
            if not self._on_disk(rel):
                continue
            path = os.path.realpath(os.path.join(root, *rel.split("/")))
            if not path.startswith(root + os.sep):  # read_checked let only plain names through
                raise NotUsable(f"a file it shouldn't have: py/{rel}")
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        sys.path_hooks.insert(0, self._hook)
        sys.path.insert(0, str(self.home))
        sys.path_importer_cache.pop(str(self.home), None)
        importlib.invalidate_caches()

    def remove(self) -> None:
        """Back to the build's own: off the path, and its folder gone. The modules already imported stay."""
        if self._hook in sys.path_hooks:
            sys.path_hooks.remove(self._hook)
        if self.home is None:
            return
        home = str(self.home)
        if home in sys.path:
            sys.path.remove(home)
        for key in [k for k in sys.path_importer_cache if k == home or k.startswith(home + os.sep)]:
            del sys.path_importer_cache[key]
        shutil.rmtree(home, ignore_errors=True)

    def _rel(self, path: str) -> str | None:
        """path's place inside py/ ("" for home itself), None when it isn't in home."""
        if self.home is None:
            return None
        home = str(self.home)
        if path == home:
            return ""
        if not path.startswith(home + os.sep):
            return None
        return path[len(home) + 1:].replace(os.sep, "/")

    def _hook(self, path: str) -> "_Finder":
        rel = self._rel(path)
        if rel is None:
            raise ImportError("not a quick fix's folder", path=path)
        return _Finder(self, rel)

    def filename(self, rel: str) -> str:
        assert self.home is not None
        return os.path.join(str(self.home), *rel.split("/"))


class _Finder:
    """A path entry finder for one folder of the fix (as PyInstaller's is for its own): pkgutil.iter_modules works."""

    def __init__(self, fix: Fix, rel: str):
        self.fix, self.rel = fix, rel

    def _base(self, name: str) -> str:
        return f"{self.rel}/{name}" if self.rel else name

    def find_spec(self, fullname: str, target=None):
        base = self._base(fullname.rpartition(".")[2])
        if f"{base}/__init__.py" in self.fix.files:
            rel, where = f"{base}/__init__.py", [self.fix.filename(base)]
        elif f"{base}.py" in self.fix.files:
            rel, where = f"{base}.py", None
        elif base in self.fix.folders:  # a folder without __init__.py (agents/guard_files): a namespace package
            spec = importlib.machinery.ModuleSpec(fullname, None, is_package=True)
            spec.submodule_search_locations = [self.fix.filename(base)]
            return spec
        else:
            return None
        return importlib.util.spec_from_file_location(fullname, self.fix.filename(rel), loader=_Loader(self.fix, rel),
                                                      submodule_search_locations=where)

    def invalidate_caches(self) -> None:
        pass

    def iter_modules(self, prefix: str = ""):
        found = {}
        for rel in self.fix.files:
            parent, _, name = rel.rpartition("/")
            if parent == self.rel and name.endswith(".py") and name != "__init__.py":
                found[name[:-3]] = False
            grand, _, folder = parent.rpartition("/")
            if grand == self.rel and folder and name == "__init__.py":
                found[folder] = True
        for name in sorted(found):
            if name.isidentifier():
                yield prefix + name, found[name]


class _Loader(importlib.abc.InspectLoader):
    def __init__(self, fix: Fix, rel: str):
        self.fix, self.rel = fix, rel

    def get_filename(self, fullname: str | None = None) -> str:
        return self.fix.filename(self.rel)

    def is_package(self, fullname: str) -> bool:
        return self.rel.endswith("/__init__.py")

    def get_source(self, fullname: str) -> str:
        return importlib.util.decode_source(self.fix.files[self.rel])

    def get_code(self, fullname: str):
        return compile(self.fix.files[self.rel], self.get_filename(), "exec", dont_inherit=True)

    def get_data(self, path: str) -> bytes:
        rel = self.fix._rel(path)
        if rel is None or rel not in self.fix.files:
            raise OSError(f"not a file of the quick fix: {path}")
        return self.fix.files[rel]


def _purge() -> None:
    for name in [m for m in sys.modules if m == "hpc_hub" or m.startswith("hpc_hub.")]:
        del sys.modules[name]


def start(environ=None) -> Fix | None:
    """The quick fix this process runs with, checked here (see the module's doc) and importable: None for the build's
    own code. Called by packaging/backend.py with the build's hpc_hub imported and nothing of the fix's: the build's
    modules are taken out of sys.modules here, so the next import of hpc_hub is the fix's."""
    environ = os.environ if environ is None else environ
    py = environ.get(PY_ENV, "")
    if not py:
        return None
    number = environ.get(NUMBER_ENV, "")
    from .. import __version__

    try:
        if not number.isdigit():
            raise NotUsable("the window named no fix number")
        files = read_checked(Path(py).parent, environ.get(VERSION_ENV) or __version__, int(number), PUBKEY)
    except NotUsable as e:
        print(f"hpc-hub: quick fix {number or '?'} not used: {e}; running the built-in version", file=sys.stderr)
        # nor by what this process starts (the keeper, the bridge): it would find the same
        environ.pop(PY_ENV, None)
        environ.pop(NUMBER_ENV, None)
        return None
    if "hpc_hub/__init__.py" not in files:
        return None  # a fix of the window's files only: its number still stands
    fix = Fix(files, built_in=Path(__file__).resolve().parents[2])
    try:
        fix.install()
    except (OSError, NotUsable) as e:
        fix.remove()
        print(f"hpc-hub: quick fix {number} not used: its files can't be put in place ({e}); running the built-in "
              "version", file=sys.stderr)
        environ.pop(PY_ENV, None)
        environ.pop(NUMBER_ENV, None)
        return None
    _purge()
    return fix


def stop(fix: Fix, environ=None) -> None:
    """The fix didn't load: the build's own code from here on (packaging/backend.py)."""
    environ = os.environ if environ is None else environ
    fix.remove()
    _purge()
    environ.pop(PY_ENV, None)
    environ.pop(NUMBER_ENV, None)
