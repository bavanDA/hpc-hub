"""Every way a cluster connection breaks and comes back, on make-believe programs, so it runs on Windows, macOS and
Linux alike. Owner, 2026-12-06: "vpn that keeps getting disconnected, or even close ssh make my friend that she is
windows keep annoying, so please write full tests and check every scenario".

The real session (connect/session.py), the real HPC Hub VPN (connect/vpn_local.py: its note, its resume, how it
stops on each system) and the real reconnect wait (api/reconnect.py) run against a World: the computer's processes
(openconnect and the forwarder, by program name), the VPN gateway (which sign-ins it still takes), the network
(up, campus or not) and the cluster's SSH login. Each test checks what happened and that the connection log says
so: no outcome is silent."""

import os
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from hpc_hub.api import reconnect
from hpc_hub.connect import duo_pushes, messages, vpn_android, vpn_helper, vpn_local, vpn_sso
from hpc_hub.connect import session as session_mod
from hpc_hub.connect.session import LOST, ClusterSession, State
from hpc_hub.connect.vpn import NeedsWebLogin, VpnError
from hpc_hub.core import ssh_async, tunnels
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.credentials import Login
from hpc_hub.core.ssh import SshError
from hpc_hub.core.text import t

from .local_servers import Authority, Server

PIN = "pin-sha256:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU="  # a server pin as openconnect gives it

HOST, GATEWAY = "login.example.edu", "vpn.example.edu"
REAL_SSH_ANSWERS = vpn_android.ssh_answers  # the world below replaces them; scenario 16 wants them back
RIDE_OUT = session_mod.RIDE_OUT  # the app's own, which the world below makes short
REAL_GATEWAY_ANSWERS = getattr(vpn_sso, "gateway_answers", None)
DUO = "Duo two-factor login for jdoe\n\n 1. Duo Push to XXX-XXX-0042\n 2. Phone call\n\nPasscode or option (1-2): "
REAL_EARLIER_REQUEST = ClusterSession._wait_for_earlier_request
FIRST_PID = 9_000_000  # never a real process: Linux's pids end at 4194304


# -- the world: processes, the gateway, the network, the cluster ----------------------------------------------

class Proc:
    """openconnect as Popen sees it."""

    def __init__(self, world: "World", pid: int):
        self.world, self.pid, self.returncode = world, pid, None
        self.stdin = SimpleNamespace(write=self._cookie, close=lambda: None)

    def _cookie(self, data: bytes) -> None:
        cookie = data.decode().strip()
        self.world.tunnels[self.pid]["cookie"] = cookie
        if cookie not in self.world.valid:  # the gateway says no: openconnect ends at once
            self.world.events.append("gateway refused the sign-in")
            self.world.exit(self.pid)

    def poll(self):
        if self.pid not in self.world.procs and self.returncode is None:
            self.returncode = 1
        return self.returncode

    def wait(self, timeout=None):
        return self.poll()


class World:
    def __init__(self, oc_name: str, tunnel_name: str, windows: bool):
        self.oc_name, self.tunnel_name, self.windows = oc_name, tunnel_name, windows
        self.net = True  # the laptop has a network
        self.campus = False  # the login node answers without a VPN
        self.firewall = False  # off campus, something accepts TCP on port 22 but no SSH server answers
        self.procs: dict[int, str] = {}  # pid -> program name
        self.tunnels: dict[int, dict] = {}  # openconnect pid -> {"port", "fwd", "cookie"}
        self.valid: set[str] = set()  # sign-ins the gateway still takes
        self.events: list[str] = []
        self.signed = 0
        self.next_pid = FIRST_PID
        self.next_port = 41000
        self.port = 0
        self.ssh: dict | None = None  # the cluster's login: {"port": local port or 0, "owner": FakeMaster}
        self.shared_ssh = True  # OpenSSH's ControlMaster outlives the window; asyncssh's login (Windows) doesn't
        self.duo = "approve"  # the SSH login's Duo: approve, late (no answer in time)
        self.vpn_duo = "approve"
        self.ssh_stall = False  # the SSH server takes the connection but the login never gets anywhere
        self.born: dict[int, str] = {}  # pid -> when it started
        self.login_stuck = False  # the login from before gives no answer, whatever the VPN does

    # processes
    def spawn(self, name: str) -> int:
        self.next_pid += 4
        self.procs[self.next_pid] = name
        self.born[self.next_pid] = f"tick {self.next_pid}"
        return self.next_pid

    def image(self, pid: int) -> str:
        return self.procs.get(pid, "")

    def started(self, pid: int) -> str:
        return self.born.get(pid, "") if pid in self.procs else ""

    def exit(self, pid: int) -> None:
        """A process ends; openconnect's forwarder goes with it, and the SSH login through it."""
        self.procs.pop(pid, None)
        tunnel = self.tunnels.get(pid)
        if tunnel:
            self.procs.pop(tunnel["fwd"], None)
            self._cut(tunnel["port"])

    def _cut(self, port: int) -> None:
        if self.ssh and self.ssh["port"] == port:
            self.events.append("ssh login ended")
            self.ssh = None

    def kill(self, pid: int, sig: int) -> None:
        if pid not in self.procs:
            raise ProcessLookupError(pid)
        if sig == getattr(signal, "SIGUSR2", None) and pid in self.tunnels:
            return self.reconnect(pid)
        self.events.append(f"kill {self.procs[pid]} {'TERM' if sig == signal.SIGTERM else 'KILL'}")
        tunnel = self.tunnels.get(pid)
        # openconnect logs out, then ends. Not on Windows, and not when these tests run on a real Windows: there
        # os.kill's SIGTERM is TerminateProcess (and SIGKILL doesn't exist, so _drop sends it), which ends it with
        # no logout (CI, 2026-12-06: the fake logged out on Windows, so its resume was refused)
        if tunnel and sig == signal.SIGTERM and not self.windows and sys.platform != "win32":
            self.logout(tunnel)
        for oc, tun in self.tunnels.items():
            if tun["fwd"] == pid and oc in self.procs:  # the forwarder hangs up: openconnect logs out and ends
                self.procs.pop(pid, None)
                self.logout(tun)
                self.exit(oc)
                return
        self.exit(pid)

    def reconnect(self, pid: int) -> None:
        """SIGUSR2: openconnect drops its link and gets back in with the sign-in it has. It ends (with no logout)
        only when the gateway no longer takes that sign-in; its forwarder and the login through it go on."""
        self.events.append("openconnect told to reconnect")
        tunnel = self.tunnels[pid]
        if self.net and tunnel.get("cookie") not in self.valid:
            self.exit(pid)
        elif self.net and tunnel.get("dead") == "link":  # a new link carries data again; other faults stay
            tunnel["dead"] = False

    def logout(self, tunnel: dict) -> None:
        if tunnel.get("cookie") in self.valid:
            self.valid.discard(tunnel["cookie"])
            self.events.append("vpn logged out")

    def openconnects(self) -> list[int]:
        return [pid for pid, name in self.procs.items() if name == self.oc_name]

    # the network
    def carries(self, port: int) -> bool:
        """The tunnel on this local port reaches the cluster's SSH server."""
        for oc, tun in self.tunnels.items():
            if tun["port"] == port and oc in self.procs and tun["fwd"] in self.procs:
                return self.net and tun.get("cookie") in self.valid and not tun.get("dead")
        return False

    def reachable(self, host: str, port: int, timeout: float = 3.0) -> bool:
        if host == GATEWAY:
            return self.net
        return self.net and (self.campus or self.firewall)

    def greets(self, host: str, port: int, timeout: float = 5.0) -> bool:
        return self.net and self.campus and host == HOST

    def hears_nothing(self, host: str, port: int, timeout: float = 5.0, forwarded: bool = False) -> bool:
        return not (self.carries(port) if forwarded else self.greets(host, port))

    def network_back(self, cfg) -> bool:
        return self.net


def make_master(world: World):
    class FakeMaster:
        """The SSH login: Duo on start, through HPC Hub's VPN when it is up (tunnels.local_port), else directly."""

        def __init__(self, cfg, username, env, log, ask=None):
            self.cfg, self.ask, self.log, self.work_node = cfg, ask, log, ""

        def start(self, timeout=180, cancelled=lambda: False):
            port = tunnels.local_port(self.cfg.host, self.cfg.port) or 0
            if world.ssh_stall or port and not world.carries(port) or not port and not world.greets(HOST, 22):
                world.events.append("ssh timed out")
                self.log(f"ssh: {t('backend.ssh.loginTimedOut')}")  # as both real logins say it
                raise SshError(t("backend.ssh.loginTimedOut"))
            answer = self.ask(DUO) if self.ask else None
            world.events.append("ssh duo")
            if answer is None:
                raise SshError(t("backend.ssh.cancelled"))
            while world.duo == "wait":  # the push is on the phone, not approved yet
                if cancelled():
                    raise SshError(t("backend.ssh.cancelled"))
                time.sleep(0.01)
            if world.duo == "late":
                raise SshError(t("backend.ssh.loginTimedOut"))
            world.ssh = {"port": port, "owner": self}

        def alive(self):
            return world.ssh is not None and (world.shared_ssh or world.ssh["owner"] is self)

        def on_login(self, command, timeout=60, fast=None):
            port = world.ssh["port"] if world.ssh else 0
            ok = self.alive() and not world.login_stuck and (world.carries(port) if port else world.greets(HOST, 22))
            return subprocess.CompletedProcess(command, 0 if ok else 255, "", "")

        def stop(self):
            if world.ssh and world.ssh["owner"] is self:
                world.ssh = None

        def find_slurm(self):
            return True

    return FakeMaster


class Listener:
    def __init__(self, lost=None):
        self.states, self.lines, self.asked = [], [], []
        self.duo_for = []  # while Duo waited: which sign-in the window was told it is for
        self.done = threading.Event()
        self._lost = lost

    def state_changed(self, s):
        self.states.append((s.state, s.detail))
        if s.state == State.DUO:
            self.duo_for.append(s.duo_for)
        else:
            assert s.duo_for == "", (s.state, s.duo_for)  # only while Duo waits
        if s.state in (State.CONNECTED, State.ERROR, State.DISCONNECTED) and not s.waiting:
            self.done.set()

    def log(self, s, line):
        self.lines.append(line)

    def ask(self, s, prompt):
        self.asked.append(prompt)
        return None

    def code(self, s, prompt, note="", auto=True):
        return None

    def lost(self, s):
        if self._lost:
            self._lost(s)

    def said(self, words: str) -> bool:
        return any(words in line for line in self.lines)


