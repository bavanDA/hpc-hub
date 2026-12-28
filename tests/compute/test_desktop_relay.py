"""The way from the cluster's login straight to the desktop's VNC socket file on its node (desktop_job.relay_command):
ssh from the login to the node, and there a small relay that joins the command's input and output to vnc.sock. No
port on the node: only you can open the socket file."""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from hpc_hub.compute import desktop_job
from tests.compute.test_desktop_gate import vnc_on_socket

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the node's Unix socket files")

FAKE_SSH = """#!/bin/sh
# the login's ssh to a compute node: options, then the node, then the command its shell runs
while [ "$#" -gt 0 ]; do
  case $1 in
    -o) shift 2;;
    --) shift; break;;
    -*) shift;;
    *) break;;
  esac
done
echo "$1" > "$HOME/node-asked"
shift
exec sh -c "$*"
"""


def read_some(out, n: int, seconds: float = 10) -> bytes:
    got = b""
    end = time.monotonic() + seconds
    while len(got) < n and time.monotonic() < end:
        part = os.read(out.fileno(), n - len(got))
        if not part:
            break
        got += part
    return got


def talk(argv, env=None, cwd=None) -> tuple[bytes, bytes, int]:
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, cwd=cwd)
    hello = read_some(p.stdout, 12)
    p.stdin.write(b"ping\x00\xff")
    p.stdin.flush()
    echo = read_some(p.stdout, 6)
    p.stdin.close()
    return hello, echo, p.wait(timeout=10)


@pytest.fixture
def desk():
    """A home with the desktop's folder for job 777 and a stand-in VNC on its socket file. A short path of its own:
    a socket file's may have about 100 characters, and pytest's folders can be longer."""
    with tempfile.TemporaryDirectory(prefix="hh", dir="/tmp") as home:
        d = Path(home) / desktop_job.DIR / "777"
        d.mkdir(parents=True)
        stop = vnc_on_socket(d)
        yield Path(home)
        stop.set()


def test_the_relay_joins_its_input_and_output_to_the_vnc_socket(desk):
    sock = desk / desktop_job.DIR / "777" / "vnc.sock"
    hello, echo, code = talk([sys.executable, "-c", desktop_job.RELAY, str(sock)])
    assert (hello, echo, code) == (b"RFB 003.008\n", b"ping\x00\xff", 0)


def test_the_relay_command_reaches_the_socket_through_ssh_to_the_node(desk):
    fake = desk / "bin"
    fake.mkdir()
    (fake / "ssh").write_text(FAKE_SSH)
    (fake / "ssh").chmod(stat.S_IRWXU)
    env = {**os.environ, "HOME": str(desk), "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}
    hello, echo, code = talk(["sh", "-c", desktop_job.relay_command("n0042", "777")], env)
    assert (hello, echo, code) == (b"RFB 003.008\n", b"ping\x00\xff", 0)
    assert (desk / "node-asked").read_text().strip() == "n0042"


def test_the_relay_imports_nothing_from_the_folder_it_starts_in(desk):
    """ssh starts the node's command in your home: a threading.py or socket.py there (or on a PYTHONPATH your
    dotfiles set) must never stand in for Python's own."""
    fake, planted = desk / "bin", desk / "planted"
    fake.mkdir()
    planted.mkdir()
    (fake / "ssh").write_text(FAKE_SSH)
    (fake / "ssh").chmod(stat.S_IRWXU)
    for name in ("threading.py", "socket.py", "selectors.py"):
        for where in (desk, planted):
            (where / name).write_text("import sys\nsys.stdout.write('planted ')\nsys.exit(3)\n")
    env = {**os.environ, "HOME": str(desk), "PYTHONPATH": str(planted),
           "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}
    hello, echo, code = talk(["sh", "-c", desktop_job.relay_command("n0042", "777")], env, cwd=desk)
    assert (hello, echo, code) == (b"RFB 003.008\n", b"ping\x00\xff", 0)


def test_the_logins_ssh_to_a_node_that_died_ends_by_itself(desk):
    """Else it stays on the login for as long as TCP waits, and holds one of the login's sessions."""
    fake = desk / "bin"
    fake.mkdir()
    (fake / "ssh").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    (fake / "ssh").chmod(stat.S_IRWXU)
    env = {**os.environ, "HOME": str(desk), "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}
    asked = subprocess.run(["sh", "-c", desktop_job.relay_command("n0042", "777")], env=env, capture_output=True,
                           text=True, timeout=20).stdout.split("\n")
    before_node = asked[:asked.index("--")]
    opts = dict(o.split("=", 1) for o in before_node if "=" in o)
    # long enough for a busy node, short enough that a dead one is given up within minutes
    assert 30 <= int(opts.get("ServerAliveInterval", 0)) * int(opts.get("ServerAliveCountMax", 3)) <= 120, opts


@pytest.mark.parametrize("node,job", [("-oProxyCommand=x", "777"), ("n0042; id", "777"), ("", "777"),
                                      ("n0042", "7 7"), ("n0042", "../777")])
def test_the_relay_command_takes_only_a_node_name_and_a_job_number(node, job):
    with pytest.raises(ValueError):
        desktop_job.relay_command(node, job)


@pytest.mark.skipif(not shutil.which("tcsh"), reason="no tcsh here")
def test_the_relay_command_works_when_your_login_shell_is_tcsh(desk):
    fake = desk / "bin"
    fake.mkdir()
    (fake / "ssh").write_text(FAKE_SSH.replace("exec sh -c", "exec tcsh -f -c"))
    (fake / "ssh").chmod(stat.S_IRWXU)
    env = {**os.environ, "HOME": str(desk), "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}
    hello, echo, code = talk(["tcsh", "-f", "-c", desktop_job.relay_command("n0042", "777")], env)
    assert (hello, echo, code) == (b"RFB 003.008\n", b"ping\x00\xff", 0)
