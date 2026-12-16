import base64
import hashlib
import io
import json
import time
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from hpc_hub.core import quickfix

ROOT = Path(__file__).resolve().parents[2]
KEY_ID = b"\x01\x02\x03\x04\x05\x06\x07\x08"


def keypair():
    sk = Ed25519PrivateKey.generate()
    raw = sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    text = f"untrusted comment: minisign public key\n{base64.b64encode(b'Ed' + KEY_ID + raw).decode()}\n"
    return sk, base64.b64encode(text.encode()).decode()


def signed(sk, data: bytes, comment: str = "timestamp:1\tfile:x.zip") -> str:
    """A signature as `tauri signer sign` writes it (prehashed minisign)."""
    sig = sk.sign(hashlib.blake2b(data, digest_size=64).digest())
    glob = sk.sign(sig + comment.encode())
    text = (f"untrusted comment: signature\n{base64.b64encode(b'ED' + KEY_ID + sig).decode()}\n"
            f"trusted comment: {comment}\n{base64.b64encode(glob).decode()}\n")
    return base64.b64encode(text.encode()).decode()


def a_zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


FIX = {"ui/index.html": "<html>fixed</html>", "py/hpc_hub/__init__.py": '__version__ = "1.0.0-beta.1"\n'}
URL = "https://github.com/bavanDA/hpc-hub/releases/download/beta/quick-fix-4.zip"


def for_fix(number: int, base: str = "1.0.0-beta.1", files: dict | None = None) -> bytes:
    """A fix zip as packaging/quick_fix.py packs it: fix.json, signed with the rest, names what it is for."""
    return a_zip({"fix.json": json.dumps({"base": base, "number": number}), **(files or FIX)})


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("HPC_HUB_QUICKFIX_DIR", str(tmp_path / "quick-fix"))
    monkeypatch.setenv("HPC_HUB_APP_VERSION", "1.0.0-beta.1")
    monkeypatch.delenv("HPC_HUB_QUICKFIX_NUMBER", raising=False)
    return tmp_path / "quick-fix"


def test_the_signature_is_checked():
    sk, pub = keypair()
    data = a_zip(FIX)
    quickfix.verify(data, signed(sk, data), pub)
    with pytest.raises(quickfix.BadFix):
        quickfix.verify(data + b"!", signed(sk, data), pub)
    other, _ = keypair()
    with pytest.raises(quickfix.BadFix):
        quickfix.verify(data, signed(other, data), pub)
    with pytest.raises(quickfix.BadFix):  # the trusted comment is signed too
        text = base64.b64decode(signed(sk, data)).decode().replace("file:x.zip", "file:y.zip")
        quickfix.verify(data, base64.b64encode(text.encode()).decode(), pub)
    with pytest.raises(quickfix.BadFix):
        quickfix.verify(data, "not a signature", pub)


def test_the_key_is_the_update_key():
    conf = json.loads((ROOT / "app" / "src-tauri" / "tauri.conf.json").read_text())
    assert quickfix.PUBKEY == conf["plugins"]["updater"]["pubkey"]


def test_only_a_newer_fix_for_this_very_version_is_offered(app):
    feed = {"base": "1.0.0-beta.1", "number": 7, "url": URL, "signature": "s", "notes": "n"}
    assert quickfix.offered(feed, app)["number"] == 7
    assert quickfix.offered({**feed, "base": "1.0.0-beta.2"}, app) is None
    assert quickfix.offered({**feed, "number": "x"}, app) is None
    app.mkdir()
    (app / "7").mkdir()
    (app / "current.json").write_text(json.dumps({"base": "1.0.0-beta.1", "number": 7}))
    assert quickfix.offered(feed, app) is None
    assert quickfix.offered({**feed, "number": 8}, app)["number"] == 8
    (app / "failed").write_text("8\n")  # a start with it never got going
    assert quickfix.offered({**feed, "number": 8}, app) is None


def test_a_fix_for_another_version_is_not_in_use(app):
    app.mkdir()
    (app / "3").mkdir()
    (app / "current.json").write_text(json.dumps({"base": "1.0.0-beta.0", "number": 3}))
    assert quickfix.current(app) is None


