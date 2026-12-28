import socket
import threading
import time

import pytest

from hpc_hub.api.methods import desktop
from hpc_hub.compute import desktop_job, vnc_bridge
from hpc_hub.compute.slurm import Allocation, StopFailed
from hpc_hub.core.ssh import REFUSED, SshError
from hpc_hub.core.text import t
from tests.compute.test_vnc_bridge import upgrade
from tests.helpers import closed_port

from .test_tools import FakeHub, FakeSession, FakeSsh
from .test_vscode import BusySlurm

READY = "@@state RUNNING|n0042|None\n@@done \n@@display 3\n@@gate 41234\n@@error \n@@end\n"
OLDER = "@@state RUNNING|n0042|None\n@@done \n@@display 3\n@@gate \n@@error \n@@end\n"  # no gate: an older HPC Hub's


@pytest.fixture
def env(monkeypatch):
    s = FakeSession(FakeSsh({'printf %s "$HOME"': "/home/jdoe"}), Allocation("123", "n0042"))
    h = FakeHub(s)
    monkeypatch.setattr(desktop, "hub", lambda: h)
    monkeypatch.setattr(desktop, "REFUSED_WAITS", (0, 0, 0), raising=False)
    monkeypatch.setattr(desktop, "PROBE_WAITS", (0, 0), raising=False)
    yield h
    for b in desktop._bridges.values():
        b.close()
    desktop._bridges.clear()


def test_start_submits_a_desktop_job(env):
    env.s.ssh.answers.update({"sbatch --parsable": "4242\n"})
    assert desktop.start("wulver", {"cpus": 4, "time": "02:00:00"}, 1920, 1080) == {"job": "4242"}
    script = next(r for r in env.s.ssh.ran if "sbatch" in r)
    assert "hpc-hub-desktop" in script and "-geometry 1920x1080" in script and "--cpus-per-task=4" in script


def test_one_desktop_per_cluster(env):
    env.s.ssh.answers.update({"squeue -h -u": "991|hpc-hub-desktop|n0007|general\n"})
    assert desktop.find("wulver") == {"job": {"id": "991", "node": "n0007"}}
    with pytest.raises(RuntimeError, match="already have a desktop"):
        desktop.start("wulver")


def test_open_forwards_the_port_and_gives_the_viewer_its_way_in(env):
    env.s.ssh.answers.update({"@@display": READY, "/password": "Ab3dEf9h\n", "/key": "k" * 40 + "\n"})
    got = desktop.open_("wulver", "777")
    assert env.s.ssh.forwarded == ("n0042", 41234)  # the gate's port
    assert got["password"] == "Ab3dEf9h" and got["url"].startswith("ws://127.0.0.1:") and got["node"] == "n0042"
    again = desktop.open_("wulver", "777")["url"]  # the same bridge, with a new one-viewer token
    assert again.rsplit("/", 1)[0] == got["url"].rsplit("/", 1)[0], "opening again reuses the bridge"
    assert again != got["url"]


def test_open_forwards_the_gate_and_the_bridge_gives_it_the_key(env):
    """open forwards the gate's port, and the bridge sends the gate its key first."""
    env.s.ssh.answers.update({"@@display": READY, "/password": "Ab3dEf9h\n", "/key": "k" * 40 + "\n"})
    gate = gate_at(env)
    got = desktop.open_("wulver", "778")
    assert env.s.ssh.forwarded == ("n0042", 41234) and got["password"] == "Ab3dEf9h"
    assert view(desktop._bridges["wulver/778"]) == b"RFB 003.008\n" and gate.keys == [b"k" * 40]


def test_a_desktop_of_an_older_hpc_hub_is_not_opened(env):
    """A desktop started by an older HPC Hub has no gate: it is not opened, and the message says what to do."""
    env.s.ssh.answers.update({"@@display": OLDER, "/password": "Ab3dEf9h\n"})
    with pytest.raises(RuntimeError, match="older HPC Hub"):
        desktop.open_("wulver", "779")
    assert getattr(env.s.ssh, "forwarded", None) is None


