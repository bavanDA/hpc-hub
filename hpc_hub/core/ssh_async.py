"""The closed login, on every system: one asyncssh connection per cluster, logged in once, that no other program
can ride. OpenSSH's ControlMaster (core/ssh.py SshMaster, which Linux and macOS used until 2026-12-19) left a socket
any program running as you could use to run commands with your login; this connection lives in HPC Hub's own
process (the SSH keeper's on a desktop, core/ssh_keeper.py), and its bridge takes only HPC Hub's own token.

The same interface as SshMaster. Login questions (password, Duo, code) go to ask, the session's prompt handler.
Quick commands run in shells kept open on the connection (the fastshell protocol), others on channels of their
own. Code that starts ssh.argv(...) or copy_argv(...) as a local process gets the bridge (ssh_bridge.py), which
runs it on this connection. Terminals are PTY channels the backend streams to the UI (open_channel); their
argv(tty=True) is a marker, not a program. Every connection lives on one event loop thread.
"""

import asyncio
import contextvars
import errno
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import traceback
import uuid
import weakref
from collections.abc import Awaitable, Callable
from concurrent.futures import wait
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

import asyncssh

from ..clusters import host_keys
from . import applog, known_hosts, loopback, remote_shell, ssh_bridge, ssh_copy, ssh_turns, stall, tunnels
from .config import ClusterConfig
from .fastshell import SLOTS, START, FastShellError, stop_line, wrap
from .paths import runtime_dir
from .ssh import (
    CHANNEL,
    CHECK,
    EXCUSED,
    REFUSED,
    REFUSED_WAITS,
    STREAM_ENDS,
    NoPlace,
    SshError,
    SshMaster,
    longest_wait,
    place_wait,
)
from .text import t
from .toml_file import try_lock, unlock

KNOWN_HOSTS = Path.home() / ".ssh" / "known_hosts"  # OpenSSH's own file, on every system
# the computer's own list, which an administrator keeps (OpenSSH's GlobalKnownHostsFile): a cluster key pinned there
# still makes a changed key fail, as with OpenSSH. Read only: a new host is added to KNOWN_HOSTS, never here.
SYSTEM_KNOWN_HOSTS = (Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / "ssh" / "ssh_known_hosts"
                      if os.name == "nt" else Path("/etc/ssh/ssh_known_hosts"))
OPTIONS: dict = {}  # more asyncssh connect options (tests leave your keys and agent out)
# the bridge's token: handed only to the bridge processes argv() starts (ssh_bridge.env_for), never put in
# os.environ, where every program HPC Hub starts would inherit it
TOKEN = secrets.token_hex(16)
# False: a login opens no port for the bridge, so only this process uses it, and argv(), copies and terminals don't
# work (the server engine, which runs commands itself: hpc_hub/engine/serve.py)
BRIDGE = True
LINE_LIMIT = 16 * 1024 * 1024  # a request line: a command can be longer than asyncio's 64 KiB default
# what a request may send before its token is checked: a program without HPC Hub's token gets no 16 MiB line read
AUTH_LIMIT = 4096
# A check that a big transfer holds up (_check). Measured with OpenSSH's server and pushes that never end: at 100 KB/s
# it is answered in 7 to 8 s, at 50 KB/s in 13 to 16 s, so there its 15 s are too short for minutes in a row, and a
# count alone would lose the login. But the late answer comes within a check or two: two excuses are enough for that,
# and a login whose commands all hang has no more of them. At 10 KB/s, or 20 KB/s to a server with a much larger window,
# that no longer helps: the login is lost during such a push.
# The same for a big output that comes in, whose data waits in the server: at 100 and 50 KB/s the login is kept, at 20
# KB/s it is lost.
EXCUSES = 2
LATE_ANSWER = 60.0  # seconds
LAST_WORDS_S = 10.0  # how long the bridge waits for a program of ours to read its answer to the end
_TOKEN_HEAD = re.compile(rb'\s*\{\s*"token"\s*:\s*"([^"\\]*)"')  # how json.dumps starts every request of ours
AUTH = "publickey,keyboard-interactive,password"
SHELL = "exec bash --norc --noprofile"
TRIES = 3
# keepalives (seconds, unanswered ones before giving up): 3 minutes, as OpenSSH's ServerAlive* on the desktop. While
# the phone app is out of sight (api/away.py) every 3 minutes, 3 times: each one wakes the phone's radio for seconds.
NEAR = (15, 12)
AWAY = (180, 3)

_pace = NEAR
_sleeping = False  # computer is asleep / in Modern Standby: keepalives pause so Windows TCP won't abort on wake
_masters: "weakref.WeakSet[AsyncSshMaster]" = weakref.WeakSet()

_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()


def _why(e: BaseException) -> str:
    """An error in a few words: its kind, and its message when it has one (a timeout often has none)."""
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__


CLOSED = "SSH connection closed"  # asyncssh's reason for a channel that failed because the connection closed


def _refused(e: BaseException) -> bool:
    """The server refused a new session (OpenSSH's sshd past its MaxSessions: OPEN_CONNECT_FAILED, "open failed"):
    nothing ran and the connection is fine, so a session may be free in a moment. Not a channel that failed as the
    connection closed, which asyncssh gives the same number with its own words (CLOSED), nor a session that opened and
    whose command got no yes (a number of asyncssh's own): that command may have run."""
    return isinstance(e, asyncssh.ChannelOpenError) and e.reason != CLOSED and e.code in (
        asyncssh.OPEN_ADMINISTRATIVELY_PROHIBITED, asyncssh.OPEN_CONNECT_FAILED, asyncssh.OPEN_RESOURCE_SHORTAGE)


class AskerGone(ConnectionError):
    """Who asked for a session went away while it was waited for: nothing was sent, and nobody hears of it."""


# whether who asked has gone, for what this context (a thread of the keeper) does for another program
asker_gone: contextvars.ContextVar[Callable[[], bool]] = contextvars.ContextVar("asker_gone", default=lambda: False)


class NeverRan(subprocess.CompletedProcess):
    """An answer 255 for a command that was never sent: it is safe to send it again."""


class NoEnd(subprocess.CompletedProcess):
    """An answer 255 for a command whose exit code never came, or whose start got no yes: it may have run."""


@dataclass
class Kept:
    """How much of each output to keep (bytes) and, once the command has ended, whether there was more. sent: False only
    when it is certain that the command never went out."""
    limit: int
    more: bool = False
    sent: bool = True


def _nobody_asks(command: str) -> subprocess.CompletedProcess:
    return NeverRan(command, 255, "", "who asked for this has gone: it never ran")


def _never_ran(command: str, why: str) -> subprocess.CompletedProcess:
    return NeverRan(command, 255, "", f"ssh: {REFUSED} ({why}), so the command never ran")


async def _up_to(proc: "asyncssh.SSHClientProcess", kept: Kept) -> tuple[bytes, bytes]:
    """communicate() that keeps kept.limit of each output. The rest is read and dropped, so the command goes on to its
    end as it would have."""
    async def read(stream) -> bytes:
        held = bytearray()
        while data := await stream.read(65536):
            room = kept.limit - len(held)
            held += data[:room]
            kept.more = kept.more or len(data) > room
        return bytes(held)
    out, err = await asyncio.gather(read(proc.stdout), read(proc.stderr))
    await proc.wait_closed()
    return out, err


async def _bridge_gone(writer: asyncio.StreamWriter) -> bool:
    """Whether the local program behind the bridge has ended. Its input can be waiting unread, and hides the end of its
    connection: so it is sent frames that say nothing, which fails once nobody is there."""
    for _ in range(2):  # the first is answered with a reset, the second meets it
        if writer.is_closing():
            break
        writer.write(ssh_bridge.frame(b"e"))
        await asyncio.sleep(0.02)
    return writer.is_closing()


COPY_WAITS = (*REFUSED_WAITS, *(3,) * 200)  # ten minutes: other copies hold their sessions for long
SAY_WAITS = 1.5  # seconds a copy waits for a session before it says so


ROOM_WAIT = 0.5  # seconds the server gets to free the session of a shell that was closed for it
NO_END = "connection to the cluster broke: no exit code came"  # the command may have run
PLAIN_POLL = 0.25  # seconds between two looks of a quick command for one of the plain sessions
Wanting = Callable[[], AbstractContextManager[Callable[[], bool]]]  # SshMaster._wanting


def _no_shells() -> AbstractContextManager[Callable[[], bool]]:
    return nullcontext(lambda: False)


async def _session(start: Callable[[], Awaitable], waits: tuple[float, ...] = REFUSED_WAITS,
                   gone: Callable[[], Awaitable[bool]] | None = None, wanting: Wanting = _no_shells):
    """What start opens on the connection, waiting for a free session while the server refuses one; an idle quick shell
    of ours makes room (wanting). AskerGone when gone says, after a wait, that who asked isn't there any more."""
    left = iter(waits)
    with wanting() as refused:
        while True:
            try:
                return await start()
            except asyncssh.ChannelOpenError as e:
                if not _refused(e):
                    raise
                pause = ROOM_WAIT if refused() else next(left, None)
                if pause is None:
                    raise
            await asyncio.sleep(pause)
            if gone and await gone():
                raise AskerGone("who asked for a session has gone")


async def _opened(start: Awaitable, kept: Kept | None = None):
    """What start opens on the connection. When this is cancelled (its time is over), asyncssh stops where it is: a
    command that wasn't sent yet never is. But it forgets the session, which would hold one of the server's MaxSessions
    for as long as the login lives: so that is closed, now or when the server's late answer opens it. kept: is told
    whether the command was sent (asyncssh notes it on the channel in the step that sends it)."""
    channels: list = []
    before = ssh_turns.OPENS.set(channels)
    try:
        return await start
    except asyncio.CancelledError:
        for chan in channels:
            ssh_turns.close_late(chan)
        raise
    finally:
        ssh_turns.OPENS.reset(before)
        if kept:  # no channel is known: it may have been
            kept.sent = not channels or any(chan.get_command() is not None for chan in channels)