@pytest.fixture(params=["windows", "linux", "mac"])
def world(request, tmp_path, monkeypatch):
    """HPC Hub's own VPN on a make-believe Windows, Linux or macOS, whatever this computer is."""
    name = request.param
    win = name == "windows"
    oc_name = "openconnect.exe" if win else "openconnect"
    tunnel_name = "hpc-hub-vpn-tunnel.exe" if win else "hpc-hub-vpn-tunnel"
    folder = tmp_path / "vpn"
    folder.mkdir()
    for f in (oc_name, tunnel_name):
        (folder / f).write_text("")
    monkeypatch.setenv("HPC_HUB_VPN_DIR", str(folder))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    for flag, on in (("WINDOWS", win), ("MAC", name == "mac"), ("LINUX", name == "linux")):
        monkeypatch.setattr(vpn_local, flag, on)
    monkeypatch.setattr(vpn_local, "OPENCONNECT", oc_name)
    monkeypatch.setattr(vpn_local, "TUNNEL", tunnel_name)
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: False)

    w = World(oc_name, tunnel_name, win)
    w.shared_ssh = not win  # Windows signs in with asyncssh, inside the backend
    monkeypatch.setattr(vpn_android, "_started", {})
    monkeypatch.setattr(vpn_android, "_stoppers", {})
    monkeypatch.setattr(vpn_android, "_signed", {})
    monkeypatch.setattr(tunnels, "_ports", {})
    monkeypatch.setattr(vpn_local, "image", w.image)
    monkeypatch.setattr(vpn_local, "started", w.started, raising=False)
    monkeypatch.setattr(os, "kill", w.kill)
    monkeypatch.setattr(vpn_android, "UP_TIMEOUT", 3)
    monkeypatch.setattr(vpn_android, "RESUME_TIMEOUT", 3)

    def free_port():
        w.next_port += 1
        w.port = w.next_port
        return w.port

    def spawn(self, argv):
        pid = w.spawn(oc_name)
        fwd = w.spawn(tunnel_name)
        self._pid_file().write_text(str(fwd))  # the forwarder's --pid-file
        w.tunnels[pid] = {"port": w.port, "fwd": fwd}
        return Proc(w, pid)

    def authenticate(self, username, password, ask=None, on_duo=None, cancelled=lambda: False, env=None, duo=None):
        w.events.append("vpn sign-in")
        if duo:
            duo(DUO, 1)
        while w.vpn_duo == "wait":  # the push is on the phone, not approved yet
            if cancelled():
                raise VpnError(t("backend.vpn.cancelled"))
            time.sleep(0.01)
        if w.vpn_duo != "approve":
            raise VpnError(t("backend.vpn.loginTimedOut"))
        w.signed += 1
        cookie = f"cookie-{w.signed}"
        w.valid.add(cookie)
        return {"COOKIE": cookie, "HOST": GATEWAY, "FINGERPRINT": PIN}

    monkeypatch.setattr(vpn_android, "free_port", free_port)
    monkeypatch.setattr(vpn_android, "tunnel_argv", lambda cfg, auth, oc, script, extra: [oc, "--script", script])
    monkeypatch.setattr(vpn_android, "ssh_answers", lambda port, timeout=5: w.carries(port))
    monkeypatch.setattr(session_mod, "ssh_answers", lambda port, timeout=5: w.carries(port))
    monkeypatch.setattr(vpn_local.LocalVpn, "_spawn", spawn)
    monkeypatch.setattr(vpn_local.LocalVpn, "_pump", lambda self, proc, last: None)
    monkeypatch.setattr(vpn_local.LocalVpn, "authenticate", authenticate)
    monkeypatch.setattr(session_mod, "reachable", w.reachable)
    if hasattr(session_mod, "ssh_greets"):
        monkeypatch.setattr(session_mod, "ssh_greets", w.greets)
    monkeypatch.setattr(session_mod, "hears_nothing", w.hears_nothing, raising=False)
    monkeypatch.setattr(vpn_sso, "gateway_answers", lambda host, port, timeout=5.0: w.net, raising=False)
    monkeypatch.setattr(session_mod, "route_device", lambda host: "")
    monkeypatch.setattr(session_mod, "network_name", lambda dev: "")
    monkeypatch.setattr(session_mod, "new_master", make_master(w))
    monkeypatch.setattr(session_mod, "RIDE_POLL", 0.01)
    monkeypatch.setattr(session_mod, "RIDE_OUT", 0.2)
    monkeypatch.setattr(session_mod.time, "sleep", lambda s: threading.Event().wait(min(s, 0.01)))
    # the node side is tests of its own (test_session, test_after_sleep): here a job that runs on
    monkeypatch.setattr(ClusterSession, "_read_limits", lambda self: None)
    monkeypatch.setattr(ClusterSession, "_job_running", lambda self, job: True)
    monkeypatch.setattr(ClusterSession, "_reuse_running_job", lambda self, quiet=False: False)
    monkeypatch.setattr(ClusterSession, "_wait_for_earlier_request", lambda self: False)
    yield w
    w.procs.clear()  # nothing real ever ran; nothing is left to end


def cluster() -> ClusterConfig:
    cfg = ClusterConfig(id="wulver", name="Wulver", host=HOST, request_node_on_connect=False)
    cfg.vpn.enabled, cfg.vpn.gateway = True, GATEWAY
    return cfg


ASKPASS = SimpleNamespace(register=lambda handler: "token", unregister=lambda token: None, env=lambda token: {})


def new_session(rec: Listener | None = None) -> tuple[ClusterSession, Listener]:
    rec = rec or Listener()
    return ClusterSession(cluster(), ASKPASS, rec), rec


def wait(s: ClusterSession, rec: Listener, timeout: float = 60) -> None:
    assert rec.done.wait(timeout), rec.lines
    if s._thread:
        s._thread.join(timeout)
    rec.done.clear()


def connected(world: World, job: str = "") -> tuple[ClusterSession, Listener]:
    """Connect pressed: the VPN signs in (Duo), then SSH (Duo); a job runs on n0042."""
    s, rec = new_session()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s, rec)
    assert s.state == State.CONNECTED and s.vpn_used, rec.lines
    assert world.events == ["vpn sign-in", "ssh duo"], world.events
    if job:
        from hpc_hub.compute.slurm import Allocation
        s.allocation = Allocation(job_id=job, node="n0042")
    world.events.clear()
    rec.lines.clear()
    return s, rec


def again(s: ClusterSession, rec: Listener, auto: bool = True, quiet: bool = False) -> None:
    """The drop was noticed and the session connects again (by itself, as reconnect.py does, or Reconnect)."""
    s.state = State.CONNECTED
    s.mark_lost()
    assert s.state == State.ERROR and s.detail == LOST
    rec.done.clear()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"), auto=auto, quiet=quiet)
    wait(s, rec)


def tunnel(world: World) -> dict:
    (oc,) = world.openconnects()
    return world.tunnels[oc]


def disconnect(s: ClusterSession, rec: Listener) -> None:
    done = threading.Event()
    s.disconnect(on_done=done.set)
    assert done.wait(20)


# -- 1. SSH dies, the VPN stays ---------------------------------------------------------------------------------

def test_1_ssh_login_dies_while_the_vpn_stays_up_reconnects_on_the_same_vpn_and_job(world):
    s, rec = connected(world, job="4242")
    oc = world.openconnects()
    world.ssh = None  # the cluster ended the login (or its keepalives gave up)
    assert not s.healthy()
    again(s, rec)
    assert s.state == State.CONNECTED, rec.lines
    assert world.events == ["ssh duo"], world.events  # no VPN sign-in, no VPN restart
    assert world.openconnects() == oc and world.signed == 1
    assert s.allocation.job_id == "4242"
    assert rec.said("VPN already up") and rec.said("Reusing job 4242 on n0042")
    disconnect(s, rec)


# -- 2 and 3. the tunnel or openconnect dies --------------------------------------------------------------------

def test_2_forwarder_gone_while_openconnect_stays_resumes_with_the_same_sign_in(world):
    s, rec = connected(world, job="4242")
    world.exit(tunnel(world)["fwd"])  # the forwarder crashed; openconnect runs on, carrying nothing
    assert s.vpn.is_active() and not s.healthy()
    again(s, rec)
    assert s.state == State.CONNECTED, rec.lines
    assert "vpn sign-in" not in world.events and world.signed == 1, world.events  # no Duo for the VPN
    assert len(world.openconnects()) == 1
    assert rec.said("doesn't answer through it") and rec.said("VPN connected again, with the same sign-in")
    disconnect(s, rec)


def test_2_resume_the_gateway_refuses_means_one_new_sign_in_and_the_log_says_so(world):
    s, rec = connected(world)
    world.exit(tunnel(world)["fwd"])
    world.valid.clear()  # the gateway ended the session meanwhile
    again(s, rec)
    assert s.state == State.CONNECTED, rec.lines
    assert world.events.count("vpn sign-in") == 1 and len(world.openconnects()) == 1, world.events
    assert rec.said("doesn't answer through it") and rec.said("vpn: ")
    disconnect(s, rec)


def test_2_with_a_vpn_web_sign_in_a_refused_resume_leaves_it_lost_with_reconnect(world, monkeypatch):
    """Reconnecting by itself never opens a sign-in page: the card says Connection lost, and Reconnect is yours."""
    from hpc_hub.connect import vpn_sso
    from hpc_hub.connect.vpn import NeedsWebLogin

    s, rec = connected(world)
    world.exit(tunnel(world)["fwd"])
    world.valid.clear()

    def web(self, *a, **k):
        raise NeedsWebLogin("web")

    monkeypatch.setattr(vpn_local.LocalVpn, "authenticate", web)
    monkeypatch.setattr(vpn_sso, "start", lambda gateway, ua: object())
    again(s, rec)
    assert (s.state, s.detail) == (State.ERROR, LOST), rec.lines
    assert rec.said("press Reconnect") and not world.openconnects()


def test_3_openconnect_dies_the_vpn_comes_back_with_its_sign_in(world):
    s, rec = connected(world, job="4242")
    world.exit(world.openconnects()[0])  # openconnect crashed (the forwarder went with it)
    assert not s.vpn.is_active() and not s.healthy()
    again(s, rec)
    assert s.state == State.CONNECTED, rec.lines
    assert "vpn sign-in" not in world.events and world.signed == 1, world.events
    assert rec.said("VPN connected again with the sign-in it had, so no Duo")
    assert len(world.openconnects()) == 1 and s.allocation.job_id == "4242"
    disconnect(s, rec)


def test_3_disconnect_after_openconnect_died_ends_nothing_else_and_leaves_no_note(world):
    s, rec = connected(world)
    world.exit(world.openconnects()[0])
    world.events.clear()
    disconnect(s, rec)
    assert s.state == State.DISCONNECTED and not world.procs, world.events
    assert not any(e.startswith("kill") for e in world.events), world.events
    assert vpn_android._read_state("wulver") is None


# -- 4. the VPN is up but the cluster doesn't answer through it (the Windows tester's log, 2026-12-05) ------------