def test_open_before_it_is_ready_says_so(env):
    queued = "@@state PENDING|(Priority)|Priority\n@@done \n@@display \n@@error \n@@end\n"
    env.s.ssh.answers.update({"@@display": queued})
    with pytest.raises(RuntimeError, match="isn't ready"):
        desktop.open_("wulver", "777")


def test_stop_ends_the_job_its_folder_and_the_bridge(env):
    env.s.ssh.answers.update({"@@display": READY, "/password": "Ab3dEf9h\n", "/key": "k" * 40 + "\n"})
    desktop.open_("wulver", "777")
    bridge = desktop._bridges["wulver/777"]
    desktop.stop("wulver", "777")
    assert "scancel 777" in env.s.ssh.ran and any("rm -rf" in r and "desktop/777" in r for r in env.s.ssh.ran)
    assert bridge.closed and "wulver/777" not in desktop._bridges


def test_stop_that_fails_keeps_the_desktop_and_says_so(env):
    """2026-12-07: Stop looked done while the job ran on: its folder and bridge stay, so it can be stopped again."""
    env.s.ssh = BusySlurm({"@@display": READY, "/password": "Ab3dEf9h\n", "/key": "k" * 40 + "\n"})
    desktop.open_("wulver", "12345")
    with pytest.raises(StopFailed, match="^Couldn't stop job 12345. It may still be running.$"):
        desktop.stop("wulver", "12345")
    assert not any("rm -rf" in r for r in env.s.ssh.ran) and not desktop._bridges["wulver/12345"].closed


def test_job_ids_are_checked(env):
    for call in (lambda: desktop.status("wulver", "7; rm -rf ~"), lambda: desktop.stop("wulver", "x")):
        with pytest.raises(ValueError):
            call()


class GateStandIn:
    """The desktop's gate as the forwarded port shows it: takes a 40-byte key, then VNC says hello and echoes."""

    def __init__(self):
        self.keys: list[bytes] = []
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        with conn:
            key = b""
            while len(key) < 40 and (part := conn.recv(40 - len(key))):
                key += part
            self.keys.append(key)
            conn.sendall(b"RFB 003.008\n")
            while data := conn.recv(65536):
                conn.sendall(data)


def gate_at(env) -> GateStandIn:
    gate = GateStandIn()

    def forward(host, port):
        env.s.ssh.forwarded = (host, port)
        return gate.port
    env.s.ssh.forward = forward
    return gate


def view(bridge, keep: list | None = None) -> bytes:
    """A viewer's first frame through the bridge (b"" when it was turned away); keep: leave it open there."""
    s, head = upgrade(bridge.port, bridge.url.rsplit("/", 1)[1])  # each viewer has an address of its own
    if b" 101 " not in head:
        s.close()
        return b""
    s.settimeout(10)
    first = vnc_bridge.read_frame(s)[1]
    if keep is None:
        s.close()
    else:
        keep.append(s)
    return first


def stream_to(hello: bytes):
    """A stream that answers as the desktop's VNC (or anything else) would, then echoes; b"": it ends at once."""
    def open_():
        mine, theirs = socket.socketpair()

        def run():
            with theirs:
                theirs.sendall(hello)
                while hello and (data := theirs.recv(65536)):
                    theirs.sendall(data)
        threading.Thread(target=run, daemon=True).start()
        return mine
    return open_


def streams(*ways):
    """Each open_stream in turn takes the next of ways: a stream maker, or an error to raise; the last one stays."""
    left = list(ways)

    def open_():
        way = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(way, Exception):
            raise way
        return way()
    return open_


VNC = stream_to(b"RFB 003.008\n")
ENDS = stream_to(b"")


def ready(env):
    env.s.ssh.answers.update({"@@display": READY, "/password": "Ab3dEf9h\n", "/key": "k" * 40 + "\n"})


def test_open_goes_straight_to_the_vnc_socket_when_the_node_lets_it(env):
    ready(env)
    env.s.ssh.stream = VNC
    got = desktop.open_("wulver", "780")
    bridge = desktop._bridges["wulver/780"]
    assert view(bridge) == b"RFB 003.008\n"
    assert getattr(env.s.ssh, "forwarded", None) is None and not any("/key" in r for r in env.s.ssh.ran)
    assert set(env.s.ssh.streamed) == {desktop_job.relay_command("n0042", "780")}
    assert got["password"] == "Ab3dEf9h" and got["direct"] is True and "note" not in got


