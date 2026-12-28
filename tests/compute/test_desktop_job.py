"""The Desktop's job script, run here with stand-ins for TurboVNC, and reading its state."""

import os
import stat
import subprocess

import pytest

from hpc_hub.compute import desktop_job
from tests.helpers import on_linux_cluster

FAKE_VNCSERVER = """#!/bin/sh
echo "args: $*" > "$HOME/vnc-args"
echo ""
echo "Desktop 'TurboVNC: n0042:3 (jdoe)' started on display n0042:3"
echo "Starting applications specified in $HOME/x"
"""


FAKE_XVNC = """#!/bin/sh
echo "-rfbport port          TCP port for RFB connections"
echo "-rfbunixpath path      path to Unix domain socket for RFB connections"
echo "-rfbunixmode mode      Unix domain socket permissions"
"""
OLD_XVNC = """#!/bin/sh
echo "-rfbport port          TCP port for RFB connections"
"""


@pytest.fixture
def node(tmp_path):
    home, bin_ = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    bin_.mkdir()
    for name, text in (("vncserver", FAKE_VNCSERVER), ("vncpasswd", "#!/bin/sh\ncat > /dev/null\nprintf binary\n"),
                       ("Xvnc", FAKE_XVNC)):
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    return home, bin_


def body(tmp_path, *size) -> str:
    """The job's script, looking for TurboVNC in the test's folder: a machine that has the real one (a cluster's own
    node) would start a real desktop here, listening on a port, and the test would wait for it until it timed out."""
    script = desktop_job.body(*size)
    assert desktop_job.TURBOVNC in script
    return script.replace(desktop_job.TURBOVNC, str(tmp_path / "no-turbovnc/vncserver"))


@on_linux_cluster
def test_the_job_starts_a_private_desktop(node, tmp_path):
    home, bin_ = node
    run = subprocess.run(["bash", "-c", body(tmp_path, 1920, 1080)], capture_output=True, text=True, timeout=30,
                         env={"HOME": str(home), "PATH": f"{bin_}:/usr/bin:/bin", "SLURM_JOB_ID": "777"})
    d = home / ".hpc-hub/desktop/777"
    assert "@@ready" in run.stdout, run.stdout + run.stderr
    assert (d / "display").read_text() == "3"
    pw = (d / "password").read_text().strip()
    assert len(pw) == 8 and pw.isalnum() and pw not in run.stdout, "the password never goes to the job's log"
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700 and stat.S_IMODE(os.stat(d / "password").st_mode) == 0o600
    args = (home / "vnc-args").read_text()
    assert "-fg" in args and "-geometry 1920x1080" in args and "-securitytypes VNC" in args
    assert f"-rfbauth {d}/passwd" in args and "startxfce4" in (d / "xstartup").read_text()


@on_linux_cluster
def test_a_desktop_folder_already_there_is_made_private(node, tmp_path):
    home, bin_ = node
    d = home / ".hpc-hub/desktop/778"
    d.mkdir(parents=True)
    d.chmod(0o755)
    run = subprocess.run(["bash", "-c", body(tmp_path)], capture_output=True, text=True, timeout=30,
                         env={"HOME": str(home), "PATH": f"{bin_}:/usr/bin:/bin", "SLURM_JOB_ID": "778"})
    assert "@@ready" in run.stdout, run.stdout + run.stderr
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700


@on_linux_cluster
def test_a_home_folder_too_deep_for_the_socket_is_said(node, tmp_path):
    """A Unix socket's path has room for 107 bytes: one more, and the desktop only said that its gate did not start."""
    room = 107 - len("/.hpc-hub/desktop/777/vnc.sock")
    for length, fits in ((room, True), (room + 1, False)):
        home = tmp_path / ("h" * (length - len(str(tmp_path)) - 1))
        home.mkdir()
        run = subprocess.run(["bash", "-c", body(tmp_path)], capture_output=True, text=True, timeout=30,
                             env={"HOME": str(home), "PATH": f"{node[1]}:/usr/bin:/bin", "SLURM_JOB_ID": "777"})
        assert ("@@ready" in run.stdout) is fits, run.stdout + run.stderr
        assert (f"@@error The path of your home folder is too long for the desktop: {home}" in run.stdout) is not fits


@on_linux_cluster
def test_no_vnc_server_says_so(tmp_path):
    run = subprocess.run(["bash", "-c", body(tmp_path)], capture_output=True, text=True, timeout=30,
                         env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "SLURM_JOB_ID": "1"})
    assert run.returncode == 1 and "@@error This cluster's compute nodes have no VNC server" in run.stdout


@pytest.mark.parametrize("out,phase,port", [
    ("@@state PENDING|(Priority)|Priority\n@@done \n@@display \n@@error \n@@end\n", "queued", 0),
    ("@@state RUNNING|n0042|None\n@@done \n@@display \n@@error \n@@end\n", "starting", 0),
    ("@@state RUNNING|n0042|None\n@@done \n@@display 3\n@@gate 41234\n@@error \n@@end\n", "ready", 41234),
    ("@@state \n@@done TIMEOUT\n@@display 3\n@@error \n@@end\n", "ended", 0),
])
def test_states(out, phase, port):
    got = desktop_job.status("777", out)
    assert got["phase"] == phase and got["port"] == port
    if phase == "ready":
        assert got["node"] == "n0042"
    if phase == "queued":
        assert got["node"] == "" and got["reason"] == "Priority"


