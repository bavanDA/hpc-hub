"""packaging/build_backend.py puts the new backend beside every app built on this computer too, also while one runs."""

import importlib.util
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("build_backend", ROOT / "packaging" / "build_backend.py")
build_backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_backend)
NAME = "hpc-hub-backend"


def sidecar(folder: Path) -> Path:
    folder.mkdir(parents=True)
    side = folder / NAME
    side.write_text("old")
    return side


@pytest.fixture
def tree(tmp_path, monkeypatch):
    monkeypatch.setattr(build_backend, "TAURI", tmp_path / "src-tauri")
    monkeypatch.delenv("CARGO_TARGET_DIR", raising=False)
    built = tmp_path / "built"
    built.write_text("new")
    return tmp_path / "src-tauri" / "target", built


def test_every_built_app_gets_the_new_backend(tree):
    target, built = tree
    sides = [sidecar(target / p) for p in ("release", "debug", "x86_64-unknown-linux-gnu/release")]
    (target / "aarch64-apple-darwin" / "debug").mkdir(parents=True)  # no backend there: none is put there
    assert build_backend.sync_built_apps(built, NAME) == sorted(sides)
    assert [s.read_text() for s in sides] == ["new"] * 3
    assert sorted(p.name for p in target.rglob("*") if p.is_file()) == [NAME] * 3  # no half-made copy stays


def test_cargos_own_target_folder_counts(tree, tmp_path, monkeypatch):
    _, built = tree
    monkeypatch.setenv("CARGO_TARGET_DIR", str(tmp_path / "elsewhere"))
    side = sidecar(tmp_path / "elsewhere" / "release")
    assert build_backend.sync_built_apps(built, NAME) == [side] and side.read_text() == "new"


def test_a_relative_target_folder_is_from_where_cargo_runs(tree, monkeypatch):
    target, built = tree
    monkeypatch.setenv("CARGO_TARGET_DIR", "out")
    side = sidecar(target.parent / "out" / "debug")
    assert build_backend.sync_built_apps(built, NAME) == [side]


def test_nothing_built_yet_is_fine(tree):
    assert build_backend.sync_built_apps(tree[1], NAME) == []


def test_the_running_file_is_replaced_not_written_into(tree):
    target, built = tree
    side = sidecar(target / "debug")
    with side.open() as running:  # a running program keeps its old file; writing into it is refused
        old = os.fstat(running.fileno()).st_ino
        try:
            build_backend.put(built, side)
        except PermissionError:  # Windows: an open file can't be replaced; the next test is about that
            return
        assert running.read() == "old" and side.stat().st_ino != old and side.read_text() == "new"


def test_a_file_in_use_is_named_and_the_others_go_on(tree, monkeypatch, capsys):
    target, built = tree
    busy, free = sidecar(target / "debug"), sidecar(target / "release")
    replace = os.replace

    def locked(src, dst):
        if Path(dst) == busy:
            raise PermissionError(13, "in use")
        replace(src, dst)
    monkeypatch.setattr(build_backend.os, "replace", locked)
    assert build_backend.sync_built_apps(built, NAME) == [free]
    said = capsys.readouterr().err
    assert str(busy) in said and "in use" in said and str(free) not in said
    assert busy.read_text() == "old" and [p.name for p in busy.parent.iterdir()] == [NAME]
