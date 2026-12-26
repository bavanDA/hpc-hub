"""Tests for Yale's no-admin VPN key-page forwarding, loopback CONNECT proxy, and LocalVpn selection."""

import socket
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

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


def test_yale_key_setup_uses_local_vpn_and_vpn_only_uses_system_vpn(monkeypatch):
    monkeypatch.setattr(vpn_local, "used", lambda cfg: True)
    monkeypatch.setattr(vpn_local, "programs", lambda: (Path("/bin/openconnect"), Path("/bin/tunnel")))
    monkeypatch.setattr(vpn_local, "_installed", lambda p: False)
    s = ClusterSession(yale.cluster(), None, object())
    s.vpn_setup = True  # SSH-key setup uses LocalVpn (zero admin)
    assert isinstance(s.vpn, vpn_local.LocalVpn)
    s.vpn_setup = False
    s.vpn_only = True  # VPN only is strictly whole-computer (system VPN)
    assert not isinstance(s.vpn, vpn_local.LocalVpn)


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
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=30) as c:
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
        assert keys_api.page_reachable("yale") == {"reachable": True, "via_vpn": True}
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
        with socket.create_connection(("127.0.0.1", port1), timeout=30) as c:
            c.sendall(b"GET / HTTP/1.1\r\nHost: sshkeys.ycrc.yale.edu\r\n\r\n")
            assert b"405" in c.recv(512)
        with socket.create_connection(("127.0.0.1", port1), timeout=30) as c:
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


def _listener_socket() -> socket.socket:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    return srv


def _connect_through(proxy_port: int, target: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=30) as c:
        c.sendall(b"CONNECT " + target + b" HTTP/1.1\r\nHost: " + target + b"\r\n\r\n")
        return c.recv(512)


def test_key_page_proxy_is_not_an_open_proxy():
    """Review of PR #17: any CONNECT host:port went out, so a local process could reach 127.0.0.1's other services
    through it. Only the key page goes to the tunnel; every other host only on 443, never to a local address."""
    tunnel = _listener_socket()
    other = _listener_socket()  # another local service the proxy must never reach
    other.settimeout(0.5)
    tunnels.use("keys.example.edu", 443, tunnel.getsockname()[1])
    try:
        proxy_port = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/")).port
        other_port = other.getsockname()[1]
        for target in (f"127.0.0.1:{other_port}", f"localhost:{other_port}", "127.0.0.1:443", "[::1]:443",
                       "10.0.0.5:443", "169.254.169.254:443", "[::ffff:127.0.0.1]:443", "login.example.edu:22"):
            resp = _connect_through(proxy_port, target.encode())
            assert b"200" not in resp.split(b"\r\n", 1)[0], target
        try:
            other.accept()
            raise AssertionError("the proxy relayed to another local port")
        except TimeoutError:
            pass
    finally:
        tunnels.drop("keys.example.edu", 443)
        key_page_proxy.close("keys.example.edu", 443)
        tunnel.close()
        other.close()


def test_key_page_proxy_refuses_local_and_private_addresses():
    for addr in ("127.0.0.1", "127.1.2.3", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "0.0.0.0",
                 "224.0.0.1", "240.0.0.1", "255.255.255.255", "100.64.0.1", "::1", "::", "fe80::1", "fc00::1",
                 "ff02::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.1.1"):
        assert not key_page_proxy.allowed_address(addr), addr
    for addr in ("8.8.8.8", "130.132.1.1", "2001:4860:4860::8888", "::ffff:8.8.8.8"):
        assert key_page_proxy.allowed_address(addr), addr


def test_key_page_proxy_connects_to_the_checked_address(monkeypatch):
    """The name is looked up once and the checked address is dialled, so DNS can't point it elsewhere in between."""
    looked: list[str] = []
    dialled: list[tuple] = []

    def lookup(host, port, *a, **k):
        looked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))]

    def dial(address, timeout=None):
        dialled.append(address)
        raise OSError("not in tests")

    monkeypatch.setattr(key_page_proxy.socket, "getaddrinfo", lookup)
    monkeypatch.setattr(key_page_proxy.socket, "create_connection", dial)
    assert key_page_proxy.open_upstream("cas.example.edu", 443) is None
    assert looked == ["cas.example.edu"] and dialled == [("93.184.215.14", 443)]


