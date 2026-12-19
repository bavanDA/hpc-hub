"""Quick fixes and settings backups at their edges: damaged signatures, feeds, zips, state files and backup files,
a full disk half way, and the same thing done twice (core/quickfix.py, core/settings_backup.py). Made-up keys,
versions and people only; seeded random cases (tests/helpers.py)."""

import base64
import errno
import json
import os
import random
import string
import sys
import time
import zipfile

import pytest

from hpc_hub.core import credentials, quickfix
from hpc_hub.core import settings_backup as backup
from tests.core.test_quickfix import URL, a_zip, for_fix, keypair, signed
from tests.helpers import CASES, random_text


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("HPC_HUB_QUICKFIX_DIR", str(tmp_path / "quick-fix"))
    monkeypatch.setenv("HPC_HUB_APP_VERSION", "1.0.0-beta.1")
    monkeypatch.delenv("HPC_HUB_QUICKFIX_NUMBER", raising=False)
    sk, pub = keypair()
    monkeypatch.setattr(quickfix, "PUBKEY", pub)
    return tmp_path / "quick-fix", sk


def _fix(sk, number: int, base: str = "1.0.0-beta.1"):
    data = for_fix(number, base)
    return data, {"base": base, "number": number, "url": URL, "signature": signed(sk, data), "notes": f"fix {number}"}


# -- signatures, feeds and zips -------------------------------------------------------------------------------------

def test_any_damaged_signature_is_refused_as_a_bad_fix_and_nothing_else():
    """quickfix.verify: "Raises BadFix unless data is signed with the update key". A changed character anywhere in
    the signature file, a cut-off one or junk must be BadFix (the window says why), never a raw Python error."""
    sk, pub = keypair()
    data = a_zip({"ui/index.html": "<html></html>"})
    good = signed(sk, data)
    text = base64.b64decode(good).decode()
    rng = random.Random("signatures")
    damaged = [good[:n] for n in range(0, len(good), 7)] + [random_text(rng, 200) for _ in range(50)]
    first = len(text.splitlines()[0]) + 1  # the "untrusted comment" line is not signed (minisign)
    for _ in range(CASES):
        i = rng.randrange(first, len(text))
        changed = text[:i] + rng.choice(string.printable) + text[i + 1:]
        if _signed_parts(changed) != _signed_parts(text):
            damaged.append(base64.b64encode(changed.encode()).decode())
    for sig in damaged:
        with pytest.raises(quickfix.BadFix):
            quickfix.verify(data, sig, pub)


def _signed_parts(text: str):
    """What the signature file says, as verify reads it: a change that leaves these the same changes nothing."""
    lines = text.splitlines()
    try:
        return base64.b64decode(lines[1]), lines[2].strip(), base64.b64decode(lines[3])
    except (IndexError, ValueError):
        return None


PIECES = ["ui", "py", "hpc_hub", "..", ".", "", "x.py", "index.html", "C:", "\\", "..\\..", "ui\\..", "~", "\u00e9",
          "a b", "/", "py:", "%2e%2e"]


