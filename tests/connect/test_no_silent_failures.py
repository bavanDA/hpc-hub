"""2026-12-06, owner: "silent is bad, try to log or show error whenever something bad happens, those logs will help
you to see the problem". A Windows tester's VPN and SSH kept dropping, and nothing said why. Each failure here used
to be swallowed; now the cluster's connection log (or, with no cluster at hand, HPC Hub's own log) says what failed
and the error it gave. No real cluster, no real VPN: everything is a stand-in."""

import os
import socket
import subprocess
import threading
from types import SimpleNamespace

import pytest

from hpc_hub.api import health, hub, reconnect
from hpc_hub.connect import askpass, network, vpn_android, vpn_helper, vpn_local
from hpc_hub.connect import session as session_mod
from hpc_hub.connect.session import LOST, ClusterSession, State
from hpc_hub.connect.vpn import Vpn, VpnError
from hpc_hub.core import ssh
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.credentials import Login
from hpc_hub.core.fastshell import FastShellError


class Listener:
    def __init__(self):
        self.lines: list[str] = []

    def state_changed(self, s):
        pass

    def log(self, s, line):
        self.lines.append(line)


def cluster(vpn: bool = False) -> ClusterConfig:
    cfg = ClusterConfig(id="t", name="Test", host="login.example.edu")
    cfg.vpn.enabled = vpn
    cfg.vpn.gateway = "vpn.example.edu" if vpn else ""
    return cfg


def a_session(monkeypatch, vpn=None, vpn_enabled: bool = False) -> tuple[ClusterSession, Listener]:
    listener = Listener()
    s = ClusterSession(cluster(vpn_enabled), None, listener)
    if vpn is not None:
        monkeypatch.setattr(ClusterSession, "vpn", property(lambda self: vpn))
    return s, listener


class Ssh:
    """A login as the session sees it: alive or not, and what a test command gives."""

    def __init__(self, alive=True, rc=0, stderr="", raises=None):
        self._alive, self.rc, self.stderr, self.raises = alive, rc, stderr, raises
        self.work_node = ""

    def alive(self):
        return self._alive

    def on_login(self, command, timeout=60):
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(command, self.rc, "", self.stderr)

    def stop(self):
        pass


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]  # nothing listens there once this closes


# -- the connection check (api/health.py, session.healthy) -----------------------------------------------------

def test_a_vpn_that_is_down_says_so(monkeypatch):
    s, said = a_session(monkeypatch, vpn=SimpleNamespace(is_active=lambda: False), vpn_enabled=True)
    s.vpn_used, s.ssh = True, Ssh()
    assert not s.healthy()
    assert said.lines == ["Connection check: the VPN is down"]


def test_an_ended_ssh_login_says_so(monkeypatch):
    s, said = a_session(monkeypatch)
    s.ssh = Ssh(alive=False)
    assert not s.healthy()
    assert said.lines == ["Connection check: the SSH login has ended"]


def test_a_cluster_that_doesnt_answer_says_how(monkeypatch):
    monkeypatch.setattr(session_mod.time, "sleep", lambda _: None)
    s, said = a_session(monkeypatch)
    s.ssh = Ssh(raises=subprocess.TimeoutExpired("true", 15))
    assert not s.healthy()
    assert said.lines == ["Connection check 1 of 2: the cluster didn't answer in 15 s",
                          "Connection check 2 of 2: the cluster didn't answer in 15 s"]
    said.lines.clear()
    s.ssh = Ssh(rc=255, stderr="Control socket connect(/run/cm-t): Connection refused\n")
    assert not s.healthy()
    assert said.lines[0] == ("Connection check 1 of 2: a test command failed (exit code 255): Control socket "
                             "connect(/run/cm-t): Connection refused")


# -- the reason on the card: the connection lost card said nothing but "Connection lost" ------------------------------

def dropped_card(s) -> dict:
    """What the card gets once the failed check marked the connection lost."""
    from hpc_hub.api.hub import session_json
    s.state = State.CONNECTED
    assert not s.healthy()
    s.mark_lost()
    return session_json(s)


