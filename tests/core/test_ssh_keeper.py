"""The SSH keeper (hpc_hub/core/ssh_keeper.py) of every desktop: keeps asyncssh sessions alive across backend restarts,
quick fixes, and full updates, as Linux's and macOS's OpenSSH ControlMaster did before the closed login."""

import asyncio
import errno
import io
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

asyncssh = pytest.importorskip("asyncssh")

from hpc_hub.connect import prompts  # noqa: E402
from hpc_hub.connect import session as session_mod  # noqa: E402
from hpc_hub.connect.session import ClusterSession, State  # noqa: E402
from hpc_hub.core import credentials, loopback, ssh, ssh_async, ssh_bridge, ssh_keeper  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from tests import fake_sshd  # noqa: E402
from tests.helpers import until  # noqa: E402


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


@pytest.fixture(autouse=True)
def _restore_bridge_env(monkeypatch):
    """Keep bridge env/token isolated per test so later asyncssh tests see their own token."""
    prev_env = os.environ.get(ssh_bridge.TOKEN_ENV)
    monkeypatch.setattr(ssh_async, "TOKEN", ssh_async.TOKEN)
    monkeypatch.setattr(ssh_bridge, "_tokens", {})
    yield
    if prev_env is None:
        os.environ.pop(ssh_bridge.TOKEN_ENV, None)
    else:
        os.environ[ssh_bridge.TOKEN_ENV] = prev_env


@pytest.fixture
def keeper(tmp_path, monkeypatch):
    """Run a real KeeperServer on a background thread (sharing fake_sshd's test asyncssh.OPTIONS)."""
    state_path = tmp_path / "ssh-keeper.json"
    token = secrets.token_hex(32)
    bridge_token = secrets.token_hex(32)
    monkeypatch.delenv(ssh_keeper.TOKEN_ENV, raising=False)
    monkeypatch.delenv(ssh_bridge.TOKEN_ENV, raising=False)
    monkeypatch.setattr(ssh_keeper, "_tokens", {})
    server = ssh_keeper.KeeperServer(state_path, token, bridge_token=bridge_token, idle_exit=60.0)
    t = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
    t.start()
    deadline = time.monotonic() + 30
    while not ssh_keeper._live_state(state_path) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ssh_keeper._live_state(state_path)
    yield server, state_path
    state = ssh_keeper._live_state(state_path)
    if state:
        ssh_keeper._rpc(state, {"op": "shutdown"}, timeout=30.0)
    t.join(timeout=30)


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

    # Backend restarts: m1 is discarded WITHOUT stop() (unlike Disconnect), and in-memory token cache is empty
    # (the new backend must load the keeper token from the OS keyring, never from ssh-keeper.json).
    del m1
    ssh_keeper._tokens.clear()
    monkeypatch.delenv(ssh_bridge.TOKEN_ENV, raising=False)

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
        argv = m.argv("cat; exit 4")
        res = subprocess.run(argv, input=b"hello", capture_output=True, timeout=30, env=ssh_bridge.env_for(argv))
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
        deadline = time.monotonic() + 30
        while b"pty xterm-256color 90x25" not in out and time.monotonic() < deadline:
            time.sleep(0.02)
        assert b"pty xterm-256color 90x25" in out
        ch.resize(110, 35)
        deadline = time.monotonic() + 30
        while b"size 110x35" not in out and time.monotonic() < deadline:
            time.sleep(0.02)
        assert b"size 110x35" in out
        ch.write("exit\n")
        assert ended.wait(30) and codes == [3]

        # set_sleeping forwards keepalive pause/resume to the keeper's master
        kept = server.masters["t"]
        ssh_async.set_sleeping(True)
        assert until(lambda: kept._conn._keepalive_interval == 0)
        ssh_async.set_sleeping(False)
        assert until(lambda: kept._conn._keepalive_interval == ssh_async.NEAR[0])
    finally:
        ssh_async.set_sleeping(False)
        m.stop()


def _ask_keeper(state_path: Path, **req) -> socket.socket:
    state = ssh_keeper._live_state(state_path)
    s = socket.create_connection(("127.0.0.1", state["port"]), timeout=20)
    s.sendall(json.dumps({"token": state["token"], **req}).encode() + b"\n")
    return s


