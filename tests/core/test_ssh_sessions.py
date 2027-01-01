"""The closed login against OpenSSH's own server, whose sessions on one connection (MaxSessions) are all taken: what
the server really answers, and that each way to open a session waits for a free one and never runs a command twice."""

import asyncio
import contextlib
import getpass
import inspect
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

asyncssh = pytest.importorskip("asyncssh")

from hpc_hub.connect import network  # noqa: E402
from hpc_hub.connect.session import ClusterSession  # noqa: E402
from hpc_hub.core import fastshell, ssh, ssh_async, ssh_bridge, ssh_keeper, stall  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from hpc_hub.files import remote_fs  # noqa: E402
from tests.core.test_ssh_turns import Link  # noqa: E402
from tests.helpers import closed_port, until  # noqa: E402

SSHD = next((p for p in ("/usr/sbin/sshd", "/usr/local/sbin/sshd") if os.path.exists(p)), "")
pytestmark = pytest.mark.skipif(not (sys.platform == "linux" and SSHD), reason="needs Linux's OpenSSH server (sshd)")
SESSIONS = 3


def children(pid: int) -> list[int]:
    """The programs pid started, and those they started in turn."""
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, check=True).stdout
    pairs = [tuple(map(int, line.split())) for line in out.splitlines()]
    found, new = [], [pid]
    while new:
        new = [p for p, parent in pairs if parent in new]
        found += new
    return found


def end(pids: list[int]) -> None:
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


@pytest.fixture
def server(tmp_path, monkeypatch):
    """This test's own sshd: its own keys and settings, a made-up home, ended by its number. (sshd, port)"""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("host", "me"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / name)], check=True)
    port = closed_port()  # until this sshd opens it
    (tmp_path / "conf").write_text(
        f"Port {port}\nListenAddress 127.0.0.1\nHostKey {tmp_path}/host\nAuthorizedKeysFile {tmp_path}/me.pub\n"
        "PidFile none\nStrictModes no\nUsePAM no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
        f"PermitUserRC no\nPrintMotd no\nSubsystem sftp internal-sftp\nMaxSessions {SESSIONS}\nSetEnv HOME={home}\n")
    with open(tmp_path / "log", "w") as log:
        p = subprocess.Popen([SSHD, "-D", "-e", "-f", str(tmp_path / "conf")], stderr=log, stdin=subprocess.DEVNULL)
    try:
        for _ in range(600):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                assert p.poll() is None, (tmp_path / "log").read_text()
                time.sleep(0.05)
        (tmp_path / "known_hosts").write_text(f"* {(tmp_path / 'host.pub').read_text()}")
        monkeypatch.setattr(ssh_async, "KNOWN_HOSTS", tmp_path / "known_hosts")
        monkeypatch.setattr(ssh_async, "SYSTEM_KNOWN_HOSTS", tmp_path / "none")
        monkeypatch.setattr(ssh_async, "OPTIONS", {"agent_path": None, "config": []})
        yield p, port
    finally:
        end([*children(p.pid), p.pid])
        p.wait(10)


@pytest.fixture
def full(server, tmp_path):
    """A login whose sessions are all taken. free(after) gives one back."""
    m = ssh_async.AsyncSshMaster(
        ClusterConfig(id="t", name="Test", host="127.0.0.1", port=server[1], ssh_key=str(tmp_path / "me")),
        getpass.getuser(), {}, lambda line: None)
    m.start(timeout=30)
    held = [ssh_async.call(m._conn.create_process("cat"), 30) for _ in range(SESSIONS)]
    m.sshd = server[0].pid
    m.free = lambda after=0.0: threading.Timer(after, lambda: ssh_async.soon(held.pop().stdin.write_eof)).start()
    yield m
    m.stop()


def quick_shells(m, count: int) -> list:
    """That many quick shells open and idle."""
    taken = [m._take_shell() for _ in range(count * ssh_async.SLOTS)]
    assert None not in taken and len(m._open) == count
    for shell in taken:
        m._return_shell(shell)
    return list(dict.fromkeys(taken))


@pytest.fixture
def with_shells(full):
    """The same, where two of the three sessions are quick shells with nothing to do."""
    full.free()
    full.free()
    for _ in range(300):
        try:
            quick_shells(full, 2)
            break
        except AssertionError:  # the server hasn't freed both yet
            full.close_shells()
            full._fast_off_until = 0.0
            time.sleep(0.1)
    assert len(full._open) == 2
    yield full


def download(m, tmp_path, name="got") -> subprocess.Popen:
    (tmp_path / "f").write_bytes(b"\0text\xff")
    (tmp_path / f"{name}.part").touch()
    argv = m.get_argv(f":{tmp_path}/f", str(tmp_path / f"{name}.part"))
    return subprocess.Popen(argv, env=ssh_bridge.env_for(argv), stdin=subprocess.PIPE, stderr=subprocess.PIPE)


def ask_download(m, tmp_path):
    p = download(m, tmp_path)
    assert p.communicate(timeout=20)[1] == b"" and p.returncode == 0
    assert (tmp_path / "got.part").read_bytes() == b"\0text\xff"


def ask_terminal(m, tmp_path):
    said, ended = [], threading.Event()
    m.open_channel("echo in a terminal", 80, 24, said.append, lambda _code: ended.set())
    assert ended.wait(20) and b"in a terminal" in b"".join(said)