def test_install_downloads_checks_and_unpacks(app, monkeypatch):
    sk, pub = keypair()
    monkeypatch.setattr(quickfix, "PUBKEY", pub)
    data = for_fix(4)
    feed = {"base": "1.0.0-beta.1", "number": 4, "url": URL, "signature": signed(sk, data), "notes": "Paste works"}
    fetched = []

    def fetch(url, limit):
        fetched.append(url)
        return json.dumps(feed).encode() if url == quickfix.FEED else data

    fix = quickfix.check(fetch)
    assert fix["number"] == 4
    assert quickfix.install(fix, fetch) == {"base": "1.0.0-beta.1", "number": 4, "notes": "Paste works"}
    assert (app / "4" / "ui" / "index.html").read_text() == "<html>fixed</html>"
    assert (app / "4" / "py" / "hpc_hub" / "__init__.py").exists()
    # kept for the window to check again at every start (quickfix.rs)
    assert (app / "4" / "fix.zip").read_bytes() == data
    assert (app / "4" / "fix.zip.sig").read_text() == feed["signature"]
    assert quickfix.check(fetch) is None  # nothing newer now


def test_a_badly_signed_fix_is_not_installed(app, monkeypatch):
    sk, pub = keypair()
    monkeypatch.setattr(quickfix, "PUBKEY", pub)
    other, _ = keypair()
    data = for_fix(4)
    fix = {"base": "1.0.0-beta.1", "number": 4, "url": URL, "signature": signed(other, data), "notes": ""}
    with pytest.raises(quickfix.BadFix):
        quickfix.install(fix, lambda url, limit: data)
    assert quickfix.current(app) is None


@pytest.mark.parametrize("name", ["../evil.py", "/etc/x", "ui/../../x", "other/file", "C:/x"])
def test_unpack_writes_nothing_outside(tmp_path, name):
    with pytest.raises(quickfix.BadFix):
        quickfix.unpack(a_zip({**FIX, name: "x"}), tmp_path / "1")
    assert not (tmp_path / "1").exists()


def test_older_fixes_are_tidied_but_not_the_running_one(app, monkeypatch):
    app.mkdir()
    for n in ("1", "2", "3"):
        (app / n).mkdir()
    (app / "current.json").write_text(json.dumps({"base": "1.0.0-beta.1", "number": 3}))
    monkeypatch.setenv("HPC_HUB_QUICKFIX_NUMBER", "2")
    quickfix.tidy(app)
    assert sorted(d.name for d in app.iterdir() if d.is_dir()) == ["2", "3"]
    assert quickfix.label() == "1.0.0-beta.1 fix 2"


def test_a_build_without_quick_fixes_offers_none(monkeypatch):
    monkeypatch.delenv("HPC_HUB_QUICKFIX_DIR", raising=False)
    assert quickfix.check(lambda url, limit: pytest.fail("no download")) is None


def test_the_store_build_never_looks_for_or_installs_a_quick_fix(app, monkeypatch):
    """The Microsoft Store installs every update: its build takes no quick fix, even with the folder set."""
    monkeypatch.setenv("HPC_HUB_STORE", "1")
    no_download = lambda url, limit: pytest.fail("no download in the Store build")  # noqa: E731
    assert quickfix.store_build()
    assert quickfix.folder() is None
    assert quickfix.check(no_download) is None
    assert quickfix.stage("1.0.0-beta.2", no_download) is None
    fix = {"base": "1.0.0-beta.1", "number": 4, "url": URL, "signature": "s"}
    with pytest.raises(quickfix.BadFix):
        quickfix.install(fix, no_download)
    assert not app.exists()
    from hpc_hub.api.methods import updates
    assert updates.quick_fix()["offered"] is None
    monkeypatch.setenv("HPC_HUB_STORE", "0")
    assert not quickfix.store_build() and quickfix.folder() == app


def test_a_quick_fix_uses_the_bundles_helpers(tmp_path):
    """ssh starts bin/hpc-hub-askpass by path; a quick fix has no bin/, so the frozen bundle's is used."""
    from hpc_hub.core import paths
    fix, bundle = tmp_path / "quick-fix" / "4" / "py", tmp_path / "_MEI123"
    (bundle / "bin").mkdir(parents=True)
    (bundle / "bin" / "hpc-hub-askpass").write_text("#!/bin/sh\n")
    assert paths.helper("hpc-hub-askpass", fix, str(bundle)) == bundle / "bin" / "hpc-hub-askpass"
    assert paths.helper("hpc-hub-askpass", ROOT, str(bundle)) == ROOT / "bin" / "hpc-hub-askpass"  # its own first
    assert paths.helper("hpc-hub-askpass", ROOT, "") == ROOT / "bin" / "hpc-hub-askpass"  # not frozen