@pytest.mark.parametrize("what", ["the terminal ends", "no such login"])
def test_a_terminals_last_words_arrive_while_someone_types(sshd, keeper, what):
    """The connection isn't reset: on Windows that drops what the app had not read yet."""
    from tests.core.test_ssh_async import _rest, _sends_on
    _, state_path = keeper
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port)
    m = ssh_keeper.PersistentSshMaster(cfg, "u", {}, lambda _: None, ask=answers([]), keeper_state=state_path)
    m.start(timeout=30)
    try:
        cluster = "t" if what == "the terminal ends" else "other"
        with _ask_keeper(state_path, op="pty", cluster=cluster, command="tmux attach -t x", cols=90, rows=25) as s:
            got = s.recv(1)
            if cluster == "t":
                while b"pty xterm-256color 90x25" not in got:
                    got += s.recv(65536)
                s.sendall(ssh_bridge.frame(b"i", b"exit\n"))
            time.sleep(0.5)
            assert _sends_on(s), "the keeper reset the connection"
            got += _rest(s)
        assert got.endswith(ssh_bridge.frame(b"x", b"3")) if cluster == "t" else b'"error"' in got, got
    finally:
        m.stop()


def test_a_sign_in_that_failed_is_answered_and_ended_without_an_error(keeper, monkeypatch):
    """The keeper listens for the app's answers during a sign-in, and has only just stopped when it ends the
    connection: two readers at once are an error, and the connection was then reset."""
    from tests.core.test_ssh_async import _rest
    _, state_path = keeper
    said: list[str] = []
    monkeypatch.setattr(ssh_keeper.applog, "note", said.append)

    def no(*_a, **_k):
        raise ssh.SshError("nobody there")
    monkeypatch.setattr(ssh_async.AsyncSshMaster, "start", no)
    with _ask_keeper(state_path, op="connect", cluster="t", host="127.0.0.1", port=1, username="u") as s:
        s.settimeout(60)
        got = _rest(s)  # an error is noted before the connection ends
    assert b"nobody there" in got and not [x for x in said if "request failed" in x], (got, said)


def test_a_program_without_the_keepers_token_gets_nothing_and_isnt_waited_for(keeper, monkeypatch):
    monkeypatch.setattr(ssh_async, "LAST_WORDS_S", 120)
    from tests.core.test_ssh_async import _rest, _sends_on
    _, state_path = keeper
    began = time.monotonic()
    with _ask_keeper(state_path, token="x" * 64, op="ping") as s:
        try:
            got = _rest(s)
        except ConnectionError:  # closed with its request unread
            got = b""
        assert got == b"" and time.monotonic() - began < 40
        assert until(lambda: not _sends_on(s), 40)  # closed, not only its sending side


def test_the_keeper_gives_a_stream_to_a_command(sshd, keeper):
    from tests.core.test_ssh_async import stream_both_ways
    _, state_path = keeper
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port)
    m = ssh_keeper.PersistentSshMaster(cfg, "u", {}, lambda _: None, ask=answers([]), keeper_state=state_path)
    m.start(timeout=30)
    try:
        stream_both_ways(m.open_stream("cat"))
        stream_both_ways(m.open_stream("cat"))  # one per viewer
    finally:
        m.stop()


def test_the_keeper_ends_a_quiet_command_whose_client_was_reset(sshd, keeper):
    """The app ended, or its viewer lagged behind and went: the keeper lives on, so what the stream held must come
    back though its command says nothing more."""
    from tests.core.test_ssh_async import close_with_bytes_unread, sessions_back
    server, state_path = keeper
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port)
    m = ssh_keeper.PersistentSshMaster(cfg, "u", {}, lambda _: None, ask=answers([]), keeper_state=state_path)
    m.start(timeout=30)
    try:
        for _ in range(ssh.STREAM_SESSIONS + 1):
            close_with_bytes_unread(m.open_stream("echo hello; cat"))
            assert sessions_back(server.masters["t"], ssh.PLAIN_SESSIONS)
    finally:
        m.stop()


