"""The three readers of a quick fix's zip take and refuse the same zips: install's unpack (core/quickfix.py), every
backend process's loader (core/fixload.py) and the window (app/src-tauri/src/quickfix.rs). One that only some of
them refused would run as a fix in one place and as the build's own code in another."""

import base64
import io
import json
import re
import struct
import warnings
import zipfile
import zlib
from pathlib import Path

import pytest

from hpc_hub.core import fixload, quickfix
from tests.core.test_quickfix import KEY_ID, keypair, signed

ROOT = Path(__file__).resolve().parents[2]
RUST = ROOT / "app" / "src-tauri" / "src" / "quickfix.rs"
V = "1.0.0-beta.1"
META = json.dumps({"base": V, "number": 4})
GOOD = {"fix.json": META, "ui/index.html": "<html>fixed</html>", "py/hpc_hub/__init__.py": "x = 1\n"}


def a_zip(entries: list[tuple[str | zipfile.ZipInfo, str | bytes]], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buf, "w", method) as z:
        warnings.simplefilter("ignore")  # zipfile warns about a name given twice, which is what some tests make
        for name, data in entries:
            z.writestr(name, data)
    return buf.getvalue()


def renamed(data: bytes, old: str, new: bytes) -> bytes:
    """data with a file's name changed in both its headers: names zipfile won't write (a NUL, a backslash)."""
    assert len(old) == len(new) and data.count(old.encode()) == 2
    return data.replace(old.encode(), new)


def loader_takes(tmp_path: Path, data: bytes) -> bool:
    sk, pub = keypair()
    folder = tmp_path / "4"
    folder.mkdir(exist_ok=True)
    (folder / "fix.zip").write_bytes(data)
    (folder / "fix.zip.sig").write_text(signed(sk, data))
    try:
        fixload.read_checked(folder, V, 4, pub)
    except fixload.NotUsable:
        return False
    return True


def unpack_takes(tmp_path: Path, data: bytes) -> bool:
    try:
        quickfix.unpack(data, tmp_path / "unpacked")
    except quickfix.BadFix:
        return False
    return True


NAMES = json.loads((RUST.parent / "testdata" / "quickfix" / "names.json").read_text(encoding="utf-8"))


def with_name(name: str) -> bytes:
    """A fix with one more file (a folder, for a name ending in /), named exactly name: zipfile on Windows would
    write a \\ in it as /, so it is put in after."""
    plain = name.replace("\\", "|")
    data = a_zip([*GOOD.items(), (plain, b"" if name.endswith("/") else b"x")], zipfile.ZIP_STORED)
    return data if plain == name else renamed(data, plain, name.encode())


@pytest.mark.parametrize("name", NAMES["taken"])
def test_a_name_the_window_takes_is_taken(tmp_path, name):
    assert loader_takes(tmp_path, with_name(name)) and unpack_takes(tmp_path, with_name(name))


@pytest.mark.parametrize("name", NAMES["refused"])
def test_a_name_the_window_refuses_is_refused(tmp_path, name):
    assert not loader_takes(tmp_path, with_name(name))
    assert not unpack_takes(tmp_path, with_name(name))


def test_a_plain_fix_is_taken_by_both_python_readers(tmp_path):
    data = a_zip([*GOOD.items(), ("py/hpc_hub/core/", b""), ("py/hpc_hub/core/m.py", "y = 2\n")])
    assert loader_takes(tmp_path, data) and unpack_takes(tmp_path, data)


@pytest.mark.parametrize("name", ["py/hpc_hub/a//b.py", "py/hpc_hub/./b.py", "ui//index2.html", "py/hpc_hub/a/.",
                                  "py/hpc_hub/./", "ui/a//", "py//"])
def test_an_empty_or_dot_part_in_a_name_is_refused(tmp_path, name):
    data = a_zip([*GOOD.items(), (name, b"x")])
    assert not loader_takes(tmp_path, data)
    assert not unpack_takes(tmp_path, data)


def test_a_name_given_twice_is_refused(tmp_path):
    data = a_zip([*GOOD.items(), ("py/hpc_hub/m.py", b"first"), ("py/hpc_hub/m.py", b"second")])
    assert not loader_takes(tmp_path, data)
    assert not unpack_takes(tmp_path, data)


def test_fix_json_given_twice_is_refused(tmp_path):
    data = a_zip([*GOOD.items(), ("fix.json", json.dumps({"base": V, "number": 5}))])
    assert not loader_takes(tmp_path, data)
    assert not unpack_takes(tmp_path, data)


@pytest.mark.parametrize("char", [b"\0", b"\\", b"\x7f", b"\xe9"])
def test_a_name_with_a_byte_outside_plain_ascii_is_refused(tmp_path, char):
    data = renamed(a_zip([*GOOD.items(), ("py/hpc_hub/aXb.py", b"x")]), "aXb", b"a" + char + b"b")
    assert not loader_takes(tmp_path, data)
    assert not unpack_takes(tmp_path, data)


