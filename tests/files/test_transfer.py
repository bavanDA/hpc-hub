import re

import pytest

from hpc_hub.core import noted
from hpc_hub.files import transfer
from tests.helpers import LocalShell, until


def test_copy_folder_between_shells(tmp_path):
    src = tmp_path / "a" / "my data"
    (src / "sub").mkdir(parents=True)
    (src / "sub" / "x.bin").write_bytes(b"0" * 3_000_000)
    (src / "r.txt").write_text("hi")
    dest = tmp_path / "b" / "inbox"
    progress, updates = transfer.Progress(), []
    transfer.copy(LocalShell(), str(src), LocalShell(), str(dest), progress, updates.append)
    assert (dest / "my data" / "sub" / "x.bin").stat().st_size == 3_000_000
    assert (dest / "my data" / "r.txt").read_text() == "hi"
    assert progress.finished and progress.done >= 3_000_000 and progress.total >= 3_000_000
    assert len(updates) > 1


def test_copy_missing_source(tmp_path):
    progress = transfer.Progress()
    with pytest.raises(transfer.TransferError):
        transfer.copy(LocalShell(), str(tmp_path / "nope"), LocalShell(), str(tmp_path / "d"), progress)
    assert progress.error


def test_copy_leaves_out_skipped_subfolders(tmp_path):
    src = tmp_path / "myproj"
    for d in ("baselines/big", "build", "results"):
        (src / d).mkdir(parents=True)
    (src / "baselines" / "big" / "x.bin").write_bytes(b"0" * 2_000_000)
    (src / "results" / "r.txt").write_text("ok")
    (src / "build" / "baselines").mkdir()  # same name deeper down is kept
    sizes = dict(transfer.subfolder_sizes(LocalShell(), str(src)))
    assert sizes["baselines"] >= 2_000_000 and "results" in sizes
    dest = tmp_path / "out"
    transfer.copy(LocalShell(), str(src), LocalShell(), str(dest), transfer.Progress(), skip=["baselines"])
    assert (dest / "myproj" / "results" / "r.txt").read_text() == "ok"
    assert not (dest / "myproj" / "baselines").exists() and (dest / "myproj" / "build" / "baselines").is_dir()


def test_copy_here_into_another_folder_and_again(tmp_path):
    src = tmp_path / "groupA" / "myproj"
    (src / "data").mkdir(parents=True)
    (src / "data" / "x.bin").write_bytes(b"0" * 2_000_000)
    (src / "skipme").mkdir()
    (src / "notes.txt").write_text("hi")
    dest = tmp_path / "groupB"
    progress = transfer.Progress()
    transfer.copy_here(LocalShell(), str(src), str(dest), progress, skip=["skipme"])
    assert (dest / "myproj" / "data" / "x.bin").stat().st_size == 2_000_000
    assert (dest / "myproj" / "notes.txt").read_text() == "hi" and not (dest / "myproj" / "skipme").exists()
    assert progress.finished and progress.done >= 2_000_000
    (src / "notes.txt").write_text("changed")
    with pytest.raises(transfer.TransferError):  # it is there: only over it when that was asked for
        transfer.copy_here(LocalShell(), str(src), str(dest), transfer.Progress())
    assert (dest / "myproj" / "notes.txt").read_text() == "hi"
    transfer.copy_here(LocalShell(), str(src), str(dest), transfer.Progress(), answer="replace")
    assert (dest / "myproj" / "notes.txt").read_text() == "changed"


def test_copy_here_missing_source(tmp_path):
    with pytest.raises(transfer.TransferError):
        transfer.copy_here(LocalShell(), str(tmp_path / "nope"), str(tmp_path / "d"), transfer.Progress(), total=1)


