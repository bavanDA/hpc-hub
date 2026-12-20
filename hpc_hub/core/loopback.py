"""Who is on the other end of a connection to one of HPC Hub's 127.0.0.1 listeners (the key page's proxy, the
Desktop's viewer bridge, SSH port forwards, the SSH keeper and bridge). Anything on this computer can reach
127.0.0.1, other people's programs on a shared machine too.

Linux: the connecting socket's owner, from /proc/net/tcp and /proc/net/tcp6 (the kernel lists every TCP socket of
this network namespace with its owner's user id). macOS: lsof, which shows a user who isn't root only that user's
own sockets, so another user's connection isn't found and is refused. Windows: GetExtendedTcpTable gives the
connecting process, and its token's user (a SID) is compared with HPC Hub's. A connection whose owner can't be found
is refused everywhere."""

import os
import socket
import struct
import subprocess
import sys

from . import applog
from .paths import no_window

TABLES = ("/proc/net/tcp", "/proc/net/tcp6")
ESTABLISHED = "01"
_said: set[str] = set()


def _address(field: str) -> tuple[str, int]:
    """"0100007F:1F90" (the kernel's hex, each 32-bit word in host order) as ("127.0.0.1", 8080)."""
    host, port = field.split(":")
    raw = bytes.fromhex(host)
    words = b"".join(struct.pack("=I", int.from_bytes(raw[i:i + 4], "big")) for i in range(0, len(raw), 4))
    if len(words) == 4:
        return socket.inet_ntop(socket.AF_INET, words), int(port, 16)
    ip = socket.inet_ntop(socket.AF_INET6, words)
    return (ip[7:] if ip.startswith("::ffff:") and "." in ip else ip), int(port, 16)


def peer_uid(peer: tuple, local: tuple) -> int | None:
    """Linux: the user id that owns the socket at peer (host, port) connected to local (host, port), the
    listener's end; None when it isn't found (gone already) or this isn't Linux."""
    want = ((peer[0], int(peer[1])), (local[0], int(local[1])))
    for table in TABLES:
        try:
            with open(table, encoding="ascii") as fh:
                next(fh, None)  # the header
                for line in fh:
                    cols = line.split()
                    if len(cols) < 8 or cols[3] != ESTABLISHED:
                        continue
                    try:
                        if (_address(cols[1]), _address(cols[2])) == want:
                            return int(cols[7])
                    except (ValueError, OSError):  # quiet: a line this reader doesn't know; the others are looked at
                        continue
        except OSError:  # quiet: no such table (no IPv6): the other one is looked at
            continue
    return None


LSOF = "/usr/sbin/lsof"
LSOF_TIMEOUT = 2.0  # seconds: a connection whose owner lsof doesn't say by then is refused


def _mac_uid(peer: tuple, local: tuple) -> int | None:
    """macOS: the user id of the process whose socket is peer, connected to local, as lsof lists it."""
    def ep(host: str, port: int) -> str:
        return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    want = f"{ep(peer[0], int(peer[1]))}->{ep(local[0], int(local[1]))}"
    try:
        out = subprocess.run([LSOF, "-nP", "-a", f"-iTCP@{ep(peer[0], int(peer[1]))}", "-sTCP:ESTABLISHED", "-Fun"],
                             capture_output=True, text=True, timeout=LSOF_TIMEOUT, **no_window()).stdout
    except (OSError, subprocess.SubprocessError):  # quiet: not found is refused, and from_you says so in the log
        return None
    uid = None
    for line in out.splitlines():
        if line.startswith("u") and line[1:].isdigit():
            uid = int(line[1:])
        elif line.startswith("n") and line[1:] == want:
            return uid
    return None


def _win_pid(peer: tuple, local: tuple) -> int | None:
    """Windows: the process id that owns the socket at peer, connected to local (GetExtendedTcpTable,
    TCP_TABLE_OWNER_PID_CONNECTIONS)."""
    import ctypes
    from ctypes import wintypes
    six = ":" in peer[0]
    family = socket.AF_INET6 if six else socket.AF_INET
    get = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    size = wintypes.DWORD(0)
    get(None, ctypes.byref(size), False, family, 4, 0)
    for _ in range(3):  # the table may grow between the two calls
        buf = ctypes.create_string_buffer(size.value + 4096)
        size = wintypes.DWORD(len(buf))
        if get(buf, ctypes.byref(size), False, family, 4, 0) == 0:
            break
    else:
        return None
    raw = buf.raw
    n = struct.unpack_from("=I", raw, 0)[0]
    want_peer = (socket.inet_pton(family, peer[0]), int(peer[1]))
    want_local = (socket.inet_pton(family, local[0]), int(local[1]))
    for i in range(n):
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
        if (la, lp) == want_peer and (ra, rp) == want_local:
            return pid
    return None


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


def owner(peer: tuple, local: tuple) -> int | str | None:
    """Who owns the socket at peer (host, port), connected to local (host, port), the listener's end: a user id, or
    on Windows a SID; None when it can't be found."""
    try:
        if os.name == "nt":
            pid = _win_pid(peer, local)
            return None if pid is None else _win_sid(None if pid == os.getpid() else pid)
        if sys.platform == "darwin":
            return _mac_uid(peer, local)
        return peer_uid(peer, local)
    except (OSError, ValueError, AttributeError, struct.error) as e:  # a lookup that failed finds no one: refused
        applog.note(f"loopback: who opened a connection couldn't be looked up ({type(e).__name__}: {e})")
        return None


def from_you(peer: tuple, local: tuple, what: str = "") -> bool:
    """The connection from peer to local comes from a program of yours. Its owner is looked up and anyone else is
    refused, also when it can't be found (said once in the log)."""
    who = owner(peer, local)
    if who is not None and who == me():
        return True
    why = "another user's program" if who is not None else "a program whose owner couldn't be found"
    if (key := f"{what}:{why}") not in _said:
        _said.add(key)
        applog.note(f"{what or 'loopback'}: refused a connection from {why} (only yours may use it)")
    return False


def sock_from_you(conn: socket.socket, what: str = "") -> bool:
    """from_you for an accepted socket."""
    try:
        return from_you(conn.getpeername()[:2], conn.getsockname()[:2], what)
    except OSError:  # quiet: it closed already; nothing to serve
        return False
