import socket
import threading

import pytest

from hpc_hub.api.methods import desktop
from hpc_hub.compute import desktop_job
from hpc_hub.compute.slurm import Allocation, StopFailed

from .test_tools import FakeHub, FakeSession, FakeSsh
from .test_vscode import BusySlurm

READY = "@@state RUNNING|n0042|None\n@@done \n@@display 3\n@@gate 41234\n@@error \n@@end\n"
OLDER = "@@state RUNNING|n0042|None\n@@done \n@@display 3\n@@gate \n@@error \n@@end\n"  # no gate: an older HPC Hub's


@pytest.fixture
def env(monkeypatch):
    s = FakeSession(FakeSsh({'printf %s "$HOME"': "/home/jdoe"}), Allocation("123", "n0042"))
    h = FakeHub(s)
    monkeypatch.setattr(desktop, "hub", lambda: h)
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
    assert desktop.open_("wulver", "777")["url"] == got["url"], "opening again reuses the bridge"


def test_open_forwards_the_gate_and_the_bridge_gives_it_the_key(env):
    """open forwards the gate's port, and the bridge sends the gate its key first."""
    env.s.ssh.answers.update({"@@display": READY, "/password": "Ab3dEf9h\n", "/key": "k" * 40 + "\n"})
    got = desktop.open_("wulver", "778")
    assert env.s.ssh.forwarded == ("n0042", 41234)
    assert desktop._bridges["wulver/778"].preface == b"k" * 40 and got["password"] == "Ab3dEf9h"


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


def stream_to(hello: bytes):
    """A stream that answers as the desktop's VNC (or anything else) would, then echoes."""
    def open_():
        mine, theirs = socket.socketpair()

        def run():
            with theirs:
                theirs.sendall(hello)
                while data := theirs.recv(65536):
                    theirs.sendall(data)
        threading.Thread(target=run, daemon=True).start()
        return mine
    return open_


@pytest.mark.xfail(strict=True, reason="open always goes through the gate's port")
def test_open_goes_straight_to_the_vnc_socket_when_the_node_lets_it(env):
    env.s.ssh.answers.update({"@@display": READY, "/password": "Ab3dEf9h\n", "/key": "k" * 40 + "\n"})
    env.s.ssh.stream = stream_to(b"RFB 003.008\n")
    got = desktop.open_("wulver", "780")
    bridge = desktop._bridges["wulver/780"]
    assert getattr(env.s.ssh, "forwarded", None) is None and bridge.opener and not bridge.preface
    assert env.s.ssh.streamed == [desktop_job.relay_command("n0042", "780")]
    assert got["password"] == "Ab3dEf9h" and not any("/key" in r for r in env.s.ssh.ran)


@pytest.mark.xfail(strict=True, reason="open always goes through the gate's port")
@pytest.mark.parametrize("hello", [b"", b"ssh: connect to host n0042 port 22: Connection refused\n"])
def test_open_falls_back_to_the_gate_when_the_way_to_the_socket_gives_no_vnc(env, hello):
    env.s.ssh.answers.update({"@@display": READY, "/password": "Ab3dEf9h\n", "/key": "k" * 40 + "\n"})
    env.s.ssh.stream = stream_to(hello) if hello else None  # None: the cluster refuses the channel
    desktop.open_("wulver", "781")
    assert env.s.ssh.forwarded == ("n0042", 41234) and env.s.ssh.streamed
    assert desktop._bridges["wulver/781"].preface == b"k" * 40
    assert any("gate" in line for line in env.s.logged), env.s.logged