def test_the_keeper_closes_a_stream_it_could_not_hand_over(sshd, keeper, monkeypatch):
    server, state_path = keeper
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port)
    m = ssh_keeper.PersistentSshMaster(cfg, "u", {}, lambda _: None, ask=answers([]), keeper_state=state_path)
    m.start(timeout=30)
    try:
        mine, theirs = socket.socketpair()
        monkeypatch.setattr(server.masters["t"], "open_stream", lambda command: theirs)
        real, failed = server._send_json, []

        async def failing(writer, obj):
            if obj == {"ok": True} and not failed:  # the stream's answer; the ones after it go through
                failed.append(1)
                raise ConnectionResetError("the client went away")
            return await real(writer, obj)
        monkeypatch.setattr(server, "_send_json", failing)
        with pytest.raises(ssh_keeper.SshError):
            m.open_stream("cat")
        with mine:
            mine.settimeout(10)
            assert mine.recv(1) == b"", "the keeper closed its end of the stream"
    finally:
        m.stop()


def test_lasting_exe_copies_outside_windows_install_dir(tmp_path, monkeypatch):
    inst = tmp_path / "HPC Hub"
    inst.mkdir()
    exe = inst / "hpc-hub-backend.exe"
    exe.write_bytes(b"fake-backend-v1")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ssh_keeper, "WINDOWS", True)
    monkeypatch.setattr(ssh_keeper, "MAC", False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    copied = ssh_keeper.lasting_exe(exe)
    assert inst not in copied.parents
    assert copied.read_bytes() == b"fake-backend-v1"
    assert copied.parent.parent == tmp_path / "local.hpchub.HpcHub" / "ssh"


@pytest.mark.skipif(sys.platform == "win32", reason="owners and modes: macOS and Linux")
def test_lasting_exe_copies_outside_the_app_on_linux_and_not_on_macos(tmp_path, monkeypatch):
    """The keeper runs on Linux and macOS too (the closed login). On Linux its copy lives outside the app, whose
    AppImage unmounts when it quits; on macOS it runs from the app, whose Keychain entries are its own."""
    app = tmp_path / "HPC Hub.app" / "Contents" / "MacOS"
    app.mkdir(parents=True)
    exe = app / "hpc-hub-backend"
    exe.write_bytes(b"fake-backend-v1")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ssh_keeper, "WINDOWS", False)
    monkeypatch.setattr(ssh_keeper, "MAC", False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    copied = ssh_keeper.lasting_exe(exe)
    assert app not in copied.parents and copied.read_bytes() == b"fake-backend-v1"
    assert copied.parent.parent == tmp_path / "data" / "hpc-hub" / "ssh"
    monkeypatch.setattr(ssh_keeper, "MAC", True)
    assert ssh_keeper.lasting_exe(exe) == exe


@pytest.mark.skipif(sys.platform == "win32", reason="owners and modes: macOS and Linux")
def test_a_lasting_copy_that_changed_or_isnt_only_yours_is_made_again(tmp_path, monkeypatch):
    """The keeper runs whatever is in its copy, and holds your logins: a copy changed since it was made, swapped for a
    link, or that others may write to is made again from the app before a keeper starts from it."""
    app = tmp_path / "app"
    app.mkdir()
    exe = app / "hpc-hub-backend"
    exe.write_bytes(b"fake-backend-v1")
    exe.chmod(0o775)  # the app's own mode isn't the copy's
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ssh_keeper, "WINDOWS", False)
    monkeypatch.setattr(ssh_keeper, "MAC", False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    copied = ssh_keeper.lasting_exe(exe)
    mode = lambda p: p.stat().st_mode & 0o777  # noqa: E731
    for folder in (tmp_path / "data" / "hpc-hub", copied.parent.parent, copied.parent):
        assert mode(folder) == 0o700, folder
    assert mode(copied) == 0o700

    copied.write_bytes(b"something else")  # changed since: same tag, other bytes
    assert ssh_keeper.lasting_exe(exe) == copied and copied.read_bytes() == b"fake-backend-v1"

    copied.chmod(0o722)  # others may write to it
    assert ssh_keeper.lasting_exe(exe) == copied and mode(copied) == 0o700
    copied.parent.chmod(0o777)
    assert ssh_keeper.lasting_exe(exe) == copied and mode(copied.parent) == 0o700

    elsewhere = tmp_path / "evil"
    elsewhere.write_bytes(b"fake-backend-v1")  # the right bytes, through a link anyone could point elsewhere
    copied.unlink()
    copied.symlink_to(elsewhere)
    assert ssh_keeper.lasting_exe(exe) == copied and not copied.is_symlink()
    assert copied.read_bytes() == b"fake-backend-v1"


@pytest.mark.skipif(sys.platform == "win32", reason="owners and modes: macOS and Linux")
def test_a_lasting_copy_under_a_folder_others_may_change_is_not_used(tmp_path, monkeypatch):
    app = tmp_path / "app"
    app.mkdir()
    exe = app / "hpc-hub-backend"
    exe.write_bytes(b"fake-backend-v1")
    data = tmp_path / "data"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(ssh_keeper, "WINDOWS", False)
    monkeypatch.setattr(ssh_keeper, "MAC", False)
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    copied = ssh_keeper.lasting_exe(exe)
    assert copied != exe
    mode = lambda p: p.stat().st_mode & 0o7777  # noqa: E731

    (data / "hpc-hub").chmod(0o777)  # HPC Hub's own folder: the copy is made again, in a folder only yours
    assert ssh_keeper.lasting_exe(exe) == copied and mode(data / "hpc-hub") == 0o700

    data.chmod(0o777)  # a folder of yours above it that anyone may change: no copy there is used, the app's own is
    try:
        assert ssh_keeper.lasting_exe(exe) == exe
        data.chmod(0o1777)  # sticky (as /tmp): others can't rename what is yours in it
        assert ssh_keeper.lasting_exe(exe) == copied
    finally:
        data.chmod(0o700)


def test_keeper_state_file_and_env_never_leak_keeper_token(keeper):
    """ssh-keeper.json holds zero tokens; keeper_token never enters os.environ; bridge_token cannot call keeper RPC."""
    server, state_path = keeper
    raw_text = state_path.read_text(encoding="utf-8")
    on_disk = json.loads(raw_text)
    assert "token" not in on_disk
    assert "bridge_token" not in on_disk
    assert server.token not in raw_text
    assert server.bridge_token not in raw_text

    # Neither token is placed in os.environ; the bridge token is strictly separate.
    assert ssh_keeper.TOKEN_ENV not in os.environ
    assert ssh_bridge.TOKEN_ENV not in os.environ
    assert server.bridge_token != server.token

    # Calling the keeper control RPC with bridge_token (or a bad token) is rejected.
    for bad in (server.bridge_token, "wrong-token", ""):
        with pytest.raises(OSError):
            ssh_keeper._rpc({"port": on_disk["port"], "token": bad}, {"op": "ping"}, timeout=30.0)

    # clean_env() strips both secret env vars from non-bridge child processes while keeping normal vars.
    cleaned = ssh_bridge.clean_env({
        "PATH": "/usr/bin",
        ssh_bridge.TOKEN_ENV: server.bridge_token,
        ssh_keeper.TOKEN_ENV: server.token,
    })
    assert cleaned == {"PATH": "/usr/bin"}


def test_a_keeper_token_that_isnt_ascii_is_refused_and_the_keeper_goes_on(keeper):
    server, state_path = keeper
    port = json.loads(state_path.read_text(encoding="utf-8"))["port"]
    for bad in ("é" * 64, "😀"):
        with pytest.raises(OSError):
            ssh_keeper._rpc({"port": port, "token": bad}, {"op": "ping"}, timeout=30.0)
        line = json.dumps({"token": bad, "op": "ping"}, ensure_ascii=False).encode() + b"\n"
        with socket.create_connection(("127.0.0.1", port), timeout=30) as raw:
            raw.sendall(line)
            raw.settimeout(5)
            assert raw.recv(100) == b""
    assert ssh_keeper._rpc({"port": port, "token": server.token}, {"op": "ping"}, timeout=30.0)["ok"]


def test_the_keeper_checks_the_token_before_reading_a_long_request(keeper):
    server, state_path = keeper
    port = json.loads(state_path.read_text(encoding="utf-8"))["port"]
    for line in (b"{" + b" " * (ssh_async.AUTH_LIMIT + 10),
                 json.dumps({"token": "0" * 64, "op": "cmd", "command": "x" * (1 << 20)}).encode() + b"\n",
                 json.dumps({"op": "ping", "token": server.token}).encode() + b"\n"):
        with socket.create_connection(("127.0.0.1", port), timeout=30) as raw:
            raw.settimeout(8)  # sooner than after the 10 s in which it waits for the end of a line
            try:
                raw.sendall(line)
                assert raw.recv(100) == b""
            except (ConnectionResetError, BrokenPipeError):  # quiet: hung up on with bytes unread, which is the point
                pass
    assert ssh_keeper._rpc({"port": port, "token": server.token}, {"op": "ping"}, timeout=30.0)["ok"]


def test_single_keeper_lock_prevents_duplicate_keepers(keeper):
    """While a keeper holds ssh-keeper.lock, a second keeper exits immediately without overwriting ssh-keeper.json."""
    first, state_path = keeper
    before = json.loads(state_path.read_text(encoding="utf-8"))
    second = ssh_keeper.KeeperServer(state_path, secrets.token_hex(32), idle_exit=60.0, lock_wait=0.05)
    asyncio.run(second.serve())
    after = json.loads(state_path.read_text(encoding="utf-8"))
    assert after == before
    assert ssh_keeper._live_state(state_path)["token"] == first.token


def test_live_state_retries_transient_ping_timeout_without_orphaning(keeper, monkeypatch):
    """One transient ping timeout (e.g. post-wake pause) retries instead of abandoning the live keeper."""
    _server, state_path = keeper
    real_rpc = ssh_keeper._rpc
    calls = 0

    def flaky_rpc(state, req, timeout=15.0):
        nonlocal calls
        calls += 1
        if calls == 1 and req.get("op") == "ping":
            raise TimeoutError("transient wake pause")
        return real_rpc(state, req, timeout=timeout)

    monkeypatch.setattr(ssh_keeper, "_rpc", flaky_rpc)
    live = ssh_keeper._live_state(state_path)
    assert live is not None
    assert calls == 2


def test_outdated_idle_keeper_shuts_down_immediately_on_sync(tmp_path, monkeypatch):
    """After an update or quick fix, an idle outdated keeper exits immediately (not after 2 minutes)."""
    state_path = tmp_path / "ssh-keeper.json"
    monkeypatch.setattr(ssh_keeper, "_tokens", {})
    server = ssh_keeper.KeeperServer(state_path, secrets.token_hex(32), idle_exit=120.0, tag="0.2.10")
    t = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
    t.start()
    deadline = time.monotonic() + 30
    while not ssh_keeper._live_state(state_path) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ssh_keeper._live_state(state_path)["tag"] == "0.2.10"

    # Quick fix arrives: sync_keeper stops the idle keeper right away.
    monkeypatch.setenv("HPC_HUB_SSH_KEEPER_TAG", "0.2.10+qf1")
    t0 = time.monotonic()
    ssh_keeper.sync_keeper(state_path)
    t.join(timeout=40)
    assert not t.is_alive()
    assert time.monotonic() - t0 < 40
    assert not state_path.exists()
    assert credentials.load(ssh_keeper.KEYRING_CLUSTER, ssh_keeper.KEYRING_KIND) is None


def test_outdated_busy_keeper_keeps_login_then_exits_immediately_on_disconnect(sshd, tmp_path, monkeypatch):
    """An outdated keeper with an active SSH login stays up (no second Duo push), drains, and exits the instant
    the last cluster disconnects (0 s wait, not 2 minutes)."""
    state_path = tmp_path / "ssh-keeper.json"
    monkeypatch.setattr(ssh_keeper, "_tokens", {})
    monkeypatch.setenv("HPC_HUB_SSH_KEEPER_TAG", "0.2.10")
    server = ssh_keeper.KeeperServer(state_path, secrets.token_hex(32), idle_exit=120.0, tag="0.2.10")
    t = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
    t.start()
    deadline = time.monotonic() + 30
    while not ssh_keeper._live_state(state_path) and time.monotonic() < deadline:
        time.sleep(0.02)

    cfg = ClusterConfig(id="wulver", name="Wulver", host="127.0.0.1", port=sshd.port)
    m = ssh_keeper.PersistentSshMaster(cfg, "u", {}, lambda _: None, ask=answers([]), keeper_state=state_path)
    m.start(timeout=30)
    assert m.alive() and len(sshd.duo) == 1

    # Update / quick fix arrives while logged in: keep the session (no Duo!), mark keeper draining.
    monkeypatch.setenv("HPC_HUB_SSH_KEEPER_TAG", "0.2.10+qf2")
    ssh_keeper.sync_keeper(state_path)
    assert server.draining is True
    assert m.alive() and len(sshd.duo) == 1
    assert m.on_login("echo still-connected", fast=False).stdout.strip() == "still-connected"

    # Disconnecting the last cluster exits the draining keeper immediately (no 2-minute idle wait).
    t0 = time.monotonic()
    m.stop()
    t.join(timeout=40)
    assert not t.is_alive()
    assert time.monotonic() - t0 < 40
    assert not state_path.exists()


def test_ensure_keeper_subprocess_replaces_outdated_keeper_without_piling_up(tmp_path, monkeypatch):
    """Spawning a real keeper subprocess hands tokens over stdin (never env/file), and an update cleanly stops the
    old keeper process before starting the new one so old keepers never pile up."""
    state_path = tmp_path / "ssh-keeper.json"
    monkeypatch.setattr(ssh_keeper, "_tokens", {})
    monkeypatch.setenv("HPC_HUB_SSH_KEEPER_IDLE", "60")
    monkeypatch.setenv("HPC_HUB_SSH_KEEPER_TAG", "build-1")
    # the keepers started here keep their token in a keyring of their own, never the real one (tests/keeper_child.py)
    keyring_log = tmp_path / "keyring.log"
    monkeypatch.setattr(ssh_keeper, "CHILD", "tests.keeper_child")
    monkeypatch.setenv("HPC_HUB_TEST_KEYRING_LOG", str(keyring_log))
    monkeypatch.chdir(Path(__file__).resolve().parents[2])
    first = ssh_keeper.ensure_keeper(state_path, wait=15.0)
    try:
        assert "store" in keyring_log.read_text(encoding="utf-8").split()
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        assert "token" not in raw and "bridge_token" not in raw
        assert first["tag"] == "build-1"
        old_pid, old_since = first["pid"], first.get("since", "")

        # Update arrives while idle: ensure_keeper stops build-1 and starts build-2.
        monkeypatch.setenv("HPC_HUB_SSH_KEEPER_TAG", "build-2")
        second = ssh_keeper.ensure_keeper(state_path, wait=15.0)
        assert second["tag"] == "build-2"
        assert second["pid"] != old_pid
        if old_since:
            assert ssh_keeper._started(old_pid) != old_since
    finally:
        if live := ssh_keeper._live_state(state_path):
            ssh_keeper._stop_existing_keeper(state_path, live, wait=5.0)


def test_code_tag_tracks_version_and_quickfix_number(monkeypatch):
    monkeypatch.delenv("HPC_HUB_SSH_KEEPER_TAG", raising=False)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setenv("HPC_HUB_APP_VERSION", "0.2.10")
    monkeypatch.delenv("HPC_HUB_QUICKFIX_NUMBER", raising=False)
    base = ssh_keeper.code_tag()
    assert base == "0.2.10"

    monkeypatch.setenv("HPC_HUB_QUICKFIX_NUMBER", "7")
    assert ssh_keeper.code_tag() == "0.2.10+qf7"
    assert ssh_keeper.code_tag() != base


def _serve(server):
    t = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
    t.start()
    deadline = time.monotonic() + 30
    while not ssh_keeper._live_state(server.path) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ssh_keeper._live_state(server.path)
    return t


def slow(ask, seconds: float):
    """A person who takes a while to type the password (and approve Duo)."""
    def answer(prompt: str) -> str | None:
        if prompts.classify(prompt) == prompts.PASSWORD:
            time.sleep(seconds)
        return ask(prompt)
    return answer


def test_a_slow_sign_in_keeps_a_fresh_keeper_up(sshd, tmp_path, monkeypatch):
    """2026-12-17 review: the keeper quit after 15 s with no login kept, counting a sign-in still waiting for the
    password or Duo as nothing: the sign-in failed and the approved Duo push was lost."""
    monkeypatch.setattr(ssh_keeper, "_tokens", {})
    server = ssh_keeper.KeeperServer(tmp_path / "ssh-keeper.json", secrets.token_hex(32), idle_exit=120.0)
    t = _serve(server)
    typed = slow(answers([]), 7.0)  # longer than the keeper's step of 5 s between two looks

    def ask(prompt):
        server.idle_exit = 0.5  # only now: a slow computer took longer than that until the keeper was seen at all
        return typed(prompt)
    cfg = ClusterConfig(id="wulver", name="Wulver", host="127.0.0.1", port=sshd.port)
    m = ssh_keeper.PersistentSshMaster(cfg, "u", {}, lambda _: None, ask=ask, keeper_state=server.path)
    try:
        m.start(timeout=30)
        assert m.alive() and t.is_alive()
    finally:
        m.stop()
        t.join(timeout=30)


def test_a_draining_keeper_waits_for_a_sign_in_in_progress(sshd, tmp_path, monkeypatch):
    """An outdated keeper ends when its last login does, but not in the middle of the next one's sign-in."""
    monkeypatch.setattr(ssh_keeper, "_tokens", {})
    server = ssh_keeper.KeeperServer(tmp_path / "ssh-keeper.json", secrets.token_hex(32), idle_exit=120.0)
    t = _serve(server)
    one = ssh_keeper.PersistentSshMaster(ClusterConfig(id="a", name="A", host="127.0.0.1", port=sshd.port), "u", {},
                                         lambda _: None, ask=answers([]), keeper_state=server.path)
    one.start(timeout=30)
    server.draining = True
    asked, typed = threading.Event(), slow(answers([]), 2.0)
    two = ssh_keeper.PersistentSshMaster(ClusterConfig(id="b", name="B", host="127.0.0.1", port=sshd.port), "u", {},
                                         lambda _: None, ask=lambda prompt: (asked.set(), typed(prompt))[1],
                                         keeper_state=server.path)
    errors: list[Exception] = []

    def sign_in():
        try:
            two.start(timeout=30)
        except Exception as e:  # noqa: BLE001 - the test says which
            errors.append(e)
    signing = threading.Thread(target=sign_in)
    signing.start()
    assert asked.wait(30)  # B is waiting for its password now
    one.stop()  # the last finished login goes
    signing.join(30)
    try:
        assert not errors and two.alive()
    finally:
        two.stop()
        t.join(timeout=30)
    assert not t.is_alive()  # then it ends


def test_a_request_longer_than_64_kib_reaches_the_cluster(sshd, keeper):
    """Setting up an AI agent sends about 73 KB in one request (agents/notes.py prepare); asyncio's default limit of
    64 KiB a line closed the connection, so the agent's tools never got installed on Windows."""
    _server, state_path = keeper
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port)
    m = ssh_keeper.PersistentSshMaster(cfg, "u", {}, lambda _: None, ask=answers([]), keeper_state=state_path)
    m.start(timeout=30)
    try:
        # to the keeper, then over its SSH connection: no local program in between, whatever the length
        long = ": " + "x" * 100_000 + "; echo through"
        res = m.on_login(long, fast=False)
        assert res.stdout.strip() == "through", (res.returncode, res.stderr[-800:])
        # the bridge's request line: its command is a local program's argument, which Windows stops at 32,767
        # characters, so the line grows through JSON's 6-byte escape of each non-ASCII letter instead
        wide = ": " + "\u00e9" * 12_000 + "; echo through"
        assert len(json.dumps({"args": [wide]})) > 64 * 1024 and len(wide) < 32_767 // 2
        argv = m.argv(wide)
        res = subprocess.run(argv, capture_output=True, timeout=30, env=ssh_bridge.env_for(argv))
        assert (res.returncode, res.stdout.strip()) == (0, b"through"), res.stderr[-800:]
    finally:
        m.stop()


