"""Fair turns for what one SSH connection sends. asyncssh hands each channel's data to the socket as fast as the
server's window for that channel allows, and never waits for the network: a big push or upload over a slow link then
puts megabytes in front of everything else, and a connection check waits behind them until the login is taken for
lost. Here only a little is handed over at a time, one packet from each channel in turn. The rest stays with its
channel, whose own back pressure then slows the program that sends it.

This uses parts of asyncssh that aren't public, only on HPC Hub's own connections (share). Where one is missing the
connection works as without it, and HPC Hub's log says so."""

import asyncio
import socket
import sys
import time
from collections import deque

from . import applog

QUANTUM = 32 * 1024  # bytes a channel may send in one turn: asyncssh's largest packet
# bytes waiting in this process, and in the system's socket but not yet sent, before the channels wait. What is on
# its way doesn't count, so a long fast link is still filled
HIGH, LOW = 64 * 1024, 16 * 1024
UNSENT = 128 * 1024
READ_AHEAD = 128 * 1024  # a local program's input held here is at most twice this (small_reads)
# TCP_NOTSENT_LOWAT, which Python 3.12 has no name for. Windows has none, and keeps a small buffer of its own
NOTSENT_LOWAT = {"linux": 25, "android": 25, "darwin": 0x201}.get(sys.platform)

_CONN = ("add_channel", "_channels", "_send_deferred_packets", "_kex_complete", "_transport")
_CHAN = ("_conn", "_flush_send_buf", "_send_buf", "_send_window")


class Turns:
    def __init__(self, conn):
        self.conn = conn
        self.full = False  # the transport asked to wait
        self.waiting: deque = deque()  # channels with data and a window for it
        self.given = 0  # bytes the channels handed over so far
        self.heard = time.monotonic()  # when something last came from the server
        self._busy = False
        self._later, self._add, self._receive = conn._send_deferred_packets, conn.add_channel, conn.data_received
        conn.data_received = self._came
        conn.pause_writing, conn.resume_writing = self._pause, self._resume
        conn._send_deferred_packets, conn.add_channel = self._keys_agreed, self._new_channel
        for chan in conn._channels.values():  # a jump host's has the one that our connection goes through
            self._hold(chan)

    def _room(self) -> bool:
        return not self.full and self.conn._kex_complete  # while new keys are agreed asyncssh would only pile it up

    def _came(self, data: bytes, datatype=None) -> None:
        self.heard = time.monotonic()
        self._receive(data, datatype)

    def _pause(self) -> None:
        self.full = True

    def _resume(self) -> None:
        self.full = False
        self._go_round()

    def _keys_agreed(self) -> None:
        self._later()
        self._go_round()

    def _new_channel(self, chan) -> int:
        self._hold(chan)
        return self._add(chan)

    def _hold(self, chan) -> None:
        if all(hasattr(chan, name) for name in _CHAN):
            flush = chan._flush_send_buf
            chan._flush_send_buf = lambda: self._wants(chan, flush)

    def _give(self, chan, flush, most: int) -> None:
        """asyncssh's own flush, with at most this much of the window. With 0 it still tells the channel's writer to
        wait, and sends the end of a channel that has no data left."""
        kept = max(0, chan._send_window - most)
        chan._send_window -= kept
        had = chan._send_window
        try:
            flush()
        finally:
            self.given += had - chan._send_window
            chan._send_window += kept

    def _wants(self, chan, flush) -> None:
        had = bool(chan._send_buf)
        if had and chan._send_window and all(c is not chan for c, _ in self.waiting):
            self.waiting.append((chan, flush))
        self._go_round()
        if chan._send_buf or not had:  # what is left waits, for its turn or for the server's window: its writer hears
            self._give(chan, flush, 0)

    def _go_round(self) -> None:
        if self._busy:
            return
        self._busy = True
        try:
            while self.waiting and self._room():
                chan, flush = self.waiting.popleft()
                if chan._send_buf and chan._conn:  # else it was closed meanwhile
                    self._give(chan, flush, QUANTUM)
                    if chan._send_buf and chan._send_window:
                        self.waiting.append((chan, flush))
        finally:
            self._busy = False

    def takes_data(self, given: int, within: float) -> bool:
        """A big transfer went on since given was read, and the server was heard in the last `within` seconds: it takes
        the data, so it is there."""
        sends = self.full or self.given - given > HIGH or any(c._send_buf for c in list(self.conn._channels.values()))
        return sends and time.monotonic() - self.heard < within


def share(conn) -> Turns | None:
    """Fair turns on this connection (asyncssh's, just made), and on the one to a jump host it goes through."""
    if missing := [name for name in _CONN if not hasattr(conn, name)]:
        applog.note(f"ssh: this asyncssh has no {', '.join(missing)}: a big transfer can hold up the connection")
        return None
    transport = conn._transport
    if (outer := transport.get_extra_info("connection")) is not None:
        share(outer)
    turns = Turns(conn)
    out = transport
    if not hasattr(out, "set_write_buffer_limits"):  # a ProxyCommand's: asyncio tells it, not the connection, to wait
        out = getattr(transport, "_stdin", None)
        transport.pause_writing, transport.resume_writing = turns._pause, turns._resume
    if out is not None:
        out.set_write_buffer_limits(HIGH, LOW)
    sock = transport.get_extra_info("socket")
    if sock is not None and NOTSENT_LOWAT is not None:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, NOTSENT_LOWAT, UNSENT)
        except OSError:  # quiet: not TCP, or a system without it: the limits above still hold
            pass
    return turns


def small_reads(reader: asyncio.StreamReader) -> None:
    """After the request line, which may be long, a local program's input is read only a little ahead of what the
    cluster takes: a push of any size must not gather here."""
    if hasattr(reader, "_limit"):
        reader._limit = READ_AHEAD