def ask_command(m, tmp_path):
    res = m._run_plain(f"echo ran >> {tmp_path}/ran; echo done", 20)
    assert res.stdout == "done\n" and (tmp_path / "ran").read_text() == "ran\n"


def ask_bridged(m, tmp_path):
    argv = m.argv(f"echo ran >> {tmp_path}/ran; cat")
    res = subprocess.run(argv, env=ssh_bridge.env_for(argv), input=b"in", capture_output=True, timeout=20)
    assert res.stdout == b"in" and (tmp_path / "ran").read_text() == "ran\n"


def ask_stream(m, tmp_path):
    with m.open_stream("cat") as stream:
        stream.settimeout(10)
        stream.sendall(b"hello")
        assert stream.recv(100) == b"hello"


@pytest.mark.parametrize("ask", [ask_download, ask_terminal, ask_command, ask_bridged, ask_stream])
def test_a_quick_shell_with_nothing_to_do_makes_room(with_shells, tmp_path, ask):
    ask(with_shells, tmp_path)
    assert len(with_shells._open) == with_shells._shells == 1
    assert with_shells.run("echo quick").stdout == "quick\n" and not with_shells._short


def test_a_quick_shell_at_work_is_never_closed(with_shells, tmp_path):
    m, got = with_shells, []
    shells = [m._take_shell() for _ in range(ssh_async.SLOTS + 1)]
    assert len(set(shells)) == 2  # both have a command

    def work(shell, i):
        got.append(shell.run(f"echo {i} >> {tmp_path}/worked; sleep 4; echo {i}", 30).stdout)
        m._return_shell(shell)
    threads = [threading.Thread(target=work, args=(s, i)) for i, s in enumerate(shells)]
    for t in threads:
        t.start()
    p = download(m, tmp_path)
    time.sleep(2.5)
    assert p.poll() is None and len(m._open) == 2 and not got
    for t in threads:
        t.join(20)
    assert p.wait(60) == 0
    each = [str(i) for i in range(len(shells))]
    assert sorted(x.strip() for x in got) == each == sorted((tmp_path / "worked").read_text().split())


def test_the_last_quick_shell_stays_for_quick_commands(with_shells, tmp_path, monkeypatch):
    """More of them than it runs at once wait their turn there, while something waits for a session."""
    m = with_shells
    ssh_async.call(ssh_async._process(m._conn, "cat", wanting=m._wanting, encoding=None), 20)
    last, off = list(m._open), m._fast_off_until
    p, got = download(m, tmp_path), []
    until(lambda: m._short)
    asked = [threading.Thread(target=lambda i=i: got.append(m.run(f"sleep 0.3; echo {i} >> {tmp_path}/ran; echo {i}")))
             for i in range(10)]
    for t in asked:
        t.start()
    for t in asked:
        t.join(30)
    each = sorted(str(i) for i in range(10))
    assert sorted(r.stdout.strip() for r in got) == each == sorted((tmp_path / "ran").read_text().split())
    assert p.poll() is None and list(m._open) == last and last[0].alive
    assert m._fast_off_until == off  # none asked for a session that the download waits for
    assert not m._using[last[0]] and m._idle == last * ssh_async.SLOTS
    m.free()
    assert p.wait(60) == 0


def test_a_command_that_has_its_session_keeps_no_shell_from_opening(with_shells, tmp_path):
    m, ran = with_shells, tmp_path / "ran"
    command = f"echo ran >> {ran}; while [ ! -e {tmp_path}/go ] && [ $SECONDS -lt 110 ]; do sleep 0.1; done"
    long = threading.Thread(target=m._run_plain, args=(command, 120))
    long.start()
    until(lambda: ran.exists() and ran.read_text() and not m._short)
    assert ran.read_text() == "ran\n" and long.is_alive() and not m._short
    m.free()
    time.sleep(0.5)
    assert len(quick_shells(m, 2)) == 2 and long.is_alive()
    (tmp_path / "go").touch()
    long.join(30)


def quick_commands(m, tmp_path, count: int, seconds: float, timeout: float = 30) -> list[str]:
    """What that many quick commands at once say; each runs once."""
    got = []

    def ask(i):
        try:
            res = m.run(f"echo {i} >> {tmp_path}/ran; sleep {seconds}; echo {i}", timeout)
            got.append(res.stdout.strip() or res.stderr)
        except subprocess.TimeoutExpired:
            got.append("timeout")
    asked = [threading.Thread(target=ask, args=(i,)) for i in range(count)]
    for t in asked:
        t.start()
    for t in asked:
        t.join(60)
    ran = (tmp_path / "ran").read_text().split()
    assert len(ran) == len(set(ran))
    return got


def test_quick_commands_wait_for_a_place_and_close_no_shell(with_shells, tmp_path):
    """More than the open shells take, and no other session is free: longer than a refused one is asked for again."""
    m, shells = with_shells, set(with_shells._open)
    count = 3 * 2 * ssh_async.SLOTS
    got = quick_commands(m, tmp_path, count, 3)
    assert sorted(got) == sorted(str(i) for i in range(count))
    assert m._open == shells and not m._short
    assert not +m._using and len(m._idle) == 2 * ssh_async.SLOTS


def test_a_quick_command_takes_a_session_that_gets_free_before_a_place_does(with_shells, monkeypatch):
    m = with_shells
    taken = [m._take_shell() for _ in range(2 * ssh_async.SLOTS)]
    m.free(1)
    monkeypatch.setattr(ssh, "PLACE_WAIT", 120)
    began = time.monotonic()
    assert m.run("echo quick", 30).stdout == "quick\n" and time.monotonic() - began < 40
    for shell in taken:
        m._return_shell(shell)


