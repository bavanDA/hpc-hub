"""Persistent Windows SSH keeper (hpc_hub/core/ssh_keeper.py): keeps asyncssh sessions alive across backend restarts,
quick fixes, and full updates so Windows stays connected like Linux's OpenSSH ControlMaster."""

import asyncio
import secrets
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

asyncssh = pytest.importorskip("asyncssh")

from hpc_hub.connect import prompts  # noqa: E402
from hpc_hub.connect import session as session_mod  # noqa: E402
from hpc_hub.connect.session import ClusterSession, State  # noqa: E402
from hpc_hub.core import ssh_async, ssh_keeper  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from tests import fake_sshd  # noqa: E402


def answers(asked: list[str]):
    def ask(prompt: str) -> str | None:
        asked.append(prompt)
        kind = prompts.classify(prompt)
        if kind == prompts.PASSWORD:
            return fake_sshd.PASSWORD
        if kind == prompts.DUO:
            return prompts.duo_reply(prompt, "push")
        return None
    return ask


@pytest.fixture
def keeper(tmp_path, monkeypatch):
    """Run a real KeeperServer on a background thread (sharing fake_sshd's test asyncssh.OPTIONS)."""
    state_path = tmp_path / "ssh-keeper.json"
    token = secrets.token_hex(32)
    monkeypatch.setenv(ssh_keeper.TOKEN_ENV, token)
    monkeypatch.setenv("HPC_HUB_SSH_BRIDGE", token)
    monkeypatch.setattr(ssh_async, "TOKEN", token)
    server = ssh_keeper.KeeperServer(state_path, token, idle_exit=60.0)
    t = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
    t.start()
    deadline = time.monotonic() + 10
    while not ssh_keeper._live_state(state_path) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ssh_keeper._live_state(state_path)
    yield server, state_path
    state = ssh_keeper._live_state(state_path)
    if state:
        ssh_keeper._rpc(state, {"op": "shutdown"}, timeout=5.0)
    t.join(timeout=10)


def test_connection_survives_backend_restart_and_session_adopt(sshd, keeper, monkeypatch):
    """Simulates an update or quick fix: the first master goes away without calling stop(), a new master
    (as in a restarted backend) adopts the live SSH session with no new login or Duo push."""
    _server, state_path = keeper
    cfg = ClusterConfig(id="wulver", name="Wulver", host="127.0.0.1", port=sshd.port)
    asked: list[str] = []
    lines: list[str] = []

    m1 = ssh_keeper.PersistentSshMaster(cfg, "u", {}, lines.append, ask=answers(asked), keeper_state=state_path)
    assert isinstance(m1, ssh_async.AsyncSshMaster)
    m1.start(timeout=30)
    assert m1.alive()
    assert asked == ["Password: ", fake_sshd.DUO]
    assert m1.on_login("echo before-update", fast=False).stdout.strip() == "before-update"

    # Backend restarts: m1 is discarded WITHOUT stop() (unlike Disconnect).
    del m1

    # New backend starts and adopts the still-running SSH session through ClusterSession.adopt().
    monkeypatch.setattr(session_mod, "new_master", lambda c, u, env, log, ask=None: ssh_keeper.PersistentSshMaster(
        c, u, env, log, ask, keeper_state=state_path))
    monkeypatch.setattr(ClusterSession, "_reuse_running_job", lambda self, quiet=False: False)
    monkeypatch.setattr(ClusterSession, "_read_limits", lambda self: None)
    monkeypatch.setattr(ClusterSession, "_wait_for_earlier_request", lambda self: False)

    seen_states, adopt_lines = [], []
    listener = SimpleNamespace(state_changed=lambda s: seen_states.append(s.state),
                               log=lambda s, line: adopt_lines.append(line))
    s = ClusterSession(cfg, None, listener)
    s.adopt("u")
    assert s.state == State.CONNECTED
    assert s.ssh is not None and s.ssh.alive()
    assert any("Picked up running SSH session" in line for line in adopt_lines)
    assert s.ssh.on_login("echo after-update", fast=False).stdout.strip() == "after-update"
    assert len(sshd.duo) == 1  # no second Duo push!

    # Explicit Disconnect stops the kept connection in the keeper.
    s.ssh.stop()
    assert not s.ssh.alive()


def test_keeper_bridge_forward_pty_and_sleep_pace(sshd, keeper, tmp_path):
    server, state_path = keeper
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port)
    m = ssh_keeper.PersistentSshMaster(cfg, "u", {}, lambda _: None, ask=answers([]), keeper_state=state_path)
    m.start(timeout=30)
    try:
        # Bridge argv works directly against the keeper's bridge port
        res = subprocess.run(m.argv("cat; exit 4"), input=b"hello", capture_output=True, timeout=30)
        assert (res.returncode, res.stdout) == (4, b"hello")

        # Port forwarding works
        with socket.create_server(("127.0.0.1", 0)) as echo_srv:
            def echo():
                conn, _ = echo_srv.accept()
                with conn:
                    conn.sendall(conn.recv(64).upper())
            threading.Thread(target=echo, daemon=True).start()
            fwd = m.forward("127.0.0.1", echo_srv.getsockname()[1])
            with socket.create_connection(("127.0.0.1", fwd), timeout=10) as c:
                c.sendall(b"ping")
                assert c.recv(64) == b"PING"

        # PTY terminal channel works
        out, ended, codes = bytearray(), threading.Event(), []
        ch = m.open_channel("tmux attach -t x", 90, 25, out.extend, lambda c: (codes.append(c), ended.set()))
        deadline = time.monotonic() + 10
        while b"pty xterm-256color 90x25" not in out and time.monotonic() < deadline:
            time.sleep(0.02)
        assert b"pty xterm-256color 90x25" in out
        ch.resize(110, 35)
        deadline = time.monotonic() + 10
        while b"size 110x35" not in out and time.monotonic() < deadline:
            time.sleep(0.02)
        assert b"size 110x35" in out
        ch.write("exit\n")
        assert ended.wait(10) and codes == [3]

        # set_sleeping forwards keepalive pause/resume to the keeper's master
        kept = server.masters["t"]
        ssh_async.set_sleeping(True)
        time.sleep(0.05)
        assert kept._conn._keepalive_interval == 0
        ssh_async.set_sleeping(False)
        time.sleep(0.05)
        assert kept._conn._keepalive_interval == ssh_async.NEAR[0]
    finally:
        ssh_async.set_sleeping(False)
        m.stop()


def test_lasting_exe_copies_outside_windows_install_dir(tmp_path, monkeypatch):
    inst = tmp_path / "HPC Hub"
    inst.mkdir()
    exe = inst / "hpc-hub-backend.exe"
    exe.write_bytes(b"fake-backend-v1")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ssh_keeper, "WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    ssh_keeper._made.clear()
    copied = ssh_keeper.lasting_exe(exe)
    assert inst not in copied.parents
    assert copied.read_bytes() == b"fake-backend-v1"
    assert copied.parent.parent == tmp_path / "local.hpchub.HpcHub" / "ssh"
