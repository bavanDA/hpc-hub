"""What asyncssh is told for a login: who, how, for how long, and which files. And what a command that got no answer
says of itself. The connection is a stand-in."""

import asyncio
import errno
import subprocess
from types import SimpleNamespace

import pytest

from hpc_hub.core import ssh_async
from hpc_hub.core.config import ClusterConfig


@pytest.fixture
def login(monkeypatch, tmp_path):
    made = SimpleNamespace(told=[], errors=[], pace=[], lines=[])

    async def create(_client, host, port, **options):
        made.told.append({"host": host, "port": port, **options})
        if made.errors:
            raise made.errors.pop(0)
        conn = SimpleNamespace(set_keepalive=lambda *a: made.pace.append(a), close=lambda: made.pace.append("closed"))
        return conn, None
    monkeypatch.setattr(ssh_async.asyncssh, "create_connection", create)
    monkeypatch.setattr(ssh_async, "BRIDGE", False)
    monkeypatch.setattr(ssh_async, "KNOWN_HOSTS", tmp_path / "new" / "known_hosts")
    made.master = ssh_async.AsyncSshMaster(ClusterConfig(id="x", name="X", host="127.0.0.1", port=1), "jdoe", {},
                                           made.lines.append)
    made.go = lambda: asyncio.run(made.master._connect(7))
    return made


def test_a_login_says_who_and_how_and_has_one_limit(login):
    login.go()
    told, = login.told
    assert (told["host"], told["port"], told["username"]) == ("127.0.0.1", 1, "jdoe")
    assert told["preferred_auth"] == login.master._auth and "password" in str(told["preferred_auth"])
    assert (told["keepalive_interval"], told["keepalive_count_max"]) == ssh_async._pace
    assert told["connect_timeout"] == told["login_timeout"] == 7  # Duo's time is in both
    assert "client_keys" not in told and "config" not in told and login.pace == login.lines == []


def test_settings_that_name_a_missing_file_are_left_out(login):
    login.errors = [FileNotFoundError(errno.ENOENT, "none", "/x/id_rsa")]
    login.go()
    assert [x.get("config", "yours") for x in login.told] == ["yours", []]
    assert "/x/id_rsa" in login.lines[-1]
    login.errors = [ConnectionRefusedError(errno.ECONNREFUSED, "no")]
    with pytest.raises(ConnectionRefusedError):
        login.go()
    assert len(login.told) == 3  # a network's error is no reason to try again


def test_a_login_made_while_the_computer_sleeps_sends_nothing_by_itself(login, monkeypatch):
    monkeypatch.setattr(ssh_async, "_sleeping", True)
    login.go()
    assert login.pace == [(0, 0)]


def test_the_bridge_is_for_this_computer_only(login, monkeypatch):
    asked = []

    async def start(_serve, *where, **_how):
        asked.append(where)
        raise OSError("no port")
    monkeypatch.setattr(ssh_async, "BRIDGE", True)
    monkeypatch.setattr(ssh_async.asyncio, "start_server", start)
    with pytest.raises(OSError, match="no port"):
        login.go()
    assert asked == [("127.0.0.1", 0)] and login.pace == ["closed"]


@pytest.mark.parametrize("sent,says", [(True, subprocess.TimeoutExpired), (False, ssh_async.NeverRan)])
def test_a_command_waits_no_longer_than_its_time(login, monkeypatch, sent, says):
    """call has a limit too: when the loop itself hangs, nothing in it keeps to the command's time."""
    limits, kept = [], ssh_async.Kept(10)

    def call(coroutine, limit):
        coroutine.close()
        limits.append(limit)
        kept.sent = sent
        raise TimeoutError
    login.go()
    monkeypatch.setattr(login.master, "alive", lambda: True)
    monkeypatch.setattr(ssh_async, "call", call)
    if sent:
        with pytest.raises(says) as e:
            login.master._try_plain("true", 7, kept=kept)
        assert e.value.timeout == 7
    else:
        res, refused = login.master._try_plain("true", 7, kept=kept)
        assert isinstance(res, says) and "7 s" in res.stderr and refused is False
    assert limits == [17]


@pytest.mark.parametrize("gone", [False, True])
def test_a_command_that_cannot_begin_is_not_tried_again(login, monkeypatch, gone):
    """Without a login, or without anybody who still waits for it: it says at once that it never ran."""
    monkeypatch.setattr(ssh_async, "call", lambda *_a: pytest.fail("it was sent"))
    if gone:
        login.go()
        monkeypatch.setattr(login.master, "alive", lambda: True)
    token = ssh_async.asker_gone.set(lambda: gone)
    try:
        res, refused = login.master._try_plain("true", 7)
    finally:
        ssh_async.asker_gone.reset(token)
    assert isinstance(res, ssh_async.NeverRan) and refused is False