def test_key_page_proxy_forwards_bytes_sent_with_the_header():
    tunnel = _listener_socket()
    got: list[bytes] = []

    def echo():
        conn, _ = tunnel.accept()
        with conn:
            conn.settimeout(30)
            got.append(conn.recv(64))
            conn.sendall(b"ok")

    threading.Thread(target=echo, daemon=True).start()
    tunnels.use("keys.example.edu", 443, tunnel.getsockname()[1])
    try:
        proxy_port = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/")).port
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=30) as c:
            c.sendall(b"CONNECT keys.example.edu:443 HTTP/1.1\r\n\r\nHELLO")
            time.sleep(0.1)  # the answer and the far side's bytes may come in one read
            assert _page(c) == b"ok"
        assert got == [b"HELLO"]
    finally:
        tunnels.drop("keys.example.edu", 443)
        key_page_proxy.close("keys.example.edu", 443)
        tunnel.close()


def _rest(c: socket.socket) -> bytes:
    got = b""
    while chunk := c.recv(65536):
        got += chunk
    return got


def _page(c: socket.socket) -> bytes:
    """What came after the proxy's 200, to the end."""
    status, page = _rest(c).split(b"\r\n\r\n", 1)
    assert b" 200 " in status
    return page


def _end_after_200(c: socket.socket) -> None:
    """The browser ends its sending side, once the proxy has taken it (the far side has said nothing yet)."""
    assert b" 200 " in c.recv(512)
    c.shutdown(socket.SHUT_WR)


class _Slow:
    """A socket that waits before one of its steps."""

    def __init__(self, sock, step: str):
        self.sock, self.step = sock, step

    def __getattr__(self, name):
        if name == self.step:
            time.sleep(0.3)
        return getattr(self.sock, name)


@pytest.fixture
def relayed(monkeypatch):
    """relayed(far, slow, step): a browser's socket whose CONNECT and HELLO are sent; far(conn) is the far side, and
    the proxy waits before each step ("recv", "send", "shutdown") on its "browser" or "far" socket."""
    listeners, clients = [], []

    def start(far, slow="", step=""):
        tunnel = _listener_socket()
        listeners.append(tunnel)
        closed = start.closed = threading.Event()

        def serve():
            conn, _ = tunnel.accept()
            with conn:
                conn.settimeout(30)
                assert conn.recv(5) == b"HELLO"
                far(conn)
            closed.set()
        threading.Thread(target=serve, daemon=True).start()
        relay = key_page_proxy._Relay
        monkeypatch.setattr(key_page_proxy, "_Relay", lambda browser, other: relay(
            _Slow(browser, step if slow == "browser" else ""), _Slow(other, step if slow == "far" else "")))
        tunnels.use("keys.example.edu", 443, tunnel.getsockname()[1])
        port = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/")).port
        c = socket.create_connection(("127.0.0.1", port), timeout=10)
        clients.append(c)
        c.sendall(b"CONNECT keys.example.edu:443 HTTP/1.1\r\n\r\nHELLO")
        return c
    yield start
    tunnels.drop("keys.example.edu", 443)
    key_page_proxy.close("keys.example.edu", 443)
    for s in (*listeners, *clients):
        s.close()


SLOW = [("", ""), *((side, step) for side in ("browser", "far") for step in ("recv", "send", "shutdown"))]


@pytest.mark.parametrize("slow,step", SLOW)
def test_the_last_bytes_arrive_when_the_browser_ends_its_side_first(relayed, slow, step):
    def far(conn):
        while conn.recv(64):  # it answers once it has heard the end
            pass
        conn.sendall(b"ok")
    c = relayed(far, slow, step)
    _end_after_200(c)
    assert _rest(c) == b"ok"


