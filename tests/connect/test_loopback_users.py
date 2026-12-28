"""What listens on 127.0.0.1 for HPC Hub (the key page's CONNECT proxy, the Desktop's viewer bridge, SSH port
forwards) is for your programs only. The connection's owner is looked up (core/loopback.py) and another user's is
refused; the viewer bridge's token lets in one viewer and is compared in constant time.

Another user is played by making loopback.me() say someone else: the test's own connection then comes from "another
user". Linux, macOS and Windows each look the owner up their own way (core/loopback.py, tests/core/test_loopback.py)."""

import socket
import sys
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from hpc_hub.compute import vnc_bridge
from hpc_hub.connect import key_page_proxy
from hpc_hub.core import loopback, tunnels
from tests.compute.test_vnc_bridge import echo_server, upgrade
from tests.helpers import until


@pytest.fixture
def someone_else(monkeypatch):
    monkeypatch.setattr(loopback, "me", lambda: "someone else")


def tunnel_stand_in():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def echo():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                conn.sendall(b"TUNNEL:" + conn.recv(64))
    threading.Thread(target=echo, daemon=True).start()
    return srv


def through_proxy() -> bytes:
    proxy = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/"))
    with socket.create_connection(("127.0.0.1", proxy.port), timeout=30) as c:
        c.sendall(b"CONNECT keys.example.edu:443 HTTP/1.1\r\nHost: keys.example.edu:443\r\n\r\n")
        got = b""
        try:
            while chunk := c.recv(4096):
                got += chunk
                if b"\r\n\r\n" in got:
                    c.sendall(b"hello")
                    got += c.recv(64)
                    break
        except OSError:
            pass
        return got


@pytest.fixture
def key_page_tunnel():
    srv = tunnel_stand_in()
    tunnels.use("keys.example.edu", 443, srv.getsockname()[1])
    yield
    key_page_proxy.close("keys.example.edu", 443)
    tunnels.drop("keys.example.edu", 443)
    srv.close()


def test_the_key_page_proxy_serves_you(key_page_tunnel):
    assert b"200 Connection Established" in through_proxy()


def test_the_key_page_proxy_refuses_another_users_program(key_page_tunnel, someone_else):
    got = through_proxy()
    assert b"200" not in got.split(b"\r\n", 1)[0] and b"TUNNEL" not in got, got


def test_a_viewer_token_lets_in_one_viewer():
    port, _ = echo_server()
    bridge = vnc_bridge.Bridge("127.0.0.1", port)
    try:
        token = urlsplit(bridge.url).path.lstrip("/")
        s, head = upgrade(bridge.port, token)
        s.close()
        assert head.startswith(b"HTTP/1.1 101")
        again, head = upgrade(bridge.port, token)
        again.close()
        assert head.startswith(b"HTTP/1.1 403"), head
        fresh = urlsplit(bridge.url).path.lstrip("/")  # opening the Desktop again gets a new one
        assert fresh != token
    finally:
        bridge.close()


def test_the_viewer_token_is_compared_in_constant_time(monkeypatch):
    import hmac
    seen = []
    real = hmac.compare_digest
    monkeypatch.setattr(hmac, "compare_digest", lambda a, b: seen.append(1) or real(a, b))
    head = b"GET /guess HTTP/1.1\r\nUpgrade: websocket\r\nSec-WebSocket-Key: x\r\n\r\n"
    assert vnc_bridge.handshake(head, "the-token") is None
    assert seen


def test_the_viewer_bridge_refuses_another_users_program(someone_else):
    port, _ = echo_server()
    bridge = vnc_bridge.Bridge("127.0.0.1", port)
    try:
        s, head = upgrade(bridge.port, urlsplit(bridge.url).path.lstrip("/"))
        s.close()
        assert not head.startswith(b"HTTP/1.1 101"), head
    finally:
        bridge.close()


def test_a_viewer_token_not_used_in_two_minutes_lets_no_one_in(monkeypatch):
    port, _ = echo_server()
    bridge = vnc_bridge.Bridge("127.0.0.1", port)
    try:
        token = urlsplit(bridge.url).path.lstrip("/")
        later = time.monotonic() + vnc_bridge.TOKEN_S + 1
        monkeypatch.setattr(vnc_bridge, "_now", lambda: later)
        s, head = upgrade(bridge.port, token)
        s.close()
        assert head.startswith(b"HTTP/1.1 403"), head
        fresh = urlsplit(bridge.url).path.lstrip("/")  # opening the Desktop again gets one that works
        s, head = upgrade(bridge.port, fresh)
        s.close()
        assert head.startswith(b"HTTP/1.1 101"), head
    finally:
        bridge.close()


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for lsof")
def test_a_crowd_at_the_key_page_proxy_doesnt_hold_up_the_next_connection(key_page_tunnel, tmp_path, monkeypatch):
    """Another user on this computer opens many connections, and each lookup is slow (lsof): the proxy still answers
    a connection that comes after them at once."""
    lsof = tmp_path / "lsof"
    lsof.write_text(f"#!/bin/sh\necho >> {tmp_path}/looks\nsleep 0.3\n")
    lsof.chmod(0o755)
    monkeypatch.setattr(loopback, "LSOF", str(lsof))
    monkeypatch.setattr(loopback.sys, "platform", "darwin")
    port = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/")).port
    crowd = [socket.create_connection(("127.0.0.1", port), timeout=30) for _ in range(25)]
    try:
        looks = tmp_path / "looks"
        before = len(looks.read_text()) if looks.exists() else 0
        with socket.create_connection(("127.0.0.1", port), timeout=30) as c:
            assert c.recv(64).startswith(b"HTTP/1.1 403")
        # one look answers for all that wait: one after another they took 25 looks, of 0.3 s each
        assert len(looks.read_text()) - before <= 6
    finally:
        for s in crowd:
            s.close()