@pytest.mark.parametrize("plain_free", [True, False])
def test_a_quick_command_that_gets_no_place_in_time_says_that_it_never_ran(with_shells, tmp_path, monkeypatch,
                                                                         plain_free):
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (0.1, 0.1))
    monkeypatch.setattr(ssh, "PLACE_WAIT", 2.0)
    monkeypatch.setattr(ssh, "NO_SHELL_WAIT", 120.0)  # the longer wait, which is for when no quick shell is open
    m = with_shells
    if not plain_free:
        for _ in range(ssh.PLAIN_SESSIONS):
            m._plain.acquire()
        end = threading.Timer(60, m._plain.release, (ssh.PLAIN_SESSIONS,))  # so a wait without an end fails here
        end.daemon = True
        end.start()
    taken = [m._take_shell() for _ in range(2 * ssh_async.SLOTS)]
    began = time.monotonic()
    res = m.run(f"echo ran >> {tmp_path}/ran", 30)
    assert res.returncode == 255 and ssh.REFUSED in res.stderr and "never ran" in res.stderr
    assert 1.5 < time.monotonic() - began < 40
    for shell in taken:
        m._return_shell(shell)
    assert m.run("echo quick").stdout == "quick\n" and not (tmp_path / "ran").exists()


def test_a_quick_command_has_its_whole_time_however_late_it_starts(with_shells, tmp_path, monkeypatch):
    monkeypatch.setattr(ssh, "PLACE_WAIT", 60.0)
    m = with_shells
    taken = [m._take_shell() for _ in range(2 * ssh_async.SLOTS)]
    threading.Timer(9, m._return_shell, (taken.pop(),)).start()
    assert quick_commands(m, tmp_path, 1, 3, timeout=8) == ["0"]
    for shell in taken:
        m._return_shell(shell)


def test_it_has_its_whole_time_also_while_something_waits_for_a_session(with_shells, tmp_path, monkeypatch):
    monkeypatch.setattr(ssh, "PLACE_WAIT", 60.0)
    m = with_shells
    with m._wanting() as refused:
        assert refused() and not refused() and m._short and len(m._open) == 1
        ssh_async.call(ssh_async._process(m._conn, "cat", encoding=None), 20)  # the session that got free
        taken = [m._take_shell() for _ in range(ssh_async.SLOTS)]
        threading.Timer(9, lambda: [m._return_shell(shell) for shell in taken]).start()
        got = quick_commands(m, tmp_path, ssh_async.SLOTS, 3, timeout=8)
    assert sorted(got) == sorted(str(i) for i in range(ssh_async.SLOTS))


def test_a_quick_command_leaves_the_next_session_to_what_waits_for_one(with_shells, monkeypatch):
    m = with_shells
    with m._wanting() as refused:
        assert refused() and not refused() and m._short and len(m._open) == 1
        taken = [m._take_shell() for _ in range(ssh_async.SLOTS)]
        assert None not in taken
        asked, plain = [], m._try_plain
        monkeypatch.setattr(m, "_try_plain", lambda *a: (asked.append(a), plain(*a))[1])
        threading.Timer(0.5, m._return_shell, (taken.pop(),)).start()
        assert m.run("echo quick").stdout == "quick\n" and not asked
        for shell in taken:
            m._return_shell(shell)


def connection(m) -> list[int]:
    """The sshd processes of this login."""
    return children(m.sshd)


@pytest.mark.parametrize("fast", [True, False])
def test_a_command_whose_connection_drops_after_it_ran_says_that_the_connection_broke(with_shells, tmp_path, fast):
    m = with_shells
    m.close_shells()
    m._fast_off_until = time.monotonic() + 60
    got = []
    line = f"echo ran > {tmp_path}/ran; echo part; sleep 20"
    ask = threading.Thread(target=lambda: got.append(m.run(line, 60, fast)))
    ask.start()
    until(lambda: (tmp_path / "ran").exists())
    end(connection(m))
    ask.join(30)
    assert got and got[0].returncode == 255 and " broke: " in got[0].stderr


def all_taken(m) -> list:
    """No session and no place left, and some wait for one."""
    taken = [m._take_shell() for _ in range(2 * ssh_async.SLOTS)]
    for _ in range(ssh.PLAIN_SESSIONS):
        m._plain.acquire()
    for _ in range(3):
        threading.Thread(target=m.run, args=("true", 60), daemon=True).start()
    until(lambda: len(m._queue) == 3)
    assert None not in taken and len(m._queue) == 3
    return taken


@pytest.mark.parametrize("busy", [True, False])
def test_a_connection_that_works_is_healthy_also_when_all_places_are_taken(with_shells, busy, monkeypatch):
    monkeypatch.setattr(ssh, "PLACE_WAIT", 120)
    m = with_shells
    if busy:
        all_taken(m)
    s = ClusterSession(m.cfg, None, SimpleNamespace(log=lambda *_: None, state_changed=lambda *_: None))
    s.ssh, began = m, time.monotonic()
    assert s.healthy() and network.link_works(m) and time.monotonic() - began < 40