def test_4_up_but_silent_with_no_sign_in_in_memory_logs_out_before_signing_in_again(world):
    """The VPN came from an earlier window (its note), so this one has no sign-in to start it again with. It ends
    with a proper logout, so the gateway frees that session before the new sign-in (2026-12-06)."""
    if sys.platform == "win32" and not world.windows:  # Linux's and macOS's logout is SIGTERM, which real Windows
        pytest.skip("can't send: there it ends the program with no logout (the [windows] case runs)")
    s, rec = connected(world)
    old = tunnel(world)
    old["dead"] = True  # the network moved under it: openconnect runs on, nothing gets through
    vpn_android._signed.clear()  # a new window: the sign-in lived in the old one's memory
    again(s, rec, auto=False)
    assert s.state == State.CONNECTED, rec.lines
    assert rec.said("doesn't answer through it")
    assert old["cookie"] not in world.valid, f"the old VPN session was left signed in on the gateway: {world.events}"
    assert world.events.count("vpn sign-in") == 1 and len(world.openconnects()) == 1, world.events
    disconnect(s, rec)


def test_4_off_campus_a_port_that_opens_but_never_says_ssh_is_not_the_campus(world):
    """2026-12-05, Windows: "The VPN is up, but wulver.njit.edu doesn't answer through it. Starting the VPN again."
    then "On the campus network, wulver.njit.edu is reachable directly, skipping VPN", then "SSH login timed out"
    and "Duo wasn't approved in time". Off campus, a firewall (or a captive portal) took the TCP connection on port
    22 but no SSH server was behind it: the campus check took an open port for the cluster."""
    s, rec = connected(world)
    world.exit(tunnel(world)["fwd"])
    vpn_android._signed.clear()  # nothing to resume with
    world.firewall = True
    again(s, rec, auto=False)
    assert not rec.said("skipping VPN"), rec.lines
    assert world.events.count("vpn sign-in") == 1, world.events
    assert s.state == State.CONNECTED and s.vpn_used, rec.lines
    disconnect(s, rec)


def test_4_on_campus_the_vpn_is_left_out_for_real_and_the_log_says_so(world):
    s, rec = connected(world)
    world.exit(tunnel(world)["fwd"])
    vpn_android._signed.clear()
    world.campus = True
    again(s, rec, auto=False)
    assert s.state == State.CONNECTED and not s.vpn_used, rec.lines
    assert rec.said("reachable directly") and rec.said("skipping VPN") and "vpn sign-in" not in world.events
    assert not world.openconnects()
    disconnect(s, rec)


def test_4_an_ssh_login_that_timed_out_before_duo_asked_does_not_blame_duo(world):
    """No Duo was ever asked (the cluster took the connection but the login never got that far), so "Duo wasn't
    approved in time" sent her to her phone for a push that never came."""
    s, rec = connected(world)
    world.ssh = None
    world.ssh_stall = True
    again(s, rec, auto=False)
    assert s.state == State.ERROR and "ssh duo" not in world.events, world.events
    assert s.detail == t("backend.connect.signInTooSlow"), s.detail
    assert rec.said(t("backend.ssh.loginTimedOut"))


def test_4_an_ssh_login_that_timed_out_at_duo_still_says_duo(world):
    s, rec = connected(world)
    world.ssh = None
    world.duo = "late"
    again(s, rec, auto=False)
    assert (s.state, s.detail) == (State.ERROR, t("backend.connect.duoTooSlow"))


# -- 5. sleep and wake ----------------------------------------------------------------------------------------------

def test_5_wake_with_the_vpn_and_the_login_kept_goes_on_without_any_duo(world):
    s, rec = connected(world, job="4242")
    world.net = False  # asleep
    assert not s.healthy()
    world.net = True  # awake: openconnect got back in with its sign-in, the login answers again
    again(s, rec, auto=True)
    assert s.state == State.CONNECTED, rec.lines
    assert world.events == [], world.events
    assert rec.said("Still signed in to the cluster, so no Duo this time")
    disconnect(s, rec)


def test_5_wake_with_the_login_alive_but_slow_to_answer_waits_for_it(world, monkeypatch):
    s, rec = connected(world, job="4242")
    monkeypatch.setattr(session_mod, "RIDE_OUT", RIDE_OUT)  # the app's own: the wait ends by the answer, on any machine
    looks = []

    def look(ssh):  # the Wi-Fi comes back while the login is waited for
        looks.append(rec.said("no Duo if it does"))
        world.net = world.net or looks.count(True) == 3
        return link_works(ssh)
    link_works = session_mod.link_works
    monkeypatch.setattr(session_mod, "link_works", look)
    world.net = False
    s.state = State.CONNECTED
    s.mark_lost()
    rec.done.clear()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"), auto=True)
    wait(s, rec)
    assert s.state == State.CONNECTED and world.events == [], (world.events, rec.lines)
    assert rec.said("no Duo if it does")
    disconnect(s, rec)


def test_5_wake_with_the_vpn_session_expired_signs_in_once_and_says_why(world):
    """A sign-in that may ask (Reconnect pressed, or the phone app in sight): Duo once. Nothing more."""
    s, rec = connected(world, job="4242")
    world.valid.clear()  # the gateway ended the session while the laptop slept
    world.exit(world.openconnects()[0])  # openconnect gave up getting back in
    again(s, rec, auto=True)
    assert s.state == State.CONNECTED, rec.lines
    assert world.events.count("vpn sign-in") == 1 and world.events.count("ssh duo") == 1, world.events
    assert len(world.openconnects()) == 1 and s.allocation.job_id == "4242"
    disconnect(s, rec)


def test_5_quiet_try_with_the_vpn_expired_asks_nothing_and_waits_for_you(world):
    """The phone in your pocket (quiet): no Duo push, no VPN sign-in; the card says lost until you come back."""
    s, rec = connected(world)
    world.valid.clear()
    world.exit(world.openconnects()[0])
    world.events.clear()
    again(s, rec, auto=True, quiet=True)
    assert (s.state, s.detail, s.held) == (State.ERROR, LOST, True), rec.lines
    assert world.events == [] and not world.openconnects(), world.events
    assert rec.said("waits until you open HPC Hub")


def test_5_quiet_try_with_the_login_kept_goes_on(world):
    s, rec = connected(world)
    again(s, rec, auto=True, quiet=True)
    assert s.state == State.CONNECTED and world.events == [], rec.lines


def test_5_wake_with_the_vpn_kept_but_the_login_gone_asks_only_ssh_duo(world):
    s, rec = connected(world, job="4242")
    world.ssh = None
    again(s, rec, auto=True)
    assert s.state == State.CONNECTED and world.events == ["ssh duo"], world.events
    assert rec.said("VPN already up")
    disconnect(s, rec)


# -- 6. another network ---------------------------------------------------------------------------------------------

def test_6_another_wifi_openconnect_gets_back_in_and_nothing_is_asked(world):
    """openconnect reconnects by itself with its sign-in (--reconnect-timeout); the login inside the tunnel goes
    on. A health check meanwhile may fail once; the next one passes."""
    s, rec = connected(world)
    world.net = False
    assert not s.healthy()
    world.net = True
    assert s.healthy()
    assert world.events == [] and len(world.openconnects()) == 1
    disconnect(s, rec)


# -- 7, 8, 9. the window closes and opens again -------------------------------------------------------------------

def close_window(world: World) -> None:
    """The backend ends: the VPN lives on (its note), the sign-in in memory doesn't, nor asyncssh's login."""
    vpn_android._started.clear()
    vpn_android._stoppers.clear()
    vpn_android._signed.clear()
    tunnels._ports.clear()
    if not world.shared_ssh:
        world.ssh = None


def test_7_the_next_window_picks_up_the_vpn_and_the_login(world):
    s, _ = connected(world)
    close_window(world)
    s2, rec2 = new_session()
    s2.adopt("jdoe")
    if world.shared_ssh:  # OpenSSH's login outlived the window
        assert s2.state == State.CONNECTED and s2.ssh and s2.vpn_used, rec2.lines
        assert rec2.said("Picked up running SSH session")
    else:  # Windows: the VPN is there, the login went with the window; Connect asks SSH's Duo only
        assert s2.state == State.DISCONNECTED and rec2.said("HPC Hub's own VPN is still up from before")
        s2.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
        wait(s2, rec2)
        assert s2.state == State.CONNECTED and rec2.said("VPN already up")
    assert "vpn sign-in" not in world.events and len(world.openconnects()) == 1, world.events
    disconnect(s2, rec2)
    assert not world.openconnects()


def test_8_the_vpn_died_while_no_window_was_open(world):
    connected(world)
    close_window(world)
    world.exit(world.openconnects()[0])
    s2, rec2 = new_session()
    s2.adopt("jdoe")
    assert s2.state == State.DISCONNECTED and not s2.vpn_used
    s2.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s2, rec2)
    assert s2.state == State.CONNECTED, rec2.lines
    assert world.events.count("vpn sign-in") == 1 and len(world.openconnects()) == 1, world.events
    assert vpn_android._read_state("wulver")["pid"] == world.openconnects()[0]  # the new one's note
    disconnect(s2, rec2)
    assert not world.openconnects() and vpn_android._read_state("wulver") is None


def test_9_after_an_update_the_next_window_takes_up_the_vpn_from_the_older_copy(world, tmp_path, monkeypatch):
    """The VPN runs from the older version's copy; the new HPC Hub's programs are elsewhere and named the same."""
    connected(world)
    close_window(world)
    newer = tmp_path / "newer"
    newer.mkdir()
    for f in (world.oc_name, world.tunnel_name):
        (newer / f).write_text("new")
    monkeypatch.setenv("HPC_HUB_VPN_DIR", str(newer))
    s2, rec2 = new_session()
    assert s2.vpn.openconnect.startswith(str(newer))
    assert s2.vpn.is_active()
    s2.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s2, rec2)
    assert s2.state == State.CONNECTED and "vpn sign-in" not in world.events, world.events
    disconnect(s2, rec2)
    assert not world.openconnects()


# -- 10. a note that points at another program ----------------------------------------------------------------------

def test_10_a_stale_note_pointing_at_another_program_is_not_a_vpn_and_nothing_is_ended(world):
    run = vpn_android._state_file("wulver")
    stranger = world.spawn("firefox.exe" if world.windows else "firefox")
    run.write_text(f'{{"pid": {stranger}, "port": 41999}}')
    vpn_local.LocalVpn(cluster(), print)._pid_file().write_text(str(stranger))
    s, rec = new_session()
    s.adopt("jdoe")
    assert s.state == State.DISCONNECTED
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s, rec)
    assert s.state == State.CONNECTED, rec.lines
    assert stranger in world.procs and not any("firefox" in e for e in world.events), world.events
    disconnect(s, rec)


