"""A damaged settings file never stops HPC Hub (core/settings_file.py): it is kept beside the new one, the last good
settings (or the defaults) are used, and you are told. A save is whole or not at all."""

import errno
import os
import tomllib

import pytest

from hpc_hub.api.methods import setup
from hpc_hub.core import config, settings_file, toml_file
from hpc_hub.projects import store

DAMAGED = [b"\0" * 50, b"[clusters", b"\xff\xfe", b'a = "x', b"clusters = 3\napp = 3\nprojects = 3\n",
           b"a=" + b"[" * 5000]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(settings_file, "_said", set())
    monkeypatch.setattr(settings_file, "_notices", [])
    monkeypatch.setattr(settings_file, "_copied", set())


def with_server():
    cfg = config.new_server("srv-lab", "Lab")
    cfg.host = "lab.example.edu"
    return [*config.default_clusters(), cfg]


@pytest.mark.parametrize("raw", DAMAGED)
@pytest.mark.parametrize("load", [config.load, config.load_app, store.load])
def test_a_damaged_file_with_no_good_copy_starts_with_the_defaults(tmp_path, raw, load):
    path = tmp_path / "x.toml"
    usual = load(path)
    path.write_bytes(raw)
    assert load(path) == usual
    assert (tmp_path / "x.toml.damaged").read_bytes() == raw and not path.exists()
    [said] = setup.notices()
    assert "x.toml was damaged" in said and str(tmp_path / "x.toml.damaged") in said
    assert load(path) == usual and setup.notices() == [said]  # said once, until it is closed
    setup.notices_seen()
    assert setup.notices() == []


@pytest.mark.parametrize("raw", DAMAGED)
def test_the_last_good_settings_come_back(tmp_path, raw):
    path = tmp_path / "clusters.toml"
    config.save(with_server(), path)
    path.write_bytes(raw)
    assert config.load(path)[-1].host == "lab.example.edu"
    assert (tmp_path / "clusters.toml.damaged").read_bytes() == raw
    assert tomllib.loads(path.read_text())["clusters"]["srv-lab"]["host"] == "lab.example.edu"
    assert "went back to your last good settings" in setup.notices()[0]


def test_a_file_that_was_fine_at_the_start_is_the_good_copy(tmp_path):
    """Saved by an older HPC Hub, or changed by hand: there is a copy to go back to from the first start on."""
    path = tmp_path / "app.toml"
    path.write_text('[app]\nappearance = "dark"\n')
    assert config.load_app(path).appearance == "dark"
    path.write_bytes(b"\0" * 9)
    assert config.load_app(path).appearance == "dark"


def test_two_damaged_files_are_both_kept(tmp_path):
    path = tmp_path / "app.toml"
    for raw in (b"\0one", b"\0two", b"\0two"):
        path.write_bytes(raw)
        config.load_app(path)
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.damaged*")} == {
        "app.toml.damaged": b"\0one", "app.toml.damaged-2": b"\0two"}


def test_a_save_never_writes_over_a_damaged_file(tmp_path):
    path = tmp_path / "app.toml"
    path.write_bytes(b"\0mine")
    config.save_app(config.AppSettings(appearance="dark"), path)
    assert (tmp_path / "app.toml.damaged").read_bytes() == b"\0mine"
    assert config.load_app(path).appearance == "dark"


def full(*_a, **_k):
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


def test_a_full_disk_starts_all_the_same_and_leaves_the_file(tmp_path, monkeypatch):
    path = tmp_path / "clusters.toml"
    config.save(with_server(), path)
    path.write_bytes(b"\0mine")
    monkeypatch.setattr(settings_file.shutil, "copy2", full)
    assert config.load(path)[-1].host == "lab.example.edu"
    assert path.read_bytes() == b"\0mine" and "couldn't be repaired" in setup.notices()[0]
    with pytest.raises(OSError):
        config.save(with_server(), path)  # no copy of it, so nothing is written over it
    assert path.read_bytes() == b"\0mine"


@pytest.mark.parametrize("where", ["fsync", "write"])
def test_a_save_that_fails_leaves_the_old_file_whole(tmp_path, monkeypatch, where):
    path = tmp_path / "clusters.toml"
    config.save(with_server(), path)
    before = path.read_bytes()
    if where == "fsync":
        monkeypatch.setattr(toml_file.os, "fsync", full)
    else:
        monkeypatch.setattr(toml_file.Path, "replace", full)
    with pytest.raises(OSError):
        config.save(config.default_clusters(), path)
    assert path.read_bytes() == before and not list(tmp_path.glob("*.tmp"))
    assert not list(tmp_path.glob(".*.tmp"))


def test_the_new_file_is_on_the_disk_before_it_takes_the_old_ones_place(tmp_path, monkeypatch):
    done = []
    sync, put = os.fsync, toml_file.Path.replace
    monkeypatch.setattr(toml_file.os, "fsync", lambda fd: (done.append("sync"), sync(fd))[1])
    monkeypatch.setattr(toml_file.Path, "replace", lambda a, b: (done.append("replace"), put(a, b))[1])
    toml_file.write_atomic(tmp_path / "a.toml", "x = 1\n")
    assert done[:2] == ["sync", "replace"]


def test_the_window_is_told_of_one_found_later(tmp_path, monkeypatch):
    told = []
    monkeypatch.setattr(settings_file, "ON_NOTICE", [lambda: told.append(1)])
    (tmp_path / "app.toml").write_bytes(b"\0")
    config.load_app(tmp_path / "app.toml")
    assert told == [1]
