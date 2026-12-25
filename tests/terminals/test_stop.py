"""Stop on a session, through the app's own login, against a real tmux: one that has ended already is no error, and one
that may still run is never called stopped."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

pytest.importorskip("asyncssh")
if not sys.platform.startswith("linux") or not shutil.which("tmux"):
    pytest.skip("needs tmux and /proc", allow_module_level=True)

import pty  # noqa: E402 - Windows has none

from hpc_hub.api.methods import terminals  # noqa: E402
from hpc_hub.compute.slurm import Allocation  # noqa: E402
from hpc_hub.core import ssh_async  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from hpc_hub.terminals import tmux  # noqa: E402
from tests import fake_sshd  # noqa: E402

NODE = "n0042"
NAME = "hpchub-agy-1700001-ab12cd34"
TOOLS = ("bash sh ps awk grep sed sleep readlink id hostname mktemp cat rm mkdir rmdir wc sort xargs kill env chmod "
         "base64 tail head tr").split()


def script(path: Path, text: str) -> None:
    path.write_text(f"#!/bin/bash\n{text}\n")
    path.chmod(0o755)


class Cluster:
    """A login node and one compute node, both this computer: bin is the login node's PATH, node_bin the node's."""

    def __init__(self, root: Path):
        self.root, self.bin, self.node_bin = root, root / "bin", root / "node"
        self.off_path = root / "opt"  # where a tmux no PATH here has can be
        for d in (self.bin, self.node_bin, self.off_path):
            d.mkdir()
            for tool in TOOLS if d != self.off_path else ():
                if found := shutil.which(tool):
                    (d / tool).symlink_to(found)
            if d != self.off_path:  # only the test's own programs are seen, never those of who runs it
                (d / "ps").unlink()
                script(d / "ps", f"""case " $* " in *" -p "*) exec {shutil.which('ps')} "$@";; esac
{shutil.which('ps')} "$@" | while read -r pid rest; do
  grep -qszxF "HPCHUB_TEST={root}" /proc/$pid/environ && echo "$pid $rest"; done; true""")
        self.tmux(self.bin)
        script(self.bin / "ssh", f"""while [ "$1" = -o ]; do shift 2; done; [ "$1" = -t ] && shift; shift
[ -f {root}/down ] && {{ echo "ssh: connect to host {NODE} port 22: Connection timed out" >&2; exit 255; }}
PATH={self.node_bin} exec bash -c "$*" """)

    @staticmethod
    def tmux(where: Path) -> None:
        shutil.copy(shutil.which("tmux"), where / "tmux")

    def start(self, name: str = NAME, where: Path | None = None, *flags: str) -> None:
        subprocess.run([str((where or self.bin) / "tmux"), *flags, "new-session", "-d", "-s", name, "sleep 300"],
                       check=True)

    def names(self, *flags: str) -> list[str]:
        return subprocess.run([str(self.bin / "tmux"), *flags, "list-sessions", "-F", "#{session_name}"],
                              capture_output=True, text=True).stdout.split()

    @property
    def socket(self) -> Path:
        return self.root / f"tmux-{os.getuid()}" / "default"


@pytest.fixture
def cluster(sshd, monkeypatch):
    root = Path(tempfile.mkdtemp(prefix="hh"))  # short: a socket's path has a limit
    c = Cluster(root)
    monkeypatch.setenv("TMUX_TMPDIR", str(root))
    monkeypatch.setenv("HPCHUB_TEST", str(root))
    monkeypatch.setenv("PATH", str(c.bin))
    monkeypatch.setattr(terminals, "_login_of", {})
    master = ssh_async.AsyncSshMaster(ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port), "u", {},
                                      print, lambda p: fake_sshd.PASSWORD if "Password" in p else "1")
    master.start(timeout=30)
    s = type("S", (), {"ssh": master, "allocation": Allocation("1700001", NODE)})()
    monkeypatch.setattr(terminals, "hub", lambda: type("H", (), {"connected": lambda self, x: s})())
    yield c
    master.stop()
    for p in Path("/proc").glob("[0-9]*"):  # what the test started and is left
        try:
            if f"HPCHUB_TEST={root}".encode() in (p / "environ").read_bytes().split(b"\0"):
                if int(p.name) != os.getpid():
                    os.kill(int(p.name), signal.SIGKILL)
        except OSError:
            pass
    shutil.rmtree(root, ignore_errors=True)


def listed(node: str = "") -> list[str]:
    return [x["name"] for x in terminals.sessions("t", node=node)["sessions"]]


def refused(node: str = "", name: str = NAME, kind: str = "tmux") -> str:
    """What the app says when Stop didn't end it: its own words, nothing of a shell's or tmux's."""
    with pytest.raises(RuntimeError) as e:
        terminals.stop("t", name, node, kind)
    said = str(e.value)
    assert "running" in said and not any(x in said for x in ("bash", "line ", "tmux-", "error", "ssh:"))
    return said


