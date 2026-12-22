"""Who is on the other end of a connection to one of HPC Hub's 127.0.0.1 listeners (the key page's proxy, the
Desktop's viewer bridge, SSH port forwards, the SSH keeper and bridge). Anything on this computer can reach
127.0.0.1, other people's programs on a shared machine too.

Linux: the connecting socket's owner, from /proc/net/tcp and /proc/net/tcp6 (the kernel lists every TCP socket of
this network namespace with its owner's user id). macOS: lsof, which shows a user who isn't root only that user's
own sockets, so another user's connection isn't found and is refused. Windows: GetExtendedTcpTable gives the
connecting process, and its token's user (a SID) is compared with HPC Hub's. A connection whose owner can't be found
is refused everywhere.

One look at the table answers for every connection waiting then, so someone opening many connections doesn't keep
yours waiting: it waits for the look under way at most, then for its own. The forwarder of the VPN without
administrator does the same (app/vpn-helper/src/tunnel_proxy/owner.rs)."""

import asyncio
import os
import socket
import struct
import subprocess
import sys
import threading
from concurrent.futures import Future

from . import applog
from .paths import no_window

TABLES = ("/proc/net/tcp", "/proc/net/tcp6")
ESTABLISHED = "01"
_said: set[str] = set()
Ends = tuple[tuple, tuple]  # a connection: peer (host, port), connected to local (host, port), the listener's end


def _address(field: str) -> tuple[str, int]:
    """"0100007F:1F90" (the kernel's hex, each 32-bit word in host order) as ("127.0.0.1", 8080)."""
    host, port = field.split(":")
    raw = bytes.fromhex(host)
    words = b"".join(struct.pack("=I", int.from_bytes(raw[i:i + 4], "big")) for i in range(0, len(raw), 4))
    if len(words) == 4:
        return socket.inet_ntop(socket.AF_INET, words), int(port, 16)
    ip = socket.inet_ntop(socket.AF_INET6, words)
    return (ip[7:] if ip.startswith("::ffff:") and "." in ip else ip), int(port, 16)


def _plain(ends: Ends) -> tuple[tuple[str, int], tuple[str, int]]:
    peer, local = ends
    return (peer[0], int(peer[1])), (local[0], int(local[1]))


def _linux_uids(ends: list[Ends]) -> list[int | None]:
    """Linux: for each connection, the user id that owns the socket at its peer's end; None when it isn't found (gone
    already) or this isn't Linux."""
    want, found = [_plain(e) for e in ends], {}
    left = set(want)
    for table in TABLES:
        if not left:
            break
        try:
            with open(table, encoding="ascii") as fh:
                next(fh, None)  # the header
                for line in fh:
                    cols = line.split()
                    if len(cols) < 8 or cols[3] != ESTABLISHED:
                        continue
                    try:
                        row = (_address(cols[1]), _address(cols[2]))
                        if row in left:
                            found[row] = int(cols[7])
                            left.discard(row)
                    except (ValueError, OSError):  # quiet: a line this reader doesn't know; the others are looked at
                        continue
        except OSError:  # quiet: no such table (no IPv6): the other one is looked at
            continue
    return [found.get(w) for w in want]


LSOF = "/usr/sbin/lsof"
LSOF_TIMEOUT = 2.0  # seconds: a connection whose owner lsof doesn't say by then is refused


def _mac_uids(ends: list[Ends]) -> list[int | None]:
    """macOS: for each connection, the user id of the process whose socket is its peer's end, as lsof lists it."""
    def host(h: str) -> str:
        return f"[{h}]" if ":" in h else h

    def name(e: Ends) -> str:
        (peer, port), (local, local_port) = _plain(e)
        return f"{host(peer)}:{port}->{host(local)}:{local_port}"
    hosts = dict.fromkeys(host(peer[0]) for peer, _ in ends)
    try:
        out = subprocess.run([LSOF, "-nP", "-a", *(f"-iTCP@{h}" for h in hosts), "-sTCP:ESTABLISHED", "-Fun"],
                             capture_output=True, text=True, timeout=LSOF_TIMEOUT, **no_window()).stdout
    except (OSError, subprocess.SubprocessError):  # quiet: not found is refused, and from_you says so in the log
        return [None] * len(ends)
    uid, found = None, {}
    for line in out.splitlines():
        if line.startswith("u"):
            uid = int(line[1:]) if line[1:].isdigit() else None
        elif line.startswith("n"):
            found.setdefault(line[1:], uid)
    return [found.get(name(e)) for e in ends]


