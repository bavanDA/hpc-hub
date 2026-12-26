"""core/loopback.py: who is on the other end of a connection to one of HPC Hub's 127.0.0.1 listeners. Linux reads
/proc/net/tcp, macOS asks lsof, Windows GetExtendedTcpTable and the process's token."""

import asyncio
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from hpc_hub.core import loopback
from tests.helpers import until


@pytest.fixture(params=["127.0.0.1", "::1"])
def pair(request):
    family = socket.AF_INET6 if ":" in request.param else socket.AF_INET
    try:
        srv = socket.socket(family, socket.SOCK_STREAM)
        srv.bind((request.param, 0))
    except OSError:
        pytest.skip(f"no {request.param} here")
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname()[:2], timeout=30)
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

    def broken(ends):
        raise struct.error("unpack_from requires a buffer of at least 24 bytes")
    for name in ("_linux_uids", "_mac_uids", "_win_sids"):
        monkeypatch.setattr(loopback, name, broken)
    assert loopback.owner(pair.getpeername()[:2], pair.getsockname()[:2]) is None
    assert not loopback.sock_from_you(pair, "test")


# -- many connections at once ----------------------------------------------------------------------------------------

def test_a_crowd_of_connections_shares_its_lookups(monkeypatch):
    """Anyone on this computer can open many connections. One look at the system's table answers for every
    connection waiting, so yours waits for two at most (one under way, then its own), never for a queue."""
    looks, asked = [], []

    def slow(ends):  # the first look goes on until everyone has come
        looks.append(len(ends))
        assert until(lambda: len(asked) == 40)
        time.sleep(0.2)
        return [int(peer[1]) for peer, _ in ends]
    monkeypatch.setattr(loopback, "owners", slow)
    with ThreadPoolExecutor(40) as pool:
        got = list(pool.map(lambda n: asked.append(n) or loopback.owner(("127.0.0.1", n), ("127.0.0.1", 1)), range(40)))
    assert got == list(range(40))  # each its own answer
    assert sum(looks) == 40 and len(looks) <= 4, looks


def test_waiting_for_a_lookup_takes_no_thread_of_the_event_loops(monkeypatch):
    """The event loop's threads (asyncio's executor) also ask you for passwords: connections that wait for their
    lookup take none of them."""
    go = threading.Event()
    monkeypatch.setattr(loopback, "owners", lambda ends: go.wait(10) and [loopback.me()] * len(ends))

    async def many():
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        waiting = [asyncio.ensure_future(loopback.yours(("127.0.0.1", n), ("127.0.0.1", 1))) for n in range(20)]
        await asyncio.sleep(0.1)
        try:
            assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 5) == "free"
        finally:
            go.set()
        return await asyncio.gather(*waiting)
    assert asyncio.run(many()) == [True] * 20


def test_a_caller_that_stops_waiting_leaves_the_others_their_answer(monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(loopback, "owners", lambda ends: go.wait(10) and [loopback.me()] * len(ends))

    async def two():
        first, second = (asyncio.ensure_future(loopback.yours(("127.0.0.1", n), ("127.0.0.1", 1))) for n in (1, 2))
        await asyncio.sleep(0.1)
        first.cancel()
        second_too = asyncio.ensure_future(loopback.yours(("127.0.0.1", 3), ("127.0.0.1", 1)))
        await asyncio.sleep(0.1)
        go.set()
        return await asyncio.wait_for(asyncio.gather(second, second_too), 10)
    assert asyncio.run(two()) == [True, True]


@pytest.mark.parametrize("wrong", [lambda ends: 1 / 0, lambda ends: []])
def test_a_look_that_fails_refuses_its_connections_and_the_next_one_works(monkeypatch, wrong):
    real = loopback.owners
    monkeypatch.setattr(loopback, "owners", wrong)
    assert loopback.owner(("127.0.0.1", 1), ("127.0.0.1", 2)) is None
    monkeypatch.setattr(loopback, "owners", real)
    assert loopback.owner(("127.0.0.1", 1), ("127.0.0.1", 2)) is None  # no such connection, and no hang


def test_one_look_tells_each_connection_its_owner():
    with socket.create_server(("127.0.0.1", 0)) as srv:
        clients = [socket.create_connection(srv.getsockname(), timeout=30) for _ in range(5)]
        taken = [srv.accept()[0] for _ in clients]
        ends = [(c.getpeername()[:2], c.getsockname()[:2]) for c in taken]
        ends.insert(2, (("127.0.0.1", 1), srv.getsockname()[:2]))  # one that isn't there
        assert loopback.owners(ends) == [loopback.me()] * 2 + [None] + [loopback.me()] * 3
        for s in (*clients, *taken):
            s.close()


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for lsof")
def test_lsof_is_asked_once_for_many_connections(tmp_path, monkeypatch):
    calls = tmp_path / "calls"
    lsof = tmp_path / "lsof"
    lsof.write_text(f"#!/bin/sh\necho \"$*\" >> {calls}\n"
                    "printf 'p1\\nu501\\nf9\\nn127.0.0.1:7->127.0.0.1:9\\nf10\\nn[::1]:8->[::1]:9\\n'\n"
                    "printf 'p2\\nu502\\nf9\\nn127.0.0.1:9->127.0.0.1:7\\n'\n")
    lsof.chmod(0o755)
    monkeypatch.setattr(loopback, "LSOF", str(lsof))
    v4, v6 = "127.0.0.1", "::1"
    ends = [((v4, 7), (v4, 9)), ((v6, 8), (v6, 9)), ((v4, 9), (v4, 7)), ((v4, 5), (v4, 9))]
    assert loopback._mac_uids(ends) == [501, 501, 502, None]
    assert calls.read_text().splitlines() == ["-nP -a -iTCP@127.0.0.1 -iTCP@[::1] -sTCP:ESTABLISHED -Fun"]
