"""A server for the engine's tests: a home of its own whose clusters are all on 127.0.0.1, with no keyring and no
session bus, and a person who types at a terminal (a PTY)."""

import errno
import fcntl
import json
import os
import pty
import re
import select
import signal
import subprocess
import sys
import termios
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = "127.0.0.1"
WHERE = ("import json; from hpc_hub.core import config; print(json.dumps([[c.host, c.port, c.vpn.enabled, "
         "c.vpn.gateway] for c in config.load()]))")


class Person:
    """Someone at a terminal of the server."""

    def __init__(self, argv: list[str], env: dict[str, str]):
        self.fd, tty = pty.openpty()
        self.seen = ""
        self._from = 0
        self.proc = subprocess.Popen(argv, stdin=tty, stdout=tty, stderr=tty, env=env, cwd=ROOT,
                                     start_new_session=True,
                                     preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))
        os.close(tty)

    def _read(self, wait: float) -> bool:
        if not select.select([self.fd], [], [], wait)[0]:
            return True
        try:
            data = os.read(self.fd, 65536)
        except OSError as e:
            if e.errno != errno.EIO:  # EIO: every program at this terminal has ended
                raise
            data = b""
        self.seen += data.decode(errors="replace")
        return bool(data)

    def sees(self, words: str, seconds: float = 60) -> None:
        """Waits for words after what was waited for before."""
        end = time.monotonic() + seconds
        while (at := self.seen.find(words, self._from)) < 0:
            assert time.monotonic() < end and self._read(0.2), f"never saw {words!r} in:\n{self.seen}"
        self._from = at + len(words)

    def types(self, line: str) -> None:
        os.write(self.fd, line.encode() + b"\n")

    def leaves(self, seconds: float = 60) -> int:
        """The exit code, once it has ended."""
        end = time.monotonic() + seconds
        while self._read(0.2):
            assert time.monotonic() < end, self.seen
        return self.proc.wait(seconds)

    def closes_the_terminal(self) -> None:
        os.close(self.fd)
        self.fd = -1
        self.proc.wait(30)


class Server:
    def __init__(self, home: Path, port: int):
        self.home, self.port = home, port
        self.people: list[Person] = []
        config = home / "config" / "hpc-hub"
        config.mkdir(parents=True)
        self.run_dir = home / "run"
        self.run_dir.mkdir(mode=0o700)
        lines = []
        for cid in ("wulver", "yale", "sdsc", "delta"):
            lines += [f"[clusters.{cid}]", f'host = "{HERE}"', f"port = {port}", "request_node_on_connect = false",
                      f"[clusters.{cid}.vpn]", "enabled = false", f'gateway = "{HERE}"']
        (config / "clusters.toml").write_text("\n".join(lines) + "\n")
        (config / "app.toml").write_text('[app]\nclusters = "wulver"\n')
        self.env = {"PATH": os.environ["PATH"], "HOME": str(home), "LANG": "C.UTF-8", "TERM": "xterm",
                    "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1", "XDG_RUNTIME_DIR": str(self.run_dir),
                    "XDG_CONFIG_HOME": str(home / "config"), "XDG_CACHE_HOME": str(home / "cache"),
                    "XDG_DATA_HOME": str(home / "data"), "XDG_STATE_HOME": str(home / "state"),
                    "DBUS_SESSION_BUS_ADDRESS": f"unix:path={home}/no-bus"}
        self.only_here()

    def only_here(self) -> None:
        """No test may sign in to a real cluster, whatever the settings' defaults are."""
        out = subprocess.run([sys.executable, "-c", WHERE], env=self.env, cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout
        assert json.loads(out) == [[HERE, self.port, False, HERE]] * 4, out

    def command(self, *words: str) -> list[str]:
        """HPCHUB_TEST_ENGINE: an installed hpc-hub-engine instead of this repository's."""
        installed = os.environ.get("HPCHUB_TEST_ENGINE")
        return [installed, *words] if installed else [sys.executable, "-m", "hpc_hub.engine", *words]

    def __call__(self, *words: str, **more) -> subprocess.CompletedProcess:
        """A command as an agent runs it: no terminal."""
        return subprocess.run(self.command(*words), env=self.env, cwd=ROOT, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=90, start_new_session=True, **more)

    def person(self, *words: str) -> Person:
        self.people.append(Person(self.command(*words), self.env))
        return self.people[-1]

    def status(self) -> dict:
        return json.loads(self("status", "--json").stdout)

    def wulver(self) -> dict:
        return next(c for c in self.status()["clusters"] if c["id"] == "wulver")

    def signs_in(self, password: str, user: str = "jdoe") -> Person:
        who = self.person("connect", "wulver")
        who.sees("UCID on Wulver (NJIT):")
        who.types(user)
        known = self.home / ".ssh" / "known_hosts"
        if not known.exists() or not known.stat().st_size:  # the first time: the server's key, before the password
            who.sees("Fingerprint: SHA256:")
            who.sees("(y/N)")
            who.types("y")
        who.sees(f"Password for {user} on Wulver (NJIT):")
        who.types(password)
        return who

    def files_with(self, secret: str) -> list[str]:
        found = [str(p) for p in self.home.rglob("*") if p.is_file() and secret.encode() in p.read_bytes()]
        for proc in Path("/proc").glob("[0-9]*"):
            for name in ("cmdline", "environ"):
                try:
                    if secret.encode() in (proc / name).read_bytes():
                        found.append(str(proc / name))
                except OSError:
                    pass  # another user's, or ended
        return found

    def ends(self) -> None:
        for who in self.people:
            if who.proc.poll() is None:
                who.proc.kill()
                who.proc.wait()
            if who.fd >= 0:
                os.close(who.fd)
        pid = self.status()["engine"].get("pid")
        if pid:
            self("stop")
            try:  # only one that didn't stop when asked
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def words(text: str) -> str:
    return re.sub(r"\s+", " ", text)
