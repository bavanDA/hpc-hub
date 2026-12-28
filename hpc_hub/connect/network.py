"""Network probes: can we reach a host, over which interface and network, does the SSH link work."""

import errno
import os
import select
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager

from ..core.ssh import CHECK, REFUSED, SshMaster

_why = threading.local()  # why the last reachable() or link_works() on this thread said no (last_failure)
_cancel = threading.local()  # optional Callable[[], bool] active on this worker thread (cancel_with)

_IN_PROGRESS = {errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EAGAIN, 10035}  # 10035: WSAEWOULDBLOCK on Windows
_POLL = 0.1


def is_cancelled() -> bool:
    fn = getattr(_cancel, "fn", None)
    return bool(fn and fn())


@contextmanager
def cancel_with(fn: Callable[[], bool]):
    """Run network probes on this thread so they abort within ~0.1 s once fn() turns true."""
    prev = getattr(_cancel, "fn", None)
    _cancel.fn = fn
    try:
        yield
    finally:
        _cancel.fn = prev


def last_failure() -> str:
    """Why the last reachable() or link_works() on this thread said no ("" if it didn't), once: for the log, so a
    VPN started "because the cluster can't be reached" says what the network answered (2026-12-06)."""
    why, _why.text = getattr(_why, "text", ""), ""
    return why


def _failed(text: str) -> bool:
    _why.text = text
    return False


def connect_socket(host: str, port: int, timeout: float = 3.0) -> socket.socket:
    """Open a TCP socket like socket.create_connection (timeout per address), aborting within ~0.1 s once
    is_cancelled() turns true."""
    if is_cancelled():
        raise OSError(errno.ECANCELED, "cancelled")
    if getattr(_cancel, "fn", None) is None:
        return socket.create_connection((host, port), timeout=timeout)
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    if not infos:
        raise OSError(f"getaddrinfo returned no addresses for {host}:{port}")
    last_err: OSError | None = None
    for family, socktype, proto, _canon, sockaddr in infos:
        if is_cancelled():
            raise OSError(errno.ECANCELED, "cancelled")
        deadline = time.monotonic() + timeout  # each address its own time, as socket.create_connection
        s = socket.socket(family, socktype, proto)
        try:
            s.setblocking(False)
            err = s.connect_ex(sockaddr)
            if err in _IN_PROGRESS:
                err = _wait_connected(s, deadline)
            if err != 0:
                raise OSError(err, os_strerror(err))
            s.setblocking(True)
            s.settimeout(timeout)
            return s
        except OSError as e:
            s.close()
            if e.errno == errno.ECANCELED:
                raise
            last_err = e
    raise last_err or OSError(f"could not connect to {host}:{port}")


def _wait_connected(s: socket.socket, deadline: float) -> int:
    """Wait for a non-blocking connect to end: 0 when it's up, else its error. Windows tells a failed connect in
    select's except list, not as writable: without it a refused port waited the whole timeout."""
    while True:
        if is_cancelled():
            raise OSError(errno.ECANCELED, "cancelled")
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError("timed out")
        _, writable, failed = select.select([], [s], [s], min(_POLL, rem))
        if failed:
            return s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) or errno.ECONNREFUSED
        if writable:
            return s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)


def os_strerror(err: int) -> str:
    try:
        return os.strerror(err) if errno.errorcode.get(err) else str(err)
    except ValueError:  # quiet: platform-specific winsock code
        return str(err)


def recv_cancelable(s: socket.socket, size: int, timeout: float) -> bytes:
    """Read up to size bytes, aborting within ~0.1 s if is_cancelled() turns true."""
    if getattr(_cancel, "fn", None) is None:
        s.settimeout(timeout)
        return s.recv(size)
    deadline = time.monotonic() + timeout
    while True:
        if is_cancelled():
            raise OSError(errno.ECANCELED, "cancelled")
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError("timed out")
        ready, _, _ = select.select([s], [], [], min(_POLL, rem))
        if ready:
            return s.recv(size)