@pytest.mark.parametrize("ssh, key", [
    (None, "loginEnded"),
    (Ssh(alive=False), "loginEnded"),
    (Ssh(raises=subprocess.TimeoutExpired("true", 15)), "noAnswer"),
    (Ssh(rc=255, stderr="jdoe@login.example.edu: Broken pipe\n"), "checkFailed"),
    (Ssh(raises=OSError("/home/jdoe/.ssh/cm-t is gone")), "checkFailed"),
])
def test_a_lost_connection_carries_its_reason_to_the_card_with_nothing_private_in_it(monkeypatch, ssh, key):
    monkeypatch.setattr(session_mod.time, "sleep", lambda _: None)
    s, _ = a_session(monkeypatch)
    s.ssh = ssh
    card = dropped_card(s)
    assert card["detail"] == session_mod.LOST and card["lost_why"].key == f"backend.connect.lostWhy.{key}"
    assert not any(private in card["lost_why"] for private in ("jdoe", "example.edu", "/home", "Broken pipe"))


def test_a_connection_lost_with_its_vpn_says_the_vpn_went_down(monkeypatch):
    s, _ = a_session(monkeypatch, vpn=SimpleNamespace(is_active=lambda: False), vpn_enabled=True)
    s.vpn_used, s.ssh = True, Ssh()
    assert dropped_card(s)["lost_why"].key == "backend.connect.lostWhy.vpnDown"


def test_the_reason_goes_with_the_next_state(monkeypatch):
    from hpc_hub.api.hub import session_json
    s, _ = a_session(monkeypatch)
    s.ssh = Ssh(alive=False)
    assert dropped_card(s)["lost_why"]
    s._set(State.ERROR, "something else")
    assert session_json(s)["lost_why"] == ""
    s._set(State.CONNECTED)
    s.ssh = Ssh()
    assert s.healthy() and session_json(s)["lost_why"] == ""
    s.mark_lost()  # no check failed: no reason is made up, and an old one never comes back
    assert session_json(s)["lost_why"] == ""


def test_a_check_that_breaks_says_why_in_the_clusters_log(monkeypatch):
    lines: list[str] = []

    def broken():
        raise OSError("ssh broke")

    s = SimpleNamespace(cfg=cluster(), state=State.CONNECTED, healthy=broken, _log=lines.append)
    health.Health(lambda: [s])._check_one(s)
    assert lines == ["Connection check broke: OSError: ssh broke"]


def test_without_a_clusters_log_it_goes_to_hpc_hubs_own(monkeypatch, capsys):
    def broken():
        raise OSError("ssh broke")

    s = SimpleNamespace(cfg=cluster(), state=State.CONNECTED, healthy=broken)
    health.Health(lambda: [s])._check_one(s)
    err = capsys.readouterr().err
    assert "t: Connection check broke: OSError: ssh broke" in err and "Traceback" in err


# -- connecting, and the login from before ----------------------------------------------------------------------

def test_reachable_says_why_not_once():
    port = closed_port()
    assert not network.reachable("127.0.0.1", port, timeout=5)
    assert f"127.0.0.1:{port}" in network.last_failure()  # refused (or, on Windows, maybe no answer in time)
    assert network.last_failure() == ""  # said once


def test_link_works_says_why_not():
    assert not network.link_works(Ssh(alive=False))
    assert network.last_failure() == "the SSH login is gone"
    assert not network.link_works(Ssh(raises=subprocess.TimeoutExpired("true", 15)))
    assert network.last_failure() == "the cluster didn't answer in 15 s"
    assert not network.link_works(Ssh(rc=255, stderr="Broken pipe\n"))
    assert network.last_failure() == "a test command failed (exit code 255): Broken pipe"
    assert network.link_works(Ssh()) and network.last_failure() == ""


def test_the_login_from_before_says_why_it_doesnt_answer(monkeypatch):
    s, said = a_session(monkeypatch)
    assert not s._login_still_open(Ssh(rc=255, stderr="Connection to login.example.edu closed by remote host.\n"))
    assert said.lines == ["The login from before doesn't answer: a test command failed (exit code 255): "
                          "Connection to login.example.edu closed by remote host."]
    said.lines.clear()
    assert not s._login_still_open(Ssh(alive=False))  # none from before (a first Connect): nothing to say
    assert said.lines == []


def test_a_vpn_server_out_of_reach_says_what_the_network_answered(monkeypatch):
    port = closed_port()
    vpn = SimpleNamespace(is_active=lambda: False)
    s, said = a_session(monkeypatch, vpn=vpn, vpn_enabled=True)
    s.cfg.vpn.gateway = f"127.0.0.1:{port}"
    with pytest.raises(VpnError):
        s._bring_up_vpn(Login("jdoe", "pw"), "token")
    assert said.lines[-1].startswith("The VPN server can't be reached: ") and f"127.0.0.1:{port}" in said.lines[-1]


