"""A save puts all of its bytes in place or changes nothing, and never goes over a version it hasn't seen: a
connection lost during the upload, a co-author's save during it, two saves at the same moment, a killed save."""

import base64
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from hpc_hub.api.methods import terminals
from hpc_hub.code import edit
from hpc_hub.files import remote_fs
from hpc_hub.files.remote_fs import FsError
from hpc_hub.latex import notes
from tests.helpers import LocalShell

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the stand-in cluster needs GNU stat and flock; "
                                                                "clusters run Linux")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Before(LocalShell):
    """The upload goes through a shell step first: {step} reads the bytes and passes them on."""

    def __init__(self, step: str):
        self.step = step

    def node_argv(self, command, tty=False):
        return ["bash", "-c", f"{{ {self.step}; }} | {{ {command}; }}"]


def cut(n: int) -> Before:
    return Before(f"head -c {n}")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    d = tmp_path / "work"
    d.mkdir()
    return d


def listing(folder) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.mark.parametrize("arrived", [0, 3])
@pytest.mark.parametrize("force", [False, True])
def test_a_save_cut_off_changes_nothing(folder, arrived, force):
    f = folder / "main.tex"
    f.write_bytes(b"one\n")
    with pytest.raises(FsError, match="Only part of the file arrived"):
        edit.save(cut(arrived), str(f), "mine, longer\n", sha(b"one\n"), force=force)
    assert listing(folder) == {"main.tex": b"one\n"}


@pytest.mark.parametrize("arrived", [0, 3])
def test_a_new_file_cut_off_is_not_there(folder, arrived):
    for new in (lambda f: edit.save(cut(arrived), f, "mine\n", ""), lambda f: edit.new_file(cut(arrived), f, "mine\n")):
        with pytest.raises(FsError, match="Only part of the file arrived"):
            new(str(folder / "new.tex"))
        assert listing(folder) == {}


def test_saves_where_options_end_at_the_first_name(folder, monkeypatch):
    """macOS and the BSDs read "chmod 644 -- file" as two files, "--" and file. GNU's tools do so too with
    POSIXLY_CORRECT."""
    monkeypatch.setenv("POSIXLY_CORRECT", "1")
    umask = os.umask(0o022)
    os.umask(umask)
    ssh = LocalShell()
    edit.new_file(ssh, str(folder / "a.py"), "a\n")
    edit.save(ssh, str(folder / "b.py"), "b\n", "")
    remote_fs.write_bytes(ssh, str(folder / "c.py"), b"c\n")
    assert listing(folder) == {"a.py": b"a\n", "b.py": b"b\n", "c.py": b"c\n"}
    assert {stat.S_IMODE(p.stat().st_mode) for p in folder.iterdir()} == {0o666 & ~umask}
    script = folder / "a.py"  # one that is there keeps its mode
    script.chmod(0o750)
    edit.save(ssh, str(script), "new\n", sha(b"a\n"))
    assert script.read_bytes() == b"new\n" and stat.S_IMODE(script.stat().st_mode) == 0o750
    pasted = remote_fs.pipe(ssh, terminals.PASTE_SH, ["png", "3"], b"png")
    assert open(pasted, "rb").read() == b"png"


@pytest.mark.parametrize("arrived", [0, 3])
def test_every_other_write_cut_off_changes_nothing(folder, arrived):
    f = folder / "choices.json"
    f.write_bytes(b"{}\n")
    with pytest.raises(FsError, match="Only part of the file arrived"):
        remote_fs.write_bytes(cut(arrived), str(f), b'{"a": 1}\n')
    assert listing(folder) == {"choices.json": b"{}\n"}


@pytest.mark.parametrize("arrived", [0, 3])
def test_notes_cut_off_stay_as_they_were(folder, arrived):
    f = folder / "notes.json"
    old = json.dumps({"version": 1, "notes": [{"id": "a", "text": "kept"}]}).encode()
    f.write_bytes(old)
    expect = hashlib.sha1(old).hexdigest()
    with pytest.raises(FsError, match="Only part of the file arrived"):
        notes._write(cut(arrived), str(f), [], expect)
    assert f.read_bytes() == old
    assert not [n for n in listing(folder) if "hpchub" in n]


@pytest.mark.parametrize("arrived", [0, 3])
def test_a_pasted_file_cut_off_is_not_there(folder, monkeypatch, arrived):
    monkeypatch.setattr(terminals, "hub",
                        lambda: SimpleNamespace(connected=lambda c: SimpleNamespace(ssh=cut(arrived)),
                                                emit=lambda *a: None))
    raw = base64.b64encode(b"0123456789").decode()
    with pytest.raises(FsError, match="Only part of the file arrived"):
        terminals.paste_file("w", str(folder), name="t.csv", data=raw)
    with pytest.raises(FsError, match="Only part of the file arrived"):
        terminals.paste_image("w", raw, next(iter(terminals.PASTE_TYPES)))
    here = folder / "t.csv"
    here.write_bytes(b"0123456789")
    with pytest.raises(FsError, match="Only part of the file arrived"):
        terminals.paste_file("w", str(folder), path=str(here))
    assert [n for n in listing(folder) if not n.endswith(".gitignore")] == ["t.csv"]
    assert listing(folder.parent / "home") == {}


