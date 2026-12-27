"""Stop on a session, through the app's own login, against a real tmux: one that has ended already is no error, and one
that may still run is never called stopped."""

import os
import shlex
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
from hpc_hub.core import remote, ssh_async  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from hpc_hub.terminals import tmux  # noqa: E402
from tests import fake_sshd  # noqa: E402
from tests.helpers import until  # noqa: E402

NODE = "n0042"
NAME = "hpchub-agy-1700001-ab12cd34"
TOOLS = ("bash sh ps awk grep sed sleep readlink id hostname mktemp cat rm mkdir rmdir wc sort xargs kill env chmod "
         "base64 tail head tr nohup setsid").split()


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
                (d / "grep").unlink()
                script(d / "grep", f"""[[ "$*" = */comm ]] || exec {shutil.which('grep')} "$@"
for f in $({shutil.which('grep')} "$@"); do
  {shutil.which('grep')} -qszxF "HPCHUB_TEST={root}" "${{f%/comm}}/environ" && echo "$f"; done; true""")
                script(d / "ps", f"""case " $* " in *" -p "*) exec {shutil.which('ps')} "$@";; esac
{shutil.which('ps')} "$@" | while read -r pid rest; do
  grep -qszxF "HPCHUB_TEST={root}" /proc/$pid/environ && echo "$pid $rest"; done; true""")
        self.tmux(self.bin)
        script(self.bin / "ssh", f"""while [ "$1" = -o ]; do shift 2; done; [ "$1" = -t ] && shift; shift
[ -f {root}/down ] && {{ cat {root}/down >&2; exit 255; }}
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
    assert "running" in said and not any(x in said for x in ("bash:", "line ", "tmux-", "error", "ssh:"))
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


class Tab:
    """A tab's own terminal on the node, where there is no tmux: the app's line, an agent started as the app does.
    ready: the file its program writes when it is ready. Without one it has a second to start, and such a test is marked
    by_the_clock, as is one where a program has to end in the five seconds Stop gives it."""

    def __init__(self, cluster, command: str, name: str = NAME, ready: str = "", **env: str):
        line = tmux.open_line(name, remote.node_shell("~", command))
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.execve("/bin/bash", ["bash", "-c", line], {**os.environ, "PATH": str(cluster.node_bin), **env})
        if ready:
            file = cluster.root / ready
            assert until(lambda: file.exists() and file.read_text().endswith("\n")), f"{command} didn't start"
        else:
            time.sleep(1)

    def close(self) -> None:
        os.close(self.fd)
        time.sleep(0.5)

    def ended(self) -> bool:
        return os.waitpid(self.pid, os.WNOHANG)[0] == self.pid


def noted(cluster, name: str) -> int:
    """The process that wrote its number into the file name."""
    return int((cluster.root / name).read_text())


def runs(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(") ")[2][0] not in "ZX"
    except OSError:
        return False


def agent(cluster, ignores: str = "") -> str:
    """An agent that writes down its number and takes no notice of these signals."""
    return shlex.join(["bash", "-c", f"{f'trap "" {ignores}; ' if ignores else ''}echo $$ > {cluster.root}/agent; "
                       "while :; do sleep 0.3; done"])


@pytest.mark.by_the_clock
@pytest.mark.parametrize("closed", [False, True])
def test_an_agent_that_runs_without_tmux_is_ended(cluster, closed):
    tab = Tab(cluster, agent(cluster))
    pid = noted(cluster, "agent")
    assert runs(pid)
    if closed:
        tab.close()  # as the app does before it calls Stop
    terminals.stop("t", NAME, NODE)
    assert not runs(pid) and tab.ended()


@pytest.mark.by_the_clock
def test_an_agent_that_ignores_a_closed_terminal_is_ended(cluster):
    tab = Tab(cluster, agent(cluster, "HUP"))
    pid = noted(cluster, "agent")
    terminals.stop("t", NAME, NODE)
    assert not runs(pid) and tab.ended()


def test_an_agent_that_does_not_end_is_told(cluster):
    Tab(cluster, agent(cluster, "HUP TERM"), ready="agent")
    pid = noted(cluster, "agent")
    assert f"bash ({pid})" in refused(NODE) and runs(pid)


def test_an_agent_that_ends_while_stop_looks_for_the_last_time_is_not_told(cluster, monkeypatch):
    """On a slow computer a look takes long, and what it saw may have ended by its end."""
    assert "$SECONDS -ge 10 " in tmux._STOP  # out of the way here, so the speed of the looks doesn't matter
    monkeypatch.setattr(tmux, "_STOP", tmux._STOP.replace("$SECONDS -ge 10 ", "$SECONDS -ge 25 "))
    sleeps = f"trap '' HUP TERM; echo $$ > {cluster.root}/agent; exec sleep 300"
    tab = Tab(cluster, shlex.join(["bash", "-c", sleeps]), ready="agent")
    pid, ps, calls = noted(cluster, "agent"), cluster.node_bin / "ps", cluster.root / "calls"
    # Stop asks ps three times before it closes the terminal, once in each look, and once before it asks to end
    ps.write_text(ps.read_text().replace("#!/bin/bash\n", f"""#!/bin/bash
echo >> {calls}
case $(wc -l < {calls}) in 4) sleep 2.1;; 6) sleep 3.1; kill -KILL {pid}
  until grep -q ') Z ' /proc/{tab.pid}/stat; do sleep 0.1; done;; esac