@pytest.mark.parametrize("shells", ["busy", "idle", "none"])
def test_a_dead_connection_is_noticed_as_soon_when_all_places_are_taken(with_shells, shells, monkeypatch):
    monkeypatch.setattr(ssh, "PLACE_WAIT", 120)
    call = ssh_async.call  # it would end a check without a time of its own 10 s later: here only after 2 minutes
    monkeypatch.setattr(ssh_async, "call", lambda what, timeout=None: call(what, timeout and timeout + 120))
    m = with_shells
    if shells == "busy":
        all_taken(m)
    elif shells == "none":
        m.close_shells()
        time.sleep(0.5)
    stopped = connection(m)
    for pid in stopped:
        os.kill(pid, signal.SIGSTOP)  # it is there, and answers nothing
    began = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        m.on_login(ssh.CHECK, timeout=2)
    assert 1.5 < time.monotonic() - began < 40
    end(stopped)
    until(lambda: not m.alive())
    assert m.on_login(ssh.CHECK, timeout=30).returncode == 255


def test_long_commands_wait_for_our_own_to_end_when_the_server_refuses_them(with_shells, tmp_path, monkeypatch):
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (0.3, 0.7))
    m = with_shells
    m.close_shells()
    got = []
    asked = [threading.Thread(target=lambda i=i: got.append(m.run(f"sleep 1; echo {i}", 90))) for i in range(8)]
    for t in asked:
        t.start()
    for t in asked:
        t.join(40)
    assert sorted(r.stdout.strip() or r.stderr for r in got) == [str(i) for i in range(8)] and not m._plain_open


@pytest.mark.parametrize("fast", [True, False])
def test_a_command_of_ours_that_has_just_ended_counts_too(full, tmp_path, monkeypatch, fast):
    """Ours ends between two tries, and something else takes its session before the next one."""
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (0.2, 2.5))
    m, got = full, []
    m._fast_off_until = time.monotonic() + 60
    m.free()
    ours = threading.Thread(target=lambda: m.run(f"echo > {tmp_path}/on; sleep 1", 90, False))
    ours.start()
    until(lambda: (tmp_path / "on").exists())
    ask = threading.Thread(target=lambda: got.append(m.run(f"echo x >> {tmp_path}/ran; echo late", 90, fast)))
    ask.start()
    ours.join()
    for _ in range(200):
        try:
            other = ssh_async.call(m._conn.create_process("cat"), 20)
            break
        except asyncssh.ChannelOpenError:
            time.sleep(0.02)
    assert not got and not m._plain_open
    time.sleep(2.5)
    ssh_async.soon(other.stdin.write_eof)
    ask.join(40)
    assert got[0].stdout == "late\n" and (tmp_path / "ran").read_text() == "x\n"


def test_a_long_command_says_soon_that_others_hold_every_session(full, monkeypatch):
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (0.1, 0.2))
    began = time.monotonic()
    res = full.run("echo long", 90)
    assert "never ran" in res.stderr and time.monotonic() - began < 40  # not the 90 s


def test_the_app_waits_longer_than_a_command_may_take_with_its_wait(monkeypatch):
    opening = inspect.signature(fastshell.FastShell.__init__).parameters["timeout"].default
    asked = []
    monkeypatch.setattr(ssh_keeper, "_rpc", lambda state, msg, timeout: asked.append(timeout) or {"kind": "none"})
    m = SimpleNamespace(_get_state=lambda: {"port": 1}, cfg=SimpleNamespace(id="x"))
    for seconds, wait in ((60, ssh.NO_SHELL_WAIT), (300, 300)):
        assert ssh.place_wait(seconds) <= ssh.longest_wait(seconds) == wait
        ssh_keeper.PersistentSshMaster._remote_cmd(m, "run", "true", seconds, ["true"], {})
        assert asked.pop() >= opening + wait + seconds + 10 + 5  # some to spare


def test_quick_commands_go_on_in_the_open_shell_while_something_waits_for_a_session(with_shells, monkeypatch):
    """However long that lasts: none asks for a session, and each has its turn."""
    m = with_shells
    order, wrong, start, plain = [], [], time.monotonic(), m._try_plain
    monkeypatch.setattr(m, "_try_plain", lambda *a: (wrong.append("asked for a session"), plain(*a))[1])

    def each_had_several():
        return min(order.count(("done", i)) for i in range(3 * ssh_async.SLOTS)) > 1

    def overtaken(at):
        """How many commands asked later than this one and were done before it."""
        later, n = set(), 0
        for what, i in order[at + 1:order.index(("done", order[at][1]), at)]:
            if what == "asks":
                later.add(i)
            elif i in later:
                n += 1
        return n

    def page(i):
        while (took := time.monotonic() - start) < 12 or took < 60 and not each_had_several():
            order.append(("asks", i))
            res = m.run(f"sleep 0.5; echo {i}")
            order.append(("done", i))
            if res.stdout != f"{i}\n":
                wrong.append(res.stderr)
    with m._wanting() as refused:
        assert refused() and not refused() and len(m._open) == 1
        pages = [threading.Thread(target=page, args=(i,)) for i in range(3 * ssh_async.SLOTS)]
        for t in pages:
            t.start()
        for t in pages:
            t.join(100)
    # each had several turns, and none waited while the others had two and more: about 3 s, on any computer
    assert not wrong and each_had_several(), (wrong, order)
    assert max(overtaken(at) for at, (what, _) in enumerate(order) if what == "asks") <= 2 * len(pages), order