def test_an_ended_desktop_says_why():
    got = desktop_job.status("1", "@@state \n@@done \n@@display \n@@error This cluster's compute nodes have no VNC "
                                  "server (TurboVNC or TigerVNC).\n@@end\n")
    assert got["phase"] == "ended" and "no VNC server" in got["problem"]
    with pytest.raises(RuntimeError):
        desktop_job.status("1", "@@state RUNNING|n0042|None\n")  # cut off


@pytest.mark.parametrize("done", ["RUNNING", "PENDING", "CONFIGURING"])
def test_a_squeue_that_failed_is_not_an_ended_desktop(done):
    """squeue said nothing (Slurm busy after a wake) while sacct still has the job running: ask again."""
    with pytest.raises(RuntimeError, match="Trying again"):
        desktop_job.status("1", f"@@state \n@@done {done}\n@@display 3\n@@error \n@@end\n")


def test_the_screen_size_stays_sane():
    assert "-geometry 640x480" in desktop_job.body(10, 10)
    assert "-geometry 7680x4320" in desktop_job.body(99999, 99999)


# VNC listens on the node itself only; a gate with a long key stands in front of it


@on_linux_cluster
def test_vnc_listens_on_the_node_itself_only_and_a_gate_with_a_long_key_stands_in_front(node, tmp_path):
    home, bin_ = node
    run = subprocess.run(["bash", "-c", body(tmp_path, 1920, 1080)], capture_output=True, text=True, timeout=30,
                         env={"HOME": str(home), "PATH": f"{bin_}:/usr/bin:/bin", "SLURM_JOB_ID": "778"})
    d = home / ".hpc-hub/desktop/778"
    assert "@@ready" in run.stdout, run.stdout + run.stderr
    assert "-localhost" in (home / "vnc-args").read_text().split()
    key = (d / "key").read_text().strip()
    assert len(key) >= 32 and key.isalnum() and key not in run.stdout
    assert stat.S_IMODE(os.stat(d / "key").st_mode) == 0o600 and (d / "gate.py").exists()


def test_ready_means_the_gates_port_is_known():
    ready = desktop_job.status("777", "@@state RUNNING|n0042|None\n@@done \n@@display 3\n@@gate 41234\n@@error \n"
                                      "@@end\n")
    assert (ready["phase"], ready["port"]) == ("ready", 41234)
    older = desktop_job.status("777", "@@state RUNNING|n0042|None\n@@done \n@@display 3\n@@gate \n@@error \n@@end\n")
    assert older["port"] == 0  # a desktop of an older HPC Hub: no gate, nothing to forward to
    assert "@@gate" in desktop_job.status_command("777") and "key" not in desktop_job.status_command("777")


def run_job(home, bin_, tmp_path, job, path_extra=""):
    return subprocess.run(["bash", "-c", body(tmp_path, 1920, 1080)], capture_output=True, text=True, timeout=60,
                          env={"HOME": str(home), "PATH": f"{bin_}:{path_extra}/usr/bin:/bin", "SLURM_JOB_ID": job})


@on_linux_cluster
def test_vnc_listens_on_a_socket_file_in_the_private_folder_only(node, tmp_path):
    home, bin_ = node
    run = run_job(home, bin_, tmp_path, "779")
    d = home / ".hpc-hub/desktop/779"
    assert "@@ready" in run.stdout, run.stdout + run.stderr
    args = (home / "vnc-args").read_text().split()
    assert args[args.index("-rfbunixpath") + 1] == f"{d}/vnc.sock" and args[args.index("-rfbunixmode") + 1] == "0600"
    assert (d / "gate").read_text().isdigit()  # written before VNC started


@on_linux_cluster
def test_a_vnc_server_without_socket_files_is_refused(node, tmp_path):
    home, bin_ = node
    (bin_ / "Xvnc").write_text(OLD_XVNC)
    run = run_job(home, bin_, tmp_path, "780")
    assert run.returncode == 1 and "@@error" in run.stdout and "socket" in run.stdout, run.stdout
    assert not (home / "vnc-args").exists()


@on_linux_cluster
def test_a_key_that_came_out_short_stops_the_job(node, tmp_path):
    """A full or partly written home: the key file is short, and the job stops before anything listens."""
    home, bin_ = node
    fake = tmp_path / "short"
    fake.mkdir()
    (fake / "head").write_text('#!/bin/sh\ncase "$*" in *40*) exec /usr/bin/head -c 7;; esac\n'
                               'exec /usr/bin/head "$@"\n')
    (fake / "head").chmod(0o755)
    run = run_job(home, bin_, tmp_path, "781", path_extra=f"{fake}:")
    assert run.returncode == 1 and "@@error" in run.stdout, run.stdout + run.stderr
    assert not (home / "vnc-args").exists()
