"""Stop on a copy between clusters through the laptop (tar | ssh | tar, transfer.copy): feature-test-plan A12 "Stop a
transfer: it must really stop the remote side" (past bug transfer-stop-noop)."""

import subprocess
import threading
import time

import pytest

from hpc_hub.core import stall
from hpc_hub.files import transfer
from tests.helpers import LocalShell, on_linux_cluster


def _run(tmp_path, monkeypatch, source: str):
    """Start a copy whose reading side runs `source`, press Stop after 0.5 s; (seconds until it ended or None,
    its error, the programs it started)."""
    monkeypatch.setattr(stall, "STALL_LIMIT", 4.0)  # a copy that never notices Stop still ends, later
    monkeypatch.setattr(transfer, "pack_command", lambda src, skip=None: source)
    monkeypatch.setattr(transfer, "unpack_command", lambda dest: "cat > /dev/null")  # takes any bytes
    started = []
    real = stall.popen
    monkeypatch.setattr(stall, "popen", lambda argv, **kw: started.append(real(argv, **kw)) or started[-1])
    progress, out = transfer.Progress(), {}

    def copy():
        try:
            transfer.copy(LocalShell(), str(tmp_path), LocalShell(), str(tmp_path / "dest"), progress, total=1)
        except transfer.TransferError as e:
            out["error"] = str(e)
    t = threading.Thread(target=copy, daemon=True)
    t.start()
    time.sleep(0.5)
    began = time.monotonic()
    progress.cancelled.set()
    t.join(10)  # generous: a busy test machine
    took = None if t.is_alive() else time.monotonic() - began
    t.join(15)
    return took, out.get("error"), started


def _ends(p, within: float = 5.0) -> bool:
    """The program has ended, or ends within a few seconds: the receiving side ends once its input closes."""
    try:
        p.wait(within)
        return True
    except subprocess.TimeoutExpired:
        return False


@on_linux_cluster
def test_stop_ends_a_copy_that_is_sending_and_both_sides_stop(tmp_path, monkeypatch):
    """A copy still sending ends at once with "Cancelled", and neither side's program is left running."""
    took, error, started = _run(tmp_path, monkeypatch, "while :; do head -c 4096 /dev/zero; sleep 0.05; done")
    assert took is not None and took < 5 and error == "Cancelled"
    assert len(started) == 2 and all(_ends(p) for p in started)


@on_linux_cluster
@pytest.mark.xfail(strict=True, reason="transfer.copy looks at Stop only when the source sends its next piece; a "
                   "source that is silent (tar on a slow filesystem, a frozen link) keeps the copy running until "
                   "the stall limit (3 minutes) and it then ends as stalled, not cancelled. copy_here has a thread "
                   "for this ('Stop can't wait for its next line'); copy has none")
def test_stop_ends_a_copy_whose_source_is_silent(tmp_path, monkeypatch):
    """The same promise while the source says nothing for a while, as copy_here keeps it for rsync listing a big
    folder (test_copy_here_stops_while_rsync_is_silent)."""
    took, error, started = _run(tmp_path, monkeypatch, "sleep 30")
    try:
        assert took is not None and took < 2 and error == "Cancelled", (took, error)
    finally:
        for p in started:
            stall.kill(p)