def test_the_bridge_token_reaches_the_bridge_only(sshd, keeper):
    """2026-12-17 review: the bridge's token was in the backend's environment, so every program HPC Hub started
    (an editor, a browser, an AI agent's tools) could use it to run commands on the cluster."""
    server, state_path = keeper
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port)
    m = ssh_keeper.PersistentSshMaster(cfg, "u", {}, lambda _: None, ask=answers([]), keeper_state=state_path)
    m.start(timeout=30)
    try:
        assert m.alive()
        assert ssh_bridge.TOKEN_ENV not in os.environ
        seen = subprocess.run([sys.executable, "-c", f"import os; print(os.environ.get({ssh_bridge.TOKEN_ENV!r}, ''))"],
                              capture_output=True, text=True, timeout=30)
        assert seen.stdout.strip() == ""
        argv = m.argv("echo hi")
        given = ssh_bridge.env_for(argv)[ssh_bridge.TOKEN_ENV]  # one of its own, made with the bridge's
        assert given and server.bridge_token not in given and ssh_bridge.OneTime(server.bridge_token)(given.encode())
        assert ssh_bridge.TOKEN_ENV not in ssh_bridge.env_for([sys.executable, "-c", "pass"])
        res = subprocess.run(argv, capture_output=True, timeout=30, env=ssh_bridge.env_for(argv))
        assert res.stdout.strip() == b"hi"
        refused = subprocess.run(argv, capture_output=True, timeout=30)  # a program without the token
        assert refused.returncode != 0 and b"hi" not in refused.stdout
    finally:
        m.stop()