def test_10_another_clusters_vpn_on_a_reused_pid_is_left_alone(world):
    """After a restart (Windows keeps the notes) the pid in wulver's old note is now another cluster's openconnect:
    wulver must not take it for its own VPN, nor end it."""
    from hpc_hub.connect import vpn_android as va
    other = world.spawn(world.oc_name)
    other_fwd = world.spawn(world.tunnel_name)
    world.tunnels[other] = {"port": 45000, "fwd": other_fwd, "cookie": "other"}
    world.valid.add("other")
    va._state_file("lochness").write_text(f'{{"pid": {other}, "port": 45000}}')
    va._state_file("wulver").write_text(  # stale: its openconnect ended with the restart, the pid is lochness's now
        f'{{"pid": {other}, "port": 45000, "since": "before the restart"}}')
    s, rec = new_session()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s, rec)
    assert other in world.procs and "other" in world.valid, world.events
    disconnect(s, rec)
    assert other in world.procs


# -- 11. Duo times out, or you stop the sign-in -----------------------------------------------------------------

def test_11_duo_too_slow_mid_reconnect_says_so_keeps_the_vpn_and_reconnect_works(world):
    s, rec = connected(world, job="4242")
    world.ssh = None
    world.duo = "late"
    again(s, rec, auto=True)
    assert (s.state, s.detail) == (State.ERROR, t("backend.connect.duoTooSlow")), rec.lines
    assert s.ssh is None and s.vpn_used and len(world.openconnects()) == 1
    assert rec.said(t("backend.connect.duoTooSlow"))
    world.duo = "approve"
    rec.done.clear()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))  # Reconnect
    wait(s, rec)
    assert s.state == State.CONNECTED and s.allocation.job_id == "4242", rec.lines
    disconnect(s, rec)


def test_11_vpn_duo_too_slow_mid_reconnect_leaves_no_vpn_and_reconnect_works(world):
    s, rec = connected(world)
    world.valid.clear()
    world.exit(world.openconnects()[0])
    world.vpn_duo = "late"
    again(s, rec, auto=True)
    assert s.state == State.ERROR and s.detail == t("backend.connect.vpnTooSlow"), (s.detail, rec.lines)
    assert not world.openconnects() and s.ssh is None
    world.vpn_duo = "approve"
    rec.done.clear()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s, rec)
    assert s.state == State.CONNECTED and len(world.openconnects()) == 1, rec.lines
    disconnect(s, rec)


def test_11_stopping_the_sign_in_while_duo_waits_is_cancelled_and_reconnect_works(world):
    s, rec = connected(world, job="4242")
    world.ssh = None
    world.duo = "wait"
    s.state = State.CONNECTED
    s.mark_lost()
    rec.done.clear()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"), auto=True)
    deadline = time.monotonic() + 30
    while "ssh duo" not in world.events and time.monotonic() < deadline:
        time.sleep(0.01)
    assert s.state == State.DUO
    s.cancel()  # Stop signing in
    wait(s, rec)
    assert (s.state, s.detail) == (State.DISCONNECTED, messages.CANCELLED), rec.lines
    assert rec.said(messages.CANCELLED) and s.ssh is None and len(world.openconnects()) == 1
    world.duo = "approve"
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))  # Reconnect
    wait(s, rec)
    assert s.state == State.CONNECTED and s.allocation.job_id == "4242", rec.lines
    disconnect(s, rec)


@pytest.mark.parametrize("ends", ["fails", "signs in", "wants a web page"])
def test_11_a_sign_in_that_was_given_up_stays_given_up_when_the_next_one_begins(world, monkeypatch, ends):
    """Its thread can still be in a question when Reconnect is pressed: the VPN's program behind it is ended all the
    same (vpn.end_stale_sign_ins asks from the next one's thread), and how it ends changes nothing on the card."""
    given_up, stuck, inside = [], threading.Event(), threading.Event()
    sign_in = vpn_local.LocalVpn.authenticate

    def authenticate(self, *args, cancelled, **kwargs):
        given_up.append(cancelled)
        if len(given_up) == 1:
            inside.set()
            stuck.wait(20)
            if ends != "signs in":
                raise VpnError("no") if ends == "fails" else NeedsWebLogin("page")
            return {"COOKIE": "old", "HOST": GATEWAY, "FINGERPRINT": PIN}
        return sign_in(self, *args, cancelled=cancelled, **kwargs)
    monkeypatch.setattr(vpn_local.LocalVpn, "authenticate", authenticate)
    s, rec = new_session()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    first = s._thread
    assert inside.wait(10) and not given_up[0]()
    s.cancel()
    s.state = State.DISCONNECTED  # as Disconnect leaves it after waiting 30 s for that thread
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s, rec)
    assert s.state == State.CONNECTED, rec.lines
    assert [over() for over in given_up] == [True, False]
    login, states = s.ssh, len(rec.states)
    stuck.set()
    first.join(10)
    assert not first.is_alive() and s.state == State.CONNECTED and s.ssh is login and login.alive()
    assert len(rec.states) == states, rec.states[states:]
    disconnect(s, rec)


class Held:
    """A step that a sign-in is still in when it is given up: it goes on when the test says so."""

    def __init__(self, first=lambda: True):
        self.first, self.inside, self.go, self.thread = first, threading.Event(), threading.Event(), None

    def __call__(self):
        if self.first() and not self.inside.is_set():
            self.thread = threading.current_thread()
            self.inside.set()
            assert self.go.wait(20)
            return True
        return False

    def ends(self):
        self.go.set()
        self.thread.join(10)
        assert not self.thread.is_alive()


def given_up_while(held, s, rec, monkeypatch) -> None:
    """Disconnect, whose wait for the sign-in is over before that has ended."""
    assert held.inside.wait(10), rec.lines
    monkeypatch.setattr(session_mod, "END_WAIT", 0.05)
    disconnect(s, rec)
    assert s.state == State.DISCONNECTED and s.ssh is None
    rec.done.clear()


def next_one_waits(s, world) -> None:
    world.duo = "wait"
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    assert until(lambda: s.state == State.DUO and s.duo_for == "ssh")


def next_one_connects(s, rec, world) -> None:
    assert s.state == State.DUO, rec.lines
    world.duo = "approve"
    wait(s, rec)
    assert s.state == State.CONNECTED and s.ssh.alive(), rec.lines
    disconnect(s, rec)


@pytest.mark.parametrize("answers", [False, True])
def test_11_a_late_look_at_the_login_from_before_leaves_the_next_login(world, monkeypatch, answers):
    s, rec = connected(world, job="4242")
    s.mark_lost()
    rec.done.clear()
    looks, held, real = [], Held(lambda: len(looks) == 2), session_mod.link_works

    def link(ssh):
        looks.append(ssh)
        if len(looks) <= 2:
            return held() and answers
        return real(ssh)
    monkeypatch.setattr(session_mod, "link_works", link)
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"), auto=True)
    given_up_while(held, s, rec, monkeypatch)
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s, rec)
    login, states = s.ssh, len(rec.states)
    assert s.state == State.CONNECTED and login.alive()
    held.ends()
    assert s.state == State.CONNECTED and s.ssh is login and login.alive() and len(rec.states) == states
    disconnect(s, rec)


@pytest.mark.parametrize("next_one", [True, False])
@pytest.mark.parametrize("node", [True, False])
def test_11_a_sign_in_that_reads_its_jobs_late_says_nothing_on_the_card(world, monkeypatch, next_one, node):
    """Nor does it take a node, or ask for one, with the next one's login."""
    from hpc_hub.compute.slurm import Allocation
    held, asked = Held(), []

    def reuse(self, quiet=False):
        if held() and node:
            self.allocation = Allocation("77", "n0001")
            return True
        return False
    monkeypatch.setattr(ClusterSession, "_reuse_running_job", reuse)
    monkeypatch.setattr(session_mod.NodesMixin, "_allocate_safely", lambda self, *a, **k: asked.append(1))
    s, rec = new_session()
    s.cfg.request_node_on_connect, s.cfg.ask_node = True, False
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    given_up_while(held, s, rec, monkeypatch)
    s.cfg.request_node_on_connect = False
    if next_one:
        next_one_waits(s, world)
    states = len(rec.states)
    s.cfg.request_node_on_connect = True
    held.ends()
    assert len(rec.states) == states and s.allocation is None and not asked, rec.states[states:]
    s.cfg.request_node_on_connect = False
    if next_one:
        next_one_connects(s, rec, world)
    else:
        assert s.state == State.DISCONNECTED and s.ssh is None


def questions_on_their_own_thread(monkeypatch, first=None) -> list:
    """As OpenSSH's come: from its askpass helper, while its sign-in ends at once when it is stopped. Its answers."""
    master, asked, answers = session_mod.new_master, [], []

    class Master(master):
        def start(self, timeout=180, cancelled=lambda: False):
            if first and not asked:
                asked.append(first)
                threading.Thread(target=lambda: answers.append(self.ask(first)), daemon=True).start()
                while not cancelled():
                    threading.Event().wait(0.01)
                raise SshError(t("backend.ssh.cancelled"))
            return super().start(timeout, cancelled)
    monkeypatch.setattr(session_mod, "new_master", Master)
    return answers


@pytest.mark.parametrize("typed", [None, "typed"])
def test_11_a_password_question_left_open_is_not_the_next_ones(world, monkeypatch, typed):
    questions_on_their_own_thread(monkeypatch, "jdoe@login's password: ")
    s, rec = new_session()
    held = Held()
    rec.password = lambda session, kind, user, ask=True: typed if held() else "pw"
    login = Login("jdoe", "")
    s.connect(login, Login("jdoe", "pw"))
    given_up_while(held, s, rec, monkeypatch)
    next_one_waits(s, world)
    states = len(rec.states)
    held.ends()
    assert not s._cancel.is_set() and len(rec.states) == states and login.password == ""
    next_one_connects(s, rec, world)


def test_11_a_password_typed_after_cancel_is_not_sent(world, monkeypatch):
    answers = questions_on_their_own_thread(monkeypatch, "jdoe@login's password: ")
    s, rec = new_session()
    held = Held()
    rec.password = lambda session, kind, user, ask=True: held() and "typed"
    s.connect(Login("jdoe", ""), Login("jdoe", "pw"))
    assert held.inside.wait(10), rec.lines
    s.cancel()
    held.ends()
    assert answers == [None]


@pytest.mark.parametrize("yes", [True, False])
def test_11_a_push_agreed_to_after_the_stop_is_not_sent_or_counted(world, monkeypatch, yes):
    questions_on_their_own_thread(monkeypatch, DUO)
    held, sent = Held(), []
    world.campus = True  # only SSH asks for Duo
    monkeypatch.setattr(duo_pushes, "ask_first", lambda cluster: not held.inside.is_set())
    monkeypatch.setattr(duo_pushes, "sent", lambda cluster: sent.append(threading.current_thread()))
    s, rec = new_session()
    rec.confirm = lambda *a, **k: held() and yes
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    given_up_while(held, s, rec, monkeypatch)
    next_one_waits(s, world)
    push, states, count = s.resend._push, len(rec.states), len(sent)
    held.ends()
    assert not s._cancel.is_set() and len(sent) == count and held.thread not in sent
    assert s.resend._push is push and len(rec.states) == states
    next_one_connects(s, rec, world)