def test_a_quick_command_takes_a_session_as_soon_as_nothing_waits_for_one(with_shells, monkeypatch):
    m, got, asked = with_shells, [], []
    plain = m._try_plain
    monkeypatch.setattr(m, "_try_plain", lambda *a: (asked.append(a), plain(*a))[1])
    with m._wanting() as refused:
        assert refused() and not refused()
        taken = [m._take_shell() for _ in range(ssh_async.SLOTS)]
        ask = threading.Thread(target=lambda: got.append(m.run("echo quick").stdout))
        ask.start()
        time.sleep(sum(ssh_async.REFUSED_WAITS) + 2)
        assert not got and not asked
    ask.join(30)
    assert got == ["quick\n"] and len(asked) == 1
    for shell in taken:
        m._return_shell(shell)


def test_a_burst_while_no_quick_shell_opens_waits_longer(with_shells, tmp_path, monkeypatch):
    monkeypatch.setattr(ssh, "PLACE_WAIT", 1.0)
    m = with_shells
    m.close_shells()
    m._fast_off_until = time.monotonic() + 60
    count = 8
    assert sorted(quick_commands(m, tmp_path, count, 1)) == sorted(str(i) for i in range(count))
    assert not m._open


@pytest.mark.parametrize("late", [False, True])
def test_a_long_command_waits_for_its_turn_and_then_has_its_whole_time(with_shells, tmp_path, monkeypatch, late):
    """late: a place gets free only after the time it waits for one, so it gives up and never runs."""
    monkeypatch.setattr(ssh_async, "place_wait", lambda timeout: 3.0 if late else 60.0)
    m = with_shells
    for _ in range(ssh.PLAIN_SESSIONS):
        m._plain.acquire()
    free = threading.Timer(6 if late else 9, m._plain.release, (ssh.PLAIN_SESSIONS,))
    free.start()
    res = m.run(f"echo ran >> {tmp_path}/ran; sleep 3; echo long", 8, fast=False)
    if late:
        assert res.returncode == 255 and "never ran" in res.stderr
    else:
        assert res.stdout == "long\n"
    free.join()
    assert m.run("echo next", fast=False).stdout == "next\n" and (tmp_path / "ran").exists() != late


@pytest.mark.parametrize("late", [False, True])
def test_a_command_on_the_node_has_its_whole_time_once_a_place_there_is_free(with_shells, tmp_path, monkeypatch, late):
    monkeypatch.setattr(ssh_async, "place_wait", lambda timeout: 3.0 if late else 60.0)
    m = with_shells
    node = m._take_shell()
    monkeypatch.setattr(m, "work_node", "n1")
    monkeypatch.setattr(m, "_shell_on", lambda name: node)
    busy = [threading.Thread(target=node.run, args=(f"touch {tmp_path}/busy{i}; sleep {6 if late else 9}", 60))
            for i in range(ssh_async.SLOTS)]
    for t in busy:
        t.start()
    assert until(lambda: len(list(tmp_path.glob("busy*"))) == ssh_async.SLOTS)
    res = m.run(f"echo ran >> {tmp_path}/ran; sleep 3; echo node", 8)
    monkeypatch.setattr(ssh_async, "place_wait", lambda timeout: 60.0)
    once = m.once_on_host("n1", "echo once", 30)
    for t in busy:
        t.join()
    if late:
        assert res.returncode == 255 and "never ran" in res.stderr
    else:
        assert res.stdout == "node\n"
    assert once.stdout == "once\n" and (tmp_path / "ran").exists() != late
    m._return_shell(node)


def test_a_quick_command_is_told_of_a_free_place_at_once(with_shells, monkeypatch):
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (120,))
    monkeypatch.setattr(ssh, "PLACE_WAIT", 150)
    m = with_shells
    taken = [m._take_shell() for _ in range(2 * ssh_async.SLOTS)]
    threading.Timer(1, m._return_shell, (taken.pop(),)).start()
    began = time.monotonic()
    assert m.run("echo quick", 30).stdout == "quick\n" and time.monotonic() - began < 40
    for shell in taken:
        m._return_shell(shell)


def test_a_quick_command_takes_a_place_while_the_plain_sessions_are_all_in_use(with_shells):
    m = with_shells
    taken = [m._take_shell() for _ in range(2 * ssh_async.SLOTS)]
    for _ in range(ssh.PLAIN_SESSIONS):
        m._plain.acquire()
    threading.Timer(6, m._return_shell, (taken.pop(),)).start()  # later than its time: that wait isn't counted
    assert m.run("sleep 1; echo quick", 5).stdout == "quick\n"  # no plain session gets free: it would never run
    m._plain.release(ssh.PLAIN_SESSIONS)
    for shell in taken:
        m._return_shell(shell)


def test_a_quick_command_whose_place_broke_waits_for_another(with_shells, tmp_path):
    m = with_shells
    taken = [m._take_shell() for _ in range(2 * ssh_async.SLOTS)]
    first, got = taken[0], []
    asked = threading.Thread(target=lambda: got.append(m.run(f"echo ran >> {tmp_path}/ran; echo quick", 30)))
    asked.start()
    time.sleep(0.7)
    real, tried = first.run, []

    def broken(command, timeout):
        tried.append(command)
        first.run = real
        raise ssh.FastShellError("shell closed")
    first.run = broken
    m._return_shell(first)
    asked.join(40)
    assert tried and got[0].stdout == "quick\n" and (tmp_path / "ran").read_text() == "ran\n"
    for shell in taken[1:]:
        m._return_shell(shell)