def test_a_failed_check_of_the_vpn_says_so(monkeypatch):
    def broken():
        raise OSError("nmcli is gone")

    s, said = a_session(monkeypatch, vpn=SimpleNamespace(is_active=broken), vpn_enabled=True)
    s.vpn_used = True
    assert s._vpn_gone() is False
    assert said.lines == ["Couldn't tell whether the VPN is still up (nmcli is gone); waiting for the login from "
                          "before"]


def test_disconnect_ends_even_when_the_vpn_helper_fails(monkeypatch):
    """Found while looking: the helper's VpnError (Windows, macOS) went past `except OSError`, ended the disconnect
    thread, and the card stayed at Disconnecting."""
    def down():
        raise VpnError("VPN helper: no answer")

    s, said = a_session(monkeypatch, vpn=SimpleNamespace(down=down), vpn_enabled=True)
    s.vpn_used = True
    s._disconnect()
    assert s.state == State.DISCONNECTED
    assert "VPN down failed: VPN helper: no answer" in said.lines


def test_a_log_file_that_cant_be_written_goes_to_hpc_hubs_own_log(monkeypatch, tmp_path, capsys):
    not_a_folder = tmp_path / "a-file"
    not_a_folder.write_text("")
    monkeypatch.setattr(session_mod, "log_dir", lambda: not_a_folder)
    s, said = a_session(monkeypatch)
    s._log("SSH session ready")
    assert said.lines == ["SSH session ready"]  # the app's panel still gets it
    assert "t: SSH session ready (its log file can't be written:" in capsys.readouterr().err


# -- connecting again by itself (api/reconnect.py) --------------------------------------------------------------

class Lost:
    def __init__(self):
        self.cfg = SimpleNamespace(id="t", name="Test", host="login.example.edu", port=22,
                                   vpn=SimpleNamespace(enabled=False, gateway=""))
        self.state, self.detail, self.vpn_only, self.lines = State.ERROR, LOST, False, []
        self.done = threading.Event()

    def _log(self, line):
        self.lines.append(line)

    def set_waiting(self, on):
        if not on:
            self.done.set()

    def connect(self, *a, **k):
        raise RuntimeError("worker thread can't start")


def run(s, **kw):
    args = {"logins": lambda cfg: (Login("jdoe", "pw"), None), "blocker": lambda s: None, "back": lambda cfg: True,
            "wait": 5.0, "poll": 0.01, "quiet": lambda: False, **kw}
    reconnect._run(s, args["logins"], args["blocker"], args["back"], args["wait"], args["poll"], args["quiet"])
    return s.lines


def test_reconnect_says_why_it_didnt():
    def no_login(cfg):
        raise ValueError("No saved login for Test")

    assert run(Lost(), logins=no_login) == [
        "The network is back, but there is no saved login to connect again with (No saved login for Test); "
        "press Reconnect"]
    other = SimpleNamespace(cfg=SimpleNamespace(name="Other"))
    assert run(Lost(), blocker=lambda s: other) == [
        "The network is back, but Other's VPN is up, so it doesn't connect again by itself; press Reconnect"]
    assert run(Lost(), back=lambda cfg: False, wait=0.0) == [
        "The network didn't come back in 0 h, so HPC Hub stopped waiting to connect again; press Reconnect"]


def test_reconnect_that_breaks_says_why(capsys):
    assert run(Lost()) == ["Connecting again by itself broke (RuntimeError: worker thread can't start); press "
                           "Reconnect"]
    assert "Traceback" in capsys.readouterr().err


# -- the hub ---------------------------------------------------------------------------------------------------

def test_a_cluster_that_cant_be_picked_up_says_why(monkeypatch, capsys):
    s = Lost()
    s.adopt = lambda username: (_ for _ in ()).throw(OSError("keyring locked"))
    monkeypatch.setattr(hub.credentials, "load", lambda cid, kind: None)
    hub.Hub._adopt_all(SimpleNamespace(sessions={"t": s}))
    assert s.lines == ["Couldn't pick up the connection from before: OSError: keyring locked"]
    assert "Traceback" in capsys.readouterr().err


def test_a_question_nobody_answers_says_so(monkeypatch):
    monkeypatch.setattr(hub, "QUESTION_SECONDS", 0.01)
    s = Lost()
    me = SimpleNamespace(_questions={}, emit=lambda *a: None, sessions={"t": s})
    assert hub.Hub.question(me, "code", {"cluster": "t"}) is None
    assert s.lines == ["Nobody answered the code question in 0.01 s, so it was given up"]