@pytest.mark.parametrize("node", ["", NODE])
def test_a_running_session_is_stopped_and_the_others_stay(cluster, node):
    if node:
        cluster.tmux(cluster.node_bin)
    cluster.start()
    cluster.start(NAME + "5")
    assert NAME in listed(node)
    terminals.stop("t", NAME, node)
    assert cluster.names() == [NAME + "5"] and NAME not in listed(node)


@pytest.mark.parametrize("node", ["", NODE])
@pytest.mark.parametrize("left", ["another session", "no server", "a socket nobody has", "nothing"])
def test_a_session_that_ended_already_is_no_error(cluster, node, left):
    """The report: Failed: can't find session: hpchub-agy-..."""
    if node:
        cluster.tmux(cluster.node_bin)
    if left != "nothing":
        cluster.start("other")
    if left in ("no server", "a socket nobody has"):
        subprocess.run([str(cluster.bin / "tmux"), "kill-server"], check=True)
        time.sleep(0.3)
    if left == "a socket nobody has":
        import socket
        cluster.socket.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(cluster.socket))
    terminals.stop("t", NAME, node)
    assert listed(node).count("other") == (2 if node else 1) * (left == "another session") or not node
    assert NAME not in listed(node)


def test_a_tab_on_a_node_without_tmux_is_closed(cluster):
    """The report: Failed: bash: line 33: tmux: command not found. Such a tab runs its program without tmux."""
    terminals.stop("t", NAME, NODE)


def raw(cluster, command: str) -> int:
    """A tab's own terminal on the node: the app's line, where there is no tmux. Its process."""
    line = tmux.open_line(NAME, command)
    pid, _ = pty.fork()
    if not pid:
        os.execve("/bin/bash", ["bash", "-c", line], {**os.environ, "PATH": str(cluster.node_bin)})
    time.sleep(0.7)
    return pid


def test_a_program_that_runs_without_tmux_is_ended(cluster):
    pid = raw(cluster, "sleep 300")
    assert os.waitpid(pid, os.WNOHANG) == (0, 0)
    terminals.stop("t", NAME, NODE)
    for _ in range(20):
        if os.waitpid(pid, os.WNOHANG)[0]:
            return
        time.sleep(0.1)
    pytest.fail("it still runs")


def test_a_program_without_tmux_that_goes_on_is_told(cluster):
    raw(cluster, "bash -c 'trap \"\" HUP; while :; do sleep 1; done'")
    assert "still running" in refused(NODE)


def test_a_tmux_that_is_not_on_the_path_is_found_by_its_server(cluster):
    """One from a module or ~/.local/bin: listed, renamed and stopped all the same."""
    cluster.tmux(cluster.off_path)
    cluster.start(where=cluster.off_path)
    got = terminals.sessions("t")
    assert [x["node"] for x in got["sessions"] if x["name"] == NAME] == ["", NODE] and NODE in got["read"]
    terminals.rename("t", NAME, "Thesis", NODE)
    assert "Thesis" in [x["label"] for x in terminals.sessions("t")["sessions"]]
    terminals.stop("t", NAME, NODE)
    assert NAME not in cluster.names()


