"""OpenSSH's login (HPC_HUB_SSH=openssh) gives a stream to a command too, as the closed login does: the desktop's
viewer goes over it straight to VNC's socket file on the node (api/methods/desktop.py)."""

import sys

import pytest

from hpc_hub.core import config, ssh
from tests.core.test_ssh_async import stream_both_ways

CAT = "import shutil, sys; shutil.copyfileobj(sys.stdin.buffer, sys.stdout.buffer)"


@pytest.mark.xfail(strict=True, reason="OpenSSH's login has no stream to a command")
def test_openssh_gives_a_stream_to_a_command(monkeypatch):
    m = ssh.SshMaster(config.default_clusters()[0], "jdoe", {}, lambda _: None)
    asked = []
    monkeypatch.setattr(m, "argv", lambda command=None, tty=False: asked.append(command) or [sys.executable, "-c", CAT])
    stream_both_ways(m.open_stream("cat"))
    assert asked == ["cat"]
