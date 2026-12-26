"""Fair turns for what one SSH connection sends. asyncssh hands each channel's data to the socket as fast as the
server's window for that channel allows, and never waits for the network: a big push or upload over a slow link then
puts megabytes in front of everything else, and a connection check waits behind them until the login is taken for
lost. Here only a little is handed over at a time, one packet from each channel in turn. The rest stays with its
channel, whose own back pressure then slows the program that sends it.

This uses parts of asyncssh that aren't public, only on HPC Hub's own connections (share). Where one is missing the
connection works as without it, and HPC Hub's log says so.

What waits outside this process is only partly in reach. Linux stops at UNSENT; macOS, as far as is known, uses that
number only to say when a socket is ready, so its send buffer can hold more; a ProxyCommand's program has buffers of
its own. Checks may wait longer there, but no data waits for ever."""

import socket
import sys
import threading
import time
from contextvars import ContextVar

from . import applog

QUANTUM = 32 * 1024  # bytes a channel may send in one turn: asyncssh's largest packet
# bytes waiting in this process, and in the system's socket but not yet sent, before the channels wait. What is on
# its way doesn't count, so a long fast link is still filled
HIGH, LOW = 64 * 1024, 16 * 1024
UNSENT = 128 * 1024
READ_AHEAD = 128 * 1024  # a local program's input held in this process is at most twice this
# TCP_NOTSENT_LOWAT, which Python 3.12 has no name for. Windows has none, and keeps a small buffer of its own
NOTSENT_LOWAT = {"linux": 25, "android": 25, "darwin": 0x201}.get(sys.platform)

_CONN = ("add_channel", "_channels", "_send_deferred_packets", "_kex_complete", "_transport")
_CHAN = ("_conn", "_flush_send_buf", "_send_buf", "_send_window")

OPENS: ContextVar[list | None] = ContextVar("OPENS", default=None)  # the channels made by what runs now (_opened)


def close_late(chan) -> None:
    """Closes a channel that nobody waits for any more. While the server hasn't answered its opening, close() does
    nothing, so it is closed when the yes comes."""
    if opened := getattr(chan, "process_open_confirmation", None):
        def confirmed(*args) -> None:
            opened(*args)
            chan.close()
        chan.process_open_confirmation = confirmed
    chan.close()


class Turns:
    def __init__(self, conn):
        self.conn = conn
        self.full = False  # the transport asked to wait
        self.waiting: dict = {}  # channels with data and a window for it, the next one first -> asyncssh's own flush
        self.given = 0  # bytes the channels handed over so far
        self.got = 0  # bytes that came from the server so far
        self.heard = time.monotonic()  # when something last came from the server
        self.excused = 0  # late checks in a row that moves_data() answered for (ssh_async._check)
        self.round = 0  # how many excuses were given so far: a check notes it when it begins
        self._counts = threading.Lock()
        self.asked_on = False  # a late check still waits for its answer
        self._busy = self._told = False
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
        self.got += len(data)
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
        if (channels := OPENS.get()) is not None:
            channels.append(chan)
        return self._add(chan)

    def _hold(self, chan) -> None:
        if missing := [name for name in _CHAN if not hasattr(chan, name)]:
            if not self._told:
                self._told = True
                _lacks(missing)
            return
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
        if had and chan._send_window:
            self.waiting.setdefault(chan, flush)
        self._go_round(chan)
        if chan._send_buf or not had:  # what is left waits, for its turn or for the server's window: its writer hears
            self._give(chan, flush, 0)

    def _go_round(self, asks=None) -> None:
        """Turns while there is room. asks: the channel that is written to; only its own failure goes to its writer."""
        if self._busy:
            return
        self._busy = True
        try:
            while self.waiting and self._room():
                chan = next(iter(self.waiting))
                flush = self.waiting.pop(chan)
                if not (chan._send_buf and chan._conn):  # it was closed meanwhile
                    continue
                try:
                    self._give(chan, flush, QUANTUM)
                except Exception as e:  # noqa: BLE001 - said, or raised to the one it belongs to
                    if chan is asks:
                        raise
                    self._broke(chan, e)
                    continue
                if chan._send_buf and chan._send_window:
                    self.waiting.setdefault(chan, flush)  # there already when its writer wrote during the turn
        finally:
            self._busy = False

    @staticmethod
    def _broke(chan, e: Exception) -> None:
        """What a channel sends can't be trusted to be whole any more: it is closed, so its own program hears of it."""
        applog.note(f"ssh: sending on a channel failed, so it is closed: {type(e).__name__}: {e}")
        try:
            chan.abort()
        except Exception as again:  # noqa: BLE001 - the other channels go on either way
            applog.note(f"ssh: closing that channel failed too: {type(again).__name__}: {again}")

    @property
    def moved(self) -> int:
        """Bytes both ways: the answer to a check waits in the server behind a big output as well."""
        return self.given + self.got

    def moves_data(self, before: int, within: float) -> bool:
        """A big transfer really moved since `moved` was `before` (data that only waits, for a program that reads
        nothing, doesn't count), and the server was heard in the last `within` seconds: so it is there."""
        return self.moved - before > HIGH and time.monotonic() - self.heard < within

    def excuse(self, began: int, most: int) -> bool:
        """Whether one more late check in a row, that began in that round, is excused. Checks that ran at the same time
        as an excused one are its round, so together they count once. A number, not a time: Windows' clock moves only
        every 16 ms."""
        with self._counts:
            if began == self.round:
                if self.excused >= most:
                    return False
                self.excused += 1
                self.round += 1
            return True


def _lacks(missing: list[str]) -> None:
    applog.note(f"ssh: this asyncssh has no {', '.join(missing)}: a big transfer can hold up the connection")


def share(conn) -> Turns | None:
    """Fair turns on this connection (asyncssh's, just made), and on the one to a jump host it goes through. One that
    has them already, as a jump host's that several connections share, keeps those."""
    if (turns := getattr(conn, "hpc_hub_turns", None)) is not None:
        return turns
    if missing := [name for name in _CONN if not hasattr(conn, name)]:
        _lacks(missing)
        return None
    transport = conn._transport
    if (outer := transport.get_extra_info("connection")) is not None:
        share(outer)
    turns = conn.hpc_hub_turns = Turns(conn)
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