def test_random_names_in_a_fix_never_write_outside_its_folder(tmp_path):
    """quickfix.unpack: "Nothing outside it is ever written", whatever names the zip holds."""
    rng = random.Random("zip-names")
    taken = 0
    for case in range(CASES // 3):
        names = {"ui/index.html"}
        for _ in range(rng.randint(1, 4)):
            head = [rng.choice(["ui", "py"])] if rng.random() < 0.7 else []  # most look like a fix's own files
            names.add("/".join(head + [rng.choice(PIECES) for _ in range(rng.randint(1, 3))]))
        files = {n: f"case {case}" for n in names if n and not n.endswith("/")}
        app = tmp_path / str(case) / "data"  # the app's data folder; quick-fix/ is in it, nothing else is
        into = app / "quick-fix" / "7"
        into.parent.mkdir(parents=True)
        part = into.with_name("7.part")  # where it is unpacked first
        try:
            quickfix.unpack(a_zip(files), into)
            taken += 1
        except quickfix.BadFix:
            assert not into.exists(), (case, names)
        except OSError:  # names that clash once made plain ("ui/." and "ui/x"): refused by the disk, still inside
            assert not into.exists(), (case, names)
        for p in (tmp_path / str(case)).rglob("*"):
            assert p in (app, into.parent) or any(p == d or d in p.parents for d in (into, part)), (case, names, p)
        assert sorted(tmp_path.iterdir()) == sorted(tmp_path / str(c) for c in range(case + 1)), (case, names)
    assert taken >= 10  # the control: plenty of the made-up fixes were good ones and did unpack


@pytest.mark.parametrize("feed", [b"<html><body>Service Unavailable</body></html>", b'{"base": "1.0.0-beta.1", "num',
                                  b"\xef\xbb\xbf\xff"])
def test_a_feed_the_download_server_mangled_is_an_error_not_no_newer_fix(app, feed):
    """update-error-hides-newer: an error must not read as "there is no newer quick fix" (en.json
    backend.updates.noNewerFix). Only a missing feed (404) means none."""
    root, _ = app
    with pytest.raises(Exception):  # noqa: B017 - any error the window shows; None would say "no newer fix"
        quickfix.check(lambda url, limit: feed)
    assert not root.exists()  # and nothing was written


@pytest.mark.parametrize("damaged", ["", "null", "[]", "[4]", '{"number": "four", "base": "1.0.0-beta.1"}',
                                     '{"base": "1.0.0-beta.1"}', '{"base": "1.0.0-beta.1", "number": 3', "\x00\xff"])
def test_a_damaged_current_json_is_no_fix_in_use_and_the_next_fix_still_installs(app, damaged):
    """A damaged state file is never read as something else, and the next install writes a whole one (cross-cutting
    check "damaged state files" in the test plan)."""
    root, sk = app
    root.mkdir()
    (root / "3").mkdir()
    (root / "current.json").write_bytes(damaged.encode("latin-1"))
    assert quickfix.current(root) is None
    data, feed = _fix(sk, 4)
    fetch = lambda url, limit: json.dumps(feed).encode() if url == quickfix.FEED else data  # noqa: E731
    assert quickfix.check(fetch)["number"] == 4
    assert quickfix.install(feed, fetch)["number"] == 4
    assert json.loads((root / "current.json").read_text()) == {"base": "1.0.0-beta.1", "number": 4, "notes": "fix 4"}


def test_installing_the_same_fix_twice_leaves_one_whole_copy(app):
    """quickfix-second-copy: Install pressed again (or an offer read twice) must leave exactly that fix, once."""
    root, sk = app
    data, feed = _fix(sk, 5)
    first = quickfix.install(feed, lambda url, limit: data)
    second = quickfix.install(feed, lambda url, limit: data)
    assert first == second == {"base": "1.0.0-beta.1", "number": 5, "notes": "fix 5"}
    assert sorted(p.name for p in root.iterdir()) == ["5", "current.json"]
    got = sorted(p.relative_to(root / "5").as_posix() for p in (root / "5").rglob("*") if p.is_file())
    assert got == ["fix.json", "fix.zip", "fix.zip.sig", "py/hpc_hub/__init__.py", "ui/index.html"]


def test_a_disk_that_fills_up_while_unpacking_keeps_the_fix_in_use(app, monkeypatch):
    """The fix in use stays in use until a new one is whole (current.json is replaced last, quickfix.install)."""
    root, sk = app
    data3, feed3 = _fix(sk, 3)
    quickfix.install(feed3, lambda url, limit: data3)
    data4, feed4 = _fix(sk, 4)

    def full(self, path=None, members=None, pwd=None):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(zipfile.ZipFile, "extractall", full)
    with pytest.raises(OSError):
        quickfix.install(feed4, lambda url, limit: data4)
    assert quickfix.current(root) == {"base": "1.0.0-beta.1", "number": 3, "notes": "fix 3"}
    assert (root / "3" / "ui" / "index.html").is_file() and (root / "3" / "fix.zip").read_bytes() == data3
    assert not (root / "4").exists()


# -- settings backups -----------------------------------------------------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    config = tmp_path / ".config" / "hpc-hub"
    config.mkdir(parents=True)
    (config / "app.toml").write_text('[app]\nappearance = "dark"\n')
    monkeypatch.setattr(backup, "CONFIG_DIR", config)
    vault: dict = {}
    monkeypatch.setattr(credentials, "load", lambda c, k: vault.get((c, k)))
    monkeypatch.setattr(credentials, "save", lambda c, k, login: vault.__setitem__((c, k), login))
    monkeypatch.setattr(backup, "SCRYPT", {"n": 2 ** 10, "r": 8, "p": 1})  # quick in tests
    return config, vault


PASSWORD = "correct horse battery"


def _same_backup(data: bytes, whole: dict) -> bool:
    try:
        got = json.loads(data)
        return ({**got, "data": None} == {**whole, "data": None}
                and base64.b64decode(got["data"]) == base64.b64decode(whole["data"]))
    except (ValueError, TypeError, KeyError):
        return False


def test_any_damaged_backup_file_is_refused_with_a_backup_error(home, monkeypatch):
    """settings_backup.unseal: "WrongPassword, or BackupError for a file that isn't an HPC Hub backup". A file cut
    off, a byte changed, or JSON of another shape is one of those two, never a raw error in the import dialog."""
    rng = random.Random("damaged-backups")
    monkeypatch.setattr(backup.os, "urandom", rng.randbytes)  # the same salt and nonce, so the same cases, each run
    blob = backup.seal({"files": {"app.toml": "[app]\n"}, "logins": []}, PASSWORD)
    damaged = [blob[:n] for n in range(0, len(blob), max(1, len(blob) // 40))]
    data_at = blob.index(b'"data"')  # bytes changed in the sealed part and the salt (the header's sizes: below)
    for _ in range(CASES // 3):
        i = rng.randrange(data_at, len(blob))
        damaged.append(blob[:i] + bytes([rng.randrange(256)]) + blob[i + 1:])
    whole = json.loads(blob)
    for key in whole:
        for value in (None, 7, "", [], {}, "x" * 5, -1, 2 ** 40):
            if key != "nonce":  # a nonce of the wrong size: below
                damaged.append(json.dumps({**whole, key: value}).encode())
    for k in ("n", "r", "p"):
        for value in (0, -1, 2 ** 21, "8", None, 1.5):
            damaged.append(json.dumps({**whole, "kdf": {**whole["kdf"], k: value}}).encode())
    damaged += [b"null", b"[]", b'"hpc-hub-backup"', b"\xff\xfe", json.dumps({**whole, "v": 2}).encode()]
    for case, data in enumerate(damaged):
        if _same_backup(data, whole):  # a space for a newline, or a base64 padding bit: the same file
            continue
        try:
            backup.unseal(data, PASSWORD)
        except backup.BackupError:
            continue
        except Exception as e:  # noqa: BLE001 - the point: say which case raised what
            pytest.fail(f"case {case}: {type(e).__name__}: {e}")
        pytest.fail(f"case {case}: a damaged file opened")


@pytest.mark.xfail(strict=True, reason="unseal() checks only the range of scrypt's n and not that it is a power of 2, "
                   "nor the nonce's size: hashlib.scrypt and AESGCM then raise a bare ValueError ('n must be a power "
                   "of 2.', 'Nonce must be between 8 and 128 bytes'), not BackupError, and the import dialog shows it; "
                   "one changed byte in the header's n (2**15 -> 22768) is enough")
@pytest.mark.parametrize("change", [{"kdf": {"name": "scrypt", "n": 22768, "r": 8, "p": 1}}, {"nonce": ""},
                                    {"nonce": "AAAA"}, {"nonce": base64.b64encode(b"x" * 200).decode()}])
def test_a_backup_whose_header_sizes_are_damaged_is_not_ours(home, change):
    """settings_backup.unseal: "WrongPassword, or BackupError for a file that isn't an HPC Hub backup"."""
    whole = json.loads(backup.seal({"files": {}, "logins": []}, PASSWORD))
    with pytest.raises(backup.BackupError):
        backup.unseal(json.dumps({**whole, **change}).encode(), PASSWORD)


def test_contents_and_passwords_of_any_characters_come_back_whole(home):
    rng = random.Random("round-trip")
    for case in range(20):
        password = random_text(rng, 30, least=8)
        contents = {"files": {"clusters.toml": random_text(rng, 200)}, "version": "1.0.0-beta.1",
                    "logins": [{"cluster": "wulver", "kind": "ssh", "username": random_text(rng, 10),
                                "password": random_text(rng, 30)}]}
        blob = backup.seal(contents, password)
        assert backup.unseal(blob, password) == contents, case
        with pytest.raises(backup.WrongPassword):
            backup.unseal(blob, password + "x")


@pytest.mark.xfail(strict=True, reason="settings_backup.summary reads x['kind'] of every login without the check "
                   "restore() makes (a dict with cluster and kind), so a backup whose logins list holds one without "
                   "a kind, or a non-dict, raises KeyError/AttributeError in the import dialog")
@pytest.mark.parametrize("odd", [{"cluster": "wulver"}, "wulver/ssh", None, {"kind": "ssh"}])
def test_a_backup_with_an_odd_login_still_says_what_it_holds(home, odd):
    """Test plan A19: "Settings backup: ... damaged file, file from a newer version, import over existing settings".
    restore() leaves such a login out and brings the rest back; the summary the import asks about must open too."""
    contents = {"files": {}, "logins": [{"cluster": "wulver", "kind": "ssh", "username": "jdoe", "password": "x"},
                                        odd]}
    assert backup.summary(contents)["logins"] == ["wulver (SSH)"]
    assert backup.restore(contents)["logins"] == 1


@pytest.mark.xfail(strict=True, reason="restore() names its aside folder by the second (before-import-%Y%m%d-%H%M%S) "
                   "and copies over what is in it, so a second import in the same second puts the first import's "
                   "files aside in place of the settings from before: those are lost")
def test_two_imports_in_one_second_keep_the_settings_from_before_both(home, monkeypatch):
    """settings_backup.restore: "The settings there now are moved aside first ... so nothing is lost"."""
    config, _ = home
    monkeypatch.setattr(backup.time, "strftime", lambda fmt, *a: time.strftime(fmt, time.localtime(1_800_000_000)))
    backup.restore({"files": {"app.toml": '[app]\nappearance = "light"\n'}})
    backup.restore({"files": {"app.toml": '[app]\nappearance = "frost"\n'}})
    kept = sorted(p.read_text() for p in config.glob("before-import-*/app.toml"))
    assert '[app]\nappearance = "dark"\n' in kept, kept


def test_an_imported_file_name_never_leaves_the_settings_folder(home, tmp_path):
    """Only settings files, by their bare name, are written, and only in ~/.config/hpc-hub (restore)."""
    config, _ = home
    rng = random.Random("import-names")
    before = {p for p in tmp_path.rglob("*")}
    # no ":" on Windows: it can't be in a file name there, and HPC Hub's settings files never hold one
    odd = "./\\~-_ " + ("" if sys.platform == "win32" else ":")
    names = {random_text(rng, 12, string.ascii_letters + odd, least=1) + rng.choice([".toml", ".json", ""])
             for _ in range(CASES)}
    backup.restore({"files": {n: "x = 1\n" for n in names}, "logins": []})
    for p in set(tmp_path.rglob("*")) - before:
        assert p.parent == config or config in p.parents, p
        if p.parent == config:
            assert p.suffix in (".toml", ".json") and not p.name.startswith("."), p
    assert not any(p.name.endswith(".import") for p in config.iterdir())
    assert os.listdir(config)  # the control: some names were plain and did land