def test_quick_shells_come_back_when_they_are_needed(with_shells, tmp_path):
    ask_download(with_shells, tmp_path)
    until(lambda: not with_shells._short)
    time.sleep(0.5)  # the download's own session is free again
    assert len(quick_shells(with_shells, 2)) == 2


def test_what_the_server_answers_when_its_sessions_are_taken(full):
    with pytest.raises(asyncssh.ChannelOpenError) as e:
        ssh_async.call(full._conn.create_process("true"), 30)
    assert (e.value.code, e.value.reason) == (asyncssh.OPEN_CONNECT_FAILED, "open failed")
    assert ssh_async._refused(e.value) and full.alive()


def test_a_command_waits_for_a_free_session_and_runs_once(full, tmp_path):
    full.free(1)
    res = full._run_plain(f"echo ran >> {tmp_path}/ran; echo done", 30)
    assert (res.returncode, res.stdout) == (0, "done\n"), res.stderr
    assert (tmp_path / "ran").read_text() == "ran\n"


def test_a_command_that_never_gets_a_session_says_so_and_never_ran(full, tmp_path, monkeypatch):
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (0.1, 0.1))
    res = full._run_plain(f"echo ran >> {tmp_path}/ran", 30)
    assert res.returncode == 255 and ssh.REFUSED in res.stderr and "broke" not in res.stderr
    assert not (tmp_path / "ran").exists() and full.alive()


def test_a_file_is_read_once_a_session_is_free(full, tmp_path):
    (tmp_path / "f").write_bytes(b"\0text\xff")
    full.free(1)
    assert remote_fs.read_bytes(full, str(tmp_path / "f")) == b"\0text\xff"


def test_a_file_is_written_once_a_session_is_free(full, tmp_path):
    full.free(1)
    remote_fs.write_bytes(full, str(tmp_path / "new"), b"\0text\xff")
    assert (tmp_path / "new").read_bytes() == b"\0text\xff"


def test_downloads_at_once_all_wait_for_a_free_session(full, tmp_path):
    (tmp_path / "f").write_bytes(b"\0text\xff")
    started = []
    for i in range(6):
        (tmp_path / f"got{i}.part").touch()
        argv = full.get_argv(f":{tmp_path}/f", str(tmp_path / f"got{i}.part"))
        started.append(subprocess.Popen(argv, env=ssh_bridge.env_for(argv), stdin=subprocess.PIPE,
                                        stderr=subprocess.PIPE))
    for after in (1, 2, 3):
        full.free(after)
    said = [p.communicate(timeout=60)[1] for p in started]
    assert [p.returncode for p in started] == [0] * 6, said
    assert all((tmp_path / f"got{i}.part").read_bytes() == b"\0text\xff" for i in range(6))


@pytest.mark.parametrize("way", ["up", "down"])
def test_a_copy_says_that_it_waits_for_a_session_and_that_is_no_stall(full, tmp_path, monkeypatch, way):
    monkeypatch.setattr(stall, "STALL_LIMIT", 4.0)
    (tmp_path / "f").write_bytes(b"\0text\xff")
    (tmp_path / "to").mkdir()
    argv = full.copy_argv(str(tmp_path / "f"), f":{tmp_path}/to/")
    if way == "down":
        (tmp_path / "to" / "f").touch()
        argv = full.get_argv(f":{tmp_path}/f", str(tmp_path / "to" / "f"))
    waits = []

    def clock():  # stall's own: only the wait for a session counts, not how long the program takes to start
        if not waits:
            return 0.0
        return (time.monotonic() if len(waits) == 1 else waits[1][1]) - waits[0][1]
    monkeypatch.setattr(stall, "time", SimpleNamespace(monotonic=clock))

    def on_wait(w):
        waits.append((w, time.monotonic()))
        if w:
            full.free(6)
    code, err = stall.run(argv, lambda: 0, "the upload of f", every=0.2, log=lambda line: None, watch=way == "up",
                          ask=way == "down", on_wait=on_wait)
    assert (code, err) == (0, "") and (tmp_path / "to" / "f").read_bytes() == b"\0text\xff"
    assert [w for w, _ in waits] == [True, False] and waits[1][1] - waits[0][1] > 4