def test_11_a_new_push_asked_for_in_the_next_sign_in_is_not_taken_by_the_one_before(world, monkeypatch):
    s, rec = new_session()
    next_one_waits(s, world)
    before = threading.Event()
    before.set()
    monkeypatch.setattr(s.resend, "_wanted", True)
    with s._part_of(before):
        assert not s._start_again("ssh")
    assert s.resend._wanted
    s.resend._wanted = False
    next_one_connects(s, rec, world)


def test_disconnect_closes_the_questions_of_its_cluster(world):
    s, rec = connected(world)
    dropped = []
    rec.drop_questions = dropped.append
    disconnect(s, rec)
    assert dropped == ["wulver"]


def test_connect_pressed_before_disconnect_is_through_goes_on(world):
    """The card says Disconnected as soon as the sign-in that was stopped has ended."""
    s, rec = new_session()
    next_one_waits(s, world)
    first = s._thread

    class Ended:
        def join(self, timeout):
            first.join(timeout)
            world.duo = "approve"
            rec.done.clear()
            s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    s._thread = Ended()
    disconnect(s, rec)
    wait(s, rec)
    assert s.state == State.CONNECTED and s.ssh.alive(), rec.lines
    disconnect(s, rec)
    assert s.state == State.DISCONNECTED and s.ssh is None


@pytest.mark.parametrize("way", ["asked for", "for an agent", "from before"])
@pytest.mark.parametrize("next_one", [True, False])
def test_11_a_node_request_that_comes_back_late_says_nothing_on_the_card(world, monkeypatch, way, next_one):
    from hpc_hub.compute import salloc, slurm
    held, stopped, got = Held(), [], []

    def allocate(ssh, profile, log, on_pending=None, cancelled=None, **_):
        held()
        on_pending("77")  # Slurm has the job by now: allocate goes on to its own look at cancelled, which ends it
        stopped.append(cancelled())
        raise slurm.SlurmError("stopped")

    def waiting(ssh):
        return slurm.Waiting("77", "Priority") if way == "from before" and held() else None
    monkeypatch.setattr(salloc, "allocate", allocate)
    monkeypatch.setattr(slurm, "waiting_job", waiting)
    monkeypatch.setattr(ClusterSession, "runs_slurm", True)
    monkeypatch.setattr(ClusterSession, "fit", lambda self, profile: profile)
    monkeypatch.setattr(ClusterSession, "_reuse_running_job", lambda self, quiet=False: False)
    s, rec = connected(world)
    monkeypatch.setattr(ClusterSession, "_wait_for_earlier_request", REAL_EARLIER_REQUEST)
    if way == "for an agent":
        s.ensure_node(got.append)
    elif way == "asked for":
        s.request_node()
    else:  # as adopt does
        s._thread = s._part_thread(s._guarded, s._wait_for_earlier_request)
        s._thread.start()
    given_up = s._cancel
    given_up_while(held, s, rec, monkeypatch)
    if next_one:
        next_one_waits(s, world)
    states = len(rec.states)
    held.ends()
    assert len(rec.states) == states and s.waiting_job == "" and s.allocation is None, rec.states[states:]
    assert given_up.is_set() and stopped == ([] if way == "from before" else [True])
    assert got == ([None] if way == "for an agent" else [])  # whoever waits for the node hears of it
    if next_one:
        next_one_connects(s, rec, world)
    else:
        assert s.state == State.DISCONNECTED


def test_11_a_vpn_that_starts_again_too_late_leaves_the_next_one_up(world, monkeypatch):
    s, rec = connected(world)
    downs, vpn = [], type(s.vpn)

    def resume(self, cancelled=None):
        s._cancel_now = threading.Event()  # the next sign-in has begun
        return False
    monkeypatch.setattr(vpn, "resume", resume)
    with monkeypatch.context() as m, s._part_of(s._cancel_now), pytest.raises(session_mod.GivenUp):
        m.setattr(vpn, "down", lambda self: downs.append(1))
        s._resume_vpn()
    assert not downs
    disconnect(s, rec)


def test_11_connect_pressed_on_the_thread_of_a_sign_in_that_was_given_up_begins_its_own(world):
    s, rec = new_session()
    with s._part_of(threading.Event()):
        s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s, rec)
    assert s.state == State.CONNECTED, rec.lines
    disconnect(s, rec)


def test_11_a_sign_in_refused_after_it_was_given_up_keeps_the_next_ones_password(world, monkeypatch):
    held, master, forgotten = Held(), session_mod.new_master, []

    class Master(master):
        def start(self, timeout=180, cancelled=lambda: False):
            held()
            raise SshError("Permission denied")
    monkeypatch.setattr(session_mod, "new_master", Master)
    s, rec = new_session()
    rec.password_refused = lambda session, kind: forgotten.append(kind)
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    given_up_while(held, s, rec, monkeypatch)
    s.wrong_password = True  # the next one's, which asks again by itself
    held.ends()
    assert not forgotten and s.wrong_password


def test_disconnect_ends_a_sign_in_that_began_since_and_was_stopped_too(world):
    s, rec = new_session()
    next_one_waits(s, world)
    first = s._thread

    class Ended:
        def join(self, timeout):
            first.join(timeout)
            world.duo = "approve"
            rec.done.clear()
            s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
            wait(s, rec)
            assert s.state == State.CONNECTED
            s.cancel()
    s._thread = Ended()
    disconnect(s, rec)
    assert s.state == State.DISCONNECTED and s.ssh is None, rec.lines


# -- 12. a network that keeps dropping ----------------------------------------------------------------------------

def until(check, timeout: float = 30) -> bool:
    deadline = time.monotonic() + timeout
    while not check() and time.monotonic() < deadline:
        time.sleep(0.01)
    return check()


def test_12_flapping_starts_one_wait_and_one_try_per_drop(world):
    s, rec = connected(world)
    starts = []

    def logins(cfg):
        return Login("jdoe", "pw"), Login("jdoe", "pw")

    def lost(sess):
        starts.append(reconnect.start(sess, logins, lambda sess: None, back=lambda cfg: world.net, poll=0.01,
                                      quiet=lambda: False))

    rec._lost = lost
    for _ in range(3):  # three drops, each noticed by the health check, a job list and a terminal
        world.net = False
        for _ in range(3):
            s.mark_lost()
        assert until(lambda: "wulver" in reconnect._waiting)
        assert not reconnect.start(s, logins, lambda sess: None, back=lambda cfg: world.net, poll=0.01)
        world.net = True
        assert until(lambda: s.state == State.CONNECTED and "wulver" not in reconnect._waiting), rec.lines
    assert starts == [True, True, True]
    assert len(world.openconnects()) == 1 and world.events == [], world.events
    assert sum("Still signed in to the cluster" in line for line in rec.lines) == 3
    disconnect(s, rec)


def test_12_reconnect_by_itself_and_reconnect_pressed_at_once_start_one_sign_in(world):
    """The reconnect wait connects just as you press Reconnect: one sign-in, one VPN, never two."""
    s, rec = connected(world)
    world.ssh = None
    world.valid.clear()
    world.exit(world.openconnects()[0])
    s.state, s.detail = State.ERROR, LOST
    hold, inside = threading.Event(), threading.Event()
    log = rec.log

    def slow_log(sess, line):  # the "by itself" line is logged before the card turns busy: press Reconnect then
        log(sess, line)
        if "by itself" in line and not inside.is_set():
            inside.set()
            hold.wait(60)

    rec.log = slow_log
    logins = (Login("jdoe", "pw"), Login("jdoe", "pw"))
    auto = threading.Thread(target=s.connect, args=logins, kwargs={"auto": True})
    auto.start()
    assert inside.wait(30)
    pressed = threading.Thread(target=s.connect, args=logins)  # you press Reconnect
    pressed.start()
    time.sleep(0.1)
    hold.set()
    auto.join(30)
    pressed.join(30)
    assert until(lambda: not s.state.busy)
    time.sleep(0.2)
    assert world.events.count("vpn sign-in") == 1 and len(world.openconnects()) == 1, world.events
    disconnect(s, rec)


def _dropped_by_itself(world, s, rec):
    """The health check notices the drop and reconnect.py waits for the network, as on the computer (no quiet= given:
    the default, not a test's choice)."""
    from hpc_hub.api import away

    def lost(sess):
        reconnect.start(sess, lambda cfg: (Login("jdoe", "pw"), Login("jdoe", "pw")), lambda sess: None,
                        back=lambda cfg: True, poll=0.01)

    rec._lost = lost
    assert not away.on_phone()
    s.mark_lost()
    assert until(lambda: "wulver" not in reconnect._waiting and not s.state.busy), rec.lines


def test_13_after_hibernating_a_gone_login_sends_no_duo_by_itself(world):
    """A Windows tester, 2026-12-07: "I hibernated my laptop... Out of the blue, it asked for Duo push. It shouldn't
    ask for Duo push unless I ask for it!" The login from before is gone: the card says dropped, nothing is pushed."""
    s, rec = connected(world, job="4242")
    world.ssh = None  # the cluster (or Windows on wake) ended the login
    _dropped_by_itself(world, s, rec)
    assert (s.state, s.detail, s.held) == (State.ERROR, LOST, True), rec.lines
    assert world.events == [], world.events  # no Duo push, no VPN sign-in
    assert rec.said("doesn't do it by itself") and rec.said("press Reconnect")
    rec.done.clear()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))  # she presses Reconnect: now Duo asks, once
    wait(s, rec)
    assert s.state == State.CONNECTED and world.events == ["ssh duo"], world.events
    assert s.allocation.job_id == "4242" and not s.held
    disconnect(s, rec)


def test_13_after_hibernating_with_the_vpn_expired_signs_in_to_nothing_by_itself(world):
    s, rec = connected(world)
    world.ssh = None
    world.valid.clear()  # the gateway ended the VPN session while the laptop slept
    world.exit(world.openconnects()[0])
    _dropped_by_itself(world, s, rec)
    assert (s.state, s.detail, s.held) == (State.ERROR, LOST, True), rec.lines
    assert world.events == [] and not world.openconnects(), world.events


def test_13_a_login_the_cluster_kept_is_picked_up_by_itself_without_duo(world):
    """A short sleep the cluster rode out: no Reconnect needed and no Duo."""
    s, rec = connected(world, job="4242")
    _dropped_by_itself(world, s, rec)
    assert s.state == State.CONNECTED and world.events == [], (world.events, rec.lines)
    assert s.allocation.job_id == "4242"
    disconnect(s, rec)


def test_12_after_giving_up_nothing_is_left_running(world):
    s, rec = connected(world)
    world.valid.clear()
    world.exit(world.openconnects()[0])
    world.vpn_duo = "late"
    again(s, rec, auto=True)
    assert s.state == State.ERROR and not world.openconnects()
    assert vpn_android._read_state("wulver") is None