@pytest.mark.skipif(sys.platform != "linux", reason="elsewhere the system itself may drop what a closed far side sent")
@pytest.mark.parametrize("slow,step", SLOW)
def test_the_last_bytes_arrive_while_the_browser_still_sends(relayed, slow, step):
    c = relayed(lambda conn: conn.sendall(b"ok"), slow, step)
    assert relayed.closed.wait(10)
    for _ in range(8):
        time.sleep(0.05)
        try:
            c.sendall(b"more")
        except OSError:
            break
    assert _page(c) == b"ok"


def test_both_sides_are_let_go_when_one_ends_and_the_other_stays_quiet(relayed, monkeypatch):
    monkeypatch.setattr(key_page_proxy, "LAST", 0.3)
    over = threading.Event()

    def far(conn):
        assert conn.recv(64) == b""  # told that the browser ended
        assert conn.recv(64) == b""
        over.wait(120)  # and stays open, saying nothing
    c = relayed(far)
    c.settimeout(60)
    _end_after_200(c)
    began = time.monotonic()
    assert _rest(c) == b"" and time.monotonic() - began < 40  # long before IDLE
    over.set()


def test_a_browser_can_go_on_after_the_far_side_has_ended(relayed):
    got = []

    def far(conn):
        conn.sendall(b"ok")
        conn.shutdown(socket.SHUT_WR)
        got.append(_rest(conn))
    c = relayed(far)
    assert _page(c) == b"ok"
    c.sendall(b"more")
    c.shutdown(socket.SHUT_WR)
    assert relayed.closed.wait(10) and got == [b"more"]


class _Far:
    """A far side whose steps are given: send is raised by each write, and reads give reads, then wait until it is cut
    or go() is called, then answer with last."""

    def __init__(self, send: OSError, reads=(), last=b""):
        self.error, self.reads, self.last = send, list(reads), last
        self.over = threading.Event()
        self.go = self.over.set

    def settimeout(self, seconds):
        pass

    def send(self, data):
        raise self.error

    def recv(self, size):
        if self.reads:
            return self.reads.pop(0)
        self.over.wait(20)
        if isinstance(self.last, OSError):
            raise self.last
        return self.last

    def shutdown(self, how):
        if how == socket.SHUT_RDWR:
            self.last = b""
            self.go()


@pytest.fixture
def to_far():
    """to_far(far): a browser's socket, and the thread of its relay to that far side."""
    made = []

    def start(far):
        ours, browser = socket.socketpair()
        ours.settimeout(10)
        relay = threading.Thread(target=key_page_proxy._Relay(browser, far).run, args=(b"HELLO",), daemon=True)
        made.append((far, ours, browser, relay))
        relay.start()
        return ours, relay
    yield start
    for far, ours, browser, relay in made:
        far.go()
        ours.close()
        relay.join(10)
        browser.close()


MUCH = b"y" * 5_000_000  # more than the system holds for a reader


def test_what_the_browser_sends_is_read_on_when_the_far_side_takes_nothing_more(to_far):
    """Unread, it would reset the browser's connection when that is closed."""
    far = _Far(BrokenPipeError(), [b"ok"])
    c, relay = to_far(far)
    c.sendall(MUCH)  # times out unless somebody reads it
    far.go()
    assert _rest(c) == b"ok"
    c.close()
    relay.join(10)
    assert not relay.is_alive()


def test_a_reset_far_side_has_ended_and_the_browser_is_read_on(to_far):
    far = _Far(BrokenPipeError(), [b"ok"], last=ConnectionResetError())
    c, relay = to_far(far)
    far.go()
    assert _rest(c) == b"ok"
    c.sendall(MUCH)
    c.close()
    relay.join(10)
    assert not relay.is_alive()