def test_the_copy_program_tells_when_it_waits_and_when_it_goes_on(full, tmp_path):
    (tmp_path / "f").write_bytes(b"x")
    (tmp_path / "got").touch()
    argv = full.get_argv(f":{tmp_path}/f", str(tmp_path / "got"))
    p = subprocess.Popen(argv, env=ssh_bridge.env_for(argv), stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert p.stderr.readline().decode().strip() == stall.WAITS
    full.free()
    assert p.communicate(timeout=60)[1].decode().split() == [stall.GOES] and p.returncode == 0


def test_a_copy_that_gets_a_session_soon_says_nothing_of_waiting(full, tmp_path):
    full.free(0.3)
    (tmp_path / "f").write_bytes(b"x")
    (tmp_path / "got").touch()
    waits = []
    assert stall.run(full.get_argv(f":{tmp_path}/f", str(tmp_path / "got")), lambda: 0, "f", every=0.2, watch=False,
                     ask=True, on_wait=waits.append) == (0, "") and not waits


def test_a_copy_that_never_gets_a_session_says_what_helps(full, tmp_path, monkeypatch):
    monkeypatch.setattr(ssh_async, "COPY_WAITS", (0.1, 0.1))
    (tmp_path / "f").write_bytes(b"x")
    (tmp_path / "got").touch()
    code, err = stall.run(full.get_argv(f":{tmp_path}/f", str(tmp_path / "got")), lambda: 0, "f", every=0.2,
                          watch=False, ask=True)
    assert code == 1 and err == ("The copy didn't start: too many terminals and chats are open on this cluster. "
                                 "Close one you don't need, then try again.\n")


def test_a_bridged_command_waits_for_a_free_session(full, tmp_path):
    full.free(1)
    argv = full.argv(f"echo ran >> {tmp_path}/ran; cat")
    res = subprocess.run(argv, env=ssh_bridge.env_for(argv), input=b"in", capture_output=True, timeout=30)
    assert (res.returncode, res.stdout) == (0, b"in"), res.stderr
    assert (tmp_path / "ran").read_text() == "ran\n"


@pytest.mark.parametrize("size", [0, 3_000_000])
def test_a_bridged_command_whose_program_has_ended_never_runs(full, tmp_path, size):
    """Ended while its command waits for a session, also with input that nobody has read yet."""
    argvs = [full.argv(f"echo {i} >> {tmp_path}/ran; cat") for i in range(6)]
    programs = [subprocess.Popen(argv, env=ssh_bridge.env_for(argv), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL) for argv in argvs]
    for p in programs:
        threading.Thread(target=feed, args=(p, b"x" * size), daemon=True).start()
    time.sleep(1.2)
    for p in programs:
        p.kill()
        p.wait(10)
    full.free()
    time.sleep(6)  # longer than all the waits
    assert not (tmp_path / "ran").exists()
    assert full._run_plain("echo fine", 30).stdout == "fine\n"


def feed(p: subprocess.Popen, data: bytes) -> None:
    try:
        p.stdin.write(data)
        p.stdin.flush()
    except OSError:  # it was ended
        pass


def test_a_terminal_that_gets_no_session_says_what_to_do(full, monkeypatch):
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (0.1, 0.1))
    with pytest.raises(ssh.SshError, match="no more sessions.*Close a terminal"):
        full.open_channel("true", 80, 24, lambda _data: None, lambda _code: None)
    assert full.alive()


@pytest.fixture
def kept(full, tmp_path):
    """The same login behind the SSH keeper: what the app holds of it, and the keeper's address."""
    path, token = tmp_path / "keeper.json", "k" * 64
    keeper = ssh_keeper.KeeperServer(path, token, bridge_token="b" * 64, idle_exit=60.0)
    keeper.masters["t"] = full
    thread = threading.Thread(target=lambda: asyncio.run(keeper.serve()), daemon=True)
    thread.start()
    assert until(lambda: ssh_keeper._live_state(path))
    state = ssh_keeper._live_state(path)
    m = ssh_keeper.PersistentSshMaster(full.cfg, full.username, {}, lambda line: None, keeper_state=path)
    monkey = pytest.MonkeyPatch()
    monkey.setattr(m, "_get_state", lambda: state)
    yield m, state
    monkey.undo()
    ssh_keeper._rpc(state, {"op": "shutdown"}, timeout=30.0)
    thread.join(30)


def test_a_terminal_through_the_keeper_says_the_same(kept, monkeypatch):
    monkeypatch.setattr(ssh_async, "REFUSED_WAITS", (0.1, 0.1))
    with pytest.raises(ssh.SshError, match="no more sessions.*Close a terminal"):
        kept[0].open_channel("true", 80, 24, lambda _data: None, lambda _code: None)


@pytest.mark.parametrize("ask", [{"op": "pty"}, {"op": "cmd", "fn": "on_login", "kwargs": {"fast": False}}])
def test_what_an_app_that_has_gone_asked_the_keeper_never_runs(kept, full, tmp_path, ask):
    command, state = f"echo ran >> {tmp_path}/ran", kept[1]
    ask = {"token": state["token"], "cluster": "t", "command": command, **ask}
    if ask["op"] == "cmd":
        ask["args"] = [command]
    with socket.create_connection(("127.0.0.1", state["port"]), 10) as s:
        s.sendall(json.dumps(ask).encode() + b"\n")
        time.sleep(1.2)
    full.free()
    time.sleep(6)
    assert not (tmp_path / "ran").exists()


def test_a_stream_says_that_no_session_is_free_so_its_caller_asks_again(full):
    with pytest.raises(ssh.SshError, match=ssh.REFUSED):
        full.open_stream("cat")
    full.free()
    for pause in (*ssh.REFUSED_WAITS, None):  # as the desktop's viewer does
        try:
            stream = full.open_stream("cat")
            break
        except ssh.SshError as e:
            assert ssh.REFUSED in str(e) and pause is not None
            time.sleep(pause)
    with stream:
        stream.settimeout(10)
        stream.sendall(b"hello")
        assert stream.recv(100) == b"hello"


def test_a_terminal_waits_for_a_free_session(full):
    full.free(1)
    said, ended = [], threading.Event()
    full.open_channel("echo in a terminal", 80, 24, said.append, lambda _code: ended.set())
    assert ended.wait(20) and b"in a terminal" in b"".join(said)


def test_a_connection_that_closes_while_a_session_is_asked_for_is_no_refusal(full, server):
    """asyncssh gives it the number of a refusal, with words of its own."""
    mine, got = children(server[0].pid), []
    assert mine
    for pid in mine:  # the server answers nothing any more
        os.kill(pid, signal.SIGSTOP)
    asked = threading.Thread(target=lambda: got.append(full._run_plain("true", 30)))
    asked.start()
    assert until(lambda: len(full._conn._channels) > SESSIONS)  # its session is asked for, with the ones held
    end(mine)
    asked.join(40)
    assert got and got[0].returncode == 255
    assert "SSH connection closed" in got[0].stderr and ssh.REFUSED not in got[0].stderr


