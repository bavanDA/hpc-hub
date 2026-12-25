"""The two checks that decide whether a VPN carries nothing, on real sockets: does anything at all come back from the
login node (network.hears_nothing), and is it really the VPN's server that answers (vpn_sso.gateway_answers)."""

import errno
import socket
import sys
import threading
import time

import pytest

from hpc_hub.connect import network, vpn_sso
from tests.helpers import closed_port

from .local_servers import Authority, Server


@pytest.fixture
def serve():
    made: list[Server] = []

    def new(does: str, tls=None) -> Server:
        made.append(Server(does, tls))
        return made[-1]

    yield new
    for s in made:
        s.close()


@pytest.fixture
def ca(tmp_path, monkeypatch):
    authority = Authority(tmp_path / "ca")
    monkeypatch.setenv("SSL_CERT_FILE", str(authority.file()))
    return authority


# -- does anything come back ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("does", ["greet", "http", "close", "reset"])
@pytest.mark.parametrize("forwarded", [True, False])
def test_a_server_that_answers_or_hangs_up_did_answer(serve, does, forwarded):
    assert not network.hears_nothing("127.0.0.1", serve(does).port, timeout=30, forwarded=forwarded)


@pytest.mark.parametrize("forwarded", [True, False])
def test_a_refused_connection_is_an_answer(forwarded):
    assert not network.hears_nothing("127.0.0.1", closed_port(), timeout=30, forwarded=forwarded)


def test_through_the_vpns_own_port_only_silence_after_the_connection_counts(serve):
    """The forwarder takes every connection itself, so the connection alone says nothing about the login node."""
    port = serve("hold").port
    assert network.hears_nothing("127.0.0.1", port, timeout=0.3, forwarded=True)
    assert not network.hears_nothing("127.0.0.1", port, timeout=0.3)  # reached directly, taking it is an answer


def fill(full: socket.socket, waiting: list[socket.socket], limit: int = 20) -> None:
    """Connect to full, which takes no connection off its queue, until the system drops new ones with no answer: two
    in a row, as one can be slow on a busy machine. How many that takes differs from system to system."""
    dropped = 0
    for _ in range(limit):
        try:
            waiting.append(socket.create_connection(full.getsockname(), timeout=1))
            dropped = 0
        except TimeoutError:
            dropped += 1
            if dropped == 2:
                return
    pytest.fail(f"the test's own set-up: its queue still took connections after {limit} of them")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows refuses where Linux and macOS drop: covered just below")
def test_a_login_node_reached_directly_that_never_answers_is_silence(monkeypatch):
    given, connect = [], network.connect_socket  # its own time is only 5 s, too close to tell by the clock
    monkeypatch.setattr(network, "connect_socket",
                        lambda *a, timeout, **k: (given.append(timeout), connect(*a, timeout=timeout, **k))[1])
    waiting: list[socket.socket] = []
    with socket.socket() as full:
        full.bind(("127.0.0.1", 0))
        full.listen(1)  # not 0: macOS reads that as its longest queue
        try:
            fill(full, waiting)
            began = time.monotonic()
            assert network.hears_nothing("127.0.0.1", full.getsockname()[1], timeout=0.5)
            assert given == [0.5] and time.monotonic() - began < 40  # the system itself tries for two minutes
        finally:
            for c in waiting:
                c.close()


SILENT, REFUSED = TimeoutError("timed out"), OSError(errno.ECONNREFUSED, "refused")
NO_IPV6, NO_WAY = OSError(errno.ENETUNREACH, "no network"), OSError(errno.EHOSTUNREACH, "no route")


@pytest.mark.parametrize("outcomes, nothing", [
    ([SILENT], True),
    ([SILENT, SILENT], True),
    ([NO_IPV6, SILENT], True),  # this computer has no IPv6: that address was never asked
    ([SILENT, NO_IPV6], True),
    ([NO_IPV6], False),  # no network at all
    ([REFUSED, SILENT], False),  # one address answered
    ([SILENT, REFUSED], False),
    ([SILENT, NO_WAY], False),  # a router may have said that: can't tell
    ([SILENT, None], False),
])
def test_every_address_of_the_login_node_counts(monkeypatch, outcomes, nothing):
    addresses = [f"192.0.2.{n}" for n in range(1, len(outcomes) + 1)]
    monkeypatch.setattr(network.socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, port)) for address in addresses])

    def connect(host, port, timeout=3.0):
        if error := outcomes[addresses.index(host)]:
            raise error
        return socket.socket()

    monkeypatch.setattr(network, "connect_socket", connect)
    assert network.hears_nothing("login.example.edu", 22) is nothing


def test_a_name_that_cant_be_looked_up_is_not_silence(monkeypatch):
    def fails(*a, **k):
        raise socket.gaierror(socket.EAI_NONAME, "no such name")

    monkeypatch.setattr(network.socket, "getaddrinfo", fails)
    assert not network.hears_nothing("login.example.edu", 22)


@pytest.mark.parametrize("check", ["login node", "vpn server"])
def test_stopping_ends_the_check_at_once_and_blames_nobody(serve, check):
    port, stop = serve("hold").port, threading.Event()
    threading.Timer(0.2, stop.set).start()
    began = time.monotonic()
    with network.cancel_with(stop.is_set):
        if check == "login node":
            assert not network.hears_nothing("127.0.0.1", port, timeout=120, forwarded=True)
        else:
            assert not vpn_sso.gateway_answers("localhost", port, timeout=120)
    assert time.monotonic() - began < 40


# -- is it the VPN's server -------------------------------------------------------------------------------------------

def test_the_vpn_server_with_its_own_certificate_answers(serve, ca):
    assert vpn_sso.gateway_answers("localhost", serve("tls", ca.context("localhost")).port)


def test_a_page_that_intercepts_tls_is_not_the_vpn_server(serve, ca, tmp_path):
    assert not vpn_sso.gateway_answers("localhost", serve("tls", ca.context("wifi.example.net")).port)
    nobody = Authority(tmp_path / "page")  # one this computer doesn't trust
    assert not vpn_sso.gateway_answers("localhost", serve("tls", nobody.context("localhost")).port)


@pytest.mark.parametrize("does", ["close", "reset", "http", "hold", "greet"])
def test_an_open_port_is_not_the_vpn_server_and_is_not_waited_for_long(serve, ca, does, monkeypatch):
    monkeypatch.setattr(vpn_sso, "GATEWAY_WAIT", 120)  # what it takes when it isn't told how long
    began = time.monotonic()
    assert not vpn_sso.gateway_answers("localhost", serve(does).port, timeout=0.5)
    assert time.monotonic() - began < 40


def test_no_vpn_server_is_no_answer(ca):
    assert not vpn_sso.gateway_answers("localhost", closed_port(), timeout=1)
