"""A sign-in left by an app that quit holds openconnect's browser port: the next one ends it first, and only it."""

import subprocess
import sys
import threading
import time

import pytest

from hpc_hub.connect import vpn
from hpc_hub.core.paths import runtime_dir

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no sign-in window of HPC Hub's on Windows")


@pytest.fixture
def waiting(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    ps = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "openconnect", "--authenticate",
                            "--external-browser", "/x/bin/hpc-hub-sso"], start_new_session=True) for _ in range(2)]
    yield ps
    for p in ps:
        p.kill()
        p.wait()


def test_only_the_sign_in_that_was_noted_is_ended(waiting):
    ours, other = waiting
    note = vpn._note_sign_in(ours.pid)
    vpn.end_stale_sign_ins()
    assert ours.wait(timeout=5) != 0 and other.poll() is None and not note.exists()


def test_a_noted_number_used_again_is_left_alone(waiting):
    note = vpn._note_sign_in(waiting[0].pid)
    note.write_text(note.read_text() + "1")
    vpn.end_stale_sign_ins()
    time.sleep(0.5)
    assert waiting[0].poll() is None and not note.exists()


def test_a_sign_in_is_noted_while_it_waits(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    stop, notes = threading.Event(), []

    def look():
        for _ in range(100):
            if seen := list(runtime_dir().glob(f"{vpn.SIGN_IN}*")):
                notes.extend(p.read_text() for p in seen)
                break
            time.sleep(0.05)
        stop.set()
    threading.Thread(target=look, daemon=True).start()
    with pytest.raises(vpn.VpnError):
        vpn.run_interactive([sys.executable, "-c", "import time; time.sleep(60)"], lambda q: None, print,
                            cancelled=stop.is_set, with_window=True)
    assert len(notes) == 1 and notes[0] and not list(runtime_dir().glob(f"{vpn.SIGN_IN}*"))
