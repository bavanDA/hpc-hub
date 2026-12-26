"""Regression tests for VPN and connection crash bugs (health check races, orphaned tunnels,
Windows log-file sharing violations, instant cancellation, and missing-cookie errors)."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_hub.connect import session, vpn, vpn_android, vpn_helper, vpn_local
from hpc_hub.connect.askpass_server import AskpassServer
from hpc_hub.core import tunnels
from hpc_hub.core.config import ClusterConfig, VpnSettings

PIN = "pin-sha256:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="  # a server pin as openconnect gives it


def _cfg(cid: str = "testvpn", key_page: str = "") -> ClusterConfig:
    return ClusterConfig(
        id=cid,
        name="Test Cluster",
        host="login.example.edu",
        port=22,
        key_page=key_page,
        vpn=VpnSettings(enabled=True, gateway="vpn.example.edu"),
    )


def _listener() -> SimpleNamespace:
    logs: list[str] = []
    return SimpleNamespace(
        logs=logs,
        state_changed=lambda s: None,
        log=lambda s, line: logs.append(line),
        ask=lambda s, prompt: None,
        code=lambda s, prompt, note="", auto=True: None,
        web_login=lambda s, start, login, profile="", title="", note="": ("", ""),
        pick_browser=lambda s: "",
        confirm=lambda s, title, text: False,
    )


def test_healthy_handles_concurrent_stop_ssh(monkeypatch):
    """A concurrent disconnect setting session.ssh = None mid-check must return False, never AttributeError."""
    monkeypatch.setattr(session.time, "sleep", lambda _: None)
    cfg = ClusterConfig(id="race", name="Race", host="login.example.edu", port=22)
    s = session.ClusterSession(cfg, AskpassServer(), _listener())

    calls = 0

    class FakeSsh:
        def alive(self) -> bool:
            return True

        def on_login(self, cmd: str, timeout: int = 15):
            nonlocal calls
            calls += 1
            # Simulate disconnect clearing self.ssh while on_login is in flight
            s.ssh = None
            return SimpleNamespace(returncode=255, stderr="Control socket closed")

    s.ssh = FakeSsh()
    assert s.healthy() is False
    assert calls == 1  # noticed self.ssh changed after attempt 1 and stopped cleanly


def test_healthy_keeps_a_login_made_again_while_it_waited(monkeypatch):
    """A reconnect during the 5 s wait puts in a new, working login: that is no lost connection (review of PR #17:
    health.py then marked a good connection "Connection lost")."""
    cfg = ClusterConfig(id="again", name="Again", host="login.example.edu", port=22)
    s = session.ClusterSession(cfg, AskpassServer(), _listener())

    class NewSsh:
        def alive(self) -> bool:
            return True

        def on_login(self, cmd: str, timeout: int = 15):
            return SimpleNamespace(returncode=0, stderr="")

    class OldSsh:
        def alive(self) -> bool:
            return True

        def on_login(self, cmd: str, timeout: int = 15):
            return SimpleNamespace(returncode=255, stderr="Control socket closed")

    monkeypatch.setattr(session.time, "sleep", lambda _: setattr(s, "ssh", NewSsh()))
    s.ssh = OldSsh()
    assert s.healthy() is True


def test_healthy_handles_oserror_without_crashing(monkeypatch):
    monkeypatch.setattr(session.time, "sleep", lambda _: None)
    cfg = ClusterConfig(id="oserr", name="OsErr", host="login.example.edu", port=22)
    s = session.ClusterSession(cfg, AskpassServer(), _listener())

    class BrokenSsh:
        def alive(self) -> bool:
            return True

        def on_login(self, cmd: str, timeout: int = 15):
            raise OSError("broken pipe")

    s.ssh = BrokenSsh()
    assert s.healthy() is False


def test_local_vpn_down_stops_orphaned_tunnel_when_openconnect_already_died(tmp_path, monkeypatch):
    """If openconnect exited on its own, down() must still terminate any orphaned hpc-hub-vpn-tunnel."""
    monkeypatch.setattr(vpn_android, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(vpn_local, "runtime_dir", lambda: tmp_path)
    v = vpn_local.LocalVpn(_cfg("orphan1"), lambda _: None)

    # Simulate an already-exited openconnect recorded in _started + an orphaned tunnel pid file
    dead_proc = SimpleNamespace(pid=424242, poll=lambda: 1)
    with vpn_android._lock:
        vpn_android._started["orphan1"] = dead_proc
    v._pid_file().write_text("515151")

    ended: list[int] = []
    monkeypatch.setattr(vpn_local, "_ours", lambda pid, name: pid == 515151 and name == vpn_local.TUNNEL)
    monkeypatch.setattr(vpn_local, "end", lambda pid: ended.append(pid))

    v.down()
    assert ended == [515151]
    assert not v._pid_file().exists()


@pytest.mark.parametrize(("since_now", "stopped"), [("1000", True), ("2000", False), ("", False)])
def test_local_vpn_down_stops_orphaned_tunnel_after_app_restart(tmp_path, monkeypatch, since_now, stopped):
    """After a crash/restart (no in-memory proc), down() still ends the orphaned tunnel it noted, and only that one:
    after a reboot the pid file can name a pid Windows gave to another cluster's tunnel since (same program name,
    another start time), and Connect on this cluster ended that one (review of PR #17)."""
    monkeypatch.setattr(vpn_android, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(vpn_local, "runtime_dir", lambda: tmp_path)
    v = vpn_local.LocalVpn(_cfg("orphan2"), lambda _: None)

    (tmp_path / "vpn-orphan2.json").write_text(json.dumps({"pid": 999991, "port": 55555}))
    v._pid_file().write_text("525252")
    (tmp_path / "vpn-orphan2.tunnel.json").write_text(json.dumps({"pid": 525252, "since": "1000"}))

    ended: list[int] = []
    monkeypatch.setattr(v, "_running", lambda pid: False)
    monkeypatch.setattr(vpn_local, "_ours", lambda pid, name: pid == 525252 and name == vpn_local.TUNNEL)
    monkeypatch.setattr(vpn_local, "started", lambda pid: since_now if pid == 525252 else "")
    monkeypatch.setattr(vpn_local, "end", lambda pid: ended.append(pid))

    v.down()
    assert ended == ([525252] if stopped else [])
    assert not v._pid_file().exists()
    assert not (tmp_path / "vpn-orphan2.json").exists()
    assert not (tmp_path / "vpn-orphan2.tunnel.json").exists()


def test_local_vpn_down_leaves_an_unnoted_tunnel_pid_alone_after_restart(tmp_path, monkeypatch):
    """A pid file with no note of the tunnel's start time, and no openconnect of this VPN running: the pid may be
    another's now, so it is left alone."""
    monkeypatch.setattr(vpn_android, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(vpn_local, "runtime_dir", lambda: tmp_path)
    v = vpn_local.LocalVpn(_cfg("orphan3"), lambda _: None)
    (tmp_path / "vpn-orphan3.json").write_text(json.dumps({"pid": 999991, "port": 55555}))
    v._pid_file().write_text("535353")

    ended: list[int] = []
    monkeypatch.setattr(v, "_running", lambda pid: False)
    monkeypatch.setattr(vpn_local, "_ours", lambda pid, name: pid == 535353 and name == vpn_local.TUNNEL)
    monkeypatch.setattr(vpn_local, "started", lambda pid: "1000")
    monkeypatch.setattr(vpn_local, "end", lambda pid: ended.append(pid))

    v.down()
    assert ended == []
    assert not v._pid_file().exists()


def test_local_vpn_notes_the_tunnel_start_time_once_up(tmp_path, monkeypatch):
    monkeypatch.setattr(vpn_android, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(vpn_local, "runtime_dir", lambda: tmp_path)
    v = vpn_local.LocalVpn(_cfg("noted"), lambda _: None)
    v._pid_file().write_text("545454")
    monkeypatch.setattr(vpn_local, "_ours", lambda pid, name: pid == 545454 and name == vpn_local.TUNNEL)
    monkeypatch.setattr(vpn_local, "started", lambda pid: "7777" if pid == 545454 else "")
    monkeypatch.setattr(vpn_android.AndroidVpn, "up", lambda self, auth, wait=0, cancelled=None: None)

    v.up({"COOKIE": "c"})
    assert json.loads((tmp_path / "vpn-noted.tunnel.json").read_text()) == {"pid": 545454, "since": "7777"}


def test_local_vpn_appends_at_the_end_when_the_messages_file_is_busy(tmp_path, monkeypatch):
    """PR 17 on Windows: O_APPEND is kept by Python's C runtime, not by the handle openconnect inherits, so its
    messages went to the start of the file and the log showed none. The handle must already sit at the end."""
    monkeypatch.setattr(vpn_android, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(vpn_local, "runtime_dir", lambda: tmp_path)
    v = vpn_local.LocalVpn(_cfg("busy"), lambda _: None)
    msg_file = v.messages_file()
    msg_file.write_bytes(b"old-line-1\nold-line-2\n")
    real_open = os.open

    def fail_trunc(path, flags, mode=0o777):
        if Path(path) == msg_file and (flags & os.O_TRUNC):
            raise PermissionError(13, "Sharing violation", str(path))
        return real_open(path, flags, mode)

    at: list[int] = []

    class Popen:
        def __init__(self, argv, stderr=None, **kw):
            at.append(os.lseek(stderr, 0, os.SEEK_CUR))

    monkeypatch.setattr(os, "open", fail_trunc)
    monkeypatch.setattr(vpn_local.subprocess, "Popen", Popen)
    v._spawn(["openconnect"])
    assert at == [msg_file.stat().st_size]


def test_local_vpn_spawn_falls_back_when_messages_file_locked(tmp_path, monkeypatch):
    """On Windows a sharing violation on O_TRUNC must fall back to O_APPEND (or DEVNULL) instead of crashing."""
    monkeypatch.setattr(vpn_android, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(vpn_local, "runtime_dir", lambda: tmp_path)
    logs: list[str] = []
    v = vpn_local.LocalVpn(_cfg("locked"), logs.append)
    msg_file = v.messages_file()
    msg_file.write_text("old-line-1\nold-line-2\n")
    old_size = msg_file.stat().st_size

    real_open = os.open

    def fail_trunc(path, flags, mode=0o777):
        if Path(path) == msg_file and (flags & os.O_TRUNC):
            raise PermissionError(13, "Sharing violation", str(path))
        return real_open(path, flags, mode)

    monkeypatch.setattr(os, "open", fail_trunc)
    proc = v._spawn([sys.executable, "-c", "import sys; sys.stderr.write('fresh-line\\n')"])
    try:
        proc.wait(timeout=30)
        assert v._log_offset == old_size
        last: list[str] = []
        v._pump(proc, last)
        assert last == ["fresh-line"]
        assert not any("old-line" in line for line in logs)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=30)

    # Even if O_APPEND also fails, _spawn falls back to DEVNULL rather than raising PermissionError
    def fail_all(path, flags, mode=0o777):
        if Path(path) == msg_file:
            raise PermissionError(13, "Sharing violation", str(path))
        return real_open(path, flags, mode)

    monkeypatch.setattr(os, "open", fail_all)
    proc2 = v._spawn([sys.executable, "-c", "pass"])
    try:
        assert proc2.wait(timeout=30) == 0
    finally:
        if proc2.poll() is None:
            proc2.kill()
            proc2.wait(timeout=30)
    assert any("messages file is busy" in line for line in logs)


def test_local_vpn_stop_pump_wakes_promptly(tmp_path, monkeypatch):
    monkeypatch.setattr(vpn_android, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(vpn_local, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(vpn_local, "TAIL", 120.0)
    v = vpn_local.LocalVpn(_cfg("pumpwake"), lambda _: None)
    v.messages_file().write_text("")

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        t = threading.Thread(target=v._pump, args=(proc, []), daemon=True)
        t.start()
        deadline = time.monotonic() + 30
        while "pumpwake" not in vpn_local._pumps and time.monotonic() < deadline:
            time.sleep(0.01)
        assert "pumpwake" in vpn_local._pumps
        joined, join = [], t.join
        monkeypatch.setattr(t, "join", lambda timeout=None: joined.append(timeout) or join(30))
        v._stop_pump()  # waits half a second for it at the most: here longer, as a busy computer may need
        assert joined == [0.5] and not t.is_alive()
    finally:
        proc.kill()
        proc.wait(timeout=30)


def test_android_vpn_up_cancels_immediately_and_cleans_up(tmp_path, monkeypatch):
    """Cancelling while waiting for the tunnel must stop openconnect immediately, not hang for 60s."""
    monkeypatch.setattr(vpn_android, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(vpn_android, "ssh_answers", lambda port, timeout=5: False)
    v = vpn_android.AndroidVpn(_cfg("cancelup"), lambda _: None)

    monkeypatch.setattr(
        v, "_spawn",
        lambda argv: subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        ),
    )
    cancel = threading.Event()
    threading.Timer(0.15, cancel.set).start()

    started = time.monotonic()
    with pytest.raises(vpn.VpnError):
        v.up({"COOKIE": "webvpn=abc"}, wait=120, cancelled=cancel.is_set)
    elapsed = time.monotonic() - started
    assert elapsed < 40
    assert tunnels.local_port("login.example.edu", 22) is None
    assert not (tmp_path / "vpn-cancelup.json").exists()


def test_missing_cookie_raises_vpn_error_not_key_error():
    v = vpn_android.AndroidVpn(_cfg("nocookie"), lambda _: None)
    with pytest.raises(vpn.VpnError):
        v.up({})
    with pytest.raises(vpn.VpnError):
        v.up({"COOKIE": ""})
    with pytest.raises(vpn.VpnError):
        vpn.nm_secrets({}, "vpn.example.edu")


def test_free_ports_returns_distinct_ports():
    ports = vpn_android.free_ports(5)
    assert len(ports) == 5
    assert len(set(ports)) == 5
    assert all(1 <= p <= 65535 for p in ports)


def test_run_interactive_stop_tolerates_already_exited_process(monkeypatch):
    """If proc.kill() raises ProcessLookupError during cancel, run_interactive raises VpnError cleanly."""
    real_popen = subprocess.Popen

    class RacyPopen(real_popen):
        def kill(self):
            super().kill()
            raise ProcessLookupError("No such process")

    monkeypatch.setattr(vpn.subprocess, "Popen", RacyPopen)
    with pytest.raises(vpn.VpnError):
        vpn.run_interactive(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            answer=lambda _: None,
            log=lambda _: None,
            cancelled=lambda: True,
        )


def test_vpn_authenticate_omits_empty_user_flag(monkeypatch):
    seen_argv: list[list[str]] = []

    def fake_run(argv, answer, log, **kwargs):
        seen_argv.append(list(argv))
        return 0, ["COOKIE='tok'"], []

    monkeypatch.setattr(vpn, "run_interactive", fake_run)
    monkeypatch.setattr(vpn, "end_stale_sign_ins", lambda: None)

    v = vpn.Vpn(_cfg("emptyuser"), lambda _: None)
    v.external_browser = ""
    v.authenticate("", "", ask=lambda _: None, on_duo=lambda: None)
    assert "--user" not in seen_argv[0]

    v.authenticate("alice", "pw", ask=lambda _: None, on_duo=lambda: None)
    idx = seen_argv[1].index("--user")
    assert seen_argv[1][idx + 1] == "alice"


def test_helper_vpn_up_cancels_immediately_and_calls_down(monkeypatch):
    """HelperVpn.up must check cancelled() during its 90s polling loop and tear down the tunnel."""
    ops: list[str] = []
    polls = 0

    def fake_request(msg, timeout=15, address=None):
        nonlocal polls
        ops.append(msg["op"])
        if msg["op"] == "status":
            polls += 1
            return {"ok": True, "state": "connecting"}
        return {"ok": True}

    monkeypatch.setattr(vpn_helper, "request", fake_request)
    monkeypatch.setattr(vpn_helper.time, "sleep", lambda _: None)
    v = vpn_helper.HelperVpn(_cfg("helpercancel"), lambda _: None)

    with pytest.raises(vpn.VpnError):
        v.up({"COOKIE": "webvpn=abc", "FINGERPRINT": PIN}, cancelled=lambda: polls >= 2)
    assert "down" in ops
    assert polls == 2


@pytest.mark.parametrize("key_page", ["https://sshkeys.ycrc.yale.edu/", ""])
def test_session_vpn_selection_for_connect_setup_and_vpn_only(monkeypatch, key_page):
    """Connect and SSH-key setup use LocalVpn (no admin); VPN only uses the whole-computer system VPN."""
    monkeypatch.setattr(vpn_local, "used", lambda cfg: True)
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: True)
    cfg = _cfg("yale-test", key_page=key_page)
    s = session.ClusterSession(cfg, AskpassServer(), _listener())
    assert isinstance(s.vpn, vpn_local.LocalVpn)
    s.vpn_setup = True
    assert isinstance(s.vpn, vpn_local.LocalVpn)
    s.vpn_setup = False
    s.vpn_only = True
    assert type(s.vpn) is vpn_helper.HelperVpn and s.vpn.vpn_only


def test_network_probes_abort_promptly_when_cancelled():
    """Tapping Stop signing in during a slow direct-reachability or SSH-greeting probe aborts within ~0.2 s
    instead of blocking for the full multi-second socket timeout."""
    import socket

    from hpc_hub.connect import network

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    stop, over = threading.Event(), threading.Event()

    def accept_silent():
        try:
            conn, _ = srv.accept()
            over.wait(120)  # not until Stop: its hang-up would end the probe too
            conn.close()
        except OSError:
            pass

    threading.Thread(target=accept_silent, daemon=True).start()
    try:
        threading.Timer(0.15, stop.set).start()
        t0 = time.monotonic()
        with network.cancel_with(stop.is_set):
            ok = network.ssh_greets("127.0.0.1", port, timeout=120)
        elapsed = time.monotonic() - t0
        assert not ok
        assert elapsed < 40, f"ssh_greets took {elapsed:.2f}s instead of aborting on cancel"
    finally:
        over.set()
        srv.close()