def test_a_release_reads_the_releases_fixes(app, monkeypatch):
    """A beta and a release each have their own feed, so a fix for either is out in a minute."""
    assert quickfix.feed_url() == quickfix.FEED  # 1.0.0-beta.1
    monkeypatch.setenv("HPC_HUB_APP_VERSION", "1.0.0")
    assert quickfix.feed_url() == quickfix.RELEASE_FEED
    feed = {"base": "1.0.0", "number": 9, "url": URL, "signature": "s", "notes": ""}
    asked = []
    assert quickfix.check(lambda url, limit: asked.append(url) or json.dumps(feed).encode())["number"] == 9
    assert asked == [quickfix.RELEASE_FEED]


def test_an_old_signed_fix_cant_be_passed_off_as_a_newer_one(app, monkeypatch):
    """The feed isn't signed: someone who can change it could offer fix 3's genuine zip as fix 9."""
    sk, pub = keypair()
    monkeypatch.setattr(quickfix, "PUBKEY", pub)
    old = for_fix(3)
    fix = {"base": "1.0.0-beta.1", "number": 9, "url": URL, "signature": signed(sk, old), "notes": ""}
    with pytest.raises(quickfix.BadFix, match="fix 3"):
        quickfix.install(fix, lambda url, limit: old)
    assert quickfix.current(app) is None and not (app / "9").exists()


def test_a_signed_fix_for_another_version_is_refused(app, monkeypatch):
    sk, pub = keypair()
    monkeypatch.setattr(quickfix, "PUBKEY", pub)
    other = for_fix(4, base="1.0.0-beta.0")  # a real fix, for the beta before
    fix = {"base": "1.0.0-beta.1", "number": 4, "url": URL, "signature": signed(sk, other), "notes": ""}
    with pytest.raises(quickfix.BadFix, match="1.0.0-beta.0"):
        quickfix.install(fix, lambda url, limit: other)
    assert quickfix.current(app) is None


def test_a_signed_zip_that_doesnt_say_what_it_is_for_is_refused(app, monkeypatch):
    sk, pub = keypair()
    monkeypatch.setattr(quickfix, "PUBKEY", pub)
    data = a_zip(FIX)  # packed before fix.json existed
    fix = {"base": "1.0.0-beta.1", "number": 4, "url": URL, "signature": signed(sk, data), "notes": ""}
    with pytest.raises(quickfix.BadFix, match="which version"):
        quickfix.install(fix, lambda url, limit: data)


@pytest.mark.parametrize("url", ["http://github.com/bavanDA/hpc-hub/releases/download/beta/q.zip",
                                 "https://example.com/bavanDA/hpc-hub/releases/download/beta/q.zip",
                                 "https://github.com/someone/hpc-hub/releases/download/beta/q.zip",
                                 "https://github.com/bavanDA/hpc-hub/releases/download/../../x/q.zip",
                                 "file:///tmp/q.zip", "", None])
def test_fixes_come_only_from_hpc_hubs_releases_over_https(app, url):
    feed = {"base": "1.0.0-beta.1", "number": 7, "url": url, "signature": "s", "notes": ""}
    assert quickfix.offered(feed, app) is None
    with pytest.raises(quickfix.BadFix):
        quickfix.install({**feed, "url": url or ""}, lambda u, limit: pytest.fail("never downloaded"))


def test_the_update_key_never_shares_a_job_with_npm():
    """The Quick fix workflow: npm ci runs hundreds of packages' code; none of it may see the key or a write token."""
    text = (ROOT / ".github" / "workflows" / "quick-fix.yml").read_text()
    build, sign = text.split("\n  sign:\n")
    assert "npm ci" in build and "SIGNING" not in build and "contents: write" not in build
    assert "GH_TOKEN" not in build.split("- run: npm ci")[1]  # only the step that reads the beta's version has it
    assert "npm ci" not in sign and "cache: npm" not in sign
    assert "--ignore-scripts" in sign and "@tauri-apps/cli@$V" in sign
    steps = sign.split("\n      - ")
    with_key = [st for st in steps if "TAURI_SIGNING_PRIVATE_KEY" in st]
    assert len(with_key) == 1 and with_key[0].startswith("name: Sign")
    assert "env:" not in sign.split("steps:")[0]  # no job-wide secrets
    assert "--unsigned" in build


