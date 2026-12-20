"""core/loopback.py: who is on the other end of a connection to one of HPC Hub's 127.0.0.1 listeners. Linux reads
/proc/net/tcp, macOS asks lsof, Windows GetExtendedTcpTable and the process's token."""

import socket

import pytest

from hpc_hub.core import loopback


@pytest.fixture(params=["127.0.0.1", "::1"])
def pair(request):
    family = socket.AF_INET6 if ":" in request.param else socket.AF_INET
    try:
        srv = socket.socket(family, socket.SOCK_STREAM)
        srv.bind((request.param, 0))
    except OSError:
        pytest.skip(f"no {request.param} here")
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname()[:2], timeout=5)
    conn, _ = srv.accept()
    yield conn
    for s in (conn, cli, srv):
        s.close()


def test_a_connection_from_this_program_is_yours(pair):
    assert loopback.owner(pair.getpeername()[:2], pair.getsockname()[:2]) == loopback.me()
    assert loopback.sock_from_you(pair, "test")


def test_a_connection_from_another_user_is_refused(pair, monkeypatch):
    monkeypatch.setattr(loopback, "me", lambda: "someone else")
    assert not loopback.sock_from_you(pair, "test")


def test_a_connection_whose_owner_cant_be_found_is_refused(pair, monkeypatch):
    monkeypatch.setattr(loopback, "owner", lambda peer, local: None)
    assert not loopback.sock_from_you(pair, "test")


def test_a_lookup_that_breaks_in_any_way_finds_no_one(pair, monkeypatch):
    """A short Windows table makes struct fail; whatever goes wrong, the connection is refused and the caller (the
    key page's proxy, say) goes on taking connections."""
    import struct

    def broken(peer, local):
        raise struct.error("unpack_from requires a buffer of at least 24 bytes")
    for name in ("peer_uid", "_mac_uid", "_win_pid"):
        monkeypatch.setattr(loopback, name, broken)
    assert loopback.owner(pair.getpeername()[:2], pair.getsockname()[:2]) is None
    assert not loopback.sock_from_you(pair, "test")