def test_copy_here_stops_while_rsync_is_silent(tmp_path, monkeypatch):
    import threading
    import time
    # a "copy" that prints its process id, then nothing for a long time, like rsync listing a big folder
    monkeypatch.setattr(transfer, "rsync_command",
                        lambda *a, **k: f'{noted.SH}\necho "PID:$(hh_note $$)" && touch {tmp_path}/runs && '
                                        'exec sleep 120')
    progress, out = transfer.Progress(), {}

    def run():
        try:
            transfer.copy_here(LocalShell(), str(tmp_path), str(tmp_path / "d"), progress, total=1)
        except transfer.TransferError as e:
            out["error"] = str(e)
    t = threading.Thread(target=run)
    started = time.monotonic()
    t.start()
    assert until((tmp_path / "runs").exists)
    time.sleep(0.5)  # its number is read
    progress.cancelled.set()
    t.join(40)
    assert not t.is_alive() and time.monotonic() - started < 40 and out["error"] == "Cancelled"  # not the 120 s


def test_stop_still_stops_when_the_cluster_cant_be_asked(tmp_path, monkeypatch):
    """2026-12-06: when asking the cluster to stop rsync failed (the connection broke), the thread watching for Stop
    died before it killed the local ssh: Stop did nothing, and the copy ran on. Now it kills it, and logs why."""
    import subprocess
    import threading
    import time
    monkeypatch.setattr(transfer, "rsync_command",
                        lambda *a, **k: f'{noted.SH}\necho "PID:$(hh_note $$)" && touch {tmp_path}/runs && '
                                        'exec sleep 120')
    lines: list[str] = []

    class Broken(LocalShell):
        log = staticmethod(lines.append)

        def on_login(self, command, timeout=60, fast=None):
            raise subprocess.TimeoutExpired(command, timeout)

    progress, out = transfer.Progress(), {}

    def run():
        try:
            transfer.copy_here(Broken(), str(tmp_path), str(tmp_path / "d"), progress, total=1)
        except transfer.TransferError as e:
            out["error"] = str(e)
    t = threading.Thread(target=run)
    t.start()
    assert until((tmp_path / "runs").exists)
    time.sleep(0.5)  # its number is read
    progress.cancelled.set()
    t.join(40)
    assert not t.is_alive() and "may still go on" in out["error"]  # nobody asked it, so nobody knows
    assert len(lines) == 2 and all(re.match(
        r"files: stopping the copy on the cluster \(ask \d, 0 of 0 done\) failed: TimeoutExpired", x) for x in lines)


# 2026-12-08: a Claude chat copied while it ran failed with "tar: ./<id>: file changed as we read it". GNU tar
# says so with exit 1 and still writes the whole archive: that copy is fine, other failures still fail.
def _tar_then(monkeypatch, code: int, said: str):
    real = transfer.pack_command
    monkeypatch.setattr(transfer, "pack_command", lambda src, skip=None:
                        f"{real(src, skip)}; printf '%s\\n' {said!r} >&2; exit {code}")


def _folder(tmp_path):
    src = tmp_path / "a" / "chat"
    src.mkdir(parents=True)
    (src / "tool.txt").write_text("out")
    return src


def test_a_file_that_changed_while_read_still_copies(tmp_path, monkeypatch):
    src = _folder(tmp_path)
    _tar_then(monkeypatch, 1, "tar: ./chat/tool.txt: file changed as we read it")
    progress = transfer.Progress()
    transfer.copy(LocalShell(), str(src), LocalShell(), str(tmp_path / "b"), progress)
    assert (tmp_path / "b" / "chat" / "tool.txt").read_text() == "out"
    assert progress.finished and not progress.error


@pytest.mark.parametrize("code,said", [
    (1, "tar: ./chat/tool.txt: file shrank by 10 bytes; padding with zeros"),  # its copy has zeros in it
    (1, "tar: ./chat/tool.txt: file changed as we read it\ntar: ./chat/x: Cannot open: Permission denied"),
    (2, "tar: ./chat/tool.txt: file changed as we read it"),  # 2: a fatal error, whatever it says
    (1, ""),
])
def test_other_tar_failures_still_fail(tmp_path, monkeypatch, code, said):
    src = _folder(tmp_path)
    _tar_then(monkeypatch, code, said)
    with pytest.raises(transfer.TransferError):
        transfer.copy(LocalShell(), str(src), LocalShell(), str(tmp_path / "b"), transfer.Progress())