# -- an update's quick fix comes with it (2026-11-22: "I have to update multiple times to reach the latest") ----

def test_an_updates_quick_fix_is_ready_for_its_first_start(app, monkeypatch):
    sk, pub = keypair()
    monkeypatch.setattr(quickfix, "PUBKEY", pub)
    data = for_fix(27, base="1.0.0-beta.3")
    feed = {"base": "1.0.0-beta.3", "number": 27, "url": URL, "signature": signed(sk, data), "notes": "Chat fixes"}
    asked = []

    def fetch(url, limit):
        asked.append(url)
        return json.dumps(feed).encode() if url == quickfix.FEED else data

    got = quickfix.stage("1.0.0-beta.3", fetch)  # this app is 1.0.0-beta.1, about to become beta.3
    assert got == {"base": "1.0.0-beta.3", "number": 27, "notes": "Chat fixes"}
    assert asked == [quickfix.FEED, URL]
    # in place as quickfix.rs looks for it at beta.3's first start: current.json, the files, the signed zip
    assert json.loads((app / "current.json").read_text())["base"] == "1.0.0-beta.3"
    assert (app / "27" / "fix.zip").read_bytes() == data and (app / "27" / "fix.zip.sig").exists()
    monkeypatch.setenv("HPC_HUB_APP_VERSION", "1.0.0-beta.3")
    assert quickfix.current(app)["number"] == 27


def test_staging_keeps_the_running_fix(app, monkeypatch):
    sk, pub = keypair()
    monkeypatch.setattr(quickfix, "PUBKEY", pub)
    app.mkdir()
    (app / "4").mkdir()  # the fix this start runs with, for 1.0.0-beta.1
    monkeypatch.setenv("HPC_HUB_QUICKFIX_NUMBER", "4")
    data = for_fix(27, base="1.0.0-beta.3")
    feed = {"base": "1.0.0-beta.3", "number": 27, "url": URL, "signature": signed(sk, data)}
    quickfix.stage("1.0.0-beta.3", lambda url, limit: json.dumps(feed).encode() if url == quickfix.FEED else data)
    assert (app / "4").is_dir()  # an update that fails to install restarts on it


def test_nothing_is_staged_without_a_fix_for_that_very_version(app, monkeypatch):
    sk, pub = keypair()
    monkeypatch.setattr(quickfix, "PUBKEY", pub)
    older = {"base": "1.0.0-beta.2", "number": 26, "url": URL, "signature": "s"}  # the feed hasn't moved on yet
    assert quickfix.stage("1.0.0-beta.3", lambda url, limit: json.dumps(older).encode()) is None
    assert quickfix.stage("", lambda url, limit: pytest.fail("no version, no download")) is None

    def missing(url, limit):
        raise quickfix.urllib.error.HTTPError(url, 404, "not found", {}, None)
    assert quickfix.stage("1.0.0-beta.3", missing) is None
    assert not (app / "current.json").exists()


def test_a_release_update_stages_from_the_releases_feed(app, monkeypatch):
    asked = []
    quickfix.stage("1.0.1", lambda url, limit: asked.append(url) or b"{}")
    assert asked == [quickfix.RELEASE_FEED]


def test_a_staged_fix_is_checked_like_any(app, monkeypatch):
    sk, pub = keypair()
    monkeypatch.setattr(quickfix, "PUBKEY", pub)
    other, _ = keypair()
    data = for_fix(27, base="1.0.0-beta.3")
    feed = {"base": "1.0.0-beta.3", "number": 27, "url": URL, "signature": signed(other, data)}
    with pytest.raises(quickfix.BadFix):
        quickfix.stage("1.0.0-beta.3", lambda url, limit: json.dumps(feed).encode() if url == quickfix.FEED else data)
    old = for_fix(26, base="1.0.0-beta.3")  # a genuine older zip offered as fix 27
    feed = {"base": "1.0.0-beta.3", "number": 27, "url": URL, "signature": signed(sk, old)}
    with pytest.raises(quickfix.BadFix):
        quickfix.stage("1.0.0-beta.3", lambda url, limit: json.dumps(feed).encode() if url == quickfix.FEED else old)
    (app).mkdir(exist_ok=True)
    (app / "failed").write_text("27\n")  # a start with it never got going
    assert quickfix.stage("1.0.0-beta.3", lambda url, limit: json.dumps(feed).encode()) is None


