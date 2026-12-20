"""The SSH keeper starts from the copy of the program that was checked (ssh_keeper._pin): on Linux through the file
it opened and checked, whatever its path names after; on Windows with no one able to change, rename or remove the
copy while it starts. Once it is up, the backend checks the keeper runs that very file."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_hub.core import ssh_keeper

LINUX = sys.platform.startswith("linux")
linux = pytest.mark.skipif(not LINUX, reason="Linux: started through /proc/self/fd")
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows: a handle that shares only reading")


def script(path: Path, word: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(f'#!/bin/sh\necho {word} > "$1"\n')
    os.chmod(path, 0o700)
    return path


@linux
def test_the_keeper_starts_from_the_copy_that_was_checked_not_what_its_path_names_later(tmp_path):
    exe = script(tmp_path / "copy" / "hpc-hub-backend", "checked")
    pin = ssh_keeper._pin(exe, ssh_keeper._sha_tag(exe))
    try:
        os.replace(script(tmp_path / "other", "swapped"), exe)  # after the check, before the start
        out = tmp_path / "out"
        subprocess.run([str(exe), str(out)], check=True, timeout=30, **pin.popen_kwargs())
        assert out.read_text().strip() == "checked"
    finally:
        pin.close()


@linux
def test_a_copy_that_doesnt_match_its_tag_or_others_could_change_isnt_started(tmp_path):
    exe = script(tmp_path / "copy" / "hpc-hub-backend", "checked")
    with pytest.raises(OSError):
        ssh_keeper._pin(exe, "0" * 16)
    tag = ssh_keeper._sha_tag(exe)
    os.chmod(exe, 0o720)
    with pytest.raises(OSError):
        ssh_keeper._pin(exe, tag)
    os.chmod(exe, 0o700)
    link = tmp_path / "copy" / "link"
    link.symlink_to(exe)
    with pytest.raises(OSError):
        ssh_keeper._pin(link, tag)


@linux
def test_the_backend_tells_a_keeper_that_runs_the_checked_copy_from_one_that_doesnt(tmp_path):
    sleep = shutil.which("sleep")
    copy = tmp_path / "copy" / "sleep"
    copy.parent.mkdir(mode=0o700)
    shutil.copyfile(sleep, copy)
    os.chmod(copy, 0o700)
    pin = ssh_keeper._pin(copy, ssh_keeper._sha_tag(copy))
    ours = subprocess.Popen([str(copy), "30"], **pin.popen_kwargs())
    other = subprocess.Popen([sleep, "30"])
    try:
        assert pin.runs(ours.pid)
        assert not pin.runs(other.pid)
        assert not pin.runs(2**22 + 7)  # no such process
    finally:
        for p in (ours, other):
            p.kill()
            p.wait()
        pin.close()


@windows
def test_a_checked_copy_cant_be_changed_or_swapped_while_the_keeper_starts(tmp_path):
    copy = tmp_path / "copy" / "hostname.exe"
    copy.parent.mkdir()
    shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32" / "hostname.exe", copy)
    other = tmp_path / "other.exe"
    other.write_bytes(b"MZ not the program")
    pin = ssh_keeper._pin(copy, ssh_keeper._sha_tag(copy))
    try:
        with pytest.raises(OSError):
            open(copy, "r+b").close()
        with pytest.raises(OSError):
            os.replace(other, copy)
        with pytest.raises(OSError):
            os.rename(copy, tmp_path / "moved.exe")
        res = subprocess.run([str(copy)], capture_output=True, text=True, timeout=30, **pin.popen_kwargs())
        assert res.returncode == 0 and res.stdout.strip()
        assert pin.runs(0)
    finally:
        pin.close()
    os.replace(other, copy)  # free again once the keeper is up


def test_the_keeper_is_started_through_the_checked_copy():
    src = Path(ssh_keeper.__file__).read_text(encoding="utf-8")

    def body(name: str) -> str:
        part = src[src.index(f"def {name}("):]
        return part[:part.index("\ndef ", 1)]

    assert "_pin(" in body("ensure_keeper") and "_start(" in body("ensure_keeper")
    assert "pin.popen_kwargs()" in body("_start") and "return _ours(" in body("_start")
    assert "pin.runs(" in body("_ours")