def test_a_browser_that_never_stops_sending_is_read_for_a_while_only(to_far, monkeypatch):
    monkeypatch.setattr(key_page_proxy, "LAST", 0.5)
    far = _Far(BrokenPipeError())
    c, relay = to_far(far)
    far.go()

    def send():
        try:
            while True:
                c.sendall(b"y" * 1000)
        except OSError:
            pass
    threading.Thread(target=send, daemon=True).start()
    relay.join(10)
    assert not relay.is_alive()


def test_a_far_side_that_is_only_slow_has_not_ended(to_far, monkeypatch):
    """Bytes left out in the middle would be worse than an end: both are cut."""
    monkeypatch.setattr(key_page_proxy, "LAST", 0.3)
    c, relay = to_far(_Far(TimeoutError()))
    assert _rest(c) == b""
    relay.join(10)
    assert not relay.is_alive()


def test_a_write_that_took_too_long_cuts_both_at_once(to_far, monkeypatch):
    """The browser isn't read on, as it is when the far side has ended."""
    def late(self, dst, chunk):
        raise TimeoutError
    monkeypatch.setattr(key_page_proxy._Relay, "_write", late)
    c, relay = to_far(_Far(TimeoutError()))
    assert _rest(c) == b""
    relay.join(10)
    assert not relay.is_alive()


def _open(port: int) -> socket.socket:
    c = socket.create_connection(("127.0.0.1", port), timeout=10)
    c.sendall(b"CONNECT keys.example.edu:443 HTTP/1.1\r\n\r\n")
    return c


@pytest.fixture
def places(monkeypatch):
    """places(n): a proxy with n places, all taken by browsers that have ended their side; the far side says nothing
    and doesn't end. (their sockets, their relays, their far sides, new() for one more connection)"""
    tunnel, opened, fars = _listener_socket(), [], []
    monkeypatch.setattr(key_page_proxy, "AT_WORK", 0.5)
    tunnels.use("keys.example.edu", 443, tunnel.getsockname()[1])

    def start(n):
        monkeypatch.setattr(key_page_proxy, "MAX_CONNECTIONS", n)
        port = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/")).port
        proxy, relays = key_page_proxy._proxies["keys.example.edu", 443], []

        def new() -> bytes:
            opened.append(socket.create_connection(("127.0.0.1", port), timeout=10))
            opened[-1].sendall(b"CONNECT keys.example.edu:443 HTTP/1.1\r\n\r\n")
            return opened[-1].recv(512)
        for _ in range(n):
            assert b" 200 " in new()
            fars.append(tunnel.accept()[0])
            assert _until(lambda: len(proxy._relays) > len(relays))
            relays += proxy._relays - set(relays)
            opened[-1].shutdown(socket.SHUT_WR)
            assert _until(lambda: relays[-1].ended)
        return opened[:n], relays, fars[:n], new
    yield start
    tunnels.drop("keys.example.edu", 443)
    key_page_proxy.close("keys.example.edu", 443)
    for s in (tunnel, *opened, *fars):
        s.close()


def _until(check) -> bool:
    deadline = time.monotonic() + 30
    while not check() and time.monotonic() < deadline:
        time.sleep(0.01)
    return bool(check())


def test_a_new_connection_gets_the_place_of_the_quietest_half_closed_one(places):
    (first, second, third), relays, fars, new = places(3)
    now = time.monotonic()
    for relay, quiet in zip(relays, (20, 25, 15), strict=True):
        relay.last = now - quiet
    for cut in (second, first, third):
        assert b" 200 " in new()
        assert cut.recv(16) == b""
    held = key_page_proxy._proxies["keys.example.edu", 443]._relays
    assert _until(lambda: len(held) == 3)
    for relay in held:
        relay.last = now - 20
    assert b" 503 " in new()  # quiet too, but both their sides are still there


def test_a_download_at_work_is_never_cut_for_a_new_connection(places):
    """It ended its side first, and the idle one after it: the idle one goes. With downloads only, nothing is cut."""
    (download, idle), relays, fars, new = places(2)
    assert _until(lambda: min(r.quiet() for r in relays) >= key_page_proxy.AT_WORK)
    fars[0].sendall(b"some")
    assert download.recv(16) == b"some"
    assert _until(lambda: not relays[0].writing)  # the relay notes the time after its write: not over the next line
    relays[0].last = time.monotonic() + 60  # at work, however slow this machine is
    assert b" 200 " in new()
    assert idle.recv(16) == b""
    assert b" 503 " in new()
    fars[0].sendall(b" more")
    fars[0].close()
    assert _rest(download) == b" more"


