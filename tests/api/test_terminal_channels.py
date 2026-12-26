"""Terminals the backend runs itself (Windows): a PTY channel on the asyncssh login, streamed as events."""

import asyncio
import base64
import threading
import time

import pytest

pytest.importorskip("asyncssh")

from hpc_hub.api.methods import terminals  # noqa: E402
from hpc_hub.core import ssh_async  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from tests import fake_sshd  # noqa: E402


class FakeHub:
    def __init__(self, ssh):
        self.s = type("S", (), {"ssh": ssh, "allocation": None})()
        self.events: list[tuple[str, dict]] = []
        self.ended = threading.Event()

    def connected(self, cluster):
        if cluster != "t":
            raise RuntimeError(f"Connect to {cluster} first")
        return self.s

    def emit(self, name, data):
        self.events.append((name, data))
        if name == "term-exit":
            self.ended.set()

    def output(self, cid) -> bytes:
        return b"".join(base64.b64decode(d["data"]) for n, d in list(self.events) if n == "term-data"
                        and d["id"] == cid)


@pytest.fixture
def hub(sshd, monkeypatch):
    cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port)
    master = ssh_async.AsyncSshMaster(cfg, "u", {}, print,
                                      lambda p: fake_sshd.PASSWORD if "Password" in p else "1")
    master.start(timeout=30)
    h = FakeHub(master)
    monkeypatch.setattr(terminals, "hub", lambda: h)
    yield h
    master.stop()


def wait_for(h, cid, text: bytes):
    deadline = time.monotonic() + 30
    while text not in h.output(cid) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert text in h.output(cid), h.output(cid)


def test_command_says_channel_and_it_runs(hub):
    argv = terminals.command("t", session="build")["argv"]
    assert argv[:2] == [ssh_async.CHANNEL, "t"]
    cid = terminals.open_channel(argv, 90, 20)
    wait_for(hub, cid, b"pty xterm-256color 90x20 ")
    terminals.resize(cid, 100, 30)
    wait_for(hub, cid, b"size 100x30")
    terminals.write(cid, "ls\n")
    wait_for(hub, cid, b"echo ls")
    terminals.close(cid)
    assert hub.ended.wait(10)
    assert hub.events[-1][0] == "term-exit" and hub.events[-1][1]["id"] == cid
    terminals.write(cid, "late\n")  # after the end: ignored


def test_only_channel_argv(hub):
    with pytest.raises(ValueError):
        terminals.open_channel(["ssh", "-tt", "host"])
    with pytest.raises(RuntimeError, match="Connect to"):
        terminals.open_channel([ssh_async.CHANNEL, "other", ""])


# 2026-11-30 report: Claude lagged in a Windows terminal. Output was written to the window on the SSH loop's thread,
# which also carries every key typed: a busy pipe to the window held both up.

def test_output_goes_out_merged_in_order_and_the_end_after_it():
    merge = terminals._Outbox.merge
    assert merge([(1, b"a", None), (1, b"b", None), (2, b"x", None), (1, b"c", None), (1, None, 0)]) == [
        ("data", 1, b"ab"), ("data", 2, b"x"), ("data", 1, b"c"), ("exit", 1, 0)]
    big = b"z" * terminals.MERGE_MAX
    assert [len(p) for k, c, p in merge([(1, big, None), (1, b"more", None)])] == [len(big), 4]


def test_a_slow_window_never_holds_up_the_ssh_loop(hub):
    slow, goes_on = threading.Event(), threading.Event()

    def emit(name, data):  # the window takes this one only once all the keys are out
        FakeHub.emit(hub, name, data)
        if name == "term-data":
            slow.set()
            goes_on.wait(120)
    hub.emit = emit
    cid = terminals.open_channel(terminals.command("t", session="build")["argv"], 90, 20)
    assert slow.wait(30)
    for n in range(5):  # keys typed while the window is busy go out at once
        terminals.write(cid, f"echo {n}\n")
        ssh_async.call(asyncio.sleep(0), 30)  # the loop answers: it isn't stuck writing to the window
    assert not goes_on.is_set()
    goes_on.set()
    wait_for(hub, cid, b"echo 4")  # and everything shows, in order
    out = hub.output(cid)
    assert out.index(b"echo 0") < out.index(b"echo 4")
    terminals.close(cid)
    assert hub.ended.wait(10)


# keys typed into a Windows terminal come as numbered notifications, handled on several threads

class Keys:
    def __init__(self):
        self.got = []

    def write(self, data):
        self.got.append(data)


def test_numbered_keys_are_written_in_typed_order(monkeypatch):
    ch = Keys()
    monkeypatch.setitem(terminals._channels, 9001, ch)
    for seq, data in ((2, "b"), (3, "c"), (1, "a"), (5, "e"), (4, "d")):  # threads finish in any order
        terminals.write(9001, data, seq)
    assert ch.got == ["a", "b", "c", "d", "e"]
    terminals.write(9001, "a", 1)  # the same keys twice: written once
    assert ch.got == ["a", "b", "c", "d", "e"]
    terminals._keys.pop(9001, None)


def test_keys_from_many_threads_at_once_keep_their_order(monkeypatch):
    ch = Keys()
    monkeypatch.setitem(terminals._channels, 9002, ch)
    seqs = list(range(1, 201))
    import random
    random.Random(4).shuffle(seqs)
    ts = [threading.Thread(target=terminals.write, args=(9002, f"{n},", n)) for n in seqs]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert "".join(ch.got) == "".join(f"{n}," for n in range(1, 201))
    terminals._keys.pop(9002, None)


def test_keys_without_a_number_are_written_at_once_as_before(monkeypatch):
    ch = Keys()
    monkeypatch.setitem(terminals._channels, 9003, ch)
    terminals.write(9003, "ls\n")
    assert ch.got == ["ls\n"]