def test_a_server_that_cannot_be_asked_is_not_called_stopped(cluster):
    """Its binary is gone from where it was, and no other tmux is there."""
    cluster.tmux(cluster.off_path)
    cluster.start(where=cluster.off_path)
    (cluster.off_path / "tmux").unlink()
    assert NODE in refused(NODE) and NAME in cluster.names()
    assert NODE not in terminals.sessions("t")["read"]  # so its tab isn't said to have ended


def test_a_socket_cleaned_out_of_tmp_is_not_the_end_of_its_session(cluster):
    cluster.start()
    cluster.socket.unlink()
    refused()


def test_a_tmux_server_of_your_own_is_left_out(cluster):
    cluster.start("mine", None, "-L", "own")
    terminals.stop("t", NAME)
    assert cluster.names("-L", "own") == ["mine"]


def test_a_kill_that_did_nothing_is_told(cluster):
    cluster.start()
    (cluster.bin / "tmux").rename(cluster.bin / "tmux.real")
    script(cluster.bin / "tmux", f'[ "$1" = kill-session ] || exec {cluster.bin}/tmux.real "$@"')
    assert "still running" in refused()


def test_a_node_that_does_not_answer_is_told(cluster):
    (cluster.root / "down").touch()
    assert refused(NODE).startswith(f"No answer from {NODE}")


@pytest.mark.parametrize("words, gone", [
    ("no server running on /tmp/tmux-1000/default", True),
    ("error connecting to /tmp/tmux-1000/default (No such file or directory)", True),
    ("failed to connect to server: Connection refused", True),
    ("failed to connect to server: No such file or directory", True),
    ("failed to connect to server", True),
    ("no sessions", True),
    ("no current session", True),
    ("error connecting to /tmp/tmux-1000/default (Permission denied)", False),
    ("failed to connect to server: Permission denied", False),
    ("access not allowed", False),
    ("protocol version mismatch (client 8, server 7)", False),
    ("open terminal failed", False),
])
def test_what_the_versions_of_tmux_say(cluster, words, gone):
    script(cluster.bin / "tmux", f"echo '{words}' >&2; exit 1")
    assert ("" in terminals.sessions("t")["read"]) is gone
    if gone:
        terminals.stop("t", NAME)
    else:
        refused()


def test_another_login_node_is_told(cluster):
    """Signing in again can reach another login node, where a session of the first one can't be seen."""
    terminals._login_of[("t", NAME)] = "login1"
    assert "login1" in refused()


def test_the_login_node_is_noted_by_the_list(cluster):
    cluster.start()
    host = terminals.sessions("t")["host"]
    assert terminals._login_of == {("t", NAME): host}
    subprocess.run([str(cluster.bin / "tmux"), "kill-session", "-t", NAME], check=True)
    terminals.stop("t", NAME)  # the same one: it ended
    assert terminals._login_of == {}


@pytest.mark.parametrize("does, ends", [("kill $pid", True), ("echo 'No screen session found.'; exit 1", False),
                                        ("", False), (None, False)])
def test_a_screen_session(cluster, does, ends):
    shutil.copy(shutil.which("sleep"), cluster.off_path / "screen")
    proc = subprocess.Popen([str(cluster.off_path / "screen"), "300"])
    try:
        if does is not None:
            script(cluster.bin / "screen", f"pid=${{2%.}}; {does}")
        name = f"{proc.pid}.work"
        if not ends:
            refused(name=name, kind="screen")
            return
        terminals.stop("t", name, kind="screen")
        proc.wait(5)
        terminals.stop("t", name, kind="screen")  # gone now: no error
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.parametrize("node", ["", NODE])
def test_renaming_a_session_that_ended_says_so(cluster, node):
    if node:
        cluster.tmux(cluster.node_bin)
    for other in (False, True):
        if other:
            cluster.start("other")
        with pytest.raises(RuntimeError, match="^This session has ended, so nothing was done$"):
            terminals.rename("t", NAME, "Thesis", node)


def test_renaming_without_tmux_says_so(cluster):
    with pytest.raises(RuntimeError, match="^tmux wasn't found there"):
        terminals.rename("t", NAME, "Thesis", NODE)