def test_a_pasted_file_that_grows_meanwhile_still_arrives(folder, monkeypatch):
    """A log that is written to while it is pasted: more bytes than it had at first are no cut upload."""
    here = folder / "run.log"
    here.write_bytes(b"0123456789")
    monkeypatch.setattr(terminals, "hub",
                        lambda: SimpleNamespace(connected=lambda c: SimpleNamespace(ssh=LocalShell()),
                                                emit=lambda *a: None))
    real = remote_fs.pipe_file

    def grown(*args, **kw):
        with here.open("ab") as more:
            more.write(b"more")
        return real(*args, **kw)
    monkeypatch.setattr(remote_fs, "pipe_file", grown)
    there = terminals.paste_file("w", str(folder), path=str(here))
    with open(there, "rb") as f:
        assert f.read() == b"0123456789more"


def test_a_change_during_a_slow_upload_is_a_question(folder):
    f = folder / "main.tex"
    f.write_bytes(b"one\n")
    slow = Before(f"head -c 2; sleep 1; printf 'co-author\\n' > {remote_fs.q(str(f))}; cat")
    r = edit.save(slow, str(f), "mine\n", sha(b"one\n"))
    assert (r["saved"], r.get("conflict"), r["sha"]) == (False, True, sha(b"co-author\n"))
    assert listing(folder) == {"main.tex": b"co-author\n"}


def test_a_file_made_during_a_slow_upload_is_a_question(folder):
    f = folder / "new.tex"
    slow = Before(f"head -c 2; sleep 1; printf 'co-author\\n' > {remote_fs.q(str(f))}; cat")
    r = edit.save(slow, str(f), "mine\n", "")
    assert not r["saved"] and r["sha"] == sha(b"co-author\n")
    assert listing(folder) == {"new.tex": b"co-author\n"}


def test_notes_written_during_a_slow_upload_stay(folder):
    f = folder / "notes.json"
    f.write_bytes(b"")
    slow = Before(f"head -c 2; sleep 1; printf '{{\"notes\": []}}' > {remote_fs.q(str(f))}; cat")
    assert notes._write(slow, str(f), [], hashlib.sha1(b"").hexdigest()) is False
    assert f.read_bytes() == b'{"notes": []}'


