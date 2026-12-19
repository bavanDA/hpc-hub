"""The closed login on Linux and macOS, as on Windows: another program running as you can't use HPC Hub's cluster
login. Until 2026-12-19 Linux and macOS signed in with an OpenSSH ControlMaster whose socket (cm-<cluster> in the
runtime folder) let any program of yours run `ssh -S <socket> cluster command` with no password and no Duo. Now the
login is asyncssh's (core/ssh_async.py, in the SSH keeper on a desktop): nothing on disk to ride, and its bridge on
a loopback port runs only what comes with HPC Hub's own token. The cluster is tests/fake_sshd.py."""

import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

asyncssh = pytest.importorskip("asyncssh")

from hpc_hub.api.hub import Hub  # noqa: E402
from hpc_hub.connect import prompts  # noqa: E402
from hpc_hub.core import applog, paths, ssh, ssh_async, ssh_bridge, ssh_keeper  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from hpc_hub.files import remote_fs  # noqa: E402
from tests import fake_sshd  # noqa: E402

WINDOWS = sys.platform == "win32"


def answers(prompt: str) -> str | None:
    kind = prompts.classify(prompt)
    if kind == prompts.PASSWORD:
        return fake_sshd.PASSWORD
    if kind == prompts.DUO:
        return prompts.duo_reply(prompt, "push")
    return None


