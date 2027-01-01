"""The kept shell on the login node when the connection or the command misbehaves: killed or frozen mid-command,
output that isn't text, output that looks like the shell's own framing, a command that reads stdin. A caller gets
an answer or an error in time, never a hang, and a command that may have run is never run twice."""

import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from hpc_hub.core import config, ssh
from hpc_hub.core.fastshell import START, FastShell, FastShellError, stop_line, wrap

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="FastShell runs a local ssh; Windows uses asyncssh")


@pytest.fixture
def shell():
    sh = FastShell(["bash", "-c"])
    yield sh
    sh.close()


def test_output_that_is_not_text_comes_back_and_the_shell_goes_on(shell):
    got = shell.run("printf 'caf\\351 \\377\\376\\0end'; printf '\\200' >&2", 30)
    assert got.stdout == "caf\ufffd \ufffd\ufffd\x00end" and got.stderr == "\ufffd"
    assert shell.run("echo ok", 30).stdout == "ok\n"


def test_output_that_looks_like_the_shells_framing_stays_with_its_command(shell):
    fake = "HPCHUB_0123456789abcdef 0 3 0"
    cmds = [f"printf '{fake}\\n%s\\n' {i}; printf '{fake}\\n' >&2" for i in range(8)]
    results = [None] * 8

    def one(i):
        results[i] = shell.run(cmds[i], 30)
    threads = [threading.Thread(target=one, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(40)
    assert [(r.stdout, r.stderr) for r in results] == [(f"{fake}\n{i}\n", f"{fake}\n") for i in range(8)]


def test_a_command_that_reads_stdin_cannot_swallow_the_next_ones(shell):
    assert shell.run("cat; read -r x; echo done", 30).stdout == "done\n"
    assert shell.run("echo next", 30).stdout == "next\n"


def test_a_command_that_leaves_a_program_running_answers_at_once(shell):
    start = time.monotonic()
    assert shell.run("sleep 120 >/dev/null 2>&1 & echo started", 150).stdout == "started\n"
    assert time.monotonic() - start < 40


# bash in a process group of its own, as the far end of a connection: killing the group ends every writer of the
# pipe at once, as a dropped connection does (killing bash alone leaves its background job holding the pipe)
OWN_GROUP = [sys.executable, "-c", "import os, sys; os.setsid(); os.execvp('bash', ['bash', '-c', sys.argv[1]])"]


def test_a_connection_that_drops_mid_command_says_so_at_once_and_that_it_may_have_run():
    sh = FastShell(OWN_GROUP)
    try:
        killer = threading.Timer(0.3, os.killpg, args=(sh.proc.pid, signal.SIGKILL))
        killer.start()
        start = time.monotonic()
        with pytest.raises(FastShellError) as e:
            sh.run("sleep 120", 150)
        assert e.value.sent and time.monotonic() - start < 40 and not sh.alive
        with pytest.raises(FastShellError) as e:
            sh.run("echo after", 5)
        assert not e.value.sent
    finally:
        sh.close()


def test_a_frozen_connection_gives_a_timeout_not_a_hang_and_the_shell_comes_back(shell):
    os.kill(shell.proc.pid, signal.SIGSTOP)
    goes_on = threading.Timer(120, os.kill, (shell.proc.pid, signal.SIGCONT))
    goes_on.daemon = True
    goes_on.start()
    try:
        start = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            shell.run("echo frozen", 1)
        assert time.monotonic() - start < 40  # it would wait till the shell goes on
    finally:
        goes_on.cancel()
        os.kill(shell.proc.pid, signal.SIGCONT)
    assert shell.run("echo back", 30).stdout == "back\n"


@pytest.mark.parametrize("broken", ["echo 'open", "cat <<END\nx", "echo )", 'echo "a\\'])
def test_a_command_that_does_not_parse_stops_only_that_command(shell, broken):
    try:
        shell.run(broken, 1)  # bash's answer, as bash -c gives it: an error, or a here-document cut at its end
    except (subprocess.TimeoutExpired, FastShellError):  # also fine: only that command is lost
        pass
    assert shell.run("echo next", 2).stdout == "next\n" and shell.alive


def test_an_open_quote_is_a_failed_command(shell):
    """An error, not an answer nor a wait: bash 5 says "unexpected EOF"; macOS's bash 3.2 only exits 1."""
    res = shell.run("echo 'open", 2)
    assert res.returncode != 0 and res.stdout == ""


class Kept:
    """A kept shell stand-in that fails with error."""

    def __init__(self, error=None):
        self.error, self.alive, self.ran, self.slots = error, True, [], 1

    def run(self, command, timeout=60):
        self.ran.append(command)
        if self.error:
            self.alive = False
            raise self.error
        return subprocess.CompletedProcess(command, 0, "kept\n", "")

    def close(self):
        self.alive = False


def _master(monkeypatch, kept=None, plain=None, start_fails=False):
    lines, plain_runs, made = [], [], []
    m = ssh.SshMaster(config.default_clusters()[0], "jdoe", {}, lines.append)

    def new_shell(**_):
        if start_fails:
            made.append(None)
            raise FastShellError("fast shell did not start (no answer in 20 s)")
        made.append(kept)
        return kept

    def run(argv, **_):
        plain_runs.append(argv[-1])
        if isinstance(plain, BaseException):
            raise plain
        return plain or subprocess.CompletedProcess(argv, 0, "plain\n", "")
    monkeypatch.setattr(m, "_new_shell", new_shell)
    monkeypatch.setattr(ssh.subprocess, "run", run)
    monkeypatch.setattr(ssh.time, "sleep", lambda _: None)
    return m, lines, plain_runs, made


def test_a_kept_shell_that_broke_after_the_command_went_is_not_run_again(monkeypatch):
    m, _, plain_runs, _ = _master(monkeypatch, Kept(FastShellError("shell closed", sent=True)))
    got = m.on_login("sbatch job.sh")
    assert got.returncode == 255 and "broke" in got.stderr and plain_runs == []


def test_a_kept_shell_that_broke_before_the_command_went_runs_it_once_on_plain_ssh(monkeypatch):
    m, lines, plain_runs, _ = _master(monkeypatch, Kept(FastShellError("shell closed", sent=False)))
    assert m.on_login("squeue").stdout == "plain\n" and plain_runs == ["squeue"]
    assert any("before the command was sent" in line for line in lines)


def test_a_kept_shell_that_wont_start_is_not_tried_again_for_a_while(monkeypatch):
    m, lines, plain_runs, made = _master(monkeypatch, start_fails=True)
    for _ in range(5):
        assert m.on_login("squeue").stdout == "plain\n"
    assert len(made) == 1 and len(plain_runs) == 5
    assert sum("didn't start" in line for line in lines) == 1


def test_a_node_shell_that_broke_after_the_command_went_is_not_run_again_on_the_login_node(monkeypatch):
    m, _, plain_runs, _ = _master(monkeypatch)
    m.work_node = "n0101"
    monkeypatch.setattr(m, "_shell_on", lambda node: Kept(FastShellError("gone", sent=True)))
    got = m.run("sbatch job.sh")
    assert got.returncode == 255 and "node" in got.stderr and plain_runs == []
    monkeypatch.setattr(m, "_shell_on", lambda node: Kept(FastShellError("gone", sent=False)))
    monkeypatch.setattr(m, "_take_shell", lambda: None)
    assert m.run("squeue").stdout == "plain\n" and plain_runs == ["squeue"]


def test_plain_ssh_that_never_answers_raises_instead_of_answering_empty(monkeypatch):
    m, _, _, _ = _master(monkeypatch, plain=subprocess.TimeoutExpired("ssh", 90))
    with pytest.raises(subprocess.TimeoutExpired):
        m.on_login("squeue", timeout=90)


def test_a_server_that_always_refuses_a_session_is_given_up_on(monkeypatch):
    refused = subprocess.CompletedProcess([], 255, "", f"channel 3: open failed: {ssh.REFUSED}\n")
    m, lines, plain_runs, _ = _master(monkeypatch, plain=refused)
    got = m.on_login("squeue", timeout=90)
    assert got.returncode == 255 and len(plain_runs) == len(ssh.REFUSED_WAITS) + 1
    assert len([line for line in lines if "exit code 255" in line]) == 1


def _named(word: str) -> list[int]:
    """The processes whose command line holds this word: a kept shell and everything it forked."""
    ps = subprocess.run(["ps", "-ww", "-eo", "pid=,args="], capture_output=True, text=True, timeout=20).stdout
    return [int(ln.split()[0]) for ln in ps.splitlines() if word in ln and "ps -ww" not in ln]


def _gone(word: str, within: float) -> bool:
    end = time.monotonic() + within
    while _named(word):
        if time.monotonic() > end:
            return False
        time.sleep(0.2)
    return True


def _kept_shell(word: str) -> subprocess.Popen:
    sh = subprocess.Popen(["bash", "--norc", "--noprofile", "-s", word], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    sh.stdin.write(START.encode())
    sh.stdin.flush()
    assert sh.stdout.readline().decode().strip() == word
    return sh


@pytest.mark.parametrize("how", ["the shell ends", "the shell is killed", "killed with the lock free"])
def test_a_command_still_running_when_the_shell_goes_leaves_nothing_behind(how):
    """2026-12-21: chats got slow. A command that ended after its connection had dropped waited for the shell's lock
    in a folder the shell had removed, for ever: 53 of these filled both CPUs of the job HPC Hub ran in."""
    word = f"HPCHUB_READY_{uuid.uuid4().hex}"
    sh = _kept_shell(word)
    try:
        lock = "" if how == "killed with the lock free" else 'mkdir "$T/l"; '  # taken: another command is printing
        sh.stdin.write((wrap("sleep 1", "HPCHUB_a") + lock + 'echo "$T"\n').encode())
        sh.stdin.flush()
        folder = Path(sh.stdout.readline().decode().strip())
        assert folder.is_dir()
        if "killed" in how:
            sh.kill()  # no EXIT trap: its folder stays, and the lock if it was taken
        else:
            sh.stdin.close()
        sh.wait(10)
        assert _gone(word, 40), "a finished command still waits to print to a shell that is gone"
        assert not folder.exists(), "the shell's folder, with the command's output, stayed on the cluster"
    finally:
        try:
            os.killpg(sh.pid, signal.SIGKILL)
        except ProcessLookupError:  # quiet: all gone, as it should be
            pass
        sh.stdout.close()


@pytest.mark.parametrize("kept,stops", [("{pid} {start}", True), ("{pid} 1{start}", False), ("", False)])
def test_a_given_up_command_is_stopped_only_as_noted(kept, stops):
    """What .p names is stopped while it has the start in it; emptied once the command was waited for."""
    word = f"HPCHUB_READY_{uuid.uuid4().hex}"
    sh, p = _kept_shell(word), subprocess.Popen(["sleep", "120"])
    try:
        sh.stdin.write(f'hh_began {p.pid}; echo "$T $hh_b"\n'.encode())
        sh.stdin.flush()
        folder, start = (sh.stdout.readline().decode().rstrip("\n").split(" ") + [""])[:2]
        if not start and not stops:
            pytest.skip("no /proc here: the number is kept only while its command isn't waited for")
        (Path(folder) / "HPCHUB_a.p").write_text((kept.format(pid=p.pid, start=start) + "\n") if kept else "")
        sh.stdin.write((stop_line("HPCHUB_a") + "echo done\n").encode())
        sh.stdin.flush()
        assert sh.stdout.readline() == b"done\n"
        if stops:
            assert p.wait(30) != 0
        else:
            time.sleep(0.3)
            assert p.poll() is None
    finally:
        p.kill()
        p.wait()
        sh.stdin.close()
        sh.wait(10)
        sh.stdout.close()


@pytest.mark.parametrize("system,reads", [("linux-gnu", True), ("linux-musl", True), ("Linux", True), ("", True),
                                          ("msys", False), ("cygwin", False)])
def test_a_programs_start_is_not_read_from_the_proc_of_git_for_windows(system, reads):
    """Its bash ends at that read, and no answer came. A command answers and can be stopped without it too. An odd
    OSTYPE, handed down by someone's own settings, changes nothing."""
    word = f"HPCHUB_READY_{uuid.uuid4().hex}"
    sh = _kept_shell(word)
    try:
        sh.stdin.write((f"OSTYPE={system}\nset -x\nexec 2>&1\nhh_began $$\nset +x\n"
                        + wrap("sleep 60", "HPCHUB_a") + 'until [ -s "$T/HPCHUB_a.p" ]; do sleep 0.05; done\n'
                        + stop_line("HPCHUB_a")).encode())
        sh.stdin.flush()
        said = []
        while not said or not said[-1].startswith("HPCHUB_a "):
            said.append(sh.stdout.readline().decode())
            assert said[-1], said
        assert any("/proc/" in line for line in said) is reads, said  # a Mac has none, but it is looked for
        assert said[-1].split()[1] != "0"  # stopped
    finally:
        sh.stdin.close()
        sh.wait(10)
        sh.stdout.close()


def test_what_names_a_command_is_emptied_once_it_was_waited_for():
    word = f"HPCHUB_READY_{uuid.uuid4().hex}"
    sh = _kept_shell(word)
    try:  # the lock is taken, so its result waits to be printed
        sh.stdin.write(('mkdir "$T/l"; ' + wrap("sleep 0.3", "HPCHUB_a") + 'echo "$T"\n').encode())
        sh.stdin.flush()
        note = Path(sh.stdout.readline().decode().strip()) / "HPCHUB_a.p"
        end = time.monotonic() + 30
        while not (note.exists() and note.read_text()) and time.monotonic() < end:
            time.sleep(0.02)
        assert note.read_text().split()[0].isdigit()
        while note.read_text() and time.monotonic() < end:
            time.sleep(0.05)
        assert note.read_text() == ""
    finally:
        sh.stdin.close()
        sh.wait(10)
        sh.stdout.close()