@pytest.mark.skipif(not shutil.which("flock"), reason="needs flock")
@pytest.mark.parametrize("there", [True, False], ids=["a file", "a new file"])
def test_of_saves_started_together_one_wins(folder, there):
    for i in range(25):
        f = folder / f"{i}.tex"
        if there:
            f.write_bytes(b"v\n")
        out: list = [None] * 3

        def one(k, f=f, out=out):
            out[k] = edit.save(LocalShell(), str(f), f"writer {k}\n", sha(b"v\n") if there else "")
        threads = [threading.Thread(target=one, args=(k,)) for k in range(3)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        won = [k for k in range(3) if out[k]["saved"]]
        assert len(won) == 1, (i, out)
        assert f.read_bytes() == b"writer %d\n" % won[0]
        assert {r["sha"] for r in out} == {sha(f.read_bytes())}  # the others' question names the winner's version
    assert len(listing(folder)) == 25


@pytest.mark.skipif(not shutil.which("flock"), reason="needs flock")
def test_a_killed_save_leaves_no_lock(folder):
    import fcntl  # not on Windows
    f = folder / "main.tex"
    f.write_bytes(b"one\n")
    holder = subprocess.Popen([sys.executable, "-c", "import fcntl, sys, time\n"
                               "f = open(sys.argv[1]); fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True)\n"
                               "time.sleep(60)", str(f)], stdout=subprocess.PIPE)
    assert holder.stdout.readline() == b"held\n"
    done = []
    waits = threading.Thread(target=lambda: done.append(edit.save(LocalShell(), str(f), "mine\n", sha(b"one\n"))))
    waits.start()
    time.sleep(0.7)
    assert not done and f.read_bytes() == b"one\n"  # another save is between its check and its write
    holder.send_signal(signal.SIGKILL)
    holder.wait()
    waits.join(timeout=15)
    assert done and done[0]["saved"] and listing(folder) == {"main.tex": b"mine\n"}
    with f.open() as again:
        fcntl.flock(again, fcntl.LOCK_EX | fcntl.LOCK_NB)  # nobody holds it


class Stat(LocalShell):
    """stat answers {says} for every path that fits {path}."""

    def __init__(self, path: str, says: str):
        self.stat = (f'stat() {{ case "${{!#}}" in {path}) echo "{says}";; *) command stat "$@";; esac; }}; '
                     'export -f stat; ')

    def node_argv(self, command, tty=False):
        return ["bash", "-c", self.stat + command]


def test_a_system_whose_stat_does_not_know_open_files(folder):
    """macOS answers for the device /dev/fd/9, not for the file that is open there: that is no reason to wait."""
    f = folder / "main.tex"
    f.write_bytes(b"one\n")
    mac = Stat("/dev/fd/*", "1:9")
    assert edit.save(mac, str(f), "two\n", sha(b"one\n"))["saved"]
    assert not edit.save(mac, str(f), "three\n", sha(b"one\n"))["saved"]
    remote_fs.write_bytes(mac, str(f), b"four\n")
    assert listing(folder) == {"main.tex": b"four\n"}


@pytest.mark.skipif(not shutil.which("flock"), reason="without flock nothing waits")
def test_a_file_that_is_another_one_at_every_look_ends_the_save(folder):
    f = folder / "main.tex"
    f.write_bytes(b"one\n")
    with pytest.raises(FsError, match="keeps changing"):
        edit.save(Stat("*/main.tex", "1:$RANDOM$RANDOM"), str(f), "two\n", sha(b"one\n"), force=True)
    assert listing(folder) == {"main.tex": b"one\n"}


def test_a_save_stopped_during_the_upload_leaves_nothing(folder):
    f = folder / "main.tex"
    f.write_bytes(b"one\n")
    p = subprocess.Popen(["bash", "-c", edit.SAVE_SH, "_", str(f), sha(b"one\n"), "0", "5"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.stdin.write(b"mi")
    p.stdin.flush()
    time.sleep(0.5)
    p.send_signal(signal.SIGHUP)  # the connection went away
    out, _ = p.communicate(timeout=15)
    assert b"SAVED" not in out and listing(folder) == {"main.tex": b"one\n"}


def test_a_save_without_flock_still_checks(folder, tmp_path):
    """busybox and some clusters have no flock: the version is still looked at after the upload."""
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("bash", "cat", "chgrp", "chmod", "cut", "head", "ln", "mktemp", "mv", "readlink", "rm", "sha256sum",
                 "sleep", "stat", "wc", "cp", "ls", "tail", "hostname"):
        (tools / name).symlink_to(shutil.which(name))

    class Bare(LocalShell):
        def node_argv(self, command, tty=False):
            return ["env", f"PATH={tools}", "bash", "-c", command]
    f = folder / "main.tex"
    f.write_bytes(b"one\n")
    assert edit.save(Bare(), str(f), "two\n", sha(b"one\n"))["saved"]
    assert not edit.save(Bare(), str(f), "three\n", sha(b"one\n"))["saved"]
    assert listing(folder) == {"main.tex": b"two\n"}


def test_a_new_file_keeps_the_usual_mode_and_never_replaces(folder):
    old = os.umask(0o022)
    try:
        assert edit.save(LocalShell(), str(folder / "a.tex"), "a\n", "")["saved"]
        edit.new_file(LocalShell(), str(folder / "b.tex"), "b\n")
    finally:
        os.umask(old)
    assert {stat.S_IMODE(p.stat().st_mode) for p in folder.iterdir()} == {0o644}
    assert {p.stat().st_nlink for p in folder.iterdir()} == {1}
    (folder / "gone.tex").symlink_to("nowhere")
    for taken in ("a.tex", "gone.tex"):
        with pytest.raises(FsError, match="exists"):
            edit.new_file(LocalShell(), str(folder / taken), "x\n")
    assert listing(folder) == {"a.tex": b"a\n", "b.tex": b"b\n"}


@pytest.mark.skipif(getattr(os, "geteuid", int)() == 0, reason="root may write everywhere")
def test_a_file_in_a_folder_you_may_not_write_in(folder):
    """Nothing can be put next to it: it is written itself, once all of the upload is there and the check is done."""
    d = folder / "group"
    d.mkdir()
    f = d / "main.tex"
    f.write_bytes(b"one\n")
    d.chmod(0o555)
    try:
        with pytest.raises(FsError, match="Only part of the file arrived"):
            edit.save(cut(3), str(f), "mine\n", sha(b"one\n"))
        assert f.read_bytes() == b"one\n"
        assert edit.save(LocalShell(), str(f), "mine\n", sha(b"one\n"))["saved"]
        assert not edit.save(LocalShell(), str(f), "late\n", sha(b"one\n"))["saved"]
        assert f.read_bytes() == b"mine\n"
    finally:
        d.chmod(0o755)


def test_both_names_of_a_file_get_the_save(folder):
    f, other = folder / "a.tex", folder / "b.tex"
    f.write_bytes(b"one\n")
    os.link(f, other)
    with pytest.raises(FsError, match="Only part of the file arrived"):
        edit.save(cut(3), str(f), "mine\n", sha(b"one\n"))
    assert edit.save(LocalShell(), str(f), "mine\n", sha(b"one\n"))["saved"]
    assert listing(folder) == {"a.tex": b"mine\n", "b.tex": b"mine\n"} and f.stat().st_nlink == 2