"""))
    terminals.stop("t", NAME, NODE)
    assert not runs(pid) and tab.ended() and len(calls.read_text()) == 8  # nothing is left: two looks


@pytest.mark.parametrize("look", [2, 4])  # the one before Stop does anything, and the first one after
def test_a_program_that_one_look_misses_is_not_called_ended(cluster, look):
    """It had just started its successor and ended, so its old number was gone and the new one not in the list yet."""
    tab = Tab(cluster, agent(cluster, "HUP TERM"), ready="agent")
    pid, ps, calls = noted(cluster, "agent"), cluster.node_bin / "ps", cluster.root / "calls"
    tab.close()
    assert until(tab.ended)
    ps.write_text(ps.read_text().replace("#!/bin/bash\n", f"""#!/bin/bash
echo >> {calls}
[ $(wc -l < {calls}) != {look} ] || {{ echo "1 ? S init"; exit; }}
"""))
    assert f"bash ({pid})" in refused(NODE) and runs(pid)


def test_stop_does_not_look_for_ever(cluster):
    """A tab that always has a program just ending: Stop answers before the app gives up waiting for it."""
    check, grep = "grep -q ') [^ZX] '", cluster.node_bin / "grep"
    assert check in tmux._STOP  # whether what the look saw still runs: here it never does
    grep.write_text(grep.read_text().replace("#!/bin/bash\n", "#!/bin/bash\n[ \"$*\" != '-q ) [^ZX] ' ] || exit 1\n"))
    Tab(cluster, agent(cluster, "HUP TERM"), ready="agent")
    assert f"bash ({noted(cluster, 'agent')})" in refused(NODE)


def test_an_agent_that_goes_on_after_its_tab_closed_is_told(cluster):
    """The app closes the tab before it calls Stop: the tab's shell has gone, and which program was in front with it."""
    tab = Tab(cluster, agent(cluster, "HUP"), ready="agent")
    pid = noted(cluster, "agent")
    tab.close()
    assert until(tab.ended) and runs(pid)
    assert f"bash ({pid})" in refused(NODE) and NODE in refused(NODE)
    assert runs(pid)  # it could be one you keep: told, not ended


@pytest.mark.by_the_clock
@pytest.mark.parametrize("closed", [False, True])
def test_what_is_not_the_tab_s_own_is_left_alone(cluster, closed):
    """A server that made a session of its own, a job for nohup, another tab with a longer name, and a program that has
    the mark of a number that is another's now."""
    root = cluster.root
    write = "echo $$ > {}; exec sleep 300"
    tab = Tab(cluster, f"setsid bash -c '{write.format(root / 'server')}' & "
                       f"nohup bash -c '{write.format(root / 'job')}' > /dev/null 2>&1 & sleep 300")
    other = Tab(cluster, "sleep 300", NAME + "5")
    dotted = Tab(cluster, "sleep 300", NAME + ".7")
    stray = subprocess.Popen(["sleep", "300"], env={**os.environ, tmux.RAW: f"{NAME}.{other.pid}"})
    if closed:
        tab.close()
    try:
        terminals.stop("t", NAME, NODE)
        assert tab.ended() and runs(noted(cluster, "server")) and runs(noted(cluster, "job"))
        assert not other.ended() and not dotted.ended() and stray.poll() is None
    finally:
        stray.kill()
        stray.wait()


