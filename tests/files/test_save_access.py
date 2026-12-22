"""Saving a file never changes who may open it: its ACL, group, owner and hard links stay, nobody gets more, and a
file you may write in a folder you may not is saved too."""

import os
import shutil
import stat
import subprocess
import sys

import pytest

from hpc_hub.code import edit
from hpc_hub.files import remote_fs
from tests.helpers import LocalShell, mac_tools, on_linux_cluster

pytestmark = on_linux_cluster
opens = pytest.mark.gnu  # opening a file to edit it: stat -c


def _acl(path) -> list[str]:
    return subprocess.run(["getfacl", "-cp", str(path)], capture_output=True, text=True, check=True).stdout.split()


def _shared(path) -> bool:
    """Give one more user write access; False where there are no ACLs."""
    if not shutil.which("setfacl"):
        return False
    return subprocess.run(["setfacl", "-m", "u:nobody:rw", str(path)], capture_output=True).returncode == 0


def _save(path, text="two\n"):
    got = edit.open_file(LocalShell(), str(path))
    assert got.writable
    assert edit.save(LocalShell(), str(path), text, got.sha)["saved"]
    assert path.read_text() == text


class WithoutTools(LocalShell):
    """A cluster without getfattr: whether an ACL was copied can't be proven."""

    def argv(self, command, tty=False):
        return ["bash", "-c", "command() { [ \"$2\" != getfattr ] || return 1; builtin command \"$@\"; }; "
                              "export -f command; " + command]
    node_argv = argv


@opens
@pytest.mark.parametrize("ssh", [LocalShell, WithoutTools])
def test_a_shared_file_keeps_its_acl(tmp_path, ssh):
    """The colleague named in it lost access, and the whole group could write (the ACL's mask became the group's)."""
    f = tmp_path / "shared.py"
    f.write_text("one\n")
    f.chmod(0o644)
    if not _shared(f):
        pytest.skip("no ACLs on this file system")
    before = _acl(f)
    assert "user:nobody:rw-" in before and "group::r--" in before
    remote_fs.write_bytes(ssh(), str(f), b"two\n")
    assert f.read_bytes() == b"two\n" and _acl(f) == before
    _save(f, "three\n")
    assert _acl(f) == before and os.listdir(tmp_path) == ["shared.py"]


@opens
def test_a_private_file_gets_no_access_from_its_folder(tmp_path):
    """A folder's default ACL gives new files more readers; a file made private there stays private."""
    f = tmp_path / "private.py"
    f.write_text("one\n")
    f.chmod(0o600)
    if not shutil.which("setfacl") or subprocess.run(
            ["setfacl", "-d", "-m", "u:nobody:rw", str(tmp_path)], capture_output=True).returncode != 0:
        pytest.skip("no ACLs on this file system")
    before = _acl(f)
    _save(f)
    assert _acl(f) == before == ["user::rw-", "group::---", "other::---"]


@opens
def test_a_file_in_a_folder_you_may_not_write_in_is_saved(tmp_path):
    """The page showed it as one you can edit, and Save failed: a new file next to it wasn't allowed."""
    if os.geteuid() == 0:
        pytest.skip("root may write everywhere")
    d = tmp_path / "grp"
    d.mkdir()
    f = d / "f.py"
    f.write_text("one\n")
    f.chmod(0o664)
    d.chmod(0o555)
    try:
        inode = f.stat().st_ino
        _save(f)
        assert f.stat().st_ino == inode and stat.S_IMODE(f.stat().st_mode) == 0o664
    finally:
        d.chmod(0o755)


@opens
def test_hard_links_stay_one_file(tmp_path):
    f, other = tmp_path / "a.py", tmp_path / "b.py"
    f.write_text("one\n")
    os.link(f, other)
    _save(f)
    assert other.read_text() == "two\n" and f.stat().st_ino == other.stat().st_ino


@opens
def test_an_own_file_is_still_replaced_whole(tmp_path):
    """A script that runs while it is saved keeps reading the old one: its file isn't written into."""
    f = tmp_path / "run.sh"
    f.write_text("one\n")
    f.chmod(0o750)
    with open(f) as running:
        _save(f)
        assert running.read() == "one\n"
    assert stat.S_IMODE(f.stat().st_mode) == 0o750