@pytest.fixture
def short_runtime(monkeypatch):
    """A runtime folder of this test's own with a short path: a Unix socket's path has room for 104 bytes on macOS,
    fewer than pytest's tmp_path there takes."""
    base = Path(tempfile.mkdtemp(prefix="hh", dir=None if WINDOWS else "/tmp"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(base))
    yield paths.runtime_dir()
    shutil.rmtree(base, ignore_errors=True)


@pytest.fixture
def login(sshd, short_runtime, monkeypatch):
    """The login this system signs in with when nothing asks for another (the sshd fixture asks for asyncssh)."""
    monkeypatch.delenv("HPC_HUB_SSH", raising=False)
    lines: list[str] = []
    cfg = ClusterConfig(id="wulver", name="Wulver", host="127.0.0.1", port=sshd.port)
    master = ssh.new_master(cfg, "u", {}, lines.append, ask=answers)
    master.lines = lines
    master.start(timeout=30)
    yield master
    master.stop()


def _sockets(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if stat.S_ISSOCK(p.lstat().st_mode)]


def test_every_desktop_signs_in_with_the_closed_login(monkeypatch):
    """Linux and macOS get what Windows has: asyncssh in the SSH keeper, which keeps the login through app restarts
    and updates as the ControlMaster did. OpenSSH's login only when HPC_HUB_SSH=openssh asks for it."""
    monkeypatch.delenv("HPC_HUB_SSH", raising=False)
    monkeypatch.delenv("HPC_HUB_SSH_PERSIST", raising=False)
    monkeypatch.setattr(ssh_async, "OPTIONS", {})
    cfg = ClusterConfig(id="wulver", name="Wulver", host="login.example.edu")
    assert ssh.backend() == "asyncssh"
    assert ssh_keeper.enabled()
    master = ssh.new_master(cfg, "jdoe", {}, print)
    assert isinstance(master, ssh_keeper.PersistentSshMaster) and master.control_path is None
    monkeypatch.setenv("HPC_HUB_SSH", "openssh")
    assert type(ssh.new_master(cfg, "jdoe", {}, print)) is ssh.SshMaster


@pytest.mark.parametrize("value", ["OpenSSH", "openssh ", " openssh", "1", "yes", "ssh", "asyncssh", ""])
def test_only_exactly_openssh_turns_the_open_login_on(value, monkeypatch):
    """A typo or any other value keeps the closed login: the open one must be asked for by its exact name."""
    monkeypatch.setenv("HPC_HUB_SSH", value)
    monkeypatch.setattr(ssh_async, "OPTIONS", {"config": []})  # no keeper: the in-process closed login
    assert ssh.backend() == "asyncssh"
    master = ssh.new_master(ClusterConfig(id="wulver", name="Wulver", host="login.example.edu"), "jdoe", {}, print)
    assert isinstance(master, ssh_async.AsyncSshMaster)


def test_the_open_login_is_said_in_the_log_once(monkeypatch):
    monkeypatch.setenv("HPC_HUB_SSH", "openssh")
    monkeypatch.setattr(ssh, "_warned_openssh", False)
    said: list[str] = []
    monkeypatch.setattr(applog, "note", said.append)
    cfg = ClusterConfig(id="wulver", name="Wulver", host="login.example.edu")
    for _ in range(2):
        assert type(ssh.new_master(cfg, "jdoe", {}, print)) is ssh.SshMaster
    assert len(said) == 1 and "HPC_HUB_SSH=openssh" in said[0] and "any program running as you" in said[0]


def test_a_second_local_process_cannot_use_the_login(login, short_runtime):
    assert isinstance(login, ssh_async.AsyncSshMaster) and login.alive()
    # nothing on disk another program could connect to: no control socket, none anywhere in the runtime folder
    assert login.control_path is None
    assert not (short_runtime / "cm-wulver").exists()
    assert _sockets(short_runtime) == []
    if not WINDOWS and shutil.which("ssh"):  # what found the old login: the real ssh, asking at the socket's path
        found = subprocess.run(["ssh", "-S", str(short_runtime / "cm-wulver"), "-O", "check", "--", "127.0.0.1"],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        assert found.returncode != 0

    # the bridge is a loopback port anyone can reach; without HPC Hub's token nothing runs
    argv = login.argv("echo rode-it")
    port = ssh_bridge.bridge_port(argv)
    assert port and ssh_async.TOKEN not in " ".join(argv)  # the token is never on a command line
    for env in (ssh_bridge.clean_env(), {**ssh_bridge.clean_env(), ssh_bridge.TOKEN_ENV: "0" * 32}):
        res = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=30)
        assert res.returncode == 255 and "rode-it" not in res.stdout
    with socket.create_connection(("127.0.0.1", port), timeout=10) as raw:  # by hand, as a program would
        raw.sendall(json.dumps({"token": "", "op": "exec", "args": ["echo rode-it"]}).encode() + b"\n")
        raw.settimeout(10)
        assert raw.recv(1000) == b""  # hung up, nothing ran
    assert sum("without HPC Hub's token" in line for line in login.lines) == 3

    # HPC Hub's own command, with the token only it hands out, still runs
    ok = subprocess.run(argv, capture_output=True, text=True, env=ssh_bridge.env_for(argv), timeout=30)
    assert (ok.returncode, ok.stdout) == (0, "rode-it\n")
    assert ssh_bridge.TOKEN_ENV not in ssh_bridge.clean_env()  # what other programs HPC Hub starts get


def _asked(port: int, line: bytes, wait: float = 5) -> bytes:
    """What the bridge or keeper on port answers line with, until it hangs up."""
    got = b""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as raw:
        raw.settimeout(wait)
        try:
            raw.sendall(line)
            while chunk := raw.recv(65536):
                got += chunk
        except (ConnectionResetError, BrokenPipeError):  # quiet: hung up on with bytes unread, also an answer
            pass
    return got


@pytest.mark.parametrize("token", ["é" * 32, "\u0000" + "a" * 31, "😀"])
def test_a_token_that_isnt_ascii_is_refused_like_any_wrong_one(login, token):
    """As str, hmac.compare_digest raised TypeError for one, outside what the bridge catches."""
    port = ssh_bridge.bridge_port(login.argv("echo rode-it"))
    for ensure_ascii in (True, False):
        line = json.dumps({"token": token, "op": "exec", "args": ["echo rode-it"]}, ensure_ascii=ensure_ascii)
        assert _asked(port, line.encode() + b"\n") == b""
    assert sum("without HPC Hub's token" in line for line in login.lines) == 2
    assert login.on_login("echo still-fine", fast=False).stdout == "still-fine\n"  # no kept shell: macOS lacks stat -c


def test_the_token_is_checked_before_a_long_request_is_read(login):
    """At most ssh_async.AUTH_LIMIT bytes come in before the token is checked: a program without it is hung up on
    then, never after a line of up to 16 MiB (or 10 s of waiting for its end)."""
    port = ssh_bridge.bridge_port(login.argv("echo rode-it"))
    started = time.monotonic()
    assert _asked(port, b"{" + b" " * (ssh_async.AUTH_LIMIT + 10)) == b""  # no newline, no token: not waited for
    assert _asked(port, b'{"token": "' + b"a" * (ssh_async.AUTH_LIMIT + 10)) == b""  # a token that never ends
    assert time.monotonic() - started < 5
    wrong = {"token": "0" * 32, "op": "exec", "args": ["echo rode-it " + "x" * (1 << 20)]}
    assert _asked(port, json.dumps(wrong).encode() + b"\n") == b""  # refused after its first bytes
    late = {"op": "exec", "args": ["echo rode-it"], "token": ssh_async.TOKEN}  # every request of ours starts with it
    assert _asked(port, json.dumps(late).encode() + b"\n") == b""

    # HPC Hub's own long command still goes through whole: the token first, then the rest of the line
    # (past AUTH_LIMIT; Windows' whole command line holds 32 767 characters, so 64 KiB lines are tested in
    # test_ssh_keeper.py, without a command line)
    argv = login.argv("echo " + "y" * 20_000 + " | wc -c")
    res = subprocess.run(argv, capture_output=True, text=True, env=ssh_bridge.env_for(argv), timeout=30)
    assert (res.returncode, res.stdout.strip()) == (0, "20001")


def test_what_hpc_hub_starts_itself_still_rides_the_login(login, sshd, tmp_path):
    """The consumers that start ssh's argv themselves (saves with data on stdin, salloc, uploads and downloads,
    terminals, VS Code and desktop links) work on the closed login."""
    assert remote_fs.pipe(login, "wc -c", [], b"hello").strip() == "5"  # remote_fs, permissions, agents' lock
    proc = login.popen("echo Pending; echo Granted", stdout=subprocess.PIPE)  # salloc's way
    assert [line.strip() for line in proc.stdout] == ["Pending", "Granted"] and proc.wait(10) == 0

    (tmp_path / "up").mkdir()
    (tmp_path / "up" / "a.txt").write_text("hello")
    (sshd.root / "dest").mkdir()
    up = login.copy_argv(str(tmp_path / "up"), ":/dest/")  # files_local's uploads, remote_fs.upload
    assert "scp" not in up[0] and not any("ControlPath" in a for a in up)
    res = subprocess.run(up, capture_output=True, text=True, env=ssh_bridge.env_for(up), timeout=30)
    assert res.returncode == 0, res.stderr
    assert (sshd.root / "dest" / "up" / "a.txt").read_text() == "hello"

    # a terminal is a channel the backend opens (terminals.open_channel), never a local ssh on a socket
    assert login.argv("tmux attach -t x", tty=True) == [ssh.CHANNEL, "wulver", "tmux attach -t x"]

    with socket.create_server(("127.0.0.1", 0)) as echo:  # VS Code and desktop links: forward()
        port = login.forward("127.0.0.1", echo.getsockname()[1])
        with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
            conn, _ = echo.accept()
            with conn:
                c.sendall(b"ping")
                conn.sendall(conn.recv(10).upper())
                assert c.recv(10) == b"PING"


@pytest.fixture
def fake_ssh(tmp_path, monkeypatch):
    """An ssh on PATH that writes down what it was asked."""
    log = tmp_path / "ssh.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "ssh").write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
    (bin_dir / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


@pytest.mark.skipif(WINDOWS, reason="no OpenSSH ControlMaster on Windows, ever")
def test_an_older_hpc_hubs_open_login_is_closed(short_runtime, fake_ssh, monkeypatch):
    """After the update the ControlMaster an older HPC Hub left running is ended and its socket removed, so it
    stops being a way in: you sign in once more instead."""
    monkeypatch.delenv("HPC_HUB_SSH", raising=False)
    old = short_runtime / "cm-wulver"
    listening = socket.socket(socket.AF_UNIX)
    listening.bind(str(old))
    listening.listen()
    note = short_runtime / "cm-notes"  # not a socket: not HPC Hub's login, left alone
    note.write_text("x")
    lines: list[str] = []
    try:
        monkeypatch.setenv("HPC_HUB_SSH", "openssh")  # the OpenSSH login asked for: its sockets are in use
        assert ssh.close_old_masters(lines.append) == 0 and old.exists()
        monkeypatch.setenv("HPC_HUB_SSH", "OpenSSH")  # not exactly the name: the closed login, so they go
        assert ssh.close_old_masters(lines.append) == 1 and not old.exists()
        listening.close()
        listening = socket.socket(socket.AF_UNIX)
        listening.bind(str(old))
        listening.listen()
        monkeypatch.delenv("HPC_HUB_SSH")
        assert ssh.close_old_masters(lines.append) == 1
    finally:
        listening.close()
    assert not old.exists() and note.exists()
    asked = [line.split() for line in fake_ssh.read_text().splitlines()]
    assert asked == [["-o", "ControlMaster=no", "-S", str(old), "-O", "exit", "--", "old-login"]] * 2
    assert any("an older HPC Hub left open (cm-wulver)" in line for line in lines)


@pytest.mark.skipif(WINDOWS, reason="no OpenSSH ControlMaster on Windows, ever")
def test_the_app_closes_them_when_it_starts(monkeypatch):
    monkeypatch.setenv("HPC_HUB_SSH_PERSIST", "0")
    called = []
    monkeypatch.setattr(ssh, "close_old_masters", lambda log: called.append(log) or 0)
    Hub._adopt_all(SimpleNamespace(sessions={}))
    assert len(called) == 1