def test_a_restarted_backend_finds_the_keeper_with_a_stale_cached_token(keeper, monkeypatch):
    """The token kept in memory is by state file now (a one-file build's launcher pid isn't the keeper's), so an
    old one can be left there: the keyring's then, and the running keeper is never taken for dead."""
    server, state_path = keeper
    ssh_keeper._remember_token(state_path, 1, "stale" * 8)
    live = ssh_keeper._live_state(state_path)
    assert live is not None and live["token"] == server.token


@pytest.mark.parametrize("bad", [b"[1]\n", b'"answer"\n', b"7\n", b"null\n"])
def test_a_line_that_isnt_an_object_ends_the_sign_in_at_once(sshd, keeper, bad):
    _server, state_path = keeper
    state = ssh_keeper._live_state(state_path)
    req = {"token": state["token"], "op": "connect", "cluster": "t", "host": "127.0.0.1", "port": sshd.port,
           "username": "u", "timeout": 60}
    with socket.create_connection(("127.0.0.1", state["port"]), timeout=20) as sock:
        sock.sendall((json.dumps(req) + "\n").encode())
        lines = sock.makefile("rb")
        asked = 0
        while True:
            msg = json.loads(lines.readline())
            if "ask" in msg:
                asked += 1
                sock.sendall(bad)
            elif "error" in msg or msg.get("ok"):
                break
    assert asked == 1 and "error" in msg, msg