def test_the_update_window_stages_before_it_installs():
    src = (ROOT / "app" / "src" / "components" / "app" / "updates.ts").read_text()
    stage = src.index("call('updates.quick_fix_stage', { version })")
    assert stage < src.index("invoke('update_ready')")  # while the backend still runs
    assert "!/ fix \\d+$/.test(version)" in src[stage - 200:stage]  # a quick fix itself stages nothing
    assert "STAGE_MS" in src[stage:stage + 200]  # never holds the update up for long


def test_a_failed_stage_never_stops_the_update(monkeypatch):
    from hpc_hub.api.methods import updates

    def bad(version):
        raise quickfix.BadFix("Signed with another key")
    monkeypatch.setattr(quickfix, "stage", bad)
    assert updates.quick_fix_stage("1.0.0-beta.3") == {"skipped": "Signed with another key"}


# -- an update that left an older backend program (2026-11-23) -------------------------------------------------

def test_the_backend_says_which_version_it_was_built_as(tmp_path, monkeypatch):
    import sys

    from hpc_hub.api.methods import app as app_methods

    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert quickfix.built_as() == ""  # not frozen: nothing to compare
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert quickfix.built_as() == ""  # a program from before the file
    (tmp_path / quickfix.BUILT_AS).write_text("0.2.7-beta.61\n", encoding="utf-8")
    monkeypatch.setenv("HPC_HUB_APP_VERSION", "0.2.7-beta.62")
    got = app_methods.version()
    assert got["build"] == "0.2.7-beta.61" and got["version"] == "0.2.7-beta.62"


def test_the_frozen_backend_carries_its_version_outside_hpc_hub():
    """A quick fix puts its own hpc_hub first on the path, so the file sits at the bundle's top, not in the package."""
    spec = (Path(__file__).resolve().parents[2] / "packaging" / "backend.spec").read_text(encoding="utf-8")
    assert 'datas.append((str(BUILT_AS), "."))' in spec and '"hpc-hub-build.txt"' in spec
    assert quickfix.BUILT_AS == "hpc-hub-build.txt" and "_MEIPASS" in Path(quickfix.__file__).read_text()


def test_the_list_of_fixes_is_read_fresh_each_time(monkeypatch):
    """2026-12-06, the owner: fix 107 was offered, and Install said "There is no newer quick fix for this version".
    The list changes in place, and GitHub's download servers handed out the one before for a minute after a new fix:
    the offer read the new list, the install the old one (106, already in use). Each read now asks past their copy.
    The zips carry their number in their name, so they never go stale."""
    asked = []

    class Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(quickfix.urllib.request, "urlopen",
                        lambda req, timeout: (asked.append(req.full_url), Answer(b"{}"))[1])
    quickfix._get(quickfix.FEED, 1024)
    quickfix._get(quickfix.FEED, 1024)
    quickfix._get(quickfix.RELEASE_FEED, 1024)
    zip_url = quickfix.DOWNLOADS + "beta/quick-fix-107.zip"
    quickfix._get(zip_url, 1024)
    assert asked[0].startswith(quickfix.FEED + "?fresh=") and asked[1].startswith(quickfix.FEED + "?fresh=")
    assert asked[0] != asked[1]  # each read its own
    assert asked[2].startswith(quickfix.RELEASE_FEED + "?fresh=")
    assert asked[3] == zip_url


def test_two_reads_at_the_same_moment_still_ask_apart(monkeypatch):
    """Windows' clock is coarse: two reads in a row had the same time, so the same query, and the second could get
    the copy the first got (CI on Windows, 2026-12-06). The query doesn't come from the clock."""
    asked = []

    class Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(quickfix.urllib.request, "urlopen",
                        lambda req, timeout: asked.append(req.full_url) or Answer(b"{}"))
    monkeypatch.setattr(time, "time_ns", lambda: 1_000)
    monkeypatch.setattr(time, "time", lambda: 1.0)
    for _ in range(5):
        quickfix._get(quickfix.FEED, 1024)
    assert len(set(asked)) == 5