# -- the VPNs ---------------------------------------------------------------------------------------------------

def test_networkmanager_not_answering_is_told_apart_from_a_vpn_that_is_down(monkeypatch):
    lines: list[str] = []
    vpn = Vpn(cluster(True), lines.append)
    failed = subprocess.CompletedProcess([], 8, "", "Error: NetworkManager is not running.\n")
    monkeypatch.setattr(vpn, "_nmcli", lambda *a, **k: failed)
    assert not vpn.is_active()
    assert lines == ["vpn: nmcli couldn't list the active connections (exit code 8): Error: NetworkManager is not "
                     "running."]


def test_a_vpn_that_nmcli_couldnt_stop_says_so(monkeypatch):
    lines: list[str] = []
    vpn = Vpn(cluster(True), lines.append)
    answers = iter([subprocess.CompletedProcess([], 0, f"{vpn.name}\n", ""),
                    subprocess.CompletedProcess([], 4, "", "Error: not authorized.\n")])
    monkeypatch.setattr(vpn, "_nmcli", lambda *a, **k: next(answers))
    vpn.down()
    assert lines == ["vpn: nmcli couldn't stop the VPN (exit code 4): Error: not authorized."]


def a_dead_openconnect(vpn) -> None:
    """The note of a VPN that was up, whose openconnect is gone: this test's own pid is never an openconnect."""
    vpn_android._state_file(vpn.cfg.id).write_text(f'{{"pid": {os.getpid()}, "port": 52011}}')


def test_an_openconnect_that_died_says_so_once_with_its_last_words(monkeypatch):
    monkeypatch.setattr(vpn_android, "_said_gone", set())
    lines: list[str] = []
    vpn = vpn_local.LocalVpn(cluster(True), lines.append)
    a_dead_openconnect(vpn)
    vpn.messages_file().write_text("Connected as 10.0.0.2\nSession terminated by server; exiting.\n\n")
    try:
        assert not vpn.is_active() and not vpn.is_active()
    finally:
        vpn_android._state_file(vpn.cfg.id).unlink()
        vpn.messages_file().unlink()
    assert lines == [f"vpn: openconnect (pid {os.getpid()}) is no longer running; its last words: Session "
                     "terminated by server; exiting."]


def test_a_vpn_whose_messages_cant_be_read_says_so():
    lines: list[str] = []
    vpn = vpn_local.LocalVpn(cluster(True), lines.append)
    vpn.messages_file().unlink(missing_ok=True)
    vpn._pump(SimpleNamespace(poll=lambda: 0, returncode=0), [])
    assert len(lines) == 1 and lines[0].startswith("vpn: its messages can't be read (")


def test_a_copy_that_fails_says_once_that_the_vpn_runs_from_the_app(monkeypatch, tmp_path):
    (tmp_path / "openconnect").mkdir()
    oc, tunnel = tmp_path / "openconnect" / "openconnect", tmp_path / "hpc-hub-vpn-tunnel"
    oc.write_text("oc")
    tunnel.write_text("tunnel")

    def full(files, tag):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(vpn_local, "_copy", full)
    monkeypatch.setattr(vpn_local, "_copy_failed", set())
    monkeypatch.setattr(vpn_local, "_made", {})
    lines: list[str] = []
    assert vpn_local.lasting(oc, tunnel, log=lines.append) == (oc, tunnel)
    assert vpn_local.lasting(oc, tunnel, log=lines.append) == (oc, tunnel)
    assert lines == ["vpn: HPC Hub's VPN programs couldn't be copied ([Errno 28] No space left on device), so they "
                     "run from the app's folder: the VPN ends when the window closes or HPC Hub updates"]


def test_a_vpn_helper_that_doesnt_answer_is_told_apart_from_a_vpn_that_is_down(monkeypatch):
    lines: list[str] = []
    vpn = vpn_helper.HelperVpn(cluster(True), lines.append)

    def gone(*a, **k):
        raise VpnError("Can't reach the VPN helper: timed out")

    monkeypatch.setattr(vpn_helper, "request", gone)
    assert not vpn.is_active()
    assert lines == ["vpn: couldn't ask the VPN helper whether the tunnel is up: Can't reach the VPN helper: timed out"]
    lines.clear()
    monkeypatch.setattr(vpn_helper, "_said", {})
    monkeypatch.setattr(vpn_helper, "request", lambda *a, **k: {"ok": True, "state": "down", "error": "reconnect "
                                                                 "failed: the server ended the session"})
    assert not vpn.is_active() and not vpn.is_active()
    assert lines == ["vpn: the VPN helper says the tunnel is down: reconnect failed: the server ended the session"]


