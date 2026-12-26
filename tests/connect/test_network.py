import errno
import socket
import subprocess
import time

import pytest

from hpc_hub.connect import network


def test_route_device(monkeypatch):
    monkeypatch.setattr(network.socket, "gethostbyname", lambda h: "128.235.212.9")
    monkeypatch.setattr(network.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, "128.235.212.9 dev vpn1 src 10.192.144.79 uid 1000 \n    cache \n", ""))
    assert network.route_device("wulver.njit.edu") == "vpn1"


class _PendingSocket:
    """A non-blocking socket whose connect is still on its way, as connect_ex leaves it."""

    def __init__(self, sockaddr_seen: list, so_error: int):
        self.seen, self.so_error, self.closed = sockaddr_seen, so_error, False

    def setblocking(self, _flag):
        pass

    def settimeout(self, _t):
        pass

    def connect_ex(self, sockaddr):
        self.seen.append(sockaddr)
        return errno.EINPROGRESS

    def getsockopt(self, _level, _opt):
        return self.so_error

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.close()


def _two_addresses(monkeypatch, so_error: int, select_fn):
    seen: list = []
    monkeypatch.setattr(network.socket, "getaddrinfo", lambda *_a, **_k: [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.1", 22)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.2", 22)),
    ])
    monkeypatch.setattr(network.socket, "socket", lambda *_a: _PendingSocket(seen, so_error))
    monkeypatch.setattr(network.select, "select", select_fn)
    return seen


@pytest.mark.parametrize("so_error", [errno.ECONNREFUSED, 0])
def test_refused_port_in_select_except_list_fails_at_once(monkeypatch, so_error):
    """Windows tells a refused connect in select's except list, not as writable: it fails at once, not after the
    whole timeout (even when SO_ERROR reads 0 there)."""
    calls = []

    def select_like_windows(r, w, x, t):
        calls.append(t)
        return [], [], list(x)

    seen = _two_addresses(monkeypatch, so_error, select_like_windows)
    t0 = time.monotonic()
    with network.cancel_with(lambda: False):
        assert network.reachable("login.example.edu", 22, timeout=120) is False
    assert time.monotonic() - t0 < 40
    assert len(calls) == 2  # one look per address, no waiting out the 120 s
    assert seen == [("192.0.2.1", 22), ("192.0.2.2", 22)]
    assert network.last_failure()


def test_each_address_gets_its_own_timeout(monkeypatch):
    """As socket.create_connection: the first address using up its time doesn't leave the next one none."""
    now = [0.0]
    monkeypatch.setattr(network.time, "monotonic", lambda: now[0])

    def select_slow_then_up(r, w, x, t):
        now[0] += t  # nothing happened in t seconds
        return ([], list(w), []) if len(seen) == 2 else ([], [], [])

    seen = _two_addresses(monkeypatch, 0, select_slow_then_up)
    with network.cancel_with(lambda: False):
        assert network.reachable("login.example.edu", 22, timeout=0.5) is True
    assert seen == [("192.0.2.1", 22), ("192.0.2.2", 22)]
