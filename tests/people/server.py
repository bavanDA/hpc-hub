"""The server the People tests change: a container of their own on 127.0.0.1, commands in it as root, and what a
person would do (sign in with a key, use sudo). image/setup.sh says who is on it."""

import os
import re
import select
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

IMAGE = Path(__file__).parent / "image"
SYSTEMS = ("debian", "ubuntu", "fedora")
LOCAL = "127.0.0.1"
ADMIN_GROUP = {"debian": "sudo", "ubuntu": "sudo", "fedora": "wheel"}


def docker(*args: str, timeout: float = 60, check: bool = True) -> subprocess.CompletedProcess:
    res = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                         stdin=subprocess.DEVNULL)
    if check and res.returncode != 0:
        raise AssertionError(f"docker {' '.join(args)[:300]}\nexit {res.returncode}\n{res.stdout}\n{res.stderr}")
    return res


def available() -> str:
    """Why these tests can't run here, or "" when they can."""
    if os.environ.get("HPCHUB_PEOPLE_SERVER") != "1":
        return "the People tests run with HPCHUB_PEOPLE_SERVER=1 (Docker); see tests/people/README.md"
    try:
        res = docker("version", check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return f"no Docker here: {e}"
    return "" if res.returncode == 0 else f"no Docker here: {res.stderr.strip()[:200]}"


def build(system: str) -> str:
    tag = f"hpchub-people:{system}"
    docker("build", "-q", "-t", tag, "--build-arg", f"SYSTEM={system}", str(IMAGE), timeout=1200)
    return tag


@dataclass
class Server:
    system: str
    container: str
    port: int
    known_hosts: Path
    host: str = LOCAL

    def root(self, command: str, check: bool = True) -> subprocess.CompletedProcess:
        """command as root inside the container, never through ssh or HPC Hub: what is really there."""
        return docker("exec", self.container, "sh", "-c", command, check=check)

    def out(self, command: str) -> str:
        return self.root(command).stdout.strip()

    def has(self, test: str) -> bool:
        return self.root(test, check=False).returncode == 0

    def user(self, name: str) -> str:
        """The account's line in the passwd file, "" when there is none."""
        return self.root(f"getent passwd {shlex.quote(name)}", check=False).stdout.strip()

    def groups(self, name: str) -> list[str]:
        return self.out(f"id -nG {shlex.quote(name)}").split()

    def home(self, name: str) -> str:
        return self.user(name).split(":")[5]

    def authorize(self, name: str, public_line: str) -> None:
        self.root(f"h=$(getent passwd {name} | cut -d: -f6); mkdir -p $h/.ssh; "
                  f"printf '%s\\n' {shlex.quote(public_line)} >> $h/.ssh/authorized_keys; "
                  f"chown -R {name} $h/.ssh; chmod 700 $h/.ssh; chmod 600 $h/.ssh/authorized_keys")

    def _ssh(self, name: str, key: Path, *options: str) -> list[str]:
        assert self.host == LOCAL and self.port > 1024, "only ever this test's own container"
        # -F none: nothing of the ssh settings, keys or known hosts of whoever runs the tests
        return ["ssh", "-F", "none", "-i", str(key), "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
                "-o", "BatchMode=yes", "-o", f"UserKnownHostsFile={self.known_hosts}",
                "-o", "GlobalKnownHostsFile=none", "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=10",
                *options, "-p", str(self.port),
                "-l", name, "--", self.host]

    def as_person(self, name: str, key: Path, command: str = "id -un") -> subprocess.CompletedProcess:
        """name signs in with their key, on their own (not HPC Hub), and runs command."""
        return subprocess.run([*self._ssh(name, key), command], capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)

    def signs_in(self, name: str, key: Path) -> bool:
        res = self.as_person(name, key)
        return res.returncode == 0 and res.stdout.strip() == name

    def stay(self, name: str, key: Path) -> subprocess.Popen:
        """name signs in and stays, as with an open terminal; close it with .kill()."""
        proc = subprocess.Popen([*self._ssh(name, key, "-tt"), "echo here; exec sleep 300"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        assert proc.stdout.readline().strip() == "here"
        return proc


def in_terminal(argv: list[str], answers: dict[str, str], seconds: float = 60) -> tuple[int, str]:
    """argv in a terminal, as HPC Hub's Terminal tab runs it; each answer is typed when its question shows."""
    import pty  # not on Windows, where these files are still read (and their tests skipped)
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp(argv[0], argv)
    said, left, end = "", dict(answers), time.monotonic() + seconds
    while time.monotonic() < end:
        if select.select([fd], [], [], 0.5)[0]:
            try:
                got = os.read(fd, 4096)
            except OSError:  # quiet: Linux says the terminal's other end is closed this way
                got = b""
            if not got:
                break
            said += got.decode(errors="replace")
        for question, answer in list(left.items()):
            if re.search(question, said):
                os.write(fd, (answer + "\n").encode())
                del left[question]
    else:
        os.kill(pid, 9)
    os.close(fd)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), said