def _win_pids(ends: list[Ends], six: bool) -> dict[Ends, int]:
    """Windows: the process id that owns the socket at each connection's peer end (GetExtendedTcpTable,
    TCP_TABLE_OWNER_PID_CONNECTIONS), of the IPv6 connections (six) or the IPv4 ones among ends."""
    import ctypes
    from ctypes import wintypes
    family = socket.AF_INET6 if six else socket.AF_INET
    want = {tuple((socket.inet_pton(family, h), int(p)) for h, p in e): e for e in ends if (":" in e[0][0]) == six}
    if not want:
        return {}
    get = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    size = wintypes.DWORD(0)
    get(None, ctypes.byref(size), False, family, 4, 0)
    for _ in range(3):  # the table may grow between the two calls
        buf = ctypes.create_string_buffer(size.value + 4096)
        size = wintypes.DWORD(len(buf))
        if get(buf, ctypes.byref(size), False, family, 4, 0) == 0:
            break
    else:
        return {}
    raw = buf.raw
    found = {}
    for i in range(struct.unpack_from("=I", raw, 0)[0]):
        if six:  # MIB_TCP6ROW_OWNER_PID: local addr[16], scope, port; remote addr[16], scope, port; state, pid
            off = 4 + i * 56
            la, lp = raw[off:off + 16], struct.unpack_from("!H", raw, off + 20)[0]
            ra, rp = raw[off + 24:off + 40], struct.unpack_from("!H", raw, off + 44)[0]
            pid = struct.unpack_from("=I", raw, off + 52)[0]
        else:  # MIB_TCPROW_OWNER_PID: state, local addr, local port, remote addr, remote port, pid
            off = 4 + i * 24
            la, lp = raw[off + 4:off + 8], struct.unpack_from("!H", raw, off + 8)[0]
            ra, rp = raw[off + 12:off + 16], struct.unpack_from("!H", raw, off + 16)[0]
            pid = struct.unpack_from("=I", raw, off + 20)[0]
        if (e := want.get(((la, lp), (ra, rp)))) is not None:
            found.setdefault(e, pid)
    return found


def _win_sids(ends: list[Ends]) -> list[str | None]:
    """Windows: for each connection, the user (a SID) of the process whose socket is its peer's end."""
    pids = _win_pids(ends, False) | _win_pids(ends, True)
    sids = {pid: _win_sid(None if pid == os.getpid() else pid) for pid in set(pids.values())}
    return [sids.get(pids.get(e)) for e in ends]


def _win_sid(pid: int | None = None) -> str | None:
    """Windows: the user (a SID string) of process pid's token, this process's when None; None when it can't be
    read (another user's process usually can't be opened: refused, as it should be)."""
    import ctypes
    from ctypes import wintypes
    k32, adv = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    proc = k32.GetCurrentProcess() if pid is None else k32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFO
    if not proc:
        return None
    token = wintypes.HANDLE()
    try:
        if not adv.OpenProcessToken(wintypes.HANDLE(proc), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
            return None
        try:
            need = wintypes.DWORD(0)
            adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(need))  # TokenUser
            buf = ctypes.create_string_buffer(need.value or 256)
            if not adv.GetTokenInformation(token, 1, buf, len(buf), ctypes.byref(need)):
                return None
            sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
            text = wintypes.LPWSTR()
            if not adv.ConvertSidToStringSidW(ctypes.c_void_p(sid), ctypes.byref(text)):
                return None
            try:
                return text.value
            finally:
                k32.LocalFree(text)
        finally:
            k32.CloseHandle(token)
    finally:
        if pid is not None:
            k32.CloseHandle(wintypes.HANDLE(proc))


