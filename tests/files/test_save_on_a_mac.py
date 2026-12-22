"""A save on a Mac as the cluster swaps in a new file, as on Linux: whoever reads the old one goes on reading it, and
nobody can open it who couldn't before."""

import os
import shutil
import stat
import subprocess
import sys

import pytest

from hpc_hub.files import remote_fs
from tests.helpers import GNU_PATH, LocalShell, mac_tools, on_linux_cluster

pytestmark = on_linux_cluster


def _tool(tmp_path, monkeypatch, name, script):
    """name, first in PATH, as script; REAL in it is the one that was first before."""
    tool = tmp_path / f"own-{name}" / name
    tool.parent.mkdir()
    tool.write_text("#!/bin/bash\n" + script.replace("REAL", shutil.which(name) or "false") + "\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}{os.pathsep}{os.environ['PATH']}")


def _gnu_tools_whose_cp_has_no_xattr(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", os.pathsep.join([*GNU_PATH, os.environ["PATH"]]))
    if subprocess.run(["mv", "--version"], capture_output=True).returncode:
        pytest.skip("needs GNU's tools")
    _tool(tmp_path, monkeypatch, "cp", 'case "$*" in *xattr*) echo "cp: built without xattr" >&2; exit 1;; esac\n'
                                       'exec REAL "$@"')


@pytest.fixture(params=["its own tools", "cp without xattr"])
def mac(request, tmp_path, monkeypatch):
    """Apple's tools, or Homebrew's GNU ones, whose cp was built without extended attributes."""
    if request.param == "its own tools":
        monkeypatch.setenv("PATH", mac_tools(tmp_path / "mac"))
    else:
        _gnu_tools_whose_cp_has_no_xattr(tmp_path, monkeypatch)
    folder = tmp_path / "d"
    folder.mkdir()
    return folder


def _save(path, text=b"two\n"):
    """Save it, and say whether a new file took its place."""
    with open(path, "rb") as running:
        old = running.read()
        running.seek(0)
        remote_fs.write_bytes(LocalShell(), str(path), text)
        assert path.read_bytes() == text and [p.name for p in path.parent.iterdir() if "hpchub" in p.name] == []
        return running.read() == old


@pytest.mark.parametrize("mode", [0o600, 0o644, 0o750, 0o440])
def test_a_save_swaps_in_a_file_with_the_same_mode_and_group(mac, mode):
    f = mac / "f"
    f.write_bytes(b"one\n")
    f.chmod(mode)
    before = f.stat()
    assert _save(f)
    now = f.stat()
    assert (stat.S_IMODE(now.st_mode), now.st_uid, now.st_gid) == (mode, before.st_uid, before.st_gid)


def test_a_save_through_a_link_leaves_the_link(mac):
    (mac / "f").write_bytes(b"one\n")
    (mac / "link").symlink_to("f")
    assert _save(mac / "link") and (mac / "link").is_symlink() and (mac / "f").read_bytes() == b"two\n"


def test_a_file_with_a_second_name_is_written_itself(mac):
    (mac / "f").write_bytes(b"one\n")
    os.link(mac / "f", mac / "other")
    assert not _save(mac / "f") and (mac / "other").read_bytes() == b"two\n"


def test_a_file_with_an_access_list_keeps_it(tmp_path, monkeypatch):
    """A new file has no list, so it isn't the same: the file itself is written."""
    monkeypatch.setenv("PATH", mac_tools(tmp_path / "mac"))
    f = tmp_path / "shared"
    f.write_bytes(b"one\n")
    if sys.platform == "darwin":
        subprocess.run(["/bin/chmod", "+a", "everyone allow read", str(f)], check=True)
    else:
        _tool(tmp_path, monkeypatch, "ls", 'REAL "$@" || exit; '
                                           'case "$*" in "-lde "*/shared) echo " 0: group:everyone allow read";; esac')

    def listed():
        return subprocess.run(["ls", "-lde", "--", str(f)], capture_output=True, text=True).stdout.splitlines()[1:]
    before = listed()
    assert before and not _save(f)
    assert listed() == before


def test_an_access_list_stays_where_cp_has_no_xattr(tmp_path, monkeypatch):
    f = tmp_path / "shared"
    f.write_bytes(b"one\n")
    if sys.platform == "darwin":
        give, show = ["/bin/chmod", "+a", "everyone allow read", str(f)], ["/bin/ls", "-lde", str(f)]
    elif shutil.which("setfacl"):
        give, show = ["setfacl", "-m", "u:1:r", str(f)], ["getfacl", "-cp", str(f)]
    else:
        pytest.skip("needs setfacl")
    if subprocess.run(give, capture_output=True).returncode:
        pytest.skip("this disk has no access lists")

    def shown():
        lines = subprocess.run(show, capture_output=True, text=True, check=True).stdout.splitlines()
        return lines[1:] if sys.platform == "darwin" else lines
    before = shown()
    _gnu_tools_whose_cp_has_no_xattr(tmp_path, monkeypatch)
    _save(f)
    assert before and shown() == before


@pytest.mark.skipif(sys.platform == "darwin", reason="stands in for a Mac")
@pytest.mark.parametrize("says, swapped", [("", True), (" 0: group:everyone allow read", False), (None, False)])
def test_a_macs_own_ls_is_asked_also_with_gnu_tools_first(tmp_path, monkeypatch, says, swapped):
    """GNU's ls may not show a Mac's access list. says: what the Mac's own one lists, None when it can't."""
    _gnu_tools_whose_cp_has_no_xattr(tmp_path, monkeypatch)
    _tool(tmp_path, monkeypatch, "uname", "echo Darwin")
    _tool(tmp_path, monkeypatch, "getfattr", "exit 0")
    own = tmp_path / "bin-ls"
    own.write_text("#!/bin/bash\n" + ("exit 1\n" if says is None else
                                      f'echo "-rw-r--r--@ 1 me us 4 f"\ncase $3 in */f) echo "{says}";; esac\n'))
    own.chmod(0o755)
    assert "LS_E=/bin/ls\n" in remote_fs.SAVE_STEPS_SH
    script = remote_fs.SAVE_STEPS_SH.replace("LS_E=/bin/ls\n", f"LS_E='{own}'\n")
    monkeypatch.setattr(remote_fs, "SAVE_STEPS_SH", script)
    folder = tmp_path / "d"
    folder.mkdir()
    f = folder / "f"
    f.write_bytes(b"one\n")
    assert _save(f) is swapped


@pytest.mark.skipif(sys.platform == "darwin", reason="its ls shows access lists")
def test_where_access_lists_dont_show_the_file_itself_is_written(tmp_path, monkeypatch):
    """FreeBSD's ls has no -e."""
    monkeypatch.setenv("PATH", mac_tools(tmp_path / "mac"))
    _tool(tmp_path, monkeypatch, "ls",
          'case $1 in *e*) echo "ls: illegal option -- e" >&2; exit 1;; esac; exec REAL "$@"')
    f = tmp_path / "f"
    f.write_bytes(b"one\n")
    assert not _save(f)
