"""An SSH server inside the test process (asyncssh) standing in for a cluster: a password and a Duo-style menu
over keyboard-interactive (or plain password auth), commands run by the local bash, SFTP on the local disk, port
forwarding, and PTYs that answer what they were opened with. Paths over SFTP are inside root."""

import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

import asyncssh

from hpc_hub.core import ssh_async

WIN_BASH = Path(r"C:\Program Files\Git\bin\bash.exe")  # not System32's bash.exe, which starts WSL
BASH = str(WIN_BASH) if sys.platform == "win32" and WIN_BASH.exists() else shutil.which("bash")
PASSWORD = "pw"
MAINTENANCE = ("+------------------------------------------+\n"
               "| Login.example is out of service for scheduled maintenance from 8:00 to 21:00 today. |\n"
               "| Please see https://hpc.example.edu/maintenance for details. |\n"
               "+------------------------------------------+\n")
DUO_OFF = "Your account is disabled and cannot access this application. Please contact your administrator."
DUO = ("Duo two-factor login for u\n\nEnter a passcode or select one of the following options:\n\n"
       " 1. Duo Push to XXX-XXX-1234\n 2. Phone call to XXX-XXX-1234\n\nPasscode or option (1-2): ")


class _Server(asyncssh.SSHServer):
    def __init__(self, sshd: "FakeSshd"):
        self.sshd = sshd
        self.step = 0

    def connection_made(self, conn) -> None:
        self.conn = conn
        self.sshd.conns.append(conn)

    def begin_auth(self, username: str) -> bool:
        if self.sshd.maintenance:  # its banner says so, then every password is refused
            self.conn.send_auth_banner(MAINTENANCE)
        self.sshd.users.append(username)
        return True

    def public_key_auth_supported(self) -> bool:
        return self.sshd.takes_keys

    def validate_public_key(self, username, key) -> bool:
        return self.sshd.takes_keys

    def password_auth_supported(self) -> bool:
        return self.sshd.mode == "password"

    def validate_password(self, username: str, password: str) -> bool:
        return password == PASSWORD

    def kbdint_auth_supported(self) -> bool:
        return self.sshd.mode == "duo"

    def get_kbdint_challenge(self, username, lang, submethods):
        self.step = 0
        return "", "", "", [("Password: ", False)]

    def validate_kbdint_response(self, username, responses):
        if self.step == 0:
            if list(responses) != [PASSWORD] or self.sshd.maintenance:
                return False
            if self.sshd.duo_off:  # Duo turned the account off: it says so, then asks for the password again
                self.step = 2
                return "", DUO_OFF, "", []
            self.step = 1
            return "", "", "", [(DUO, False)]
        if self.step == 2:
            return False
        self.sshd.duo.append(list(responses))
        if self.sshd.trace:  # a push counted at the source, for the trace's check of pushes nobody asked for
            self.sshd.trace.push()
        if len(self.sshd.duo) <= self.sshd.unanswered:
            return self._nobody()
        return list(responses) == ["1"]

    @staticmethod
    async def _nobody() -> bool:
        """The push is on the phone and nobody looks at it."""
        await asyncio.sleep(60)
        return False

    def connection_requested(self, dest_host, dest_port, orig_host, orig_port) -> bool:
        return True


class FakeSshd:
    def __init__(self, root: Path, mode: str = "duo"):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.mode = mode  # "duo": password then Duo over keyboard-interactive; "password": password auth
        self.duo: list[list[str]] = []  # what was answered to the Duo menu
        self.unanswered = 0  # the first pushes, this many, that nobody answers
        self.maintenance = False  # down for maintenance: the banner says so, and every password is refused
        self.duo_off = False  # Duo says the account is disabled after the right password (Wulver, 2026-12-08)
        self.trace = None  # a TraceRecorder (tests/trace/recorder.py) that gets each push
        self.users: list[str] = []  # each user name a sign-in came with
        self.takes_keys = False  # any SSH key signs in
        self.login_shell = [BASH, "-c"]  # what a command is given to
        self.key = asyncssh.generate_private_key("ssh-ed25519")  # or (key, its certificate)
        self.key_algs = ()  # how it may sign with that key; () is asyncssh's own choice
        self.window = 2 * 1024 * 1024  # bytes a channel takes before it must be read: OpenSSH's, and asyncssh's own
        self.server = None
        self.conns: list = []
        self.port = 0

    def start(self) -> None:
        self.server = ssh_async.call(asyncssh.create_server(
            lambda: _Server(self), "127.0.0.1", 0, server_host_keys=[self.key], server_host_key_algs=self.key_algs,
            process_factory=self._handle,
            sftp_factory=lambda chan: asyncssh.SFTPServer(chan, chroot=str(self.root)), allow_pty=True,
            encoding=None, window=self.window), 30)
        self.port = self.server.sockets[0].getsockname()[1]

    def stop(self) -> None:
        if self.server:
            ssh_async.soon(self.server.close)

    def public(self) -> str:
        """Its host key as a known_hosts line has it: the kind and the key."""
        return " ".join(self.key.export_public_key().decode().split()[:2])

    def drop(self) -> None:
        """Every connection breaks, as when the network goes."""
        for conn in self.conns:
            ssh_async.soon(conn.abort)
        self.conns = []

    async def _handle(self, process: asyncssh.SSHServerProcess) -> None:
        if process.get_terminal_type():
            return await self._pty(process)
        command, script = process.command or "exec bash", None
        env = None
        if sys.platform == "win32":
            # a cluster's sshd hands bash any command; Windows' command line stops at 32,767 characters, and Git
            # bash's reading of it loses non-ASCII text and some quotes: as a script file it arrives whole, as on a
            # cluster. sh and bash in it are Git's too, never System32's bash.exe
            env = {**os.environ, "PATH": os.path.dirname(BASH) + os.pathsep + os.environ.get("PATH", "")}
            fd, script = tempfile.mkstemp(suffix=".sh")
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(command + "\n")
        argv = [BASH, script.replace("\\", "/")] if script else [*self.login_shell, command]
        local = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=env)

        async def feed():
            try:
                while data := await process.stdin.read(65536):
                    local.stdin.write(data)
                    await local.stdin.drain()
            except (OSError, asyncssh.Error):
                pass
            finally:
                local.stdin.close()

        async def pump(src, dst):
            try:
                while data := await src.read(65536):
                    dst.write(data)
            except (OSError, asyncssh.Error):  # the client closed this channel mid-output: as in a real sshd only the
                src._transport.close()  # command hears of it (a broken pipe), never the connection's other channels

        feeder = asyncio.get_running_loop().create_task(feed())
        await asyncio.gather(pump(local.stdout, process.stdout), pump(local.stderr, process.stderr))
        rc = await local.wait()
        feeder.cancel()
        if script:
            os.unlink(script)
        process.exit(rc)

    @staticmethod
    async def _pty(process: asyncssh.SSHServerProcess) -> None:
        width, height, *_ = process.get_terminal_size()
        process.stdout.write(f"pty {process.get_terminal_type()} {width}x{height} {process.command}\r\n".encode())
        while True:
            try:
                data = await process.stdin.read(1024)
            except asyncssh.TerminalSizeChanged as e:
                process.stdout.write(f"size {e.width}x{e.height}\r\n".encode())
                continue
            if not data or b"exit" in data:
                break
            process.stdout.write(b"echo " + data)
        process.exit(3)