def me() -> int | str | None:
    """Who HPC Hub runs as, in owner()'s terms: a user id, or on Windows a SID."""
    return _win_sid() if os.name == "nt" else os.getuid()


def owners(ends: list[Ends]) -> list[int | str | None]:
    """One look at the system's table: who owns the socket at each connection's peer end, a user id or on Windows a
    SID; None where it can't be found."""
    try:
        if os.name == "nt":
            return _win_sids(ends)
        return _mac_uids(ends) if sys.platform == "darwin" else _linux_uids(ends)
    except (OSError, ValueError, AttributeError, struct.error) as e:  # a lookup that failed finds no one: refused
        applog.note(f"loopback: who opened a connection couldn't be looked up ({type(e).__name__}: {e})")
        return [None] * len(ends)


class _Lookups:
    """The connections waiting for their owner. One thread looks, for all of them at once, and again while more came
    meanwhile: a look starts after each connection it answers for was made, so it can't miss one that is still there."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: list[tuple[Ends, Future]] = []
        self._looking = False

    def ask(self, ends: Ends) -> Future:
        """A Future of owners()' answer for this connection."""
        answer: Future = Future()
        with self._lock:
            self._waiting.append((ends, answer))
            if self._looking:
                return answer
            self._looking = True
        try:
            threading.Thread(target=self._look, daemon=True, name="loopback-owners").start()
        except RuntimeError as e:  # no thread to be had: looked up here
            applog.note(f"loopback: no thread for looking up who opened a connection ({e})")
            self._look()
        return answer

    def _look(self) -> None:
        while True:
            with self._lock:
                batch, self._waiting = self._waiting, []
                if not batch:
                    self._looking = False
                    return
            try:
                found = owners([ends for ends, _ in batch])
            except Exception as e:  # noqa: BLE001 - whatever breaks, they are refused and the next ones looked up
                applog.note(f"loopback: who opened a connection couldn't be looked up ({type(e).__name__}: {e})")
                found = []
            found += [None] * (len(batch) - len(found))
            for (_, answer), who in zip(batch, found):
                if answer.set_running_or_notify_cancel():  # False: its caller waits no more
                    answer.set_result(who)


_lookups = _Lookups()


def owner(peer: tuple, local: tuple) -> int | str | None:
    """Who owns the socket at peer (host, port), connected to local (host, port), the listener's end: a user id, or
    on Windows a SID; None when it can't be found. Waits for the lookup: on an event loop use yours()."""
    return _lookups.ask((peer, local)).result()


def _is_you(who: int | str | None, what: str) -> bool:
    if who is not None and who == me():
        return True
    why = "another user's program" if who is not None else "a program whose owner couldn't be found"
    if (key := f"{what}:{why}") not in _said:
        _said.add(key)
        applog.note(f"{what or 'loopback'}: refused a connection from {why} (only yours may use it)")
    return False


def from_you(peer: tuple, local: tuple, what: str = "") -> bool:
    """The connection from peer to local comes from a program of yours. Its owner is looked up and anyone else is
    refused, also when it can't be found (said once in the log)."""
    return _is_you(owner(peer, local), what)


async def yours(peer: tuple, local: tuple, what: str = "") -> bool:
    """from_you on an event loop, which goes on meanwhile; the wait takes none of its executor's threads either."""
    return _is_you(await asyncio.wrap_future(_lookups.ask((peer, local))), what)


def _ends(conn: socket.socket) -> Ends | None:
    try:
        return conn.getpeername()[:2], conn.getsockname()[:2]
    except OSError:  # quiet: it closed already; nothing to serve
        return None


def sock_from_you(conn: socket.socket, what: str = "") -> bool:
    """from_you for an accepted socket."""
    ends = _ends(conn)
    return ends is not None and from_you(*ends, what)


async def sock_yours(conn: socket.socket, what: str = "") -> bool:
    """yours for an accepted socket."""
    ends = _ends(conn)
    return ends is not None and await yours(*ends, what)