def reachable(host: str, port: int, timeout: float = 3.0) -> bool:
    _why.text = ""
    try:
        with connect_socket(host, port, timeout=timeout):
            return True
    except TimeoutError:
        return _failed(f"no answer from {host}:{port} in {timeout:g} s")
    except OSError as e:
        return _failed(f"{host}:{port}: {e.strerror or e}")


def ssh_greets(host: str, port: int, timeout: float = 5.0) -> bool:
    """An SSH server at host:port says hello ("SSH-2.0-..."). An open port alone isn't one: off campus a firewall
    or a Wi-Fi's sign-in page can take the connection with nothing behind it (2026-12-06)."""
    _why.text = ""
    try:
        with connect_socket(host, port, timeout=timeout) as s:
            hello = recv_cancelable(s, 64, timeout)
    except OSError as e:
        return _failed(f"{host}:{port} took the connection, but no SSH server said hello ({e.strerror or e})")
    if not hello.startswith(b"SSH-"):
        return _failed(f"{host}:{port} took the connection, but what answered isn't an SSH server")
    return True


def hears_nothing(host: str, port: int, timeout: float = 5.0, forwarded: bool = False) -> bool:
    """Only silence comes back from host:port. A login node that refuses, resets or hangs up did answer, whatever
    else is wrong with it, and so did one that takes the connection. False too when it can't be told: no such name,
    no network, stopped. forwarded: the port is HPC Hub's own VPN's on this computer, which takes every connection
    itself, so there it is silence after that; a hang-up can be the login node's or the forwarder's own."""
    try:
        if forwarded:
            with connect_socket(host, port, timeout=timeout) as s:
                try:
                    recv_cancelable(s, 64, timeout)
                except TimeoutError:  # quiet: silence is the answer asked for; the session's log says it
                    return True
            return False
        addresses = {info[4][0] for info in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)}
    except OSError:  # quiet: something answered, or it can't be told (see above)
        return False
    silent = False
    for address in addresses:
        try:
            connect_socket(str(address), port, timeout=timeout).close()
            return False
        except TimeoutError:
            silent = True
        except OSError as e:
            if e.errno != errno.ENETUNREACH:  # that one: no way there from this computer (IPv6), so it wasn't asked
                return False
    return silent


def route_device(host: str) -> str:
    """Network interface the laptop uses to reach host (vpn0, wlp3s0…), or "". Only the log's words depend on it
    (which network you are on): "" just says less, so its failures stay quiet (no ip on Windows and macOS)."""
    try:
        ip = socket.gethostbyname(host)
        out = subprocess.run(["ip", "route", "get", ip], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):  # quiet: only the log's wording depends on it (see above)
        return ""
    words = out.split()
    return words[words.index("dev") + 1] if "dev" in words[:-1] else ""


def network_name(dev: str) -> str:
    """NetworkManager connection on that interface, e.g. NJITsecure."""
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "NAME,DEVICE", "connection", "show", "--active"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):  # quiet: only the log's wording; no nmcli off Linux
        return ""
    for line in out.splitlines():
        name, _, device = line.rpartition(":")
        if dev and device == dev:
            return name.replace("\\:", ":")
    return ""


def answered(res: subprocess.CompletedProcess) -> bool:
    """Whether the server answered a test command: a refusal, because all its sessions are taken, is an answer too."""
    return res.returncode == 0 or REFUSED in (res.stderr or "")


def link_works(ssh: SshMaster) -> bool:
    """The login is alive and a command really gets through (not just a stale socket). No: last_failure says why."""
    _why.text = ""
    try:
        if not ssh.alive():
            return _failed("the SSH login is gone")
        res = ssh.on_login(CHECK, timeout=15)
    except subprocess.TimeoutExpired:
        return _failed("the cluster didn't answer in 15 s")
    except (OSError, subprocess.SubprocessError) as e:
        return _failed(f"{type(e).__name__}: {e}")
    if not answered(res):
        return _failed(f"a test command failed (exit code {res.returncode}): {(res.stderr or '').strip()[:200]}")
    return True