async def _process(conn, *args, gone: Callable[[], Awaitable[bool]] | None = None, wanting: Wanting = _no_shells,
                   **kwargs) -> "asyncssh.SSHClientProcess":
    """conn.create_process, waiting REFUSED_WAITS for a free session while the server refuses one; gone and wanting:
    _session's."""
    for a in args:
        a.encode()  # one that can't be sent fails here: later the session would already be open, and stay so
    return await _session(lambda: _opened(conn.create_process(*args, **kwargs)), gone=gone, wanting=wanting)


async def _stop_asked(reader: asyncio.StreamReader) -> bool:
    """Waits until the local copy program says stop (any stdin: True) or goes away (False)."""
    try:
        while head := await reader.read(1):
            await reader.readexactly(int.from_bytes(await reader.readexactly(ssh_bridge.HEAD.size - 1), "big"))
            if head == b"i":
                return True
    except (OSError, asyncio.IncompleteReadError):  # quiet: it went away
        pass
    return False


def _said(what: str, error: BaseException | None) -> str:
    """what, with the error and where it came from: one entry in HPC Hub's log."""
    if error is None:
        return what
    trace = "".join(traceback.format_exception(type(error), error, error.__traceback__)).rstrip()
    return f"{what}: {_why(error)}\n{trace}"


def _on_loop_error(_loop: asyncio.AbstractEventLoop, context: dict) -> None:
    """What the loop couldn't hand to anyone (a task's error no one awaited, a callback that raised) goes to HPC
    Hub's log. 2026-12-06: asyncio's own report went to a logger nothing set up, so it could be lost."""
    applog.note(_said(f"ssh: on the SSH loop: {context.get('message') or 'an error'}", context.get("exception")))


def _run_loop(lp: asyncio.AbstractEventLoop) -> None:
    try:
        lp.run_forever()
    except BaseException as e:  # the loop itself stopped: every login on it is gone, and that must be said
        applog.note(_said("ssh: the SSH loop stopped", e))
        raise


def loop() -> asyncio.AbstractEventLoop:
    global _loop
    with _loop_lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            _loop.set_exception_handler(_on_loop_error)
            threading.Thread(target=_run_loop, args=(_loop,), daemon=True, name="asyncssh").start()
    return _loop


def _logged(task: asyncio.Task, what: str) -> asyncio.Task:
    """task, whose failure (not a cancel) goes to HPC Hub's log as soon as it ends, not when it is garbage."""
    def done(t: asyncio.Task) -> None:
        if not t.cancelled() and t.exception() is not None:
            applog.note(_said(f"ssh: {what} failed", t.exception()))
    task.add_done_callback(done)
    return task


async def _wait(awaitable: Awaitable):
    return await awaitable


def call(awaitable: Awaitable, timeout: float | None = None):
    """Await it on the loop and wait for the answer (from any other thread). TimeoutError after timeout."""
    future = asyncio.run_coroutine_threadsafe(_wait(awaitable), loop())
    try:
        return future.result(timeout)
    except TimeoutError:
        future.cancel()
        raise


async def _long_line(reader: asyncio.StreamReader) -> bytes:
    """The rest of a line of up to LINE_LIMIT bytes, on a reader that keeps only a little ready: its limit holds for all
    that comes after the line too, and a push of any size must not gather there."""
    line = bytearray()
    while len(line) <= LINE_LIMIT:
        try:
            return bytes(line + await reader.readuntil(b"\n"))
        except asyncio.LimitOverrunError as e:
            line += await reader.readexactly(e.consumed)
        except asyncio.IncompleteReadError as e:
            return bytes(line + e.partial)
    raise ValueError("the request is too long")


async def read_request(reader: asyncio.StreamReader, token: str | Callable[[bytes], bool]) -> dict | None:
    """One request line, {"token": ..., then the rest}, for the bridge and the SSH keeper. Its token is read and
    checked first, from at most AUTH_LIMIT bytes, and only then the rest of the line (up to LINE_LIMIT: a long
    command). The tokens are compared as bytes, so one that isn't ASCII is refused like any wrong one (as str,
    hmac.compare_digest raised TypeError). None: refused, or nothing came."""
    head, quotes = b"", 0
    while len(head) < AUTH_LIMIT and quotes < 4:  # {"token": "..." ends at its 4th quote; ours never escape one
        byte = await reader.read(1)
        if not byte or byte == b"\n":
            return None
        head += byte
        quotes += byte == b'"'
    m = _TOKEN_HEAD.fullmatch(head)
    ok = (token(m.group(1)) if callable(token) else hmac.compare_digest(m.group(1), token.encode())) if m else False
    if not ok:
        return None
    req = json.loads(head + await _long_line(reader))
    return req if isinstance(req, dict) else None