def _on_a_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def test_the_keeper_looks_its_caller_up_off_its_event_loop(keeper, monkeypatch):
    """Looking a connection's owner up can take seconds (lsof on macOS): it runs beside the keeper's event loop, so
    the other connections it serves go on meanwhile."""
    server, state_path = keeper
    port = json.loads(state_path.read_text(encoding="utf-8"))["port"]
    seen = []
    monkeypatch.setattr(loopback, "owners", lambda ends: seen.append(_on_a_loop()) or [loopback.me()] * len(ends))
    assert ssh_keeper._rpc({"port": port, "token": server.token}, {"op": "ping"}, timeout=30.0)["ok"]
    assert seen == [False]


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="user ids")
def test_a_folder_above_owned_by_another_user_is_refused_and_the_log_says_why(tmp_path, monkeypatch):
    """A folder's owner can rename what is in it whatever its mode, so a folder above the copies owned by another
    user (not root) is refused even when no one else may write to it; the log names that user and says so."""
    from hpc_hub.core import paths
    folder = tmp_path / "mine"
    folder.mkdir(mode=0o700)
    me = os.getuid()
    assert paths.safe_above(folder) == ""
    monkeypatch.setattr(paths.os, "getuid", lambda: me + 1)  # as if another user owned it
    why = paths.safe_above(folder)
    assert str(folder) in why and "owner" in why and "rename" in why, why


@pytest.mark.parametrize("why, said", [(errno.ENOSPC, "backend.core.diskFull"),
                                       (errno.EACCES, "backend.ssh.keeperSlow")])
def test_a_helper_that_cant_start_on_a_full_disk_says_the_disk_is_full(tmp_path, monkeypatch, why, said):
    """It ends at once when it can't write its state; that read "took too long to start"."""
    def write(fd):
        raise OSError(why, os.strerror(why))
    monkeypatch.setattr(ssh_keeper.os, "fsync", write)
    ended = SimpleNamespace(pid=2**22 + 1, stdin=io.BytesIO(), poll=lambda: 1)
    monkeypatch.setattr(ssh_keeper.subprocess, "Popen", lambda *a, **kw: ended)
    with pytest.raises(ssh_keeper.SshError) as e:
        ssh_keeper.ensure_keeper(tmp_path / "ssh-keeper.json", wait=0.3)
    assert e.value.args[0].key == said
