"""2026-12-06, owner: "silent is bad, log or show an error whenever something bad happens", and nothing may take the
app down. A Windows tester kept losing SSH and nobody could see why. Each case here was silent (or crashed, or hung)
before; now it leaves a line in the cluster's log or HPC Hub's own, or an error the window shows. Everything is a
stand-in: no real cluster, no real ssh."""

import os
import subprocess
import sys
import time

import pytest

from hpc_hub.core import applog, browser, credentials, my_key, settings_backup, ssh
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.fastshell import FastShell, FastShellError

POSIX = pytest.mark.skipif(sys.platform == "win32", reason="OpenSSH's ControlMaster and kept shells: not on Windows")


def master() -> tuple[ssh.SshMaster, list[str]]:
    lines: list[str] = []
    cfg = ClusterConfig(id="t", name="Test", host="login.example.edu")
    return ssh.SshMaster(cfg, "jdoe", dict(os.environ), lines.append), lines


@pytest.fixture
def noted(monkeypatch) -> list[str]:
    lines: list[str] = []
    monkeypatch.setattr(applog, "note", lines.append)
    return lines


def python_instead(monkeypatch, name: str, code: str) -> None:
    """subprocess.<name> runs this Python code in place of the program it was given (ssh)."""
    real = getattr(subprocess, name)
    monkeypatch.setattr(subprocess, name, lambda argv, *a, **kw: real([sys.executable, "-c", code], *a, **kw))


# -- OpenSSH (Linux, macOS) ---------------------------------------------------------------------------------------

def test_output_that_isnt_utf8_doesnt_break_a_command(monkeypatch):
    """A file name in Latin-1 (or any binary output) on plain ssh raised UnicodeDecodeError, so the call failed:
    the kept shells already read it with errors="replace", plain ssh didn't."""
    m, _ = master()
    monkeypatch.setattr(m, "argv", lambda command: [sys.executable, "-c",
                                                    "import sys; sys.stdout.buffer.write(b'caf\\xe9\\n')"])
    res = m._run_plain("ls", 30)
    assert res.returncode == 0 and res.stdout.startswith("caf")


@POSIX
def test_a_login_banner_that_isnt_utf8_is_still_logged(monkeypatch):
    """The thread reading ssh's messages died on such a byte: nothing the login said after it was logged, and the
    sign-in error was a bare "SSH login failed"."""
    m, lines = master()
    python_instead(monkeypatch, "Popen",
                   "import sys; sys.stderr.buffer.write(b'Welcome to caf\\xe9\\n'); sys.exit(255)")
    with pytest.raises(ssh.SshError, match="Welcome to caf"):
        m.start(timeout=10)
    deadline = time.monotonic() + 30
    while not any("exit code 255" in line for line in lines) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert lines == ["ssh: Welcome to caf�", "ssh: the SSH login ended (exit code 255)"]


def test_no_ssh_program_is_an_error_the_window_shows(monkeypatch):
    """A computer without OpenSSH raised FileNotFoundError out of the sign-in; now an SshError saying so, logged."""
    m, lines = master()

    def missing(argv, **kw):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(subprocess, "Popen", missing)
    with pytest.raises(ssh.SshError, match="Install OpenSSH"):
        m.start(timeout=30)
    assert len(lines) == 1 and lines[0].startswith("ssh: couldn't start ssh: FileNotFoundError")


@POSIX
def test_a_stuck_login_check_doesnt_hang(monkeypatch):
    """ssh -O check had no time limit: a master that stopped answering held up every caller of alive() for good."""
    m, lines = master()
    m.control_path.parent.mkdir(parents=True, exist_ok=True)
    m.control_path.touch()
    monkeypatch.setattr(ssh, "CONTROL_WAIT", 0.5)
    python_instead(monkeypatch, "run", "import time; time.sleep(120)")
    started = time.monotonic()
    assert not m.alive()
    assert time.monotonic() - started < 40
    assert lines == ["ssh: the SSH login didn't answer a check in 0.5 s: counted as gone"]
    m.control_path.unlink()


@POSIX
def test_a_stuck_forward_or_exit_doesnt_hang(monkeypatch):
    m, lines = master()
    monkeypatch.setattr(ssh, "CONTROL_WAIT", 0.5)
    python_instead(monkeypatch, "run", "import time; time.sleep(120)")
    started = time.monotonic()
    with pytest.raises(ssh.SshError, match="Port forward failed"):
        m.forward("n0042", 8888)
    m.control_path.parent.mkdir(parents=True, exist_ok=True)
    m.control_path.touch()
    m.stop()  # the app's quit waits for this
    assert time.monotonic() - started < 40
    assert any("forwarding a port to n0042:8888 failed: TimeoutExpired" in line for line in lines)
    assert any("asking the SSH login to end failed: TimeoutExpired" in line for line in lines)