def writes(cluster, name: str, then: str = "exec sleep 300") -> str:
    return f"bash -c 'echo $$ > {cluster.root}/{name}; {then}'"


@pytest.mark.by_the_clock
@pytest.mark.parametrize("ignores", ["", "HUP"])
@pytest.mark.parametrize("redirected", ["> /dev/null 2>&1", "< /dev/null > /dev/null 2>&1", ""])
def test_a_nohup_job_of_the_program_in_front_lives(cluster, ignores, redirected):
    """A script and an agent's shell have no job control: the job stays in the group in front. "": nohup's own file."""
    front = f"cd {cluster.root}; nohup {writes(cluster, 'job')} {redirected} & "
    front += f'trap "" {ignores}; ' if ignores else ""
    front += f"echo $$ > {cluster.root}/agent; while :; do sleep 0.3; done"
    Tab(cluster, shlex.join(["bash", "-c", front]))
    job, front_pid = noted(cluster, "job"), noted(cluster, "agent")
    assert os.getpgid(job) == os.getpgid(front_pid)
    terminals.stop("t", NAME, NODE)
    assert runs(job) and not runs(front_pid)


@pytest.mark.by_the_clock
def test_a_nohup_job_of_the_bashrc_lives(cluster):
    (cluster.root / ".bashrc").write_text(
        f"[ -e {cluster.root}/job ] || nohup {writes(cluster, 'job')} > /dev/null 2>&1 &\nsleep 0.3\n")
    Tab(cluster, "true", HOME=str(cluster.root))
    job = noted(cluster, "job")
    terminals.stop("t", NAME, NODE)
    assert runs(job)


@pytest.mark.by_the_clock
def test_a_background_program_without_nohup_ends_with_its_tab(cluster):
    """As in tmux: the closed terminal ends it."""
    Tab(cluster, shlex.join(["bash", "-c", f"{writes(cluster, 'job')} & while :; do sleep 0.3; done"]))
    job = noted(cluster, "job")
    terminals.stop("t", NAME, NODE)
    assert not runs(job)


def test_a_program_fed_by_another_is_told_and_not_ended(cluster):
    """It may be the agent's helper or yours: nobody can tell."""
    child = f"bash -c 'trap \"\" HUP; echo $$ > {cluster.root}/child; while :; do sleep 0.3; done'"
    Tab(cluster, shlex.join(["bash", "-c", f"sleep 300 | {child} > /dev/null 2>&1"]), ready="child")
    pid = noted(cluster, "child")
    assert f"bash ({pid})" in refused(NODE) and runs(pid)


def test_an_agent_behind_the_program_in_front_is_told(cluster):
    """It gave its editor a group of its own, in front."""
    front = (f"trap '' HUP TERM; echo $$ > {cluster.root}/agent; set -m; {writes(cluster, 'editor')}; "
             "while :; do sleep 0.3; done")
    Tab(cluster, shlex.join(["bash", "-c", front]), ready="editor")
    pid = noted(cluster, "agent")
    assert f"bash ({pid})" in refused(NODE) and runs(pid)


@pytest.mark.parametrize("name, shown", [
    (r"\x1b[31m\rhi\x07", "[31mhi ("), (r"a\nhpchub-stop g", "ahpchub-stop g ("), (r"\xe2\x80\xaeedon", "edon ("),
    (r"\x1b\x07", None)])
def test_a_program_s_name_is_shown_in_plain_letters(cluster, name, shown):
    code = (f"import ctypes, signal, time; signal.signal(1, 1); signal.signal(15, 1); "
            f"ctypes.CDLL(None).prctl(15, b'{name}', 0, 0, 0); "
            f"print('named', file=open('{cluster.root}/named', 'w'), flush=True); time.sleep(300)")
    Tab(cluster, shlex.join([sys.executable, "-c", code]), ready="named")
    said = refused(NODE)
    assert said.isprintable() and said.isascii()
    assert shown in said if shown else said.startswith(f"The tab is closed, but a program from it is still running on "
                                                       f"{NODE}. End")


@pytest.mark.by_the_clock
def test_stop_goes_by_the_clock(cluster):
    """Where looking takes long (thousands of programs), it answers well before the 30 s the app waits."""
    Tab(cluster, agent(cluster, "HUP TERM"))
    ps = cluster.node_bin / "ps"
    ps.write_text(ps.read_text().replace("#!/bin/bash\n", "#!/bin/bash\nsleep 1.2\n"))
    began = time.monotonic()
    refused(NODE)
    assert time.monotonic() - began < 13