@pytest.mark.parametrize("way", [None, ENDS, stream_to(b"ssh: connect to host n0042 port 22: Connection refused\n")])
def test_open_falls_back_to_the_gate_when_the_way_to_the_socket_gives_no_vnc_and_says_so(env, way):
    ready(env)
    gate = gate_at(env)
    env.s.ssh.stream = way  # None: the cluster refuses the channel
    got = desktop.open_("wulver", "781")
    assert env.s.ssh.forwarded == ("n0042", 41234) and len(env.s.ssh.streamed) == 3, "tried, and tried again"
    assert got["direct"] is False and got["note"] == t("backend.desktop.throughGate")
    assert any("gate" in line for line in env.s.logged), env.s.logged
    assert view(desktop._bridges["wulver/781"]) == b"RFB 003.008\n" and gate.keys == [b"k" * 40]


def test_open_tries_the_way_to_the_socket_again_before_the_gate(env):
    ready(env)
    env.s.ssh.stream = streams(ENDS, SshError("channel open failed"), VNC)
    got = desktop.open_("wulver", "782")
    assert got["direct"] is True and len(env.s.ssh.streamed) == 3
    assert getattr(env.s.ssh, "forwarded", None) is None


def test_each_new_viewer_tries_the_way_to_the_socket_again(env):
    ready(env)
    gate = gate_at(env)
    env.s.ssh.stream = ENDS
    assert desktop.open_("wulver", "783")["direct"] is False
    env.s.ssh.stream = VNC  # the node lets it through now
    assert view(desktop._bridges["wulver/783"]) == b"RFB 003.008\n"
    assert gate.keys == [], "this viewer went straight to VNC"
    assert desktop.open_("wulver", "783")["direct"] is True, "and opening again says so"


def test_a_stream_refused_when_a_viewer_comes_is_tried_again(env):
    ready(env)
    env.s.ssh.stream = VNC
    desktop.open_("wulver", "784")
    before = len(env.s.ssh.streamed)
    env.s.ssh.stream = streams(SshError(REFUSED), SshError(REFUSED), VNC)
    assert view(desktop._bridges["wulver/784"]) == b"RFB 003.008\n"
    assert len(env.s.ssh.streamed) - before == 3 and getattr(env.s.ssh, "forwarded", None) is None


def test_a_stream_still_refused_sends_that_viewer_through_the_gate(env):
    ready(env)
    gate = gate_at(env)
    env.s.ssh.stream = VNC
    desktop.open_("wulver", "785")
    before = len(env.s.ssh.streamed)
    env.s.ssh.stream = streams(SshError(REFUSED))
    assert view(desktop._bridges["wulver/785"]) == b"RFB 003.008\n" and gate.keys == [b"k" * 40]
    assert len(env.s.ssh.streamed) - before == len(desktop.REFUSED_WAITS) + 1
    assert any("gate" in line for line in env.s.logged), env.s.logged


def test_viewers_straight_to_vnc_are_capped_and_the_next_goes_through_the_gate(env):
    ready(env)
    gate = gate_at(env)
    env.s.ssh.stream = VNC
    desktop.open_("wulver", "786")
    bridge, kept = desktop._bridges["wulver/786"], []
    try:
        for _ in range(desktop.DIRECT_VIEWERS):
            assert view(bridge, kept) == b"RFB 003.008\n"
        assert gate.keys == []
        assert view(bridge, kept) == b"RFB 003.008\n" and gate.keys == [b"k" * 40], "one more: the gate"
    finally:
        for s in kept:
            s.close()
    straight, end = False, time.monotonic() + 10
    while not straight and time.monotonic() < end:  # the viewers left: the next goes straight again
        through_gate = len(gate.keys)
        assert view(bridge) == b"RFB 003.008\n"
        straight = len(gate.keys) == through_gate
        time.sleep(0.1)
    assert straight