# -- Windows specifics ------------------------------------------------------------------------------------------

def test_windows_asyncssh_gives_duo_the_whole_login_time(monkeypatch):
    """asyncssh's connect_timeout covers the whole login, Duo included: 30 s left too little to find the phone and
    approve the push, so on Windows "Duo wasn't approved in time" came while you were still approving. OpenSSH
    (macOS, Linux) waits the whole login timeout, 3 minutes."""
    seen = {}

    async def create_connection(factory, host, port, **kwargs):
        seen.update(kwargs)
        raise OSError(111, "refused")

    monkeypatch.setattr(ssh_async.asyncssh, "create_connection", create_connection)
    cfg = ClusterConfig(id="wulver", name="Wulver", host="127.0.0.1", port=1)
    with pytest.raises(SshError):
        ssh_async.AsyncSshMaster(cfg, "jdoe", {}, print).start(timeout=180)
    assert seen["login_timeout"] == 180
    assert seen["connect_timeout"] is None or seen["connect_timeout"] >= 180, seen


def test_stopping_an_adopted_vpn_on_linux_and_macos_ends_it_even_if_logout_hangs(world, monkeypatch):
    """A VPN from an earlier window (no Popen): SIGTERM asks openconnect to log out, which can hang on a dead
    network; it is ended after 5 s all the same, or it lived on unseen next to the next one."""
    if world.windows or sys.platform == "win32":  # Windows has no SIGKILL; it ends it through its forwarder
        pytest.skip("Windows ends it through its forwarder (test_vpn_local)")
    connected(world)
    close_window(world)
    oc = world.openconnects()[0]
    fwd = tunnel(world)["fwd"]
    real_kill = world.kill

    def stubborn(pid, sig):  # the logout hangs: openconnect stays through SIGTERM and its forwarder's end
        if pid == oc and sig == signal.SIGTERM:
            world.events.append("kill openconnect TERM (hangs)")
        elif pid == fwd:
            world.procs.pop(fwd, None)
        else:
            real_kill(pid, sig)

    monkeypatch.setattr(os, "kill", stubborn)
    vpn_local.LocalVpn(cluster(), print).down()
    assert oc not in world.procs and "kill openconnect KILL" in world.events, world.events


# -- the checks themselves, for real ------------------------------------------------------------------------------

def _server(hello: bytes):
    import socket
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                if hello:
                    conn.sendall(hello)
                else:
                    conn.recv(1)  # takes the connection and says nothing, as a firewall can

    threading.Thread(target=serve, daemon=True).start()
    return listener


def test_an_ssh_server_greets_and_an_open_port_alone_does_not():
    from hpc_hub.connect.network import ssh_greets
    ssh, silent, other = _server(b"SSH-2.0-made-up\r\n"), _server(b""), _server(b"HTTP/1.1 200 OK\r\n")
    try:
        assert ssh_greets("127.0.0.1", ssh.getsockname()[1])
        assert not ssh_greets("127.0.0.1", silent.getsockname()[1], timeout=0.5)
        assert not ssh_greets("127.0.0.1", other.getsockname()[1])
    finally:
        for s in (ssh, silent, other):
            s.close()


def test_a_process_start_time_is_known_and_stays_the_same():
    """vpn_local.started on this very system (Linux /proc, macOS ps, Windows GetProcessTimes)."""
    first = vpn_local.started(os.getpid())
    assert first and vpn_local.started(os.getpid()) == first
    assert vpn_local.started(FIRST_PID) == ""  # no such process


# -- the Duo window says which sign-in it is for (2026-12-08, the owner couldn't tell) ----------------------------

def test_duo_says_it_is_for_the_vpn_then_for_ssh(world):
    s, rec = new_session()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s, rec)
    assert s.state == State.CONNECTED and world.events == ["vpn sign-in", "ssh duo"], world.events
    assert rec.duo_for == ["vpn", "ssh"] and s.duo_for == "", rec.duo_for  # the VPN's Duo, then SSH's
    disconnect(s, rec)


def test_waking_with_the_vpn_kept_asks_only_an_ssh_duo_and_says_so(world):
    s, rec = connected(world, job="4242")
    rec.duo_for.clear()
    world.ssh = None
    again(s, rec, auto=True)
    assert s.state == State.CONNECTED and rec.duo_for == ["ssh"], rec.duo_for
    disconnect(s, rec)


# -- 12. Each step says what it does -----------------------------------------------------------------------------
# 2026-12-08 owner: connecting is "very slow, you can for example say connecting to vpn ... and ssh". The card said
# Connecting VPN for 21 s while it checked the VPN from before, then went to SSH without it on the campus network.

def _steps(rec: Listener) -> list[str]:
    return [d for _, d in rec.states if d]


def test_12_the_first_connect_says_each_step_in_order(world):
    s, rec = new_session()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s, rec)
    steps = _steps(rec)
    order = ["Checking if your SSH sign-in from before still works…",
             f"Checking if {HOST} answers without the VPN…",
             f"Connecting to the VPN at {GATEWAY}…",
             f"Signing in to {HOST} over SSH as jdoe…"]
    at = [steps.index(x) for x in order]
    assert at == sorted(at), steps
    disconnect(s, rec)


def test_12_a_vpn_from_before_says_it_is_checked_and_on_campus_no_vpn_is_said(world):
    s, rec = connected(world)
    world.exit(tunnel(world)["fwd"])
    vpn_android._signed.clear()
    world.campus = True
    rec.states.clear()
    again(s, rec, auto=False)
    steps = _steps(rec)
    assert f"Checking if the VPN still reaches {HOST}…" in steps
    assert f"Checking if {HOST} answers without the VPN…" in steps
    assert f"Connecting to the VPN at {GATEWAY}…" not in steps  # it never connected one
    assert f"Signing in to {HOST} over SSH as jdoe…" in steps
    disconnect(s, rec)


def test_12_while_a_step_runs_the_card_isnt_left_with_an_empty_line(world):
    s, rec = new_session()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s, rec)
    busy = [(st, d) for st, d in rec.states if st in (State.VPN, State.SIGNING_IN)]
    assert busy and all(d for _, d in busy[1:]), busy  # the first is Connect pressed, before any step began
    disconnect(s, rec)


# -- 14. Send a new push -----------------------------------------------------------------------------------------
# 2026-12-11 owner: "add option to resend the duo". The step Duo waits in starts again, and nothing else does.

@pytest.fixture
def soon(monkeypatch):
    from hpc_hub.connect import duo_resend
    monkeypatch.setattr(duo_resend, "STEP", 0.02)  # 5 s for you, a moment for the tests


def start(world, rec=None, change=lambda cfg: None, askpass=ASKPASS, vpn_password="pw"):
    cfg = cluster()
    change(cfg)
    rec = rec or Listener()
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("jdoe", "pw"), Login("jdoe", vpn_password))
    return s, rec


def waits(s, count=0) -> bool:
    """A push waits that may be sent again now."""
    return until(lambda: (s.resend.told() or {}) == {"count": count, "sending": False, "in": 0.0})


def failed(rec) -> bool:
    return any(state in (State.ERROR, State.DISCONNECTED) for state, _ in rec.states)


def test_14_a_new_ssh_push_signs_in_to_ssh_again_and_the_vpn_stays_up(world, soon):
    world.duo = "wait"
    s, rec = start(world)
    assert until(lambda: s.duo_for == "ssh") and waits(s), rec.lines
    assert s.resend_duo() == {"sent": True, "in": 0}
    assert waits(s, 1), rec.lines
    assert world.events == ["vpn sign-in", "ssh duo", "ssh duo"] and len(world.openconnects()) == 1, world.events
    assert s.duo_for == "ssh" and not failed(rec), rec.states
    world.duo = "approve"
    wait(s, rec)
    assert s.state == State.CONNECTED and not s.wrong_password and s.resend.told() is None, rec.lines
    disconnect(s, rec)


def test_14_a_new_vpn_push_signs_in_to_the_vpn_again_then_ssh_goes_on(world, soon):
    world.vpn_duo = "wait"
    rec = Listener()
    refused = []
    rec.password_refused = lambda s, kind: refused.append(kind)
    s, rec = start(world, rec)
    assert until(lambda: s.duo_for == "vpn") and waits(s), rec.lines
    assert s.resend_duo()["sent"] and waits(s, 1), rec.lines
    assert world.events == ["vpn sign-in"] * 2 and not failed(rec), world.events
    world.vpn_duo = "approve"
    wait(s, rec)
    assert s.state == State.CONNECTED and world.events == ["vpn sign-in", "vpn sign-in", "ssh duo"], world.events
    assert refused == [] and len(world.openconnects()) == 1
    disconnect(s, rec)


def test_14_pressed_too_early_or_twice_sends_nothing_more(world):
    world.duo = "wait"
    s, rec = start(world)
    assert until(lambda: s.duo_for == "ssh"), rec.lines
    for _ in range(5):
        answer = s.resend_duo()
        assert not answer["sent"] and 0 < answer["in"] <= 5
    assert world.events == ["vpn sign-in", "ssh duo"]
    s.cancel()
    wait(s, rec)


def test_14_a_phone_call_can_be_asked_for_again_a_passcode_has_nothing_to_send(world, soon):
    world.duo = world.vpn_duo = "wait"
    s, rec = start(world, change=lambda cfg: setattr(cfg, "duo_answer", "phone"))
    assert waits(s) and s.resend_duo()["sent"] and waits(s, 1), rec.lines
    assert rec.said("Duo call sent (vpn)")
    s.cancel()
    wait(s, rec)

    world.vpn_duo = "approve"
    s, rec = start(world, change=lambda cfg: setattr(cfg, "duo_answer", "passcode"))
    wait(s, rec)
    assert s.resend.told() is None and not s.resend_duo()["sent"]
    assert not rec.said("push sent") and not rec.said("call sent")


def test_14_many_unanswered_pushes_ask_first_and_not_now_keeps_the_one_that_waits(world, soon):
    from hpc_hub.connect import duo_pushes
    world.vpn_duo = "wait"
    rec, asked = Listener(), []
    rec.confirm = lambda s, title, text, yes="": asked.append(text) or len(asked) > 1
    s, rec = start(world, rec)
    assert waits(s) and s.resend_duo()["sent"] and waits(s, 1) and not asked
    assert duo_pushes.unanswered("wulver") == 2
    assert s.resend_duo() == {"sent": False, "in": 0} and len(asked) == 1 and "2" in asked[0]
    assert s.state == State.DUO and world.events == ["vpn sign-in"] * 2  # the one on your phone goes on
    assert s.resend_duo()["sent"] and waits(s, 2)
    assert len(asked) == 2 and duo_pushes.unanswered("wulver") == 3  # asked once for it, not again before it goes
    world.vpn_duo = "approve"
    wait(s, rec)
    assert s.state == State.CONNECTED and duo_pushes.unanswered("wulver") == 0, rec.lines
    disconnect(s, rec)