@pytest.mark.parametrize("had, known", [(False, False), (True, True)])
def test_without_proc_a_program_is_not_called_gone(cluster, monkeypatch, had, known):
    """macOS has no /proc: where the tab may have run without tmux, its program can't be looked for."""
    monkeypatch.setattr(tmux, "_STOP", tmux._STOP.replace("/proc", "/noproc"))
    if had:
        cluster.tmux(cluster.node_bin)
    if known:
        terminals.stop("t", NAME, NODE)
    else:
        assert "couldn't check" in refused(NODE)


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


def test_a_server_that_lost_its_place_to_a_newer_one_is_not_forgotten(cluster):
    """A cleaner took its socket out of /tmp, and a new tab started another server there."""
    cluster.start()
    cluster.socket.unlink()
    cluster.start("newer")
    assert cluster.names() == ["newer"]
    assert "" not in terminals.sessions("t")["read"] and "couldn't check" in refused()


@pytest.mark.by_the_clock
@pytest.mark.parametrize("has_timeout", [True, False])
@pytest.mark.parametrize("usual", [False, True])
def test_a_server_that_hangs_elsewhere_holds_nothing_up(cluster, has_timeout, usual):
    if has_timeout:
        for d in (cluster.bin, cluster.node_bin):
            (d / "timeout").symlink_to("/usr/bin/timeout")
    elsewhere = cluster.root / "else"
    elsewhere.mkdir()
    env = {**os.environ, "TMUX_TMPDIR": str(elsewhere)}
    ask = [str(cluster.bin / "tmux"), "new-session", "-d", "-P", "-F", "#{pid}", "-s", "mine", "sleep 300"]
    server = int(subprocess.run(ask, check=True, env=env, capture_output=True, text=True).stdout)
    if usual:
        cluster.start("other")
    os.kill(server, signal.SIGSTOP)
    began = time.monotonic()
    got = terminals.sessions("t")
    assert "" not in got["read"] and ("other" in [x["name"] for x in got["sessions"]]) is usual
    assert "couldn't check" in refused()
    assert time.monotonic() - began < 12  # the login node, the node and Stop, 2 s each at most


def test_a_server_of_your_own_elsewhere_does_not_keep_a_place_unread(cluster):
    """It answers, and has none of the app's sessions."""
    elsewhere = cluster.root / "else"
    elsewhere.mkdir()
    subprocess.run([str(cluster.bin / "tmux"), "new-session", "-d", "-s", "mine", "sleep 300"], check=True,
                   env={**os.environ, "TMUX_TMPDIR": str(elsewhere)})
    assert terminals.sessions("t")["read"] == ["", NODE]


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
    assert terminals.sessions("t")["read"] == [] and refused()  # not read, so its tab isn't said to have ended


def test_a_server_with_its_socket_elsewhere_is_not_read_and_is_stopped(cluster, monkeypatch):
    elsewhere = cluster.root / "else"
    elsewhere.mkdir()
    subprocess.run([str(cluster.bin / "tmux"), "new-session", "-d", "-s", NAME, "sleep 300"], check=True,
                   env={**os.environ, "TMUX_TMPDIR": str(elsewhere)})
    assert "" not in terminals.sessions("t")["read"]
    terminals.stop("t", NAME)
    monkeypatch.setenv("TMUX_TMPDIR", str(elsewhere))
    assert cluster.names() == []


def without_names(monkeypatch) -> None:
    """As on a system whose /proc has no names, or that has none: servers are looked for with ps."""
    for script_of in ("_STOP", "LIST", "_LOOK"):
        monkeypatch.setattr(tmux, script_of, getattr(tmux, script_of).replace("/proc/self/comm", "/none"))


def test_a_server_is_found_with_ps_too(cluster, monkeypatch):
    without_names(monkeypatch)
    cluster.start()
    cluster.socket.unlink()
    assert terminals.sessions("t")["read"] == [] and refused()