async def _last_words(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Before a socket of the bridge or the SSH keeper is closed: ends only our side, then reads on, and drops it,
    until the program closes its own (it does once it read our exit code), for at most LAST_WORDS_S. A socket closed
    while the program still sends its input is reset, and on Windows the program then loses what it had not read yet:
    a refusal, the end of a command's output, its exit code."""
    await asyncio.sleep(0)  # a task that read here and was cancelled just now lets go of the reader

    async def rest() -> None:
        writer.write_eof()  # goes after everything written before
        while await reader.read(65536):
            pass
    try:
        await asyncio.wait_for(rest(), LAST_WORDS_S)
    except (OSError, TimeoutError):  # quiet: the program went away, or took its time: closed now either way
        pass


def soon(fn: Callable, *args) -> None:
    """Call fn on the loop. A channel that is gone already is no news; any other error goes to HPC Hub's log."""
    def run():
        try:
            fn(*args)
        except (OSError, asyncssh.Error):  # quiet: the channel is gone already (keys typed into an ended terminal)
            pass
        except Exception as e:  # noqa: BLE001 - last resort on the loop: say it, and keep the loop going
            applog.note(_said(f"ssh: {getattr(fn, '__qualname__', fn)} on the SSH loop failed", e))
    loop().call_soon_threadsafe(run)


class _LocalPort:
    """asyncssh's tunnel to a cluster behind the phone's VPN (tunnels.py): the TCP connection goes to the local
    port that leads there, while the login still checks the host key under the cluster's own name."""

    def __init__(self, port: int):
        self.port = port

    async def create_connection(self, session_factory, _host: str, _port: int):
        return await asyncio.get_running_loop().create_connection(session_factory, "127.0.0.1", self.port)


def known_files() -> list[Path]:
    """Your known_hosts, then the computer's (SYSTEM_KNOWN_HOSTS, then ssh_known_hosts2 beside it, as OpenSSH's
    default reads both) when you can read them."""
    files = [KNOWN_HOSTS]
    for f in (SYSTEM_KNOWN_HOSTS, SYSTEM_KNOWN_HOSTS.with_name(SYSTEM_KNOWN_HOSTS.name + "2")):
        if f.is_file() and os.access(f, os.R_OK):
            files.append(f)
    return files


def pinned() -> known_hosts.File:
    """The keys HPC Hub came with (clusters/host_keys.py)."""
    return known_hosts.read(host_keys.KNOWN.encode())


def pinned_keys(host: str, port: int) -> list:
    """The keys HPC Hub came with for host; none for a host it doesn't know."""
    return known_hosts.Known([pinned()]).match(host, "", port)[0]


COPY, COPY_AGE = "known-", 24 * 3600  # the name of a jump host's copy, and the seconds after which one is left over


def _clear_copies() -> None:
    """Copies that a crash, or a program that held them, left behind. Only old ones: a login may use a new one."""
    for folder in runtime_dir().glob(COPY + "*"):
        try:
            if folder.is_dir() and not folder.is_symlink() and time.time() - folder.stat().st_mtime > COPY_AGE:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:  # quiet: gone meanwhile; the next login looks again
            pass


def _settings(host: str, config, port, user):
    """What your ssh_config says of host, read by asyncssh; more than once when it is read again for a login: with
    Match final, or under the full name (CanonicalizeHostname)."""
    def read(name: str, **again):
        return asyncssh.SSHClientConnectionOptions(host=name, port=port, username=user, config=config,
                                                   client_keys=None, agent_path=None, **again)
    first = read(host)
    final = first.config.has_match_final()
    full = [f"{host}.{domain}" for domain in first.canonical_domains] if first.canonicalize_hostname else []
    return [first, *([read(host, final=True)] if final else []),
            *(read(name, canonical=True, final=final) for name in full)]


def _jump_hosts(told: list, config, depth: int = 0) -> list[tuple] | None:
    """(host, its name in known_hosts, port, files) of each jump host asyncssh may look up on the way that these
    settings (_settings) describe; a jump host's own jump hosts too. files: the known_hosts OpenSSH reads for it.
    None: there is no jump host."""
    found, unsure = [], len(told) > 1
    for each in told:
        if not isinstance(each.tunnel, str) or depth > 8:  # deeper: a circle, which asyncssh ends
            continue
        for n, hop in enumerate(each.tunnel.split(",")):
            who, _, place = hop.rpartition("@")
            name, _, its = place.rpartition(":") if ":" in place else (place, "", "")
            jump = _settings(name, config, int(its) if its else (), who or ())
            for one in jump:
                yours, computers = (one.config.get(k) for k in ("UserKnownHostsFile", "GlobalKnownHostsFile"))
                found.append((one.host, one.host_key_alias or one.host, one.port, [Path(f).expanduser() for f in (
                    *([KNOWN_HOSTS] if yours is None else yours),
                    *(known_files()[1:] if computers is None else computers))]))
            if n == 0:  # the next ones are reached through the one before, not by their own jump hosts
                found += _jump_hosts(jump, config, depth + 1) or []
    return found if found or unsure else None


KNOWN_LOCK = "known-hosts.lock"  # in the runtime folder (yours only)
KNOWN_WAIT = 2.0  # seconds a sign-in waits for its turn: looking a key up and adding it takes a moment
KNOWN_PAUSE = 0.1  # seconds before it connects again for its turn, which others may have taken once more
KNOWN_SPIN = 0.05  # seconds of that in which this process's other connections stand still


@contextmanager
def _known_hosts_turn(spin: float = KNOWN_SPIN):
    """One new key at a time among HPC Hub's processes, so that two first connections to a host can't both find it new
    and each take another key. TimeoutError when another one holds it for longer than spin: every connection of this
    process stands still in here, so the longer wait is _turn_is_free. Where no lock can be had (a runtime
    folder that can't be used) it goes on without one."""
    fd = -1
    try:
        fd = os.open(runtime_dir() / KNOWN_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        locked = try_lock(fd)
    except (OSError, RuntimeError) as e:
        applog.note(f"ssh: no lock for adding a host key ({type(e).__name__}: {e})")
        locked = None
    try:
        until = time.monotonic() + spin
        while locked is False:
            if time.monotonic() > until:
                raise TimeoutError("another HPC Hub is adding a key")
            time.sleep(0.01)
            locked = try_lock(fd)
        yield
    finally:
        if fd >= 0:
            if locked:
                unlock(fd)
            os.close(fd)


async def _turn_is_free(until: float) -> bool:
    """Waits for the turn's holder to be done, till until (time.monotonic()), while other connections go on."""
    while True:
        try:
            with _known_hosts_turn(0):
                return True
        except TimeoutError:  # quiet: another HPC Hub still has it; the caller says so when it gives up
            if time.monotonic() > until:
                return False
        await asyncio.sleep(0.05)


def _host_key_kinds(conn: asyncssh.SSHClientConnection) -> list[bytes]:
    """The kinds of host key the server said it has (the second list of its key exchange message, RFC 4253 7.1); none
    when it said nothing yet. asyncssh keeps that message, but has no call of its own for it."""
    said = getattr(conn, "_server_kexinit", b"")
    at = 17  # after the message's number and 16 random bytes: two lists, each with its length in front
    for _ in range(2):
        end = at + 4 + int.from_bytes(said[at:at + 4], "big")
        kinds, at = said[at + 4:end], end
    return kinds.split(b",") if kinds else []


def jump_host_message(host: str, reason: str) -> str:
    """The jump host your ssh_config leads through to host wasn't let through; reason: asyncssh's, which names it."""
    named = re.search(r" for host (\S+)", reason)
    return t("backend.ssh.jumpHostKey", jump=named[1] if named else "", host=host)


SHA1_KEYS = {"ssh-rsa", "ssh-dss", "ssh-rsa-cert-v01@openssh.com", "ssh-dss-cert-v01@openssh.com"}


def old_key_message(host: str, reason: str) -> str | None:
    """What to say when all the server can sign its host key with is SHA-1, which asyncssh refuses, as OpenSSH does.
    reason: asyncssh's, which lists all it knows itself. None: it is about something else."""
    offered = re.search(r"No matching host key algorithm.* received (\S+)$", reason)
    if not offered or not set(offered[1].split(",")) <= SHA1_KEYS:
        return None
    return t("backend.ssh.oldHostKey", host=host, offered=offered[1].replace(",", ", "))


def revoked_key_message(host: str, places: list) -> str:
    """The server showed a key somebody marked as not to be trusted any more. places: (its name in known_hosts, port,
    files) where that line may be."""
    where = next((f for name, port, files in places for f in files
                  if known_hosts.Known([_parsed(f)]).match(name, "", port)[2]), KNOWN_HOSTS)
    return t("backend.ssh.hostKeyRevoked", host=host, file=str(where))


def _parsed(path: Path) -> known_hosts.File:
    try:
        return known_hosts.read(path.read_bytes())
    except OSError:  # quiet: a file that can't be read says nothing here; a login says so (_read_known)
        return known_hosts.read(b"")


def changed_key_message(host: str, where: Path | None) -> str:
    """A changed host key: whose key it differs from, and how to go on when the cluster really changed it."""
    said = t("backend.ssh.keyShipped") if where is None else t("backend.ssh.keyInFile", file=str(where))
    return t("backend.ssh.hostKeyChanged", host=host, where=said, known=str(KNOWN_HOSTS))


def warn_unpinned(host: str, port: int, log: Callable[[str], None]) -> None:
    """A key in a known_hosts file for a cluster HPC Hub knows that isn't one HPC Hub came with: still trusted (it
    is how you take a key the cluster changed to, and OpenSSH trusts it too), but said at every sign-in."""
    pins = pinned_keys(host, port)
    if not pins:
        return
    for f in known_files():
        for key in known_hosts.Known([_parsed(f)]).match(host, "", port)[0]:
            if key not in pins:
                log(f"ssh: Warning: {f} has a key for {host} ({key.get_algorithm()} {key.get_fingerprint()}) "
                    "that isn't the one HPC Hub came with. It is trusted because it is there: if you didn't add "
                    "it after the cluster's staff said its key changed, take that line out.")


class _Client(asyncssh.SSHClient):
    def __init__(self, master: "AsyncSshMaster"):
        self.m = master
        self.tries = {"password": 0, "kbdint": 0}  # like OpenSSH's NumberOfPasswordPrompts
        self.conn: asyncssh.SSHClientConnection | None = None
        master._client = self

    def connection_made(self, conn: asyncssh.SSHClientConnection) -> None:
        self.conn = conn
        self.m._reached = True
        self.m._turns = ssh_turns.share(conn)

    def connection_lost(self, exc: Exception | None) -> None:
        if self.m._client is not self:  # given up for a new try: its end can come after that one began
            return
        self.m._lost = True
        if exc:
            self.m.log(f"ssh: {exc}")
        elif self.m._conn is not None:  # not stop(): the cluster closed it (2026-12-06: that said nothing)
            self.m.log("ssh: the cluster closed the connection")

    def auth_banner_received(self, msg: str, lang: str) -> None:
        self.m._log_lines(msg)

    def validate_host_public_key(self, host: str, addr: str, port: int, key: asyncssh.SSHKey) -> bool:
        """Asked for a key that wasn't known when this connection began: at its start, and again at every new key
        exchange (each 1 GB or hour, or when the cluster likes). Then only the key it began with goes on, as in
        OpenSSH, and known_hosts, which has that key by now, isn't asked: nothing is taken as new there."""
        began_with = self.conn.get_server_host_key() if self.conn else None
        if began_with is not None:
            return key == began_with
        return self.m._accept_new(host, addr, port, key)

    async def _ask(self, prompt: str) -> str | None:
        if not self.m.ask:
            return None
        return await asyncio.get_running_loop().run_in_executor(None, self.m.ask, prompt)

    def _again(self, method: str) -> bool:
        self.tries[method] += 1
        return self.tries[method] <= TRIES

    async def password_auth_requested(self) -> str | None:
        if not self._again("password"):
            return None
        return await self._ask(f"{self.m.username}@{self.m.cfg.host}'s password: ")  # as OpenSSH asks

    def kbdint_auth_requested(self) -> str | None:
        return "" if self._again("kbdint") else None

    async def kbdint_challenge_received(self, name: str, instructions: str, lang: str,
                                        prompts: list[tuple[str, bool]]) -> list[str] | None:
        self.m._log_lines(f"{name}\n{instructions}")  # OpenSSH prints these; only the prompts are questions
        answers = []
        for prompt, _echo in prompts:
            answer = await self._ask(prompt)
            if answer is None:
                return None
            answers.append(answer)
        return answers


class _Shell:
    """A shell kept open on a channel (fastshell's protocol). Lives on the loop."""

    def __init__(self, proc: asyncssh.SSHClientProcess, slots: int = SLOTS):
        self.proc = proc
        self.closed = False
        self.waiting: dict[bytes, asyncio.Future] = {}
        self.free = asyncio.Semaphore(slots)
        self.reader: asyncio.Task | None = None

    @classmethod
    async def open(cls, conn: asyncssh.SSHClientConnection, timeout: float, launcher: str,
                   slots: int = SLOTS) -> "_Shell":
        ready = f"HPCHUB_READY_{uuid.uuid4().hex}"
        shell = cls(await _opened(conn.create_process(remote_shell.line(f"{launcher} -s {ready}"), encoding=None,
                                                      stderr=asyncssh.DEVNULL)), slots)
        try:
            shell.proc.stdin.write(START.encode())
            await asyncio.wait_for(shell._line_with(ready.encode()), timeout)
        except (FastShellError, OSError, asyncssh.Error, TimeoutError) as e:
            shell.close()
            raise FastShellError(f"fast shell did not start ({_why(e)})") from e
        except asyncio.CancelledError:  # the opening took most of the time: nothing may stay open on the cluster
            shell.close()
            raise
        shell.reader = _logged(asyncio.create_task(shell._read_results()), "a kept shell's reader")
        return shell

    def close(self, error: str = "shell closed") -> None:
        self.closed = True
        self.proc.close()
        waiting, self.waiting = self.waiting, {}
        for future in waiting.values():
            if not future.done():
                future.set_exception(FastShellError(error, sent=True))

    async def _line_with(self, word: bytes) -> bytes:
        while True:
            line = await self.proc.stdout.readline()
            if not line.endswith(b"\n"):
                raise FastShellError("shell closed")
            if word in line:
                return line

    async def _read_results(self) -> None:
        """Hands each result to the command waiting for it; one given up on is dropped."""
        error = "shell closed"
        try:
            while True:
                head = (await self._line_with(b"HPCHUB_")).split()
                rc, n_out, n_err = int(head[1]), int(head[2]), int(head[3])
                out = await self.proc.stdout.readexactly(n_out)
                err = await self.proc.stdout.readexactly(n_err)
                future = self.waiting.pop(head[0], None)
                if future and not future.done():
                    future.set_result(subprocess.CompletedProcess(
                        "", rc, out.decode(errors="replace"), err.decode(errors="replace")))
        except (OSError, ValueError, IndexError, FastShellError, asyncio.IncompleteReadError, asyncssh.Error) as e:
            error = str(e) or error
        except Exception as e:  # noqa: BLE001 - unforeseen: say it, and free the commands waiting (they would hang)
            applog.note(_said("ssh: a kept shell's reader broke", e))
            error = _why(e)
        self.close(error)

    async def run(self, command: str, timeout: float) -> subprocess.CompletedProcess:
        """timeout counts from the command's start; NoPlace when it can't start in place_wait's time."""
        try:
            async with asyncio.timeout(place_wait(timeout)):
                await self.free.acquire()
        except TimeoutError:
            raise NoPlace("the shell had no free place, so the command never ran")
        try:
            async with asyncio.timeout(timeout):
                res = await self._sent(command)
        except TimeoutError:
            raise subprocess.TimeoutExpired(command, timeout)
        finally:
            self.free.release()
        res.args = command
        return res

    async def _sent(self, command: str) -> subprocess.CompletedProcess:
        if self.closed:
            raise FastShellError("shell closed")
        token = f"HPCHUB_{uuid.uuid4().hex}"
        future = asyncio.get_running_loop().create_future()
        self.waiting[token.encode()] = future
        try:
            self.proc.stdin.write(wrap(command, token).encode())
        except (OSError, asyncssh.Error) as e:
            self.close()
            raise FastShellError(str(e))
        try:
            return await future
        except asyncio.CancelledError:  # out of time: stop only this command
            self.waiting.pop(token.encode(), None)
            try:
                self.proc.stdin.write(stop_line(token).encode())
            except (OSError, asyncssh.Error):  # quiet: the shell is gone, and the command with it
                pass
            raise


class _SyncShell:
    """What SshMaster's shell pool holds: a _Shell, used from worker threads."""
    def __init__(self, master: "AsyncSshMaster", timeout: float = 20, launcher: str = SHELL, slots: int = SLOTS):
        self.master = master
        self.slots = slots
        conn = master._conn
        if conn is None or not master.alive():
            raise FastShellError("not connected")
        try:
            self.shell = call(_Shell.open(conn, timeout, launcher, slots), timeout + 10)
        except FastShellError:
            raise
        except (OSError, asyncssh.Error, TimeoutError) as e:
            raise FastShellError(f"fast shell did not start ({_why(e)})") from e

    @property
    def alive(self) -> bool:
        return not self.shell.closed and self.shell.proc.exit_status is None and self.master.alive()

    def run(self, command: str, timeout: float = 60) -> subprocess.CompletedProcess:
        try:
            return call(self.shell.run(command, timeout), place_wait(timeout) + timeout + 10)
        except TimeoutError:
            soon(self.shell.close)
            raise subprocess.TimeoutExpired(command, timeout)

    def close(self) -> None:
        soon(self.shell.close)


class Channel:
    """A terminal: a PTY channel whose output goes to on_data (bytes) and whose end to on_exit (code)."""

    def __init__(self, proc: asyncssh.SSHClientProcess):
        self.proc = proc
        self.task: asyncio.Task | None = None  # its output pump (the loop only keeps a weak reference)

    def write(self, data: str) -> None:
        soon(self.proc.stdin.write, data.encode())

    def resize(self, cols: int, rows: int) -> None:
        soon(self.proc.change_terminal_size, max(1, int(cols)), max(1, int(rows)))

    def close(self, wait: float = 0.0) -> None:
        if wait > 0:
            async def _close() -> None:
                self.proc.close()
                await asyncio.sleep(0)  # let the transport write SSH_MSG_CHANNEL_CLOSE before the laptop sleeps
            try:
                call(_close(), wait)
                return
            except (OSError, asyncssh.Error, TimeoutError):  # quiet: channel already gone or loop busy
                pass
        soon(self.proc.close)


def set_pace(away: bool) -> None:
    """The phone app went out of sight (away) or came back: every login, and the next ones, keep alive at that
    pace."""
    global _pace
    _pace = AWAY if away else NEAR
    if not _sleeping:
        for master in list(_masters):
            master.pace(_pace)


def set_sleeping(sleeping: bool) -> None:
    """The computer is about to sleep / enter Modern Standby (True) or has woken and its network is ready (False):
    pause SSH keepalives while asleep so no probe is written into a dead Windows NIC on wake (Windows TCP aborts
    unacknowledged data in ~21 s, far sooner than Linux's ~15 min)."""
    global _sleeping
    _sleeping = sleeping
    keepalive = (0, 0) if sleeping else _pace
    for master in list(_masters):
        master.pace(keepalive)


def poke_all() -> int:
    """Send one SSH keepalive on every live connection right now (Android's AlarmManager heartbeat while the CPU
    was suspended). Refreshes carrier/Wi-Fi NAT mappings and VPN tunnels without waiting for frozen monotonic timers."""
    sent = 0
    for master in list(_masters):
        if master.poke():
            sent += 1
    return sent


class AsyncSshMaster(SshMaster):
    def __init__(self, cfg: ClusterConfig, username: str, env: dict, log: Callable[[str], None],
                 ask: Callable[[str], str | None] | None = None):
        super().__init__(cfg, username, env, log)
        self.control_path = None  # nothing on disk: the login lives in this process
        self.ask = ask
        self._conn: asyncssh.SSHClientConnection | None = None
        self._turns: ssh_turns.Turns | None = None  # what the connection sends takes turns
        self._lost = False
        self._reached = False  # this login got as far as the cluster itself, past any jump host
        self._client: _Client | None = None  # this login's connection, from its first moment
        self._jumps: list[tuple] = []  # the jump hosts on the way (_jump_hosts)
        self._name = cfg.host  # the cluster's name in known_hosts: your HostKeyAlias, if one is set
        self._busy = False  # the cluster's key was refused only because another HPC Hub had the turn at known_hosts
        self._why = ""  # why the cluster's key was refused, when it isn't that it changed
        self._bridge: asyncio.Server | None = None
        self._port = 0
        self._listeners: list = []
        _masters.add(self)

    def start(self, timeout: float = 180, cancelled: Callable[[], bool] = lambda: False) -> None:
        if self.alive():
            return
        self.stop()
        future = asyncio.run_coroutine_threadsafe(self._connect(timeout), loop())
        while not wait([future], 0.25).done:
            if cancelled():
                future.cancel()
                self.stop()
                raise SshError(t("backend.ssh.cancelled"))
        try:
            future.result()
        except asyncssh.PermissionDenied:
            raise self._error(t("backend.ssh.permissionDenied", who=f"{self.username}@{self.cfg.host}",
                                how=self._auth))
        except asyncssh.HostKeyNotVerifiable as e:
            if e.reason.startswith(("Host key is revoked", "Host CA key is revoked")):
                named = re.search(r" for host (\S+)", e.reason)
                host = self.cfg.host if self._reached or not named else named[1]
                places = [(self._name, self.cfg.port, self._known_files())] if self._reached else [
                    place for jump, *place in self._jumps if jump == host]
                raise self._error(revoked_key_message(host, places))
            if not self._reached:
                raise self._error(jump_host_message(self.cfg.host, e.reason))
            if e.reason.startswith(("Certificate ", "Host CA ")):  # its key may be the one it always had
                raise self._error(t("backend.ssh.hostCertificate", host=self.cfg.host, reason=e.reason))
            raise self._error(self._why or changed_key_message(self.cfg.host, self._pinned_in()))
        except asyncssh.Error as e:
            if self._another_kind():
                raise self._error(changed_key_message(self.cfg.host, self._pinned_in()))
            jumps = {jump[0] for jump in self._jumps}
            old = (old_key_message(self.cfg.host, e.reason) if self._reached
                   else old_key_message(jumps.pop(), e.reason) if len(jumps) == 1 else None)
            raise self._error(old or e.reason or str(e) or t("backend.ssh.loginFailed"))
        except TimeoutError:
            raise self._error(t("backend.ssh.loginTimedOut"))
        except FileNotFoundError as e:
            raise self._error(t("backend.ssh.fileMissing", file=str(e.filename)))
        except OSError as e:
            if self._another_kind():
                raise self._error(changed_key_message(self.cfg.host, self._pinned_in()))
            raise self._error(t("backend.ssh.connectFailed", host=self.cfg.host, port=self.cfg.port,
                                error=str(e.strerror or e)))
        except ValueError as e:  # your ssh_config, or a known_hosts file it names, can't be read: it says which line
            raise self._error(str(e) or t("backend.ssh.loginFailed"))
        warn_unpinned(self.cfg.host, self.cfg.port, self.log)

    @property
    def _auth(self) -> str:
        """A server you added signs in with its key only: never a password or a code."""
        return "publickey" if getattr(self.cfg, "is_server", False) else AUTH

    def _error(self, message: str) -> SshError:
        self.log(f"ssh: {message}")
        return SshError(message)

    async def _connect(self, timeout: float) -> None:
        self._client, self._jumps, self._name = None, [], self.cfg.host
        try:
            KNOWN_HOSTS.parent.mkdir(parents=True, exist_ok=True)
            KNOWN_HOSTS.touch(exist_ok=True)
        except OSError as e:
            raise self._error(self._unusable(self.cfg.host, e))
        keys = {"client_keys": [self.cfg.ssh_key]} if self.cfg.ssh_key else {}  # the key you picked
        if keys and not Path(self.cfg.ssh_key).is_file():  # moved or deleted since: sign in as if none was picked
            self.log(f"ssh: The key you picked, {self.cfg.ssh_key}, isn't there any more. Using your usual keys.")
            keys = {}
        local = tunnels.local_port(self.cfg.host, self.cfg.port)
        via = {"tunnel": _LocalPort(local)} if local else {}
        options = {**keys, **via, **OPTIONS}

        # connect_timeout is asyncssh's limit for the whole login, Duo included, not only for reaching the cluster:
        # at 30 s the push had to be approved within 30 s of connecting, or the card said "Duo wasn't approved in
        # time" (2026-12-06, Windows). The whole login gets timeout now, as OpenSSH's does (SshMaster.start).
        async def once(**more):
            self._client, self._lost, self._reached, self._busy, self._why = None, False, False, False, ""
            try:
                known = await asyncio.to_thread(self._known_ready)
            except OSError as e:  # the folder of the computer's own list is closed to you
                raise self._error(self._unusable(self.cfg.host, e))
            return await asyncssh.create_connection(
                lambda: _Client(self), self.cfg.host, self.cfg.port, username=self.username,
                known_hosts=known.match, preferred_auth=self._auth,
                keepalive_interval=_pace[0], keepalive_count_max=_pace[1],
                connect_timeout=timeout, login_timeout=timeout, **{**options, **more})

        # The key is checked inside asyncssh, where waiting would stop every connection of this process. So a key that
        # didn't get its turn is refused there, before anything was asked or sent, and the whole of it starts over
        # once the turn is free.
        async def connect(**more):
            until = None
            while True:
                try:
                    return await once(**more)
                except asyncssh.HostKeyNotVerifiable:
                    if not self._busy:
                        raise
                    until = until or time.monotonic() + KNOWN_WAIT
                    if time.monotonic() > until or not await _turn_is_free(until):
                        raise
                    await asyncio.sleep(KNOWN_PAUSE)
        try:
            folder = await asyncio.to_thread(self._jump_hosts_known, options)
            try:
                conn, _ = await connect(**({"config": self._with_copy(options, folder)} if folder else {}))
            finally:
                if folder:
                    self._remove_copy(folder)
        except OSError as e:
            if e.errno != errno.ENOENT:  # a network error; ENOENT is always a file here, never the connection
                raise
            # your ~/.ssh/config names a key (IdentityFile) or program (ProxyCommand) that isn't there: OpenSSH
            # skips a missing key, asyncssh gives up. So sign in again without that file, as ssh would.
            self.log(f"ssh: Your SSH settings (.ssh/config) name {e.filename or 'a file'}, which isn't there. "
                     "Signing in without them.")
            self._jumps, self._name = [], self.cfg.host
            conn, _ = await connect(config=[])
        if BRIDGE:
            await self._open_bridge(conn)
        self._conn = conn
        if _sleeping:
            conn.set_keepalive(0, 0)

    async def _open_bridge(self, conn: asyncssh.SSHClientConnection) -> None:
        self._one_time = ssh_bridge.OneTime(TOKEN)  # each bridge process's own token, made with TOKEN
        try:
            self._bridge = await asyncio.start_server(self._serve_bridge, "127.0.0.1", 0,
                                                      limit=ssh_turns.READ_AHEAD)
        except OSError:
            conn.close()
            raise
        self._port = self._bridge.sockets[0].getsockname()[1]
        ssh_bridge.register(self._port, TOKEN)

    def pace(self, keepalive: tuple[int, int]) -> None:
        """How often this login says it is there (NEAR or AWAY)."""
        conn = self._conn
        if conn is not None and not self._lost:
            loop().call_soon_threadsafe(conn.set_keepalive, *keepalive)

    def poke(self) -> bool:
        """Send one keepalive@openssh.com request now without advancing the failure counter toward disconnect."""
        conn = self._conn
        if conn is None or self._lost:
            return False

        def send() -> None:
            if self._conn is not conn or self._lost:
                return
            make = getattr(conn, "_make_keepalive_request", None)
            if callable(make):
                conn.create_task(make())

        loop().call_soon_threadsafe(send)
        return True

    def _log_lines(self, text: str) -> None:
        for line in text.splitlines():
            if line.strip():
                self.log(f"ssh: {line.rstrip()}")

    def _jump_hosts_known(self, options: dict) -> str | None:
        """A folder with a known_hosts of its own for the jump hosts your ssh_config leads through; None without any.
        asyncssh reads known_hosts for a jump host by itself, with its own rules (known_hosts.py), so it gets a file
        with only what is known of them. A host that is missing in it is refused, never taken as new."""
        try:
            _clear_copies()
        except (OSError, RuntimeError) as e:  # nothing to do with this login
            applog.note(f"ssh: old copies of known_hosts weren't looked for ({type(e).__name__}: {e})")
        config = options.get("config", ())
        told = _settings(self.cfg.host, config, self.cfg.port, self.username)
        self._name = told[-1].host_key_alias or self.cfg.host
        jumps = None if "tunnel" in options else _jump_hosts(told, config)
        if jumps is None:
            return None
        self._jumps = jumps
        lines = b""
        for host, name, port, files in jumps:
            try:
                lines += known_hosts.Known([known_hosts.read(self._read_known(f, True, False) or b"")
                                            for f in files]).only(name, port)
            except OSError as e:
                raise self._error(self._unusable(host, e))
        try:
            folder = tempfile.mkdtemp(prefix=COPY, dir=runtime_dir())
        except OSError as e:
            raise self._error(self._unusable(self.cfg.host, e))
        try:
            Path(folder, "known_hosts").write_bytes(lines)
            file = Path(folder, "known_hosts").as_posix()
            Path(folder, "config").write_text(f'UserKnownHostsFile "{file}"\nGlobalKnownHostsFile "{file}"\n',
                                              encoding="utf-8")
        except OSError as e:
            self._remove_copy(folder)
            raise self._error(self._unusable(self.cfg.host, e))
        return folder

    @staticmethod
    def _with_copy(options: dict, folder: str) -> list[str]:
        """The settings asyncssh reads: the copy first, as the first value counts, then yours."""
        yours = Path.home() / ".ssh" / "config"  # what asyncssh reads when it isn't told
        return [str(Path(folder, "config")),
                *options.get("config", [str(yours)] if os.access(yours, os.R_OK) else [])]

    @staticmethod
    def _remove_copy(folder: str) -> None:
        """Never fails: the login is done by now. What a scanner holds open goes with a later login (_clear_copies)."""
        try:
            shutil.rmtree(folder)
        except OSError as e:
            applog.note(f"ssh: a copy of known_hosts stays for now ({type(e).__name__}: {e})")

    def _known_files(self) -> list[Path]:
        """Your known_hosts, then the computer's (SYSTEM_KNOWN_HOSTS and its ...2) when you can read them."""
        return known_files()

    def _read_known(self, path: Path, strict: bool = False, say: bool = True) -> bytes:
        """What is in the known_hosts file path. A file that can't be read gives nothing, except when strict (deciding
        whether a key is new): then its OSError goes up, so a key is never taken as new because its file couldn't be
        read. say: also how many lines are skipped, as OpenSSH skips them."""
        try:
            data = path.read_bytes()
        except FileNotFoundError:  # quiet: none (yet): nothing known from it
            return b""
        except OSError as e:
            if strict:
                e.filename = e.filename or str(path)  # a read that fails halfway names no file
                raise
            if say:
                self.log(f"ssh: {path} couldn't be read ({e}): its host keys aren't used")
            return b""
        if say and (bad := known_hosts.read(data).bad):
            self.log(f"ssh: {path}: {bad} line(s) couldn't be read and were skipped, as OpenSSH skips them")
        return data

    def _known_hosts(self, strict: bool = False, say: bool = True) -> known_hosts.Known:
        """The host keys the login trusts: both files, as OpenSSH reads both, each on its own, so no line of one can run
        into the other's (2026-12-19: a user file with no last newline made the computer's first line, a pin or
        @revoked, part of a comment). Then the supported clusters' own keys: never trusted on first use."""
        return known_hosts.Known([*(known_hosts.read(self._read_known(f, strict, say) or b"")
                                    for f in self._known_files()), pinned()])

    def _known_ready(self) -> known_hosts.Known:
        """_known_hosts with this cluster looked up already: that is remembered, so a very long file takes its time
        here, in a thread of its own, not on the loop of all connections."""
        known = self._known_hosts()
        known.match(self._name, "", self.cfg.port)
        return known

    def _pinned_in(self) -> Path | None:
        """The file that holds this cluster's other key, for the message when its key changed; None when it is the
        key HPC Hub came with (clusters/host_keys.py, inside the app, where it can't be changed)."""
        for f in self._known_files():
            known = known_hosts.Known([_parsed(f)]).match(self._name, "", self.cfg.port)
            if known[0] or known[1]:
                return f
        if pinned_keys(self._name, self.cfg.port):
            return None  # the key HPC Hub came with: the cluster's isn't that one
        return KNOWN_HOSTS

    def _accept_new(self, host: str, addr: str, port: int, key: asyncssh.SSHKey) -> bool:
        """OpenSSH's StrictHostKeyChecking=accept-new: a new host is remembered (in your known_hosts only), a changed
        key refused, whether your file or the computer's knew the host. A key that is known for this host by now
        (another first connection added it since this one began) is taken."""
        self._busy, self._why = False, ""
        try:
            with _known_hosts_turn():
                return self._accept_in_turn(host, addr, port, key)
        except TimeoutError as e:
            self.log(f"ssh: {host}'s key isn't accepted: {e}")
            if not self._knows_another(host, addr, port, key):
                self._busy, self._why = True, t("backend.ssh.keyTurnBusy", host=host)
            return False

    def _knows_another(self, host: str, addr: str, port: int, key: asyncssh.SSHKey) -> bool:
        """What can be read now knows the host by other keys than this one: that is said first, whatever else is
        wrong."""
        known = self._known_hosts(say=False).match(host, addr, port)
        return key in known[2] or bool(known[0] or known[1]) and key not in known[0]

    def _another_kind(self) -> bool:
        """This login ended before the cluster showed a key, because it has none of the kinds known for it: as much a
        changed key as another one of the same kind. What asyncssh says of it depends on its version, and OpenSSH's
        server hangs up without a word, so the server's own list decides."""
        conn = self._client.conn if self._client else None
        if conn is None or conn.get_server_host_key() is not None:
            return False
        has = _host_key_kinds(conn)
        keys, authorities = getattr(conn, "_trusted_host_keys", None), getattr(conn, "_trusted_ca_keys", None)
        if not has or not (keys or authorities):
            return False
        fits = {kind for key in keys or () for kind in key.sig_algorithms}
        return not any(kind in fits or authorities and b"-cert-" in kind for kind in has)

    @staticmethod
    def _unusable(host: str, e: Exception) -> str:
        """known_hosts (or the computer's) can't be read or made: which file, and what is wrong with it. Never with the
        system's "Permission denied", "Connection timed out" or "No route to host": those are ssh's words too, and the
        card took them for a password the cluster refused or a cluster that can't be reached (connect/messages.py)."""
        why = (t("backend.ssh.fileNoAccess") if isinstance(e, PermissionError)
               else t("backend.ssh.fileNoAnswer") if isinstance(e, TimeoutError | ConnectionError)
               or getattr(e, "errno", None) in (errno.EHOSTUNREACH, errno.ENETUNREACH)
               else str(getattr(e, "strerror", None) or e))
        return t("backend.ssh.knownHostsUnusable", host=host, file=str(getattr(e, "filename", None) or KNOWN_HOSTS),
                 error=why)

    def _accept_in_turn(self, host: str, addr: str, port: int, key: asyncssh.SSHKey) -> bool:
        try:
            known = self._known_hosts(strict=True, say=False).match(host, addr, port)
        except (OSError, ValueError, asyncssh.Error) as e:  # fail closed: a key whose file couldn't be read isn't new
            self.log(f"ssh: the known hosts couldn't be read ({type(e).__name__}: {e}), so {host}'s key isn't "
                     "accepted")
            if not self._knows_another(host, addr, port, key):
                self._why = self._unusable(host, e)
            return False
        if key in known[2]:  # asyncssh refuses a revoked key before asking; one revoked since then is refused here
            self._why = revoked_key_message(self.cfg.host, [(host, port, self._known_files())])
            return False
        if known[0] or known[1]:
            return key in known[0]
        entry = host if port == 22 else f"[{host}]:{port}"
        kind, data = key.export_public_key().decode().split()[:2]
        try:
            with open(KNOWN_HOSTS, "a+b") as fh:
                fh.seek(0, os.SEEK_END)
                if fh.tell():  # a file whose last line has no newline: the new line starts on its own
                    fh.seek(-1, os.SEEK_END)
                    if fh.read(1) != b"\n":
                        fh.write(b"\n")
                fh.write(f"{entry} {kind} {data}\n".encode())
        except OSError as e:
            self.log(f"ssh: {entry}'s key couldn't be saved in {KNOWN_HOSTS}: {e}")
        self.log(f"ssh: Warning: Permanently added '{entry}' ({kind}) to the list of known hosts.")
        return True

    def alive(self) -> bool:
        return self._conn is not None and not self._lost

    def stop(self) -> None:
        self.close_shells()
        conn, bridge, listeners = self._conn, self._bridge, self._listeners
        ssh_bridge.forget(self._port)
        self._conn, self._bridge, self._listeners, self._port = None, None, [], 0
        if conn or bridge:
            try:
                call(self._shutdown(conn, bridge, listeners), 15)
            except Exception as e:  # noqa: BLE001 - it is going away either way
                self.log(f"ssh: closing the connection didn't finish: {type(e).__name__}: {e}")

    @staticmethod
    async def _shutdown(conn, bridge, listeners) -> None:
        for listener in listeners:
            listener.close()
        if bridge:
            bridge.close()
        if conn:
            conn.close()
            await conn.wait_closed()

    def argv(self, command: str | None = None, tty: bool = False) -> list[str]:
        """A local command line for command on this connection: the bridge, or for a terminal the marker
        terminals.open_channel takes (no local program can ride this connection with a PTY)."""
        if tty:
            return [CHANNEL, self.cfg.id, command or ""]
        return ssh_bridge.argv(self._port, "exec", self.wrap(command) if command else "")

    def copy_argv(self, src: str, dst: str) -> list[str]:
        """Like scp -r src dst (remote paths written as ':path'), over SFTP on this connection."""
        return ssh_bridge.argv(self._port, "copy", src, dst)

    def get_argv(self, src: str, dst: str) -> list[str]:
        """Download into what is there for it already: an empty folder, or an empty .part file (ssh_copy.copy's mine).
        In a folder every name that doesn't end in .part is then a whole file. Anything on its stdin stops it: it ends
        once nothing is written any more and all it made in the folder is gone (stall.run's ask). A keeper from before
        an update answers NO_GET."""
        return ssh_bridge.argv(self._port, "get", src, dst)

    def _new_shell(self, **kwargs) -> _SyncShell:
        return _SyncShell(self, **self._launch(kwargs))

    def on_login(self, command: str, timeout: float = 60, fast: bool | None = None) -> subprocess.CompletedProcess:
        return self._check(timeout) if command == CHECK else super().on_login(command, timeout, fast)

    def _check(self, timeout: float) -> subprocess.CompletedProcess:
        """Whether the server answers, for the connection check: that waits for no place, so a busy connection isn't
        taken for a lost one, and a lost one is noticed in timeout also when it is busy. A free place in a shell that is
        open, else a session, whose refusal is an answer as well (network.answered). On a slow link a big transfer can
        still hold it up: then a server that takes or sends the data, and was heard in the second half of that time,
        counts as there (EXCUSED), up to EXCUSES times in a row. One that moves data while every command hangs is found
        out so: the question is asked on beside this, and only a real answer starts the count again."""
        turns = self._turns
        before, began = (turns.moved, turns.round) if turns else (0, 0)
        try:
            res = self._ask(timeout)
        except subprocess.TimeoutExpired:
            if (turns is None or self._turns is not turns or not self.alive()
                    or not turns.moves_data(before, timeout / 2) or not turns.excuse(began, EXCUSES)):
                raise
            self._ask_on(turns)
            return subprocess.CompletedProcess(CHECK, 0, "", EXCUSED)
        if turns and res.returncode == 0:
            turns.excused = 0
        return res

    def _ask_on(self, turns: ssh_turns.Turns) -> None:
        """Waits longer for an answer beside the checks, one at a time: a late one shows that commands still run."""
        def ask() -> None:
            try:
                if self._ask(LATE_ANSWER).returncode == 0:
                    turns.excused = 0
            except subprocess.TimeoutExpired:  # quiet: no answer, so the count stands and the next check says it
                pass
            finally:
                turns.asked_on = False
        if not turns.asked_on:
            turns.asked_on = True
            threading.Thread(target=ask, daemon=True, name="late-check").start()

    def _ask(self, timeout: float) -> subprocess.CompletedProcess:
        with self._shell_lock:
            shell = None if self._queue else self._place()
        if shell:
            try:
                return shell.run(CHECK, timeout)
            except FastShellError as e:
                if e.sent:
                    return subprocess.CompletedProcess(CHECK, 255, "", f"connection to the cluster broke: {e}")
            finally:
                self._return_shell(shell)
        conn = self._conn
        if conn is None or not self.alive():
            return subprocess.CompletedProcess(CHECK, 255, "", "Not connected to the cluster")

        async def ask() -> int | None:
            async with asyncio.timeout(timeout):  # opening it too: a dead link never answers that
                return (await self._exec(conn, CHECK, timeout))[0]
        try:
            rc, err = call(ask(), timeout + 10), ""
        except TimeoutError:
            raise subprocess.TimeoutExpired(CHECK, timeout)
        except (OSError, asyncssh.Error) as e:
            if _refused(e):
                return _never_ran(CHECK, _why(e))
            rc, err = 255, f"connection to the cluster broke: {_why(e)}"
        if rc is None:
            rc, err = 255, NO_END
        return subprocess.CompletedProcess(CHECK, rc, "", err)

    def once(self, command: str, timeout: float, kept: Kept) -> subprocess.CompletedProcess:
        """A command line of a person's or an agent's: sent once at most, whatever it answers. on_login sends a line
        again when Slurm wasn't found, which is right only for HPC Hub's own single commands. NeverRan and NoEnd say
        what is known of one that has no exit code."""
        ran = self.wrap(command)
        res = self._run_plain(command, timeout, kept)
        self.slurm_found_late(ran, res)  # for the next command: this one isn't sent again
        return res

    def _run_plain(self, command: str, timeout: float, kept: Kept | None = None) -> subprocess.CompletedProcess:
        """In a session of its own, with its whole timeout once it starts. A burst waits here for place_wait's time
        instead of being refused by the server; one that can't start then says that it never ran. So does one that the
        server refuses for all of REFUSED_WAITS while none of ours has a session, or gets or gives back one."""
        left, until, seen = iter(REFUSED_WAITS), time.monotonic() + place_wait(timeout), self._plain_moves
        with ExitStack() as wait:
            no_session = wait.enter_context(self._wanting())
            while True:
                if not self._plain.acquire(timeout=max(0.0, until - time.monotonic())):
                    res = _never_ran(command, "all sessions for commands are in use")
                    self._said_plain(res)
                    return res
                try:
                    res, refused = self._try_plain(command, timeout, wait.close, kept)  # its own run is no wait
                finally:
                    self._plain.release()
                if not refused:
                    return res
                pause = ROOM_WAIT if no_session() else next(left, None)
                if pause is None and (self._plain_open or self._plain_moves != seen):  # ours come and go: patience anew
                    pause, left = min(REFUSED_WAITS[-1], until - time.monotonic()), iter(REFUSED_WAITS)
                    seen = self._plain_moves
                if pause is None or pause <= 0 and time.monotonic() >= until:
                    self._said_plain(res)
                    return res
                time.sleep(pause)

    def _run_quick(self, command: str, timeout: float) -> subprocess.CompletedProcess:
        """In a session of its own or in a place that gets free in an open shell, whichever comes first: it closes no
        shell for itself. Once it starts it has its whole timeout: cut off sooner, nobody would know whether an sbatch
        submitted its job. So it waits at most place_wait's time (longest_wait's while no shell is open), and else
        never starts and says so. While something else waits for a session it takes none."""
        left, began, pause, seen = iter(REFUSED_WAITS), time.monotonic(), 0.0, self._plain_moves
        while True:
            until = began + (place_wait if self._shell_open() else longest_wait)(timeout)
            kept = self._next_is_kept()
            if shell := self._wait_place(until - time.monotonic() if kept else pause, began, kept):
                try:
                    if asker_gone.get()():
                        return _nobody_asks(command)
                    return shell.run(command, timeout)
                except FastShellError as e:
                    if e.sent:
                        return subprocess.CompletedProcess(command, 255, "", f"connection to the cluster broke: {e}")
                    self.log(f"ssh: a quick shell broke before the command was sent ({e}): it waits for another place")
                finally:
                    self._return_shell(shell)
            if kept:
                if time.monotonic() < until:
                    continue
                res = _never_ran(command, "the next session is for what waits for one")
                pause = 0.0
            elif self._plain.acquire(blocking=False):
                try:
                    res, refused = self._try_plain(command, timeout)
                finally:
                    self._plain.release()
                if not refused:
                    return res
                pause = next(left, None)
                if pause is None:
                    ours = self._open or self._plain_open or self._plain_moves != seen  # as in _run_plain
                    pause, left = min(REFUSED_WAITS[-1], until - time.monotonic()) if ours else 0, iter(REFUSED_WAITS)
                    seen = self._plain_moves
            else:  # a burst
                res = _never_ran(command, "all sessions for commands are in use")
                pause = min(PLAIN_POLL, until - time.monotonic())
            if pause <= 0:
                self._said_plain(res)
                return res

    def _try_plain(self, command: str, timeout: float,
                   opened: Callable[[], None] = lambda: None,
                   kept: Kept | None = None) -> tuple[subprocess.CompletedProcess, bool]:
        """command in a session of its own (the caller has one of _plain), and whether the server refused that one: then
        nothing ran. opened: called once it has it."""
        conn = self._conn
        if conn is None or not self.alive():
            return NeverRan(command, 255, "", "Not connected to the cluster"), False
        if asker_gone.get()():
            return _nobody_asks(command), False
        has = []

        def has_it() -> None:
            opened()
            with self._shell_lock:
                has.append(1)
                self._plain_open += 1
                self._plain_moves += 1
        if kept:
            kept.sent = True  # not what an attempt that was refused left
        try:
            less = {"kept": kept} if kept else {}
            rc, out, err = call(self._exec(conn, self.wrap(command), timeout, has_it, **less), timeout + 10)
        except TimeoutError:
            if kept and not kept.sent:
                return NeverRan(command, 255, "", f"the cluster opened no session in {timeout:g} s"), False
            raise subprocess.TimeoutExpired(command, timeout)
        except (OSError, asyncssh.Error) as e:
            # refused: past the server's MaxSessions nothing ran, so wait for a free session; the connection
            # is fine, so it never says it broke (2026-12-21 report: a chat message failed that way)
            if _refused(e):
                return _never_ran(command, _why(e)), True
            broke = NoEnd if kept is None or kept.sent else NeverRan
            res = broke(command, 255, "", f"connection to the cluster broke: {_why(e)}")
            self._said_plain(res)
            return res, False
        finally:
            with self._shell_lock:
                self._plain_open -= len(has)
                self._plain_moves += len(has)
        if rc is None:
            said = "\n".join(x for x in (err.decode(errors="replace").strip(), NO_END) if x)
            res = NoEnd(command, 255, out.decode(errors="replace"), said)
            self._said_plain(res)
            return res, False
        self._plain_said = ""
        return subprocess.CompletedProcess(command, rc, out.decode(errors="replace"),
                                           err.decode(errors="replace")), False

    @staticmethod
    async def _exec(conn, command: str, timeout: float,
                    opened: Callable[[], None] = lambda: None,
                    kept: Kept | None = None) -> tuple[int | None, bytes, bytes]:
        """Its exit code is None when the connection ended before that came. With kept, the session has to open within
        timeout: ended in here, it is known whether the command was sent."""
        command.encode()  # as in _process
        mark = remote_shell.new_mark()
        opening = _opened(conn.create_process(remote_shell.line(command, mark), encoding=None,
                                              stdin=asyncssh.DEVNULL), kept)
        proc = await (asyncio.wait_for(opening, timeout) if kept else opening)
        opened()
        try:
            out, err = await asyncio.wait_for(_up_to(proc, kept) if kept else proc.communicate(), timeout)
        finally:
            proc.close()
        out, err = (remote_shell.Output(mark).whole(x) for x in (out, err))
        return proc.exit_status, out, err

    def forward(self, remote_host: str, remote_port: int) -> int:
        """Forward a free local port to remote_host:remote_port over the connection."""
        conn = self._conn
        if conn is None:
            raise SshError(t("backend.ssh.notConnected"))
        try:
            port = [0]  # the listener's, once it has one: the end another program connects to

            async def yours(orig_host: str, orig_port: int) -> bool:  # not another user's program
                # beside the loop: the lookup can take seconds (lsof), and every channel of the connection is on it
                return await loopback.yours((orig_host, orig_port), ("127.0.0.1", port[0]), "SSH port forward")

            listener = call(conn.forward_local_port("127.0.0.1", 0, remote_host, int(remote_port),
                                                    accept_handler=yours), 30)
            port[0] = listener.get_port()
        except (OSError, asyncssh.Error, TimeoutError) as e:
            raise SshError(t("backend.ssh.forwardFailedWhy", error=str(e)))
        self._listeners.append(listener)
        return listener.get_port()

    def open_stream(self, command: str) -> socket.socket:
        """command on the cluster, without a terminal: what is sent to the socket given back is its input, and what
        it says comes back on it (the desktop's viewer goes over this straight to VNC's socket file). Its errors go to
        HPC Hub's log."""
        conn = self._conn
        if conn is None or not self.alive():
            raise SshError(t("backend.ssh.notConnected"))
        give_back = self._stream_session()
        try:
            mine, theirs = socket.socketpair()
        except OSError as e:
            give_back()
            raise SshError(t("backend.ssh.forwardFailedWhy", error=_why(e))) from e
        try:
            call(self._stream(conn, command, theirs, self.log, give_back, self._wanting), 30)
        except (OSError, asyncssh.Error, TimeoutError) as e:  # _stream closed its own end and the command
            mine.close()
            give_back()
            if _refused(e):  # its callers wait and ask again, or go another way
                raise SshError(f"ssh: {REFUSED} ({_why(e)})") from e
            raise SshError(t("backend.ssh.forwardFailedWhy", error=_why(e))) from e
        return mine

    @staticmethod
    async def _stream(conn, command: str, sock: socket.socket, log: Callable[[str], None],
                      give_back: Callable[[], None], wanting: Wanting = _no_shells) -> None:
        proc, mark = None, remote_shell.new_mark()  # what a start file prints is never part of the stream
        try:
            line = remote_shell.line(command, mark)
            proc = await _session(lambda: _opened(conn.create_process(line, encoding=None)), (), wanting=wanting)
            reader, writer = await asyncio.open_connection(sock=sock)
        except BaseException:  # cancelled too (open_stream's timeout): nothing may stay open on the cluster
            if proc:
                proc.close()
            sock.close()
            raise

        async def up():
            try:
                while data := await reader.read(65536):
                    proc.stdin.write(data)
                    await proc.stdin.drain()
            except (OSError, asyncssh.Error):  # quiet: the local end was reset, or the command ended first
                pass
            try:
                proc.stdin.write_eof()  # however the local end went
            except (OSError, asyncssh.Error):  # quiet: the command ended first
                pass
            await asyncio.sleep(STREAM_ENDS)  # run cancels this when the command ends
            log(f"ssh: a stream's command didn't end {STREAM_ENDS:g} s after its input did: closed")
            proc.close()

        async def down():
            out = remote_shell.Output(mark)
            try:
                while data := await proc.stdout.read(65536):
                    if data := out.feed(data):
                        writer.write(data)
                        await writer.drain()
                if left := out.end():
                    writer.write(left)
                    await writer.drain()
            except (OSError, asyncssh.Error):  # quiet: the local end or the connection went away
                proc.close()
            writer.close()

        async def said():  # read to its end, so a command that says much never waits for it
            told, err = b"", remote_shell.Output(mark)
            while part := await proc.stderr.read(65536):
                told += err.feed(part)[:2000 - len(told)]
            told += err.end()[:2000 - len(told)]
            if told:
                log(f"ssh: a stream's command said: {told.decode(errors='replace').strip()[:300]}")

        async def run():
            try:
                await asyncio.gather(down(), said())
            finally:
                up_task.cancel()
                proc.close()
                give_back()
        up_task = asyncio.get_running_loop().create_task(up())
        _logged(asyncio.get_running_loop().create_task(run()), "a stream to a command")

    def open_channel(self, command: str, cols: int, rows: int, on_data: Callable[[bytes], None],
                     on_exit: Callable[[int], None]) -> Channel:
        """A PTY on the cluster running command (a login shell when empty). on_data and on_exit are called
        on the loop thread. SshError says why there is none."""
        conn, left = self._conn, asker_gone.get()
        if conn is None or not self.alive():
            raise SshError(t("backend.ssh.notConnected"))

        async def gone() -> bool:
            return left()
        try:
            return call(self._open_channel(conn, command, cols, rows, on_data, on_exit, gone,
                                           self._wanting), 30)
        except (OSError, asyncssh.Error, TimeoutError) as e:
            raise SshError(t("backend.ssh.noFreeSession") if _refused(e) else _why(e)) from e

    @staticmethod
    async def _open_channel(conn, command, cols, rows, on_data, on_exit, gone=None,
                            wanting: Wanting = _no_shells) -> Channel:
        sent = [remote_shell.line(command)] if command else []
        proc = await _process(conn, *sent, gone=gone, wanting=wanting, encoding=None, stderr=asyncssh.STDOUT,
                              term_type="xterm-256color", term_size=(max(1, cols), max(1, rows)))

        async def pump():
            try:
                while data := await proc.stdout.read(65536):
                    on_data(data)
                await proc.wait_closed()
            except (OSError, asyncssh.Error):  # quiet: the channel broke; on_exit's 255 tells the terminal
                pass
            except Exception as e:  # noqa: BLE001 - passing the output on failed: say it, and still end the terminal
                applog.note(_said("ssh: a terminal's output couldn't be passed on", e))
                proc.close()
            on_exit(255 if proc.exit_status is None else proc.exit_status)

        channel = Channel(proc)
        channel.task = _logged(asyncio.get_running_loop().create_task(pump()), "a terminal's output")
        return channel

    async def _serve_bridge(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if await self._answer_bridge(reader, writer):
                await _last_words(reader, writer)
        finally:
            writer.close()

    async def _answer_bridge(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
        """Whether the program at the other end had a token of ours, so what it was told must reach it."""
        ours = []
        try:
            sock = writer.get_extra_info("socket")
            # its token, too, below; the owner beside the loop (lsof can take seconds)
            if sock is None or not await loopback.sock_yours(sock, "ssh bridge"):
                return False
            older = []

            def check(got: bytes) -> bool:  # an HPC Hub from before one-time tokens brings this bridge's own token
                if hmac.compare_digest(got, self._one_time.token.encode()):
                    older.append(True)
                    ours.append(True)
                    return False
                if good := self._one_time(got):
                    ours.append(True)
                return good
            header = await asyncio.wait_for(read_request(reader, check), 10)
            if header is None and older:  # it has the token, so it is HPC Hub's: it is told, though still refused
                said = t("backend.ssh.olderApp")
                self.log(f"ssh: {said}")
                writer.write(ssh_bridge.frame(b"e", f"{said}\n".encode()) + ssh_bridge.frame(b"x", b"255"))
                await writer.drain()
                return True
            if header is None:
                self.log("ssh: a local program without HPC Hub's token asked to use the connection: refused")
                return False
            op, args, conn = header.get("op"), [str(a) for a in header.get("args") or []], self._conn
            if conn is None:
                writer.write(ssh_bridge.frame(b"e", b"Not connected to the cluster\n"))
                rc = 255
            elif op == "exec" and len(args) == 1:
                rc = await self._bridge_exec(conn, args[0], reader, writer, self._wanting)
            elif op == "copy" and len(args) == 2:
                rc = await self._bridge_copy(conn, args[0], args[1], reader, writer, self.log, wanting=self._wanting)
            elif op == "get" and len(args) == 2 and args[0].startswith(":") and not args[1].startswith(":"):
                rc = await self._bridge_copy(conn, args[0], args[1], reader, writer, self.log,
                                             ssh_copy.Mine(), self._wanting)
            else:
                writer.write(ssh_bridge.frame(b"e", f"Unknown request {op}\n".encode()))
                rc = 2
            writer.write(ssh_bridge.frame(b"x", str(rc).encode()))
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):  # quiet: the local program went away (it was stopped)
            pass
        except (OSError, ValueError, TimeoutError, asyncssh.Error) as e:
            self.log(f"ssh: a command through the connection broke: {type(e).__name__}: {e}")
        return bool(ours)

    @staticmethod
    async def _bridge_exec(conn, command: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                           wanting: Wanting = _no_shells) -> int:
        mark = remote_shell.new_mark()
        try:
            proc = await _process(conn, *([remote_shell.line(command, mark)] if command else []), encoding=None,
                                  gone=lambda: _bridge_gone(writer), wanting=wanting)
        except AskerGone:  # quiet: the local program was ended, and its command never began
            return 255
        except (OSError, asyncssh.Error) as e:
            # REFUSED, as OpenSSH says it: callers that wait for a free session (chat_copy) know it
            why = f"ssh: {REFUSED} ({_why(e)})" if _refused(e) else f"connection to the cluster broke: {e}"
            writer.write(ssh_bridge.frame(b"e", f"{why}\n".encode()))
            return 255

        async def feed():  # stdin from the local process; its socket closing means it was stopped
            try:
                while True:
                    kind, size = ssh_bridge.HEAD.unpack(await reader.readexactly(ssh_bridge.HEAD.size))
                    data = await reader.readexactly(size)
                    try:
                        if kind == b"i":
                            proc.stdin.write(data)
                            await proc.stdin.drain()
                        elif kind == b"c":
                            proc.stdin.write_eof()
                    except (OSError, asyncssh.Error):  # quiet: the command stopped reading its input
                        pass
            except (OSError, asyncio.IncompleteReadError):  # quiet: the local program ended, so its command does
                proc.close()

        async def pump(stream, kind: bytes):
            said = remote_shell.Output(mark) if command else None
            while data := await stream.read(65536):
                if data := said.feed(data) if said else data:
                    writer.write(ssh_bridge.frame(kind, data))
                    await writer.drain()
            if said and (left := said.end()):
                writer.write(ssh_bridge.frame(kind, left))
                await writer.drain()

        feeder = _logged(asyncio.get_running_loop().create_task(feed()), "a bridged command's input")
        try:
            await asyncio.gather(pump(proc.stdout, b"o"), pump(proc.stderr, b"e"))
            await proc.wait_closed()
        except (OSError, asyncssh.Error):  # quiet: the local program or the connection went; rc 255 says so
            proc.close()
        finally:
            feeder.cancel()
            await asyncio.wait({feeder})  # it no longer reads: _last_words does
        return 255 if proc.exit_status is None else proc.exit_status

    @staticmethod
    async def _bridge_copy(conn, src: str, dst: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                           log: Callable[[str], None] = applog.note, mine: "ssh_copy.Mine | None" = None,
                           wanting: Wanting = _no_shells) -> int:
        """scp -r over SFTP (ssh_copy.py: its links, and what it can't take along; mine: get_argv's). An upload where
        no data moved for stall.STALL_LIMIT seconds is stopped (on a dead connection SFTP waits for ever), and so is a
        copy whose local program went away (it was stopped); either way the SFTP channel is closed."""
        def remote(path: str) -> str:
            path = path[1:]
            return "." if path in ("", "~", "~/") else path[2:] if path.startswith("~/") else path

        upload = dst.startswith(":") and not src.startswith(":")
        name = os.path.basename(src.rstrip("/\\"))
        watch, sent, opened, left = stall.Watch(), {}, [], ssh_copy.Left()
        since, told = time.monotonic(), []

        async def open_sftp():
            try:
                sftp = await _opened(conn.start_sftp_client())
            except asyncssh.ChannelOpenError as e:
                if _refused(e):
                    watch.saw(object())  # this wait is no stall
                    if not told and time.monotonic() - since >= SAY_WAITS:
                        told.append(True)
                        writer.write(ssh_bridge.frame(b"e", f"{stall.WAITS}\n".encode()))
                raise
            if told:
                writer.write(ssh_bridge.frame(b"e", f"{stall.GOES}\n".encode()))
            return sftp

        def moved(srcpath, _dstpath, done: int, _total: int) -> None:
            sent[srcpath] = done
            watch.saw((len(sent), sum(sent.values())))

        async def copy() -> None:
            sftp = await _session(open_sftp, COPY_WAITS, wanting=wanting)
            opened.append(sftp)
            if src.startswith(":") and not dst.startswith(":"):
                await ssh_copy.copy(sftp, remote(src), dst, False, moved, left, mine)
            elif upload:
                await ssh_copy.copy(sftp, src, remote(dst), True, moved, left)
            else:
                raise ValueError("copy one local and one remote path")

        job = asyncio.ensure_future(copy())
        job.add_done_callback(lambda j: j.cancelled() or j.exception())  # a stopped one may end with an error: no news
        stop = asyncio.ensure_future(_stop_asked(reader))
        try:
            while not job.done():
                await asyncio.wait({job, stop}, timeout=stall.POLL)
                if job.done():
                    break
                if stop.done():  # Cancel, or the local program was stopped (by its own stall guard)
                    job.cancel()
                    await asyncio.wait({job}, timeout=2)  # it takes its unfinished files away
                    if stop.result() and mine:
                        for sftp in opened:  # it may wait for an answer that comes late
                            sftp.exit()
                        await asyncio.wait({job}, timeout=600)
                        if job.done():
                            await asyncio.to_thread(mine.undo)
                    log(f"ssh: a copy of {name} stopped: "
                        f"{'it was cancelled' if stop.result() else 'its local program went away'}")
                    return 255
                if upload and watch.stalled():
                    job.cancel()
                    log(f"ssh: the upload of {name} stopped: no data moved for "
                        f"{watch.limit:.0f} s; {sum(sent.values())} bytes sent so far")
                    writer.write(ssh_bridge.frame(b"e", f"{stall.message(watch.limit)}\n".encode()))
                    return 1
            job.result()
            if line := left.line():
                writer.write(ssh_bridge.frame(b"e", line.encode()))
        except (OSError, ValueError, asyncssh.Error) as e:
            if mine and not mine.files:  # nothing came, so its folders are of no use
                mine.undo()
            why = t("backend.files.noSession") if _refused(e) else e
            writer.write(ssh_bridge.frame(b"e", f"{left.line()}{why}\n".encode()))
            return 1
        finally:
            stop.cancel()
            for sftp in opened:  # closes the channel; no wait for the cluster's answer, which may never come
                sftp.exit()
        return 0
