"""Tests for Yale's no-admin VPN key-page forwarding, loopback CONNECT proxy, and LocalVpn selection."""

import socket
import threading
from pathlib import Path
from urllib.parse import urlsplit

from hpc_hub.api import hub as hub_module
from hpc_hub.api.methods import keys as keys_api
from hpc_hub.clusters import yale
from hpc_hub.connect import key_page_proxy, vpn_android, vpn_local
from hpc_hub.connect.session import ClusterSession
from hpc_hub.core import my_key, tunnels


def test_forward_args_includes_key_page():
    cfg = yale.cluster()
    args = vpn_android.forward_args(cfg, 52011, key_port=52012)
    assert "-L" in args
    assert "52011:bouchet.ycrc.yale.edu:22" in args
    assert "52012:sshkeys.ycrc.yale.edu:443" in args


def test_yale_vpn_only_uses_local_vpn_without_admin(monkeypatch):
    monkeypatch.setattr(vpn_local, "used", lambda cfg: True)
    monkeypatch.setattr(vpn_local, "programs", lambda: (Path("/bin/openconnect"), Path("/bin/tunnel")))
    monkeypatch.setattr(vpn_local, "_installed", lambda p: False)
    s = ClusterSession(yale.cluster(), None, object())
    s.vpn_only = True
    assert isinstance(s.vpn, vpn_local.LocalVpn)


def test_key_page_connect_proxy_routes_target_through_local_tunnel():
    # Stand-in for the LocalVpn forwarded port for sshkeys.ycrc.yale.edu:443
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    tunnel_port = srv.getsockname()[1]

    def echo():
        conn, _ = srv.accept()
        with conn:
            data = conn.recv(64)
            conn.sendall(b"TUNNEL:" + data)

    t = threading.Thread(target=echo, daemon=True)
    t.start()
    tunnels.use("sshkeys.ycrc.yale.edu", 443, tunnel_port)
    try:
        proxy_url = key_page_proxy.proxy_url_for("https://sshkeys.ycrc.yale.edu/")
        assert proxy_url.startswith("http://127.0.0.1:")
        proxy_port = urlsplit(proxy_url).port
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as c:
            c.sendall(b"CONNECT sshkeys.ycrc.yale.edu:443 HTTP/1.1\r\nHost: sshkeys.ycrc.yale.edu:443\r\n\r\n")
            resp = c.recv(1024)
            assert b"200 Connection Established" in resp
            c.sendall(b"hello")
            assert c.recv(64) == b"TUNNEL:hello"
    finally:
        tunnels.drop("sshkeys.ycrc.yale.edu", 443)
        srv.close()


def test_keys_page_reachable_and_test_use_local_tunnel(monkeypatch):
    cfg = yale.cluster()

    class FakeSession:
        def __init__(self):
            self.cfg = cfg

    class FakeHub:
        def session(self, cid):
            return FakeSession()

    monkeypatch.setattr(hub_module, "_hub", FakeHub())
    # Listener on a local tunnel port makes page_reachable return True
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    local_https = srv.getsockname()[1]
    tunnels.use("sshkeys.ycrc.yale.edu", 443, local_https)
    tunnels.use(cfg.host, cfg.port, 54321)
    try:
        assert keys_api.page_reachable("yale") == {"reachable": True}
        assert keys_api.page_open("yale")["proxy"].startswith("http://127.0.0.1:")

        used_async = []
        fake_key = my_key.MyKey("/tmp/id_ed25519", "ed25519", "ssh-ed25519 AAAA", 0.0)
        monkeypatch.setattr(my_key, "find", lambda *a: fake_key)
        def fail_ssh(*a, **k):
            raise AssertionError("should use asyncssh")
        monkeypatch.setattr(my_key, "test", fail_ssh)
        monkeypatch.setattr(my_key, "test_asyncssh",
                            lambda key, user, c: used_async.append(user) or my_key.Result("ok", "Yale"))
        got = keys_api.test("yale", "ab123")
        assert got["ok"] is True and used_async == ["ab123"]
    finally:
        tunnels.drop("sshkeys.ycrc.yale.edu", 443)
        tunnels.drop(cfg.host, cfg.port)
        srv.close()


def test_key_page_proxy_rejects_non_connect_and_restarts_on_port_change():
    assert key_page_proxy.proxy_url_for("https://sshkeys.ycrc.yale.edu/") == ""

    s1 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s1.bind(("127.0.0.1", 0))
    s1.listen(4)
    p1 = s1.getsockname()[1]

    s2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s2.bind(("127.0.0.1", 0))
    s2.listen(4)
    p2 = s2.getsockname()[1]

    tunnels.use("sshkeys.ycrc.yale.edu", 443, p1)
    try:
        url1 = key_page_proxy.proxy_url_for("https://sshkeys.ycrc.yale.edu/")
        port1 = urlsplit(url1).port
        with socket.create_connection(("127.0.0.1", port1), timeout=5) as c:
            c.sendall(b"GET / HTTP/1.1\r\nHost: sshkeys.ycrc.yale.edu\r\n\r\n")
            assert b"405" in c.recv(512)
        with socket.create_connection(("127.0.0.1", port1), timeout=5) as c:
            c.sendall(b"CONNECT badtarget HTTP/1.1\r\nHost: badtarget\r\n\r\n")
            assert b"400" in c.recv(512)

        # Updating the local tunnel port restarts the proxy on a fresh loopback port
        tunnels.use("sshkeys.ycrc.yale.edu", 443, p2)
        url2 = key_page_proxy.proxy_url_for("https://sshkeys.ycrc.yale.edu/")
        assert url2.startswith("http://127.0.0.1:") and url2 != url1
    finally:
        tunnels.drop("sshkeys.ycrc.yale.edu", 443)
        s1.close()
        s2.close()
