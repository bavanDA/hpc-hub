"""Once a quick fix has been used, no older fix for the same version runs again, though it is genuinely signed: the
highest number used is kept apart from current.json (floor.json), and install, every backend process's loader and
the window (quickfix.rs) refuse a fix below it."""

import json
from pathlib import Path

import pytest

from hpc_hub.core import fixload, quickfix
from tests.core.test_quickfix import URL, for_fix, keypair, signed

V = "1.0.0-beta.1"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("HPC_HUB_QUICKFIX_DIR", str(tmp_path / "quick-fix"))
    monkeypatch.setenv("HPC_HUB_APP_VERSION", V)
    monkeypatch.delenv("HPC_HUB_QUICKFIX_NUMBER", raising=False)
    sk, pub = keypair()
    monkeypatch.setattr(quickfix, "PUBKEY", pub)
    monkeypatch.setattr(fixload, "PUBKEY", pub)
    return tmp_path / "quick-fix", sk


def put_in(sk, number: int, base: str = V) -> dict:
    data = for_fix(number, base)
    fix = {"base": base, "number": number, "url": URL, "signature": signed(sk, data), "notes": ""}
    return quickfix.install(fix, lambda url, limit: data, version=base if base != V else "")


def test_installing_a_fix_raises_the_floor_and_an_older_one_is_refused(app):
    root, sk = app
    assert quickfix.floor(root, V) == 0
    put_in(sk, 5)
    assert quickfix.floor(root, V) == 5
    with pytest.raises(quickfix.BadFix):
        put_in(sk, 4)  # genuine, but older than one already used
    assert quickfix.current(root)["number"] == 5
    put_in(sk, 6)
    assert quickfix.floor(root, V) == 6


def test_current_json_naming_an_older_fix_doesnt_bring_it_back(app):
    root, sk = app
    put_in(sk, 4)
    keep = (root / "4").rename(root.parent / "kept-4")  # the older one, kept aside
    put_in(sk, 5)
    keep.rename(root / "4")
    (root / "current.json").write_text(json.dumps({"base": V, "number": 4}))
    assert quickfix.current(root) is None
    env = {fixload.PY_ENV: str(root / "4" / "py"), fixload.NUMBER_ENV: "4", fixload.VERSION_ENV: V,
           "HPC_HUB_QUICKFIX_DIR": str(root)}
    assert fixload.start(env) is None
    assert fixload.PY_ENV not in env
    # the fix at the floor still loads
    env = {fixload.PY_ENV: str(root / "5" / "py"), fixload.NUMBER_ENV: "5", fixload.VERSION_ENV: V,
           "HPC_HUB_QUICKFIX_DIR": str(root)}
    assert fixload.below_floor(env, 5) is False and fixload.below_floor(env, 4) is True


def test_an_older_fix_isnt_offered(app):
    root, sk = app
    put_in(sk, 5)
    (root / "current.json").unlink()
    feed = {"base": V, "number": 4, "url": URL, "signature": "s"}
    assert quickfix.offered(feed, root) is None
    assert quickfix.offered({**feed, "number": 6}, root)["number"] == 6


def test_the_floor_is_kept_for_each_version(app):
    root, sk = app
    put_in(sk, 5)
    put_in(sk, 2, base="1.0.0-beta.2")  # staged for an update about to be installed
    assert quickfix.floor(root, V) == 5 and quickfix.floor(root, "1.0.0-beta.2") == 2


def test_a_floor_that_cant_be_read_lets_no_fix_run_until_one_is_installed(app):
    root, sk = app
    put_in(sk, 4)
    (root / "floor.json").write_text("not json")
    assert quickfix.current(root) is None
    env = {fixload.PY_ENV: str(root / "4" / "py"), fixload.NUMBER_ENV: "4", fixload.VERSION_ENV: V,
           "HPC_HUB_QUICKFIX_DIR": str(root)}
    assert fixload.below_floor(env, 4) is True
    put_in(sk, 5)
    assert quickfix.floor(root, V) == 5 and quickfix.current(root)["number"] == 5


def test_the_window_keeps_the_same_floor_file():
    rust = Path(__file__).resolve().parents[2] / "app" / "src-tauri" / "src" / "quickfix.rs"
    rust = rust.read_text(encoding="utf-8")
    assert f'const FLOOR: &str = "{fixload.FLOOR}";' in rust