# -- SSH ----------------------------------------------------------------------------------------------------------

def test_the_ssh_logins_end_is_said_with_its_exit_code():
    lines: list[str] = []
    m = ssh.SshMaster(cluster(), "jdoe", {}, lines.append)
    proc = SimpleNamespace(stderr=iter(["Timeout, server login.example.edu not responding.\n"]),
                           wait=lambda timeout=None: 255)
    m._read_errors(proc)
    assert lines == ["ssh: Timeout, server login.example.edu not responding.",
                     "ssh: the SSH login ended (exit code 255)"]


def test_a_quick_shell_that_doesnt_start_says_so(monkeypatch):
    lines: list[str] = []
    m = ssh.SshMaster(cluster(), "jdoe", {}, lines.append)

    def broken(**kw):
        raise FastShellError("fast shell did not start")

    monkeypatch.setattr(m, "_new_shell", broken)
    assert m._take_shell() is None
    assert lines == ["ssh: a quick shell on the login node didn't start (fast shell did not start); plain ssh for 2 "
                     "minutes"]


def test_asyncssh_says_when_the_cluster_closed_the_connection():
    ssh_async = pytest.importorskip("hpc_hub.core.ssh_async")
    lines: list[str] = []
    m = SimpleNamespace(_conn=object(), _lost=False, log=lines.append)
    ssh_async._Client(m).connection_lost(None)
    assert m._lost and lines == ["ssh: the cluster closed the connection"]
    lines.clear()
    m._conn = None  # stop() closed it: nothing to say
    ssh_async._Client(m).connection_lost(None)
    assert lines == []


def test_asyncssh_that_doesnt_close_says_so(monkeypatch):
    ssh_async = pytest.importorskip("hpc_hub.core.ssh_async")
    lines: list[str] = []
    m = ssh_async.AsyncSshMaster(cluster(), "jdoe", {}, lines.append)
    m._conn = SimpleNamespace(close=lambda: None)

    def stuck(awaitable, timeout=None):
        awaitable.close()
        raise TimeoutError("15 s")

    monkeypatch.setattr(ssh_async, "call", stuck)
    m.stop()
    assert lines == ["ssh: closing the connection didn't finish: TimeoutError: 15 s"]


def test_askpass_says_why_it_had_no_answer(monkeypatch, capsys):
    monkeypatch.delenv("HPC_HUB_ASKPASS_SOCK", raising=False)
    monkeypatch.setattr(askpass.sys, "argv", ["askpass", "Password: "])
    assert askpass.main() == 1
    assert "hpc-hub askpass: not started by HPC Hub" in capsys.readouterr().err


def test_a_port_that_opens_with_no_ssh_server_says_so(monkeypatch):
    """Off campus a firewall can take the connection on port 22 with nothing behind it: the VPN then connects, and
    the log says why (the campus check, session.py _answers_directly)."""
    from hpc_hub.connect import network

    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        port = srv.getsockname()[1]
        silent = threading.Thread(target=lambda: srv.accept()[0].sendall(b"HTTP/1.1 200 OK\r\n\r\n"), daemon=True)
        silent.start()
        assert not network.ssh_greets("127.0.0.1", port, timeout=2)
        assert "isn't an SSH server" in network.last_failure()


def test_without_nmcli_no_vpn_of_networkmanagers_is_up_and_the_log_says_why(monkeypatch):
    """A computer with no NetworkManager (Windows, macOS, a Linux without it): picking up the connection from before
    asked nmcli, which raised, so HPC Hub's own VPN from before wasn't picked up (CI, 2026-12-06)."""
    from hpc_hub.connect import vpn as vpn_mod
    from hpc_hub.core.config import ClusterConfig

    def missing(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "nmcli")

    monkeypatch.setattr(vpn_mod.subprocess, "run", missing)
    lines: list[str] = []
    cfg = ClusterConfig(id="wulver", name="Wulver", host="login.example.edu")
    assert vpn_mod.Vpn(cfg, lines.append).is_active() is False
    assert any("nmcli" in line and "isn't installed" in line for line in lines), lines