def test_a_crowd_at_the_key_page_proxy_takes_few_threads(key_page_tunnel, monkeypatch):
    """Connections past the limit wait in the system's queue until one before them is done with."""
    monkeypatch.setattr(key_page_proxy, "MAX_WAITING", 4, raising=False)
    go, lock, now = threading.Event(), threading.Lock(), []

    def slow(conn, what=""):
        with lock:
            now.append(conn)
        return go.wait(20) and False
    monkeypatch.setattr(loopback, "sock_from_you", slow)
    port = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/")).port
    crowd = [socket.create_connection(("127.0.0.1", port), timeout=30) for _ in range(20)]
    try:
        assert until(lambda: len(now) >= 4)
        time.sleep(0.5)  # and no more of them
        assert len(now) == 4
        go.set()
        for s in crowd:  # every one is answered in the end
            s.settimeout(20)
            assert s.recv(64).startswith(b"HTTP/1.1 403")
    finally:
        go.set()
        for s in crowd:
            s.close()


def test_the_key_page_proxy_goes_on_after_accept_failed(key_page_tunnel, monkeypatch):
    """No file descriptor left just then (someone opened too many connections): it waits a moment and goes on."""
    import errno
    assert b"200 Connection Established" in through_proxy()
    proxy = key_page_proxy._proxies["keys.example.edu", 443]  # other tests may have left theirs

    class Full:
        failed = 0

        def __getattr__(self, name):
            return getattr(real, name)

        def accept(self):
            if self.failed < 3:
                self.failed += 1
                raise OSError(errno.EMFILE, "Too many open files")
            return real.accept()
    pauses, sleep = [], time.sleep
    monkeypatch.setattr(key_page_proxy, "time", SimpleNamespace(
        monotonic=time.monotonic, sleep=lambda s: (pauses.append(s), sleep(s))))
    real, full = proxy._sock, Full()
    proxy._sock = full
    through_proxy()  # the accept that was waiting already
    assert b"200 Connection Established" in through_proxy()
    assert full.failed == 3 and pauses == [key_page_proxy.ACCEPT_PAUSE] * 3


@pytest.fixture
def owner_by_port(monkeypatch):
    """The ports of your own connections; every other one is another user's. The real lookup runs all the same."""
    mine, real = set(), loopback.sock_from_you

    def told(conn, what=""):
        real(conn, what)
        try:
            return conn.getpeername()[1] in mine
        except OSError:
            return False
    monkeypatch.setattr(loopback, "sock_from_you", told)
    return mine


def owners_wait(port: int, mine: set, limit: float = 60) -> float:
    """Seconds until the proxy answers a connection of yours."""
    began = time.monotonic()
    with socket.socket() as c:
        c.settimeout(limit)
        c.bind(("127.0.0.1", 0))
        mine.add(c.getsockname()[1])
        c.connect(("127.0.0.1", port))
        c.sendall(b"CONNECT other.example:1 HTTP/1.1\r\n\r\n")
        assert c.recv(64).startswith(b"HTTP/1.1 403")
    return time.monotonic() - began


def test_another_users_connections_that_keep_sending_take_no_places(key_page_tunnel, owner_by_port, monkeypatch):
    """More of them than may wait, each sending a byte now and then: they are closed at once, so you are answered."""
    monkeypatch.setattr(key_page_proxy, "MAX_WAITING", 4)
    monkeypatch.setattr(key_page_proxy, "DRAIN_S", 120)  # held for that long each, 40 would take 20 minutes
    port = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/")).port
    stop, crowd = threading.Event(), []

    def drip():
        while not stop.wait(0.1):
            for s in crowd[:]:
                try:
                    s.send(b"x")
                except OSError:
                    crowd.remove(s)
    try:
        for _ in range(40):
            crowd.append(socket.create_connection(("127.0.0.1", port), timeout=20))
        threading.Thread(target=drip, daemon=True).start()
        assert until(lambda: not crowd, 40)
        assert owners_wait(port, owner_by_port) < 40
    finally:
        stop.set()
        for s in crowd[:]:
            s.close()


def test_what_is_read_before_closing_has_one_limit(monkeypatch):
    monkeypatch.setattr(key_page_proxy, "DRAIN_S", 0.5)
    ours, theirs = socket.socketpair()
    stop = threading.Event()

    def drip():
        while not stop.wait(0.1):
            try:
                theirs.send(b"x")
            except OSError:
                return
    threading.Thread(target=drip, daemon=True).start()
    timer = threading.Timer(120, stop.set)
    timer.start()
    try:
        began = time.monotonic()
        key_page_proxy._answer(ours, b"503 Service Unavailable")
        assert time.monotonic() - began < 40
    finally:
        timer.cancel()
        stop.set()
        ours.close()
        theirs.close()