class _Unwoken:
    """A socket where cutting it wakes no thread that waits on it, as on Windows. Its other side hears of the cut once
    it is closed."""

    def __init__(self, sock):
        self.sock = sock

    def __getattr__(self, name):
        return getattr(self.sock, name)

    def shutdown(self, how):
        if how != socket.SHUT_RDWR:
            self.sock.shutdown(how)


def test_a_cut_connection_gives_its_place_back_where_nothing_wakes_it(places, monkeypatch):
    real = key_page_proxy._Relay
    monkeypatch.setattr(key_page_proxy, "_Relay", lambda browser, far: real(_Unwoken(browser), _Unwoken(far)))
    (first, second), relays, fars, new = places(2)
    now = time.monotonic()
    for relay, quiet in zip(relays, (25, 20), strict=True):
        relay.last = now - quiet
    for cut in (first, second):
        assert b" 200 " in new()
        assert cut.recv(16) == b""


def _ends(relay, first: bytes, then=lambda: None) -> bool:
    """Whether the relay ends soon after then()."""
    t = threading.Thread(target=relay.run, args=(first,), daemon=True)
    t.start()
    then()
    t.join(8)
    return not t.is_alive()


def test_a_far_side_that_takes_nothing_holds_no_cut_connection():
    """It waits to write then, not to read."""
    (ours, browser), (theirs, far) = socket.socketpair(), socket.socketpair()
    relay = key_page_proxy._Relay(_Unwoken(browser), _Unwoken(far))

    def cut():
        assert theirs.recv(16) == b"y" * 16  # and no more of it
        time.sleep(0.2)
        relay.cut()
    try:
        assert _ends(relay, MUCH, cut)
    finally:
        for s in (ours, browser, theirs, far):
            s.close()


def test_a_browser_that_went_away_lets_go_of_a_quiet_far_side_at_once():
    """Not only after IDLE, for which it kept its place."""
    class Gone(_Far):
        def recv(self, size):
            raise ConnectionResetError
    theirs, far = socket.socketpair()
    try:
        assert _ends(key_page_proxy._Relay(Gone(ConnectionResetError()), _Unwoken(far)), b"")
    finally:
        theirs.close()
        far.close()


def test_a_download_waiting_for_a_slow_browser_is_at_work(places):
    (download,), (relay,), (far,), new = places(1)
    sender = threading.Thread(target=lambda: (far.sendall(MUCH), far.close()), daemon=True)
    sender.start()
    assert _until(lambda: relay.writing and time.monotonic() - relay.last > 1)  # the browser takes nothing
    assert b" 503 " in new()
    assert _rest(download) == MUCH
    sender.join(10)


def test_key_page_proxy_limits_header_and_connections(monkeypatch):
    """The browser sees the 431 and the close a moment before the proxy's thread frees its slot (on a busy node the
    next connection came first and got 503). The second connection waits for that thread, as no browser holds the
    64 connections it would take to notice."""
    tunnel = _listener_socket()
    tunnels.use("keys.example.edu", 443, tunnel.getsockname()[1])
    monkeypatch.setattr(key_page_proxy, "MAX_CONNECTIONS", 1)
    monkeypatch.setattr(key_page_proxy, "TIMEOUT", 1)
    handled = threading.Event()
    handle = key_page_proxy._Proxy._handle

    def handle_then_tell(self, client):
        handle(self, client)
        handled.set()

    monkeypatch.setattr(key_page_proxy._Proxy, "_handle", handle_then_tell)
    try:
        proxy_port = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/")).port
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=30) as c:
            c.sendall(b"CONNECT keys.example.edu:443 HTTP/1.1\r\nX: " + b"a" * 20000)
            assert b"431" in c.recv(512)
        assert handled.wait(30)
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=30) as held:
            held.sendall(b"CONNECT keys.example.edu:443 HTTP/1.1\r\n\r\n")
            assert b"200" in held.recv(512)
            assert b"503" in _connect_through(proxy_port, b"keys.example.edu:443")
    finally:
        tunnels.drop("keys.example.edu", 443)
        key_page_proxy.close("keys.example.edu", 443)
        tunnel.close()