def test_a_mac_as_the_cluster_writes_a_file_the_same_way(tmp_path, monkeypatch):
    if os.geteuid() == 0:
        pytest.skip("root may write everywhere")
    monkeypatch.setenv("PATH", mac_tools(tmp_path / "mac"))
    d = tmp_path / "d"
    d.mkdir()
    for name in ("own", "linked", "shut/f"):
        (d / name).parent.mkdir(exist_ok=True)
        (d / name).write_text("one\n")
        (d / name).chmod(0o750)
    os.link(d / "linked", d / "other")
    (d / "link").symlink_to("own")
    (d / "shut").chmod(0o555)
    shut = (d / "shut" / "f").stat().st_ino
    try:
        with open(d / "own") as running:
            for name in ("link", "linked", "shut/f", "new"):
                remote_fs.write_bytes(LocalShell(), str(d / name), b"two\n")
            assert running.read() == "one\n"  # the file itself isn't written into
    finally:
        (d / "shut").chmod(0o755)
    assert {n: (d / n).read_text() for n in ("own", "other", "shut/f", "new")} == dict.fromkeys(
        ("own", "other", "shut/f", "new"), "two\n")
    assert (d / "link").is_symlink() and (d / "shut" / "f").stat().st_ino == shut
    assert {stat.S_IMODE((d / n).stat().st_mode) for n in ("own", "linked", "shut/f")} == {0o750}
    assert sorted(os.listdir(d)) == ["link", "linked", "new", "other", "own", "shut"]


@pytest.mark.skipif(sys.platform == "darwin", reason="stands in for a Mac")
@pytest.mark.parametrize("says, swapped", [("", True), (" 0: group:everyone allow read", False), (None, False)])
def test_a_macs_own_ls_is_asked_also_with_gnu_tools_first(tmp_path, monkeypatch, says, swapped):
    """GNU's ls may not show a Mac's access list, and its cp there copies no extended attributes. says: what the Mac's
    own ls lists, None when it can't."""
    tools = {"uname": "echo Darwin", "getfattr": "exit 0", "own-ls": "exit 1" if says is None else
             f'echo "-rw-r--r--@ 1 me us 4 f"\ncase $3 in */f) echo "{says}";; esac',
             "cp": f'case "$*" in *xattr*) exit 1;; esac\nexec {shutil.which("cp")} "$@"'}
    (tmp_path / "bin").mkdir()
    for name, script in tools.items():
        (tmp_path / "bin" / name).write_text(f"#!/bin/bash\n{script}\n")
        (tmp_path / "bin" / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    assert "LS_E=/bin/ls\n" in remote_fs.REPLACE_SH
    monkeypatch.setattr(remote_fs, "REPLACE_SH", remote_fs.REPLACE_SH.replace("LS_E=/bin/ls\n", "LS_E=own-ls\n"))
    f = tmp_path / "f"
    f.write_text("one\n")
    f.chmod(0o640)
    before = f.stat().st_ino
    with open(f) as running:
        remote_fs.write_bytes(LocalShell(), str(f), b"two\n")
        assert (f.stat().st_ino != before) is swapped and running.read() == ("one\n" if swapped else "two\n")
    assert f.read_text() == "two\n" and stat.S_IMODE(f.stat().st_mode) == 0o640


def test_writing_into_the_file_puts_the_old_text_back_when_it_fails(tmp_path):
    """The new text doesn't fit (a full quota): the file holds what it held."""
    f = tmp_path / "a.py"
    f.write_text("the old text\n")
    (tmp_path / "keep").mkdir()
    new = tmp_path / "new"
    new.write_text("x" * 100)
    script = remote_fs.REPLACE_SH + r"""
cat() { if [ "$2" = "$WHICH" ]; then command head -c 10 -- "$2"; return 1; fi; command cat "$@"; }
WHICH=$2; write_over "$1" "$2" "$3"
"""
    got = subprocess.run(["bash", "-c", script, "_", str(f), str(new), str(tmp_path / "keep")], capture_output=True,
                         text=True)
    assert got.returncode == 2 and "It is as it was before" in got.stderr
    assert f.read_text() == "the old text\n" and os.listdir(tmp_path / "keep") == []
