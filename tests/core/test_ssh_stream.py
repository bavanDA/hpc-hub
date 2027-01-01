"""OpenSSH's login (HPC_HUB_SSH=openssh) gives a stream to a command too, as the closed login does: the desktop's
viewer goes over it straight to VNC's socket file on the node (api/methods/desktop.py)."""

import sys

import pytest

from hpc_hub.core import config, ssh
from tests.core.test_ssh_async import close_with_bytes_unread, read_to_end, sessions_back, stream_both_ways

CAT = "import shutil, sys; shutil.copyfileobj(sys.stdin.buffer, sys.stdout.buffer)"


@pytest.fixture(autouse=True)
def streams_end_by_themselves(monkeypatch):
    """As in test_ssh_async.py: a stream that is only closed after STREAM_ENDS is seen."""
    monkeypatch.setattr(ssh, "STREAM_ENDS", 120)


def test_openssh_gives_a_stream_to_a_command(monkeypatch):
    m = ssh.SshMaster(config.default_clusters()[0], "jdoe", {}, lambda _: None)
    asked = []
    monkeypatch.setattr(m, "argv", lambda command=None, tty=False: asked.append(command) or [sys.executable, "-c", CAT])
    stream_both_ways(m.open_stream("cat"))
    assert asked == ["cat"]


def runs(m, monkeypatch, code: str) -> None:
    monkeypatch.setattr(m, "argv", lambda command=None, tty=False: [sys.executable, "-c", code])


def test_an_openssh_stream_holds_one_of_the_plain_sessions_until_it_ends(monkeypatch):
    m = ssh.SshMaster(config.default_clusters()[0], "jdoe", {}, lambda _: None)
    runs(m, monkeypatch, CAT)
    monkeypatch.setattr(ssh, "STREAM_WAIT", 0.2, raising=False)
    for _ in range(ssh.PLAIN_SESSIONS - 1):
        assert m._plain.acquire(blocking=False)
    try:
        stream = m.open_stream("cat")
        with pytest.raises(ssh.SshError):
            m.open_stream("cat")
        stream_both_ways(stream)
        assert sessions_back(m, 1)
    finally:
        for _ in range(ssh.PLAIN_SESSIONS - 1):
            m._plain.release()


def test_an_openssh_stream_whose_command_says_much_on_stderr_still_ends(monkeypatch):
    m = ssh.SshMaster(config.default_clusters()[0], "jdoe", {}, lambda _: None)
    runs(m, monkeypatch, "import sys; sys.stderr.write('x' * 3000000); sys.stderr.flush(); "
                         "sys.stdout.buffer.write(b'done')")
    assert read_to_end(m.open_stream("talk")) == b"done"


def test_an_openssh_stream_whose_command_hangs_is_closed_after_its_input_ended(monkeypatch):
    m = ssh.SshMaster(config.default_clusters()[0], "jdoe", {}, lambda _: None)
    monkeypatch.setattr(ssh, "STREAM_ENDS", 0.3, raising=False)
    runs(m, monkeypatch, "import time; time.sleep(60)")
    stream = m.open_stream("hangs")
    assert m._plain.acquire(blocking=False)
    m._plain.release()
    stream.close()
    assert sessions_back(m, ssh.PLAIN_SESSIONS) and m._streams.acquire(blocking=False)


def test_an_openssh_stream_that_cant_start_gives_its_session_back(monkeypatch):
    m = ssh.SshMaster(config.default_clusters()[0], "jdoe", {}, lambda _: None)
    monkeypatch.setattr(m, "argv", lambda command=None, tty=False: ["/no/such/program"])
    for _ in range(ssh.PLAIN_SESSIONS + 1):
        with pytest.raises(ssh.SshError, match="No such file|cannot find the file"):
            m.open_stream("cat")
    assert sessions_back(m, ssh.PLAIN_SESSIONS) and m._streams.acquire(blocking=False)


def test_an_openssh_stream_reset_with_bytes_unread_ends_its_quiet_command_at_once(monkeypatch):
    m = ssh.SshMaster(config.default_clusters()[0], "jdoe", {}, lambda _: None)
    runs(m, monkeypatch, "import sys; sys.stdout.buffer.write(b'hello'); sys.stdout.flush(); " + CAT)
    for _ in range(ssh.STREAM_SESSIONS + 1):
        close_with_bytes_unread(m.open_stream("cat"))
        assert sessions_back(m, ssh.PLAIN_SESSIONS)