@pytest.mark.parametrize("name, by_ps", [("tmuxp", False), ("tmux-helper", False), ("tmuxp", True)])
def test_a_program_that_is_only_named_like_tmux_is_no_server(cluster, monkeypatch, name, by_ps):
    if by_ps:
        without_names(monkeypatch)
    shutil.copy(shutil.which("sleep"), cluster.off_path / name)
    proc = subprocess.Popen([str(cluster.off_path / name), "300"], start_new_session=True)
    try:
        assert terminals.sessions("t")["read"] == ["", NODE]
        terminals.stop("t", NAME)
        terminals.stop("t", NAME, NODE)
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.parametrize("running", [False, True])
def test_a_ps_that_does_not_know_the_options(cluster, monkeypatch, running):
    """busybox's: /proc is read instead."""
    for d in (cluster.bin, cluster.node_bin):
        script(d / "ps", "echo 'ps: unrecognized option: u' >&2; exit 1")
        cat = os.path.realpath(d / "cat")
        (d / "cat").unlink()  # of all programs, only the test's own
        script(d / "cat", f"""case "$1" in /proc/*/status) ;; *) exec {cat} "$@";; esac
for f; do grep -qszxF "HPCHUB_TEST={cluster.root}" "${{f%/status}}/environ" || continue; {cat} "$f"; done
true""")
    if running:
        cluster.tmux(cluster.off_path)
        cluster.start(where=cluster.off_path)
        cluster.socket.unlink()
        assert terminals.sessions("t")["read"] == [] and refused(NODE)
        return
    without_names(monkeypatch)
    assert terminals.sessions("t")["read"] == ["", NODE]
    terminals.stop("t", NAME, NODE)


@pytest.mark.parametrize("flag", ["-L", "-uL"])
def test_a_tmux_server_of_your_own_is_left_out(cluster, flag):
    cluster.start("mine", None, flag, "own")
    (cluster.root / f"tmux-{os.getuid()}" / "own").rename(cluster.root / "own")  # it can't be asked
    assert terminals.sessions("t")["read"] == ["", NODE]
    terminals.stop("t", NAME)
    (cluster.root / "own").rename(cluster.root / f"tmux-{os.getuid()}" / "own")
    assert cluster.names("-L", "own") == ["mine"]


def test_a_kill_that_did_nothing_is_told(cluster):
    cluster.start()
    (cluster.bin / "tmux").rename(cluster.bin / "tmux.real")
    script(cluster.bin / "tmux", f'[ "$1" = kill-session ] || exec {cluster.bin}/tmux.real "$@"')
    assert "still running" in refused()


def test_a_node_that_does_not_answer_is_told(cluster):
    (cluster.root / "down").write_text(f"ssh: connect to host {NODE} port 22: Connection timed out\n")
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
    ("tmux: error while loading shared libraries: libevent.so: cannot open shared object file: "
     "No such file or directory", False),
])
def test_what_the_versions_of_tmux_say(cluster, words, gone):
    script(cluster.bin / "tmux", f"echo '{words}' >&2; exit 1")
    assert ("" in terminals.sessions("t")["read"]) is gone
    if gone:
        terminals.stop("t", NAME)
    else:
        refused()


@pytest.mark.parametrize("jobs, over", [
    ("", True), ("1700009 1700009 n0077", True), ("1700001 1700001 n0042", False), ("1700009 1700009 n0042", False),
    (None, False)])  # None: squeue doesn't answer
def test_a_node_that_refuses_you_because_its_job_is_over(cluster, jobs, over):
    (cluster.root / "down").write_text("Access denied by pam_slurm_adopt: you have no active jobs on this node\n")
    script(cluster.bin / "squeue", "exit 1" if jobs is None else f"echo '{jobs}'")
    script(cluster.bin / "scontrol", 'echo "$3"')
    if over:
        assert terminals.stop("t", NAME, NODE) == {"note": f"The job on {NODE} has ended, and this session with it"}
    else:
        assert "allowed" in refused(NODE)


@pytest.mark.parametrize("words, squeue", [
    ("Permission denied (publickey,password).", "true"),
    ("Access denied by pam_slurm_adopt: you have no active jobs on this node", "echo 'slurm_load_jobs error' >&2")])
def test_a_refusal_that_says_nothing_of_the_job(cluster, words, squeue):
    (cluster.root / "down").write_text(f"{words}\n")
    script(cluster.bin / "squeue", squeue)
    assert "allowed" in refused(NODE)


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


def test_a_screen_of_someone_else_with_that_number_is_not_yours(cluster):
    (cluster.bin / "ps").unlink()
    script(cluster.bin / "ps", f'echo "{os.getuid() + 1} Ss screen"')
    script(cluster.bin / "screen", f"touch {cluster.root}/asked")
    terminals.stop("t", "4242.work", kind="screen")
    assert not (cluster.root / "asked").exists()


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