def test_a_name_another_header_field_renames_is_refused(tmp_path):
    """Info-ZIP's Unicode path field (0x7075) names a file anew: readers that read it and readers that don't would
    see two different files."""
    info = zipfile.ZipInfo("py/hpc_hub/m.py")
    other = b"py/hpc_hub/n.py"
    info.extra = struct.pack("<HHBI", 0x7075, 5 + len(other), 1, zlib.crc32(info.filename.encode())) + other
    data = a_zip([*GOOD.items(), (info, b"x")])
    assert not loader_takes(tmp_path, data)
    assert not unpack_takes(tmp_path, data)


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_a_file_packed_other_than_stored_or_deflated_is_refused(tmp_path, method):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in GOOD.items():
            z.writestr(name, text)
        z.writestr("py/hpc_hub/m.py", b"x = 1\n", compress_type=method)
    assert not loader_takes(tmp_path, buf.getvalue())
    assert not unpack_takes(tmp_path, buf.getvalue())


def test_a_file_bigger_than_a_file_may_be_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(fixload, "MAX_FILE", 100)
    data = a_zip([*GOOD.items(), ("py/hpc_hub/big.py", b"#" * 101)])
    assert not loader_takes(tmp_path, data)
    assert not unpack_takes(tmp_path, data)


def test_a_zip_with_too_many_files_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(fixload, "MAX_FILES", 5)
    data = a_zip([*GOOD.items(), *((f"py/hpc_hub/m{i}.py", b"") for i in range(3))])
    assert not loader_takes(tmp_path, data)
    assert not unpack_takes(tmp_path, data)


@pytest.mark.parametrize("number", ["true", "4.0", '"4"'])
def test_a_fix_number_that_isnt_a_whole_number_is_refused(tmp_path, number):
    rest = [(name, text) for name, text in GOOD.items() if name != "fix.json"]
    data = a_zip([*rest, ("fix.json", f'{{"base": "{V}", "number": {number}}}')])
    assert not loader_takes(tmp_path, data)
    with pytest.raises(quickfix.BadFix):
        quickfix.signed_for(data)


def test_the_limits_are_the_windows_limits():
    """The same sizes and count everywhere: the window's and the backend's (60 MiB a zip, as install downloads)."""
    rust = RUST.read_text(encoding="utf-8")

    def const(name: str) -> int:
        m = re.search(rf"const {name}: \w+ = ([\d_ *]+);", rust)
        assert m, name
        return eval(m.group(1).replace("_", ""))  # noqa: S307 - digits and * only, from the repository

    assert const("MAX_ZIP") == fixload.MAX_ZIP == quickfix.MAX_ZIP
    assert const("MAX_FILE") == fixload.MAX_FILE
    assert const("MAX_FILES") == fixload.MAX_FILES == quickfix.MAX_FILES


def legacy(sk, data: bytes, comment: str = "timestamp:1\tfile:x.zip") -> str:
    """A minisign signature of the file itself ("Ed"), not of its BLAKE2b-512 hash ("ED")."""
    sig = sk.sign(data)
    glob = sk.sign(sig + comment.encode())
    text = (f"untrusted comment: signature\n{base64.b64encode(b'Ed' + KEY_ID + sig).decode()}\n"
            f"trusted comment: {comment}\n{base64.b64encode(glob).decode()}\n")
    return base64.b64encode(text.encode()).decode()


def test_only_a_signature_of_the_files_hash_is_taken_as_the_window_takes_it():
    sk, pub = keypair()
    data = a_zip(list(GOOD.items()))
    fixload.verify(data, signed(sk, data), pub)
    with pytest.raises(fixload.Unsigned):
        fixload.verify(data, legacy(sk, data), pub)
    with pytest.raises(quickfix.BadFix):
        quickfix.verify(data, legacy(sk, data), pub)
    assert "key.verify(data, &sig, false)" in RUST.read_text(encoding="utf-8")  # the window: no legacy kind either


def local_header(data: bytes, name: str) -> int:
    at = data.find(b"PK\x03\x04")
    while at >= 0:
        size = struct.unpack("<H", data[at + 26:at + 28])[0]
        if data[at + 30:at + 30 + size] == name.encode():
            return at
        at = data.find(b"PK\x03\x04", at + 4)
    raise AssertionError(name)


@pytest.mark.parametrize("field", ["name", "crc", "size"])
def test_a_file_whose_two_headers_disagree_is_refused(tmp_path, field):
    """The window reads each file's own header too and refuses one that says otherwise than the zip's directory;
    so do the backend's readers, also for files they don't read (ui/ in the loader)."""
    data = bytearray(a_zip([*GOOD.items(), ("ui/a.js", b"x = 1")], zipfile.ZIP_STORED))
    at = local_header(bytes(data), "ui/a.js")
    if field == "name":
        data[at + 30 + len("ui/")] = ord("b")
    else:
        data[at + (14 if field == "crc" else 22)] ^= 1
    assert not loader_takes(tmp_path, bytes(data))
    assert not unpack_takes(tmp_path, bytes(data))