def test_open_looks_for_the_way_in_without_holding_up_the_other_desktops(env):
    ready(env)
    go, looks = threading.Event(), threading.Event()

    def slow():
        looks.set()
        go.wait(120)
        return VNC()
    env.s.ssh.stream = slow
    opening = threading.Thread(target=desktop.open_, args=("wulver", "787"), daemon=True)
    opening.start()
    assert looks.wait(30)
    try:
        assert desktop._lock.acquire(timeout=30), "another desktop's open or stop would wait for this one"
        desktop._lock.release()
    finally:
        go.set()
        opening.join(30)


def test_a_desktop_stopped_while_it_opens_leaves_no_bridge(env):
    ready(env)
    go, looks, failed = threading.Event(), threading.Event(), []

    def slow():
        looks.set()
        go.wait(120)
        return VNC()

    def open_it():
        try:
            desktop.open_("wulver", "788")
        except RuntimeError as e:
            failed.append(str(e))
    env.s.ssh.stream = slow
    opening = threading.Thread(target=open_it, daemon=True)
    opening.start()
    assert looks.wait(30)
    stopping = threading.Thread(target=desktop.stop, args=("wulver", "788"), daemon=True)
    stopping.start()
    stopping.join(30)
    stopped = not stopping.is_alive()
    go.set()
    opening.join(30)
    stopping.join(30)
    assert stopped, "stop didn't wait for the open"
    assert failed == [t("backend.desktop.notReady")] and "wulver/788" not in desktop._bridges


def test_the_gates_port_is_forwarded_again_when_the_first_one_ended(env):
    ready(env)
    gate = gate_at(env)
    ended = closed_port()
    ports = [ended, gate.port]
    env.s.ssh.forward = lambda host, port: ports.pop(0)
    env.s.ssh.stream = ENDS
    desktop.open_("wulver", "789")
    assert view(desktop._bridges["wulver/789"]) == b"RFB 003.008\n" and gate.keys == [b"k" * 40]


@pytest.mark.parametrize("way", [VNC, ENDS])  # ENDS: the gate's port was forwarded, and ended with the login
def test_a_viewer_that_comes_while_the_login_is_gone_is_told_and_the_log_says_why(env, monkeypatch, way):
    ready(env)
    ended = closed_port()
    env.s.ssh.forward = lambda host, port: ended
    env.s.ssh.stream = way
    desktop.open_("wulver", "790")
    bridge, crashed = desktop._bridges["wulver/790"], []
    monkeypatch.setattr(threading, "excepthook", lambda args: crashed.append(repr(args.exc_value)))
    login, env.s.ssh = env.s.ssh, None  # Disconnect, or the login dropped
    env.s.logged.clear()
    s, head = upgrade(bridge.port, bridge.url.rsplit("/", 1)[1])  # each viewer has an address of its own
    s.close()
    assert head.startswith(b"HTTP/1.1 502") and not crashed, crashed
    assert any("790" in line and t("backend.ssh.notConnected") in line for line in env.s.logged), env.s.logged
    env.s.ssh, login.stream = login, VNC  # signed in again
    assert view(bridge) == b"RFB 003.008\n"


def test_open_says_so_when_the_login_goes_while_the_desktop_is_looked_up(env, monkeypatch):
    ready(env)
    real = desktop.status

    def status(cluster, job):
        got = real(cluster, job)
        env.s.ssh = None
        return got
    monkeypatch.setattr(desktop, "status", status)
    with pytest.raises(SshError, match=t("backend.ssh.notConnected")):
        desktop.open_("wulver", "791")


def test_stop_says_so_when_the_login_goes_before_the_folder_is_cleaned(env, monkeypatch):
    ready(env)
    env.s.ssh.stream = VNC
    desktop.open_("wulver", "792")
    monkeypatch.setattr(desktop.slurm, "cancel", lambda ssh, job: setattr(env.s, "ssh", None))
    with pytest.raises(SshError, match=t("backend.ssh.notConnected")):
        desktop.stop("wulver", "792")
    assert "wulver/792" in desktop._bridges, "it can be stopped again"