def test_14_approved_while_it_asks_closes_the_question_and_sends_nothing(world, soon):
    world.vpn_duo = "wait"
    rec, dropped, answer = Listener(), threading.Event(), []
    rec.drop_questions = lambda cluster: dropped.set()
    rec.confirm = lambda s, title, text, yes="": dropped.wait(10)  # "yes", but too late
    s, rec = start(world, rec)
    assert waits(s) and s.resend_duo()["sent"] and waits(s, 1)
    asking = threading.Thread(target=lambda: answer.append(s.resend_duo()))
    asking.start()
    assert until(lambda: s.resend._asking)
    world.vpn_duo = "approve"
    wait(s, rec)
    asking.join(10)
    assert dropped.is_set() and answer == [{"sent": False, "in": 0}]
    assert s.state == State.CONNECTED and world.events == ["vpn sign-in", "vpn sign-in", "ssh duo"], world.events
    disconnect(s, rec)


def test_14_stop_signing_in_still_stops_and_the_next_sign_in_counts_from_the_start(world, soon):
    world.vpn_duo = "wait"
    s, rec = start(world)
    assert waits(s) and s.resend_duo()["sent"] and waits(s, 1)
    s.cancel()
    wait(s, rec)
    assert (s.state, s.detail) == (State.DISCONNECTED, messages.CANCELLED) and not s.resend_duo()["sent"]
    rec.confirm = lambda *a, **k: True
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    assert waits(s, 0), s.resend.told()
    s.cancel()
    wait(s, rec)


@pytest.mark.parametrize("password", ["pw", ""])
def test_14_the_vpns_sign_in_window_is_started_again_when_hpc_hub_can_fill_it_in(world, soon, monkeypatch, password):
    """Yale: Microsoft's page, then Duo's, in HPC Hub's window (sso.py). Without a saved password you typed it there,
    and a new window would make you type it all again: no button."""
    from hpc_hub.connect.session import SSO_PASS, SSO_PUSH, SSO_USER
    handlers, filled = [], []
    askpass = SimpleNamespace(register=lambda h: handlers.append(h) or "token", unregister=lambda token: None,
                              env=lambda token: {})

    def authenticate(self, username, password, ask=None, on_duo=None, cancelled=lambda: False, env=None, duo=None):
        world.events.append("vpn window")
        filled.append((handlers[-1](SSO_USER), handlers[-1](SSO_PASS)))
        handlers[-1](SSO_PUSH)
        while not cancelled():
            if world.vpn_duo == "approve":
                world.valid.add("cookie-w")
                return {"COOKIE": "cookie-w", "HOST": GATEWAY, "FINGERPRINT": PIN}
            time.sleep(0.01)
        raise VpnError(t("backend.vpn.cancelled"))

    monkeypatch.setattr(vpn_local.LocalVpn, "authenticate", authenticate)
    world.vpn_duo = "wait"
    s, rec = start(world, askpass=askpass, vpn_password=password)
    assert until(lambda: filled), rec.lines
    if password:
        assert waits(s) and s.resend_duo()["sent"] and waits(s, 1), rec.lines
        assert world.events == ["vpn window"] * 2 and filled == [("jdoe", "pw")] * 2
    else:
        time.sleep(0.1)
        assert s.resend.told() is None and not s.resend_duo()["sent"] and world.events == ["vpn window"]
    world.vpn_duo = "approve"
    wait(s, rec)
    assert s.state == State.CONNECTED and not failed(rec), rec.lines
    assert handlers[-1](SSO_PUSH) == "" and s.resend.told() is None  # a window that says so too late changes nothing
    disconnect(s, rec)


def test_14_a_new_push_in_the_vpns_window_leaves_the_next_question_to_be_asked(world, soon, monkeypatch):
    """You agreed to that one push only: SSH's own push still asks first when too many went unanswered."""
    from hpc_hub.connect import duo_pushes
    from hpc_hub.connect.session import SSO_PASS, SSO_PUSH
    handlers = []
    askpass = SimpleNamespace(register=lambda h: handlers.append(h) or "token", unregister=lambda token: None,
                              env=lambda token: {})

    def authenticate(self, username, password, ask=None, on_duo=None, cancelled=lambda: False, env=None, duo=None):
        handlers[-1](SSO_PASS)
        handlers[-1](SSO_PUSH)
        while not cancelled():
            if world.vpn_duo == "approve":
                world.valid.add("cookie-w")
                return {"COOKIE": "cookie-w", "HOST": GATEWAY, "FINGERPRINT": PIN}
            time.sleep(0.01)
        raise VpnError(t("backend.vpn.cancelled"))

    monkeypatch.setattr(vpn_local.LocalVpn, "authenticate", authenticate)
    monkeypatch.setattr(duo_pushes, "answered", lambda cluster: None)  # still too many when SSH's turn comes
    world.vpn_duo = "wait"
    rec, asked = Listener(), []
    rec.confirm = lambda s, title, text, yes="": asked.append(text) or True
    s, rec = start(world, rec, askpass=askpass)
    assert waits(s) and s.resend_duo()["sent"] and waits(s, 1) and not asked, rec.lines
    world.vpn_duo = "approve"
    wait(s, rec)
    assert s.state == State.CONNECTED and len(asked) == 1, rec.lines
    disconnect(s, rec)


# -- 15. The VPN runs but carries no data ----------------------------------------------------------------------------
# 2026-12-15, Linux: after a short Wi-Fi blip openconnect kept its link to the VPN server but nothing came through the
# tunnel, and the card stayed on "Picking up your login again" without ever naming the VPN. An extra nudge in the
# health check had sent reconnects down the wrong way (scenarios 2, 5 and 6), so this one waits first, is given once,
# and never signs out, ends a program or sends a push.

NUDGE = "openconnect told to reconnect"


@pytest.fixture
def silent(world, monkeypatch):
    """The app waits 30 s for data and 4 minutes for the login; here a moment and a few seconds. Windows can't tell
    openconnect to reconnect, so there it is the whole wait."""
    monkeypatch.setattr(session_mod, "VPN_SILENT", 0.1, raising=False)
    monkeypatch.setattr(session_mod, "RIDE_OUT", 8.0 if nudges(world) else 2.0)


def nudges(world: World) -> list[str]:
    """What the one try to wake the tunnel leaves behind: Windows has no signal for it."""
    return [NUDGE] if not world.windows and hasattr(signal, "SIGUSR2") else []


def why_key(s: ClusterSession) -> str:
    return getattr(getattr(s, "lost_why", ""), "key", "")


def stopped_for_the_vpn(s: ClusterSession) -> bool:
    return (s.state, s.detail, why_key(s)) == (State.ERROR, LOST, "backend.connect.lostWhy.vpnSilent")


@pytest.mark.parametrize("quiet", [True, False])
def test_15_a_vpn_that_carries_nothing_is_found_and_said_and_nobody_is_signed_out(world, silent, quiet, monkeypatch):
    if nudges(world):
        monkeypatch.setattr(session_mod, "RIDE_OUT", 120.0)
    s, rec = connected(world, job="4242")
    oc, login = world.openconnects(), world.ssh
    tunnel(world)["dead"] = True
    began = time.monotonic()
    again(s, rec, quiet=quiet)
    assert stopped_for_the_vpn(s), (s.state, s.detail, rec.lines)
    took = time.monotonic() - began
    assert took < 40 if nudges(world) else took >= session_mod.RIDE_OUT, took  # told and still silent: not all the wait
    assert world.events == nudges(world), world.events  # once; no push, no logout, nothing ended
    assert world.openconnects() == oc and world.ssh is login and world.signed == 1
    assert s.held == quiet and rec.said("nothing comes through it")
    disconnect(s, rec)


def test_15_told_to_reconnect_the_vpn_carries_data_again_and_the_login_goes_on(world, silent):
    if not nudges(world):
        pytest.skip("Windows has no signal that tells openconnect to reconnect")
    s, rec = connected(world, job="4242")
    tunnel(world)["dead"] = "link"
    again(s, rec, quiet=True)
    assert s.state == State.CONNECTED and world.events == [NUDGE], (world.events, rec.lines)
    assert rec.said("no Duo this time") and s.lost_why == ""
    disconnect(s, rec)


def test_15_reconnect_then_starts_the_vpn_again_with_its_sign_in(world, silent):
    s, rec = connected(world, job="4242")
    tunnel(world)["dead"] = True
    again(s, rec, quiet=True)
    assert stopped_for_the_vpn(s), rec.lines
    world.events.clear()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))  # you press Reconnect
    wait(s, rec)
    assert s.state == State.CONNECTED and s.lost_why == "", rec.lines
    assert "vpn sign-in" not in world.events and world.events.count("ssh duo") == 1, world.events
    assert world.signed == 1 and len(world.openconnects()) == 1
    disconnect(s, rec)


def test_15_a_vpn_that_woke_up_after_all_gives_the_login_back_with_no_duo(world, silent):
    s, rec = connected(world, job="4242")
    tunnel(world)["dead"] = True
    again(s, rec, quiet=True)
    assert stopped_for_the_vpn(s), rec.lines
    tunnel(world)["dead"] = False
    world.events.clear()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"))
    wait(s, rec)
    assert s.state == State.CONNECTED and world.events == [], (world.events, rec.lines)
    disconnect(s, rec)


def test_15_with_no_network_the_vpn_is_not_blamed_and_not_touched(world, silent, monkeypatch):
    """Scenarios 5 and 6: just after a wake or on the way to another Wi-Fi nothing answers, the VPN server either."""
    monkeypatch.setattr(session_mod, "RIDE_OUT", 1.0)
    s, rec = connected(world)
    world.net = False
    again(s, rec, quiet=True)
    assert (s.state, s.detail) == (State.ERROR, LOST) and not stopped_for_the_vpn(s), rec.lines
    assert world.events == [], world.events


def test_15_a_short_silence_after_a_wake_is_waited_out(world, monkeypatch):
    """Scenario 5 and 6 again: openconnect gets back in by itself a moment later, well within the time it is given."""
    monkeypatch.setattr(session_mod, "VPN_SILENT", 5.0, raising=False)
    monkeypatch.setattr(session_mod, "RIDE_OUT", 8.0)
    s, rec = connected(world)
    tun = tunnel(world)
    tun["dead"] = True
    threading.Timer(0.3, lambda: tun.update(dead=False)).start()
    again(s, rec, quiet=True)
    assert s.state == State.CONNECTED and world.events == [], (world.events, rec.lines)
    disconnect(s, rec)


def test_15_a_slow_login_behind_a_vpn_that_works_is_still_waited_for(world, silent, monkeypatch):
    monkeypatch.setattr(session_mod, "RIDE_OUT", 60.0)
    s, rec = connected(world)
    world.login_stuck = True
    threading.Timer(1.0, lambda: setattr(world, "login_stuck", False)).start()
    again(s, rec, quiet=True)
    assert s.state == State.CONNECTED and world.events == [], (world.events, rec.lines)
    disconnect(s, rec)