def test_a_command_whose_connection_closes_never_runs_again(full, server, tmp_path):
    full.free()
    ran, got = tmp_path / "ran", []
    asked = threading.Thread(target=lambda: got.append(full._run_plain(f"echo ran >> {ran}; sleep 60", 30)))
    asked.start()
    until(lambda: ran.exists())
    end(children(server[0].pid))
    asked.join(40)
    assert got and got[0].returncode != 0 and ssh.REFUSED not in got[0].stderr
    assert ran.read_text() == "ran\n"


# -- openings that are cut off -------------------------------------------------------------------------------------

async def copy(m, line) -> None:
    """A download whose local program goes away at once."""
    reader = asyncio.StreamReader()
    reader.feed_eof()
    await m._bridge_copy(m._conn, ":f", "got", reader, SimpleNamespace(write=lambda data: None), lambda line: None)


async def stream(m, line) -> None:
    mine, theirs = socket.socketpair()
    with mine:
        await m._stream(m._conn, line, theirs, lambda line: None, lambda: None)


OPENINGS = {
    "a command": lambda m, line: m._exec(m._conn, line, 60),
    "a terminal": lambda m, line: m._open_channel(m._conn, line, 80, 24, lambda data: None, lambda rc: None),
    "a quick shell": lambda m, line: ssh_async._Shell.open(m._conn, 60, ssh_async.SHELL),
    "a copy": copy,
    "a stream": stream,
}


@pytest.fixture
def linked(server, tmp_path):
    """A login over a Link."""
    link = Link(server[1])
    m = ssh_async.AsyncSshMaster(
        ClusterConfig(id="t", name="Test", host="127.0.0.1", port=link.port, ssh_key=str(tmp_path / "me")),
        getpass.getuser(), {}, lambda line: None)
    m.start(timeout=30)
    yield m, link
    link.close()
    m.stop()


async def cut(m, what: str, line: str, after: float = 0.2) -> None:
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(after):
            await OPENINGS[what](m, line)


@pytest.mark.parametrize("what", OPENINGS)
def test_what_opens_after_its_time_is_closed_and_holds_no_session(linked, tmp_path, monkeypatch, what):
    """On a slow link the server's yes comes when nobody waits any more. Those sessions stayed open for as long as the
    login, until the server gave no more of them. And their command never runs: it was reported as timed out."""
    monkeypatch.setattr(stall, "POLL", 0.02)  # how often a copy looks whether its program is there: within the cut
    m, link = linked

    def works() -> bool:
        try:
            return ssh_async.call(m._exec(m._conn, "echo ok", 60), 60)[1] == b"ok\n"
        except ssh_async.asyncssh.ChannelOpenError:  # the server hasn't freed the others yet
            return False
    link.let(0)  # no opening reaches the server
    for _ in range(SESSIONS):
        ssh_async.call(cut(m, what, f"echo ran >> {tmp_path}/ran"), 60)
    asked = len(m._conn._channels)
    link.let(None)
    assert asked == SESSIONS and until(lambda: not m._conn._channels), m._conn._channels
    assert until(works) and not until((tmp_path / "ran").exists, 1)


def test_a_terminals_command_that_waits_for_its_screen_is_not_sent_later(linked, tmp_path):
    """The session is open, but the server hasn't answered the step before the command."""
    m, link = linked
    link.let(1)  # the opening passes, and nothing after it
    ssh_async.call(cut(m, "a terminal", f"echo ran >> {tmp_path}/ran", 2), 60)
    assert link.left <= 0 and len(m._conn._channels) == 1
    link.let(None)
    assert until(lambda: not m._conn._channels) and not until((tmp_path / "ran").exists, 1)


def test_a_command_reported_as_timed_out_does_not_run_later(linked, tmp_path, monkeypatch):
    """An sbatch, say, that is then submitted a second time."""
    m, link = linked
    call = ssh_async.call
    monkeypatch.setattr(ssh_async, "call", lambda what, timeout: call(what, 1))  # it waits 10 s longer than the command
    link.let(0)
    with pytest.raises(subprocess.TimeoutExpired):
        m._run_plain(f"echo ran >> {tmp_path}/ran", 1)
    link.let(None)
    assert until(lambda: not m._conn._channels) and not until((tmp_path / "ran").exists, 1)


def test_a_quick_shell_whose_start_is_cut_off_is_closed(full, monkeypatch):
    """Its opening took most of the time, so what is left ends while it waits for the shell's first line."""
    full.free()
    waits = threading.Event()

    async def silent(shell, word):
        waits.set()
        await asyncio.sleep(120)
    monkeypatch.setattr(ssh_async._Shell, "_line_with", silent)

    openings = []

    def opened() -> bool:  # refused until the server has freed the session
        openings.append(asyncio.run_coroutine_threadsafe(
            ssh_async._Shell.open(full._conn, 100, ssh_async.SHELL), ssh_async.loop()))
        return until(lambda: waits.is_set() or openings[-1].done()) and waits.is_set()
    assert until(opened)
    before = len(full._conn._channels)
    openings[-1].cancel()
    assert until(lambda: len(full._conn._channels) < before)
