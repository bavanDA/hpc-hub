"""TM-L07: what listens on 127.0.0.1 for HPC Hub (the key page's CONNECT proxy, the Desktop's viewer bridge, SSH port
forwards) is for your programs only. Anything on this computer can reach 127.0.0.1, other people's programs on a
shared machine too. On Linux the connection's owner is looked up (/proc/net/tcp) and another user's is refused;
the viewer bridge's token lets in one viewer and is compared in constant time.

Another user is played by making os.getuid() say someone else: the test's own connection then comes from "another
user"."""

import os
import socket
import sys
import threading
from urllib.parse import urlsplit

import pytest

from hpc_hub.compute import vnc_bridge
from hpc_hub.connect import key_page_proxy
from hpc_hub.core import tunnels
from tests.compute.test_vnc_bridge import echo_server, upgrade

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the owner of a loopback connection is "
                                "looked up in /proc/net/tcp")


@pytest.fixture
def someone_else(monkeypatch):
    real = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: real + 4242)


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
    with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as c:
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


@linux_only
def test_the_key_page_proxy_serves_you(key_page_tunnel):
    assert b"200 Connection Established" in through_proxy()


@linux_only
@pytest.mark.xfail(strict=True, reason="TM-L07: the key page's CONNECT proxy has no authentication: any local user's "
                   "program goes through your VPN to the key page")
def test_the_key_page_proxy_refuses_another_users_program(key_page_tunnel, someone_else):
    got = through_proxy()
    assert b"200" not in got.split(b"\r\n", 1)[0] and b"TUNNEL" not in got, got


@pytest.mark.xfail(strict=True, reason="TM-L07: the viewer bridge's token can be used again and again")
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


@pytest.mark.xfail(strict=True, reason="TM-L07: the viewer bridge compares its token with !=")
def test_the_viewer_token_is_compared_in_constant_time(monkeypatch):
    import hmac
    seen = []
    real = hmac.compare_digest
    monkeypatch.setattr(hmac, "compare_digest", lambda a, b: seen.append(1) or real(a, b))
    head = b"GET /guess HTTP/1.1\r\nUpgrade: websocket\r\nSec-WebSocket-Key: x\r\n\r\n"
    assert vnc_bridge.handshake(head, "the-token") is None
    assert seen


@linux_only
@pytest.mark.xfail(strict=True, reason="TM-L07: the viewer bridge takes another user's viewer that has the token")
def test_the_viewer_bridge_refuses_another_users_program(someone_else):
    port, _ = echo_server()
    bridge = vnc_bridge.Bridge("127.0.0.1", port)
    try:
        s, head = upgrade(bridge.port, urlsplit(bridge.url).path.lstrip("/"))
        s.close()
        assert not head.startswith(b"HTTP/1.1 101"), head
    finally:
        bridge.close()
