"""The build records what it unpacks (packaging/bundle_files.py, packaging/backend.spec), and the frozen backend checks
those files against it (hpc_hub/core/bundled.py)."""

import hashlib
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = (ROOT / "packaging" / "backend.spec").read_text(encoding="utf-8")
ENTRY = (ROOT / "packaging" / "backend.py").read_text(encoding="utf-8")
BUILD = (ROOT / "packaging" / "build_backend.py").read_text(encoding="utf-8")


def bundle_files():
    spec = importlib.util.spec_from_file_location("bundle_files", ROOT / "packaging" / "bundle_files.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_file_unpacked_is_recorded_by_where_it_goes(tmp_path):
    (tmp_path / "en.json").write_bytes(b"{}")
    (tmp_path / "lib.so").write_bytes(b"\x7fELF")
    (tmp_path / "base_library.zip").write_bytes(b"PK")
    toc = [("hpc_hub\\locales\\en.json" if sys.platform == "win32" else "hpc_hub/locales/en.json",
            str(tmp_path / "en.json"), "DATA"),
           ("lib.so", str(tmp_path / "lib.so"), "BINARY"), ("_csv.so", str(tmp_path / "lib.so"), "EXTENSION"),
           ("base_library.zip", str(tmp_path / "base_library.zip"), "DATA"),
           ("libz.so.1", "libz.so.1.3", "SYMLINK"), ("v", "", "OPTION")]
    got = bundle_files().digests(toc, lambda dest, src, kind: src)
    assert got == {"hpc_hub/locales/en.json": hashlib.sha256(b"{}").hexdigest(),
                   "lib.so": hashlib.sha256(b"\x7fELF").hexdigest(), "_csv.so": hashlib.sha256(b"\x7fELF").hexdigest(),
                   "base_library.zip": hashlib.sha256(b"PK").hexdigest()}


def test_a_library_is_recorded_as_the_build_packs_it(tmp_path):
    """macOS: PyInstaller rewrites and signs each library as it packs it, so the record is of what it packs."""
    (tmp_path / "lib.dylib").write_bytes(b"as found")
    (tmp_path / "packed.dylib").write_bytes(b"as packed")
    seen = []

    def processed(dest, src, kind):
        seen.append((dest, kind))
        return str(tmp_path / "packed.dylib")

    got = bundle_files().digests([("lib.dylib", str(tmp_path / "lib.dylib"), "BINARY")], processed)
    assert got == {"lib.dylib": hashlib.sha256(b"as packed").hexdigest()} and seen == [("lib.dylib", "BINARY")]


def test_the_record_is_a_module_that_gives_it_back(tmp_path):
    files = {"a/b.txt": "0" * 64, "c'd.so": "f" * 64}
    path = bundle_files().write(files, tmp_path)
    assert path.name == "hpc_hub_bundle_files.py"
    spec = importlib.util.spec_from_file_location("hpc_hub_bundle_files", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.FILES == files


def test_the_spec_puts_the_record_in_the_programs_own_archive():
    assert "bundle_files" in SPEC
    pyz = SPEC[SPEC.index("pyz = PYZ("):]
    pyz = pyz[:pyz.index("\n")]
    assert "(bundle_files.MODULE, str(RECORD), \"PYMODULE\")" in pyz
    # recorded from what goes in: the analysis' data files and libraries, as the EXE packs them (no strip, no UPX)
    assert re.search(r"digests\(\[\*a\.datas, \*a\.binaries\]", SPEC)
    exe = SPEC[SPEC.index("exe = EXE("):]
    assert "upx=False" in exe and "strip=False" in exe


def test_the_frozen_backend_checks_its_files_before_anything_else():
    first = ENTRY.index("bundled.start()")
    assert first < ENTRY.index("from hpc_hub.core import fixload") and first < ENTRY.index("import hpc_hub.api")
    assert '"--check-files"' in ENTRY


def test_each_build_checks_its_record_against_what_it_unpacks():
    assert "--check-files" in BUILD
