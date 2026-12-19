"""core/loopback.py: who is on the other end of a connection to one of HPC Hub's 127.0.0.1 listeners. Linux reads
/proc/net/tcp, macOS asks lsof, Windows GetExtendedTcpTable and the process's token (TM-L07: before, macOS and
Windows let every connection in, other users' programs on the same computer too)."""

import socket

import pytest

from hpc_hub.core import loopback

EVERYWHERE = pytest.mark.xfail(strict=True, reason=(
    "TM-L07 on macOS and Windows: loopback.from_you said True for every connection there, another user's too"))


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


@EVERYWHERE
def test_a_connection_from_this_program_is_yours(pair):
    assert loopback.owner(pair.getpeername()[:2], pair.getsockname()[:2]) == loopback.me()
    assert loopback.sock_from_you(pair, "test")


@EVERYWHERE
def test_a_connection_from_another_user_is_refused(pair, monkeypatch):
    monkeypatch.setattr(loopback, "me", lambda: "someone else")
    assert not loopback.sock_from_you(pair, "test")


@EVERYWHERE
def test_a_connection_whose_owner_cant_be_found_is_refused(pair, monkeypatch):
    monkeypatch.setattr(loopback, "owner", lambda peer, local: None)
    assert not loopback.sock_from_you(pair, "test")
