"""Who is on the other end of a connection to one of HPC Hub's 127.0.0.1 listeners (the key page's proxy, the
Desktop's viewer bridge, SSH port forwards, the SSH keeper and bridge). Anything on this computer can reach
127.0.0.1, other people's programs on a shared machine too (threat model TM-L07).

Linux: the connecting socket's owner, from /proc/net/tcp and /proc/net/tcp6 (the kernel lists every TCP socket of
this network namespace with its owner's user id). macOS and Windows have no such table without a native call; they
are single-person desktops in practice, and the listeners that hold a login check a secret token as well."""

import os
import socket
import struct
import sys

from . import applog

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


def from_you(peer: tuple, local: tuple, what: str = "") -> bool:
    """The connection from peer to local comes from a program of yours. Linux: its owner is looked up and anyone
    else is refused (also when it can't be found: it is said in the log). Elsewhere: True (see the module's notes)."""
    if not sys.platform.startswith("linux"):
        return True
    uid = peer_uid(peer, local)
    if uid == os.getuid():
        return True
    why = "another user's program" if uid is not None else "a program whose owner couldn't be found"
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