def test_key_page_proxy_answers_busy_without_a_reset(monkeypatch):
    """PR 17 on Windows: the 503 for one connection too many closed with the browser's header unread, the reset
    threw the answer away (WinError 10053). The proxy now ends cleanly: the answer, then an orderly end."""
    tunnel = _listener_socket()
    tunnels.use("keys.example.edu", 443, tunnel.getsockname()[1])
    monkeypatch.setattr(key_page_proxy, "MAX_CONNECTIONS", 1)
    try:
        proxy_port = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/")).port
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=30) as held:
            held.sendall(b"CONNECT keys.example.edu:443 HTTP/1.1\r\n\r\n")
            assert b"200" in held.recv(512)
            with socket.create_connection(("127.0.0.1", proxy_port), timeout=30) as c:
                c.sendall(b"CONNECT keys.example.edu:443 HTTP/1.1\r\nHost: keys.example.edu:443\r\n\r\n")
                time.sleep(0.2)  # the proxy answers and closes while the header is still unread on its side
                got = b""
                while True:
                    chunk = c.recv(512)  # a reset raises here instead of an orderly end (b"")
                    if not chunk:
                        break
                    got += chunk
                assert b"503" in got
    finally:
        tunnels.drop("keys.example.edu", 443)
        key_page_proxy.close("keys.example.edu", 443)
        tunnel.close()


def test_key_page_proxy_relay_ends_when_idle(monkeypatch):
    tunnel = _listener_socket()
    held: list[socket.socket] = []
    threading.Thread(target=lambda: held.append(tunnel.accept()[0]), daemon=True).start()
    tunnels.use("keys.example.edu", 443, tunnel.getsockname()[1])
    monkeypatch.setattr(key_page_proxy, "IDLE", 0.5)
    try:
        proxy_port = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/")).port
        with socket.create_connection(("127.0.0.1", proxy_port), timeout=30) as c:
            c.sendall(b"CONNECT keys.example.edu:443 HTTP/1.1\r\n\r\n")
            assert b"200" in c.recv(512)
            assert c.recv(16) == b""  # closed by the proxy after IDLE, not kept open for good
    finally:
        tunnels.drop("keys.example.edu", 443)
        key_page_proxy.close("keys.example.edu", 443)
        tunnel.close()
        for s in held:
            s.close()


def test_key_page_proxy_closes_when_the_vpn_goes_down(tmp_path, monkeypatch):
    from hpc_hub.core.config import ClusterConfig, VpnSettings

    monkeypatch.setattr(vpn_android, "runtime_dir", lambda: tmp_path)
    monkeypatch.setattr(vpn_local, "runtime_dir", lambda: tmp_path)
    cfg = ClusterConfig(id="kp", name="KP", host="login.example.edu", port=22, key_page="https://keys.example.edu/",
                        vpn=VpnSettings(enabled=True, gateway="vpn.example.edu"))
    tunnel = _listener_socket()
    tunnels.use("keys.example.edu", 443, tunnel.getsockname()[1])
    try:
        proxy_port = urlsplit(key_page_proxy.proxy_url_for("https://keys.example.edu/")).port
        vpn_local.LocalVpn(cfg, lambda _: None).down()
        with pytest.raises(OSError):  # refused: the proxy no longer listens
            socket.create_connection(("127.0.0.1", proxy_port), timeout=2).close()
    finally:
        tunnels.drop("keys.example.edu", 443)
        key_page_proxy.close("keys.example.edu", 443)
        tunnel.close()