def test_a_command_that_cant_reach_the_cluster_is_logged_once(monkeypatch):
    m, lines = master()
    results = iter([255, 255, 0, 255])
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(
        a, rc := next(results), "", "ssh: connect to host login.example.edu port 22: Network is unreachable\n"
        if rc else ""))
    for _ in range(4):
        m._run_plain("squeue", 30)
    said = "ssh: a command couldn't reach the cluster (exit code 255): ssh: connect to host login.example.edu " \
           "port 22: Network is unreachable"
    assert lines == [said, said]  # once, then again only after it worked in between


def test_a_node_shell_that_doesnt_start_says_why(monkeypatch):
    m, lines = master()

    def broken(**kw):
        raise FastShellError("fast shell did not start (no answer in 20 s)")

    monkeypatch.setattr(m, "_new_shell", broken)
    assert m._shell_on("n0042") is None
    assert lines == ["ssh: a shell on n0042 didn't start (fast shell did not start (no answer in 20 s)): not tried "
                     "there for a minute"]


# -- kept shells ------------------------------------------------------------------------------------------------

def test_a_kept_shell_with_no_program_is_a_fastshellerror():
    """Its callers fall back to plain ssh on FastShellError; a FileNotFoundError went past them."""
    with pytest.raises(FastShellError, match="did not start .*FileNotFoundError"):
        FastShell(["/nonexistent/hpc-hub-test-ssh"], timeout=30)


@POSIX
def test_a_kept_shell_that_doesnt_start_says_why():
    # it reads our first line before it ends, so the end always comes after the write, however busy the machine
    with pytest.raises(FastShellError, match=r"did not start \(FastShellError: shell closed\)"):
        FastShell([sys.executable, "-c", "import sys; sys.stdin.readline()"], timeout=30)


def test_a_kept_shell_that_ends_before_we_write_says_why(monkeypatch):
    """A busy machine can run the shell to its end before the first write: that says broken pipe, not a hang."""
    send = FastShell._send

    def late(self, text):
        self.proc.wait(timeout=30)
        send(self, text)

    monkeypatch.setattr(FastShell, "_send", late)
    # Windows says it as OSError: [Errno 22] Invalid argument (CI, 2026-12-08)
    with pytest.raises(FastShellError, match=r"did not start \((BrokenPipeError: |OSError: \[Errno 22\])"):
        FastShell([sys.executable, "-c", "pass"], timeout=30)


# -- this computer ------------------------------------------------------------------------------------------------

def test_a_saved_login_that_cant_be_read_is_logged_without_the_secret(monkeypatch, noted):
    monkeypatch.setattr(credentials, "_cache", {})
    monkeypatch.setattr(credentials, "_lookup", lambda attrs: "hunter2-not-json")
    assert credentials.load("t", credentials.SSH) is None
    assert noted == ["keyring: the saved ssh login for t can't be read (JSONDecodeError): it counts as none"]
    assert "hunter2" not in noted[0]


def test_a_picked_key_thats_gone_is_logged(monkeypatch, tmp_path, noted):
    monkeypatch.setattr(my_key, "ssh_dir", lambda: tmp_path)
    assert my_key.find(str(tmp_path / "id_gone")) is None
    assert len(noted) == 1 and noted[0].startswith(f"keys: the key you picked, {tmp_path / 'id_gone'}, can't be used")


def test_a_login_the_keyring_cant_give_is_said_to_be_left_out_of_a_backup(monkeypatch, noted):
    def locked(cluster, kind):
        raise RuntimeError("the keyring is locked")

    monkeypatch.setattr(settings_backup.credentials, "load", locked)
    assert settings_backup._logins(["t"]) == []
    assert any("the keyring couldn't give the ssh login for t" in line and "the keyring is locked" in line
               for line in noted)


def test_chrome_that_cant_start_falls_back_to_the_system_browser(monkeypatch, noted):
    monkeypatch.setattr(browser, "chrome", lambda: "/opt/example/chrome")
    monkeypatch.setattr(browser, "find", lambda name: browser.Profile("Profile 2", "Uni"))

    def gone(argv, **kw):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(browser.subprocess, "Popen", gone)
    assert browser.open_url("https://example.org/a", "Uni") is False
    assert len(noted) == 1 and "couldn't start Chrome (/opt/example/chrome)" in noted[0]