def test_15_a_sign_in_the_gateway_ended_brings_no_push_when_the_vpn_is_told_to_reconnect(world, silent):
    s, rec = connected(world)
    world.valid.clear()  # the link is up, but the gateway takes that sign-in no more
    again(s, rec, quiet=True)
    assert (s.state, s.detail, s.held) == (State.ERROR, LOST, True), rec.lines
    assert not {"vpn sign-in", "ssh duo", "vpn logged out"} & set(world.events), world.events


@pytest.mark.parametrize("step", ["vpn", "ssh"])
def test_15_a_slow_duo_approval_is_not_taken_for_a_dead_vpn(world, silent, step):
    setattr(world, "vpn_duo" if step == "vpn" else "duo", "wait")
    s, rec = start(world)
    assert until(lambda: s.duo_for == step), rec.lines
    threading.Event().wait(1.0)  # many times VPN_SILENT: you are looking for your phone
    assert s.state == State.DUO and NUDGE not in world.events and not failed(rec), world.events
    world.vpn_duo = world.duo = "approve"
    wait(s, rec)
    assert s.state == State.CONNECTED and world.events == ["vpn sign-in", "ssh duo"], world.events
    disconnect(s, rec)


def test_15_the_computers_own_vpn_is_named_but_never_touched(world, silent, monkeypatch):
    monkeypatch.setattr(session_mod, "RIDE_OUT", 1.0)
    s, rec = connected(world)
    tunnel(world)["dead"] = True
    calls = []
    system = SimpleNamespace(is_active=lambda: True, down=lambda: calls.append("down"),
                             nudge=lambda: calls.append("nudge"), resume=lambda cancelled: calls.append("resume"))
    monkeypatch.setattr(ClusterSession, "vpn", property(lambda self: system))
    monkeypatch.setattr(ClusterSession, "_own_vpn", lambda self: False)
    again(s, rec, quiet=True)
    assert stopped_for_the_vpn(s) and calls == [] and world.events == [], (calls, world.events, rec.lines)


def test_15_stopping_while_it_waits_blames_nothing(world, monkeypatch):
    monkeypatch.setattr(session_mod, "VPN_SILENT", 3.0, raising=False)
    monkeypatch.setattr(session_mod, "RIDE_OUT", 8.0)
    s, rec = connected(world)
    tunnel(world)["dead"] = True
    s.state = State.CONNECTED
    s.mark_lost()
    rec.done.clear()
    s.connect(Login("jdoe", "pw"), Login("jdoe", "pw"), auto=True, quiet=True)
    assert until(lambda: s.detail == t("backend.connect.pickingUpLogin")), rec.lines
    s.cancel()
    wait(s, rec)
    assert not stopped_for_the_vpn(s) and world.events == [], (world.events, rec.lines)


def test_15_only_this_clusters_own_openconnect_is_ever_told(world):
    vpn = vpn_local.LocalVpn(cluster(), print)
    assert not vpn.nudge()  # none
    stranger = world.spawn("firefox.exe" if world.windows else "firefox")
    vpn_android._state_file("wulver").write_text(f'{{"pid": {stranger}, "port": 41999}}')
    assert not vpn.nudge()
    other = world.spawn(world.oc_name)  # its pid was this one's before a restart
    vpn_android._state_file("wulver").write_text(f'{{"pid": {other}, "port": 41999, "since": "before"}}')
    assert not vpn.nudge() and world.events == []


def test_15_a_vpn_from_an_earlier_window_is_told_too(world):
    connected(world)
    close_window(world)
    assert vpn_local.LocalVpn(cluster(), print).nudge() == bool(nudges(world))
    assert world.events == nudges(world)


# -- 16. Who answers: the same with the real network checks and small local servers ----------------------------------

WAITING = "backend.connect.vpnSilentWaiting"


@pytest.fixture
def wire(world, tmp_path, monkeypatch):
    """The checks that decide (does anything come back through the VPN, does its server answer) are the app's own
    here, on real sockets; only the programs and the login stay make-believe. forward and gateway: what the two
    servers do now."""
    from hpc_hub.connect import network
    ca = Authority(tmp_path / "ca")
    forward = Server("greet")  # the VPN's forwarder
    gateway = Server("tls", ca.context("localhost"))
    monkeypatch.setattr(vpn_android, "free_port", lambda: setattr(world, "port", forward.port) or forward.port)
    monkeypatch.setattr(session_mod, "hears_nothing", getattr(network, "hears_nothing", None), raising=False)
    monkeypatch.setattr(session_mod, "reachable", lambda host, port, timeout=3.0: (
        network.reachable if host == "localhost" else world.reachable)(host, port, timeout))
    monkeypatch.setattr(session_mod, "ssh_answers", REAL_SSH_ANSWERS)
    monkeypatch.setattr(vpn_sso, "gateway_answers", REAL_GATEWAY_ANSWERS, raising=False)
    monkeypatch.setattr(session_mod, "HEAR", 0.4, raising=False)
    monkeypatch.setattr(vpn_sso, "GATEWAY_WAIT", 0.5, raising=False)
    monkeypatch.setattr(session_mod, "VPN_SILENT", 0.1, raising=False)
    monkeypatch.setattr(session_mod, "RIDE_OUT", 4.0)
    monkeypatch.setenv("SSL_CERT_FILE", str(ca.file()))
    monkeypatch.setitem(globals(), "GATEWAY", f"localhost:{gateway.port}")
    yield SimpleNamespace(forward=forward, gateway=gateway, ca=ca)
    forward.close()
    gateway.close()


@pytest.fixture
def slow_login(world, wire):
    """Dropped while the login node gives no answer; by itself it answers again later, still within the wait."""
    s, rec = connected(world)
    world.login_stuck = True
    timer = threading.Timer(2.5, lambda: setattr(world, "login_stuck", False))
    timer.start()
    yield s, rec
    timer.cancel()


def not_blamed(world, s, rec) -> None:
    """As before HPC Hub looked at the VPN at all: it waited, and the login came back with no Duo."""
    assert s.state == State.CONNECTED and world.events == [], (s.state, why_key(s), world.events, rec.lines)
    assert not rec.said("nothing comes through it")
    disconnect(s, rec)


def test_16_a_silent_vpn_whose_server_answers_is_found(world, wire):
    s, rec = connected(world)
    world.login_stuck, wire.forward.does = True, "hold"
    again(s, rec, quiet=True)
    assert stopped_for_the_vpn(s) and world.events == nudges(world), (why_key(s), world.events, rec.lines)


@pytest.mark.parametrize("page", ["close", "hold", "http", "own certificate", "other name"])
def test_16_a_wifi_sign_in_page_is_not_taken_for_the_vpn_server(world, wire, slow_login, tmp_path, page):
    s, rec = slow_login
    wire.forward.does = "hold"
    if page == "own certificate":  # it answers TLS for every address, with a certificate nobody vouches for
        wire.gateway.tls = Authority(tmp_path / "page").context("localhost")
    elif page == "other name":  # a real certificate, for the page's own name
        wire.gateway.tls = wire.ca.context("wifi.example.net")
    else:
        wire.gateway.does = page
    again(s, rec, quiet=True)
    not_blamed(world, s, rec)


@pytest.mark.parametrize("node", ["close", "reset", "refuse", "greet", "http"])
def test_16_a_login_node_that_hangs_up_is_not_a_silent_vpn(world, wire, slow_login, node):
    s, rec = slow_login
    if node == "refuse":  # the forwarder's own port is gone: that says nothing about the VPN
        wire.forward.close()
    wire.forward.does = node
    again(s, rec, quiet=True)
    not_blamed(world, s, rec)


def cant_be_told(world, monkeypatch, which: str) -> None:
    if which == "computer's own":
        system = SimpleNamespace(is_active=lambda: True, down=lambda: world.events.append("down"),
                                 nudge=lambda: False, resume=lambda cancelled: world.events.append("resume"))
        monkeypatch.setattr(ClusterSession, "vpn", property(lambda self: system))
        monkeypatch.setattr(ClusterSession, "_own_vpn", lambda self: False)
    else:
        monkeypatch.setattr(vpn_local.LocalVpn, "nudge", lambda self: False)  # as on Windows


@pytest.mark.parametrize("which", ["as on Windows", "computer's own"])
def test_16_a_vpn_that_cant_be_told_is_named_and_waited_for_all_the_time(world, wire, monkeypatch, which):
    """It gets back in by itself, long after one that was told would have been given up."""
    s, rec = connected(world)
    cant_be_told(world, monkeypatch, which)
    world.login_stuck, wire.forward.does = True, "hold"

    def back():
        world.login_stuck, wire.forward.does = False, "greet"

    timer = threading.Timer(3.0, back)
    timer.start()
    again(s, rec, quiet=True)
    assert s.state == State.CONNECTED and world.events == [], (s.state, why_key(s), world.events, rec.lines)
    assert WAITING in [getattr(detail, "key", "") for _, detail in rec.states] and s.lost_why == ""


@pytest.mark.parametrize("which", ["as on Windows", "computer's own"])
def test_16_a_vpn_that_cant_be_told_and_stays_silent_is_named_at_the_end(world, wire, monkeypatch, which):
    s, rec = connected(world)
    cant_be_told(world, monkeypatch, which)
    world.login_stuck, wire.forward.does = True, "hold"
    began = time.monotonic()
    again(s, rec, quiet=True)
    assert stopped_for_the_vpn(s) and world.events == [], (why_key(s), world.events, rec.lines)
    assert time.monotonic() - began >= session_mod.RIDE_OUT


def test_16_the_vpn_is_still_named_when_ssh_gives_up_first(world, wire, monkeypatch):
    s, rec = connected(world)
    cant_be_told(world, monkeypatch, "as on Windows")
    world.login_stuck, wire.forward.does = True, "hold"
    timer = threading.Timer(2.5, lambda: setattr(world, "ssh", None))  # ServerAlive: about 3 minutes in the app
    timer.start()
    again(s, rec, quiet=True)
    assert stopped_for_the_vpn(s) and s.held and world.events == [], (why_key(s), world.events, rec.lines)


def test_16_a_vpn_that_came_back_is_not_blamed_for_a_login_that_did_not(world, wire, monkeypatch):
    s, rec = connected(world)
    cant_be_told(world, monkeypatch, "as on Windows")
    world.login_stuck, wire.forward.does = True, "hold"
    timer = threading.Timer(2.0, lambda: setattr(wire.forward, "does", "greet"))
    timer.start()
    again(s, rec, quiet=True)
    assert (s.state, s.detail) == (State.ERROR, LOST) and why_key(s) != "backend.connect.lostWhy.vpnSilent", rec.lines
    keys = [getattr(detail, "key", "") for _, detail in rec.states]
    assert keys.index(WAITING) < len(keys) - 1 - keys[::-1].index("backend.connect.pickingUpLogin")  # and says so
