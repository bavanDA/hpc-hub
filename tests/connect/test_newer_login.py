"""Someone disconnects and connects again while the login from before is still being checked, or while its first steps
run: the new login is never taken for the one that was lost, and a login that ended breaks nothing."""

import subprocess
import threading
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.health import Health
from hpc_hub.api.methods import jobs
from hpc_hub.connect import session as session_mod
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.core import ssh as ssh_mod
from hpc_hub.core.config import ClusterConfig


class Listener:
    def __init__(self):
        self.lines: list[str] = []

    def state_changed(self, s):
        pass

    def log(self, s, line):
        self.lines.append(line)


class Ssh:
    """A login whose commands get no answer; `then(n)` runs during the n-th."""

    def __init__(self, then=lambda n: None):
        self.asked, self.then = 0, then

    def alive(self):
        return True

    def on_login(self, command, timeout=60):
        self.asked += 1
        self.then(self.asked)
        raise subprocess.TimeoutExpired(command, timeout)


@pytest.fixture
def s(monkeypatch):
    monkeypatch.setattr(session_mod.time, "sleep", lambda _: None)
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), None, Listener())
    s.state = State.CONNECTED
    monkeypatch.setattr(s, "check_node", lambda: None)
    return s


@pytest.mark.parametrize("during", [1, 2])
def test_a_login_made_during_either_attempt_is_not_lost(s, during):
    new = Ssh()

    def then(n):
        if n == during:
            s.ssh = new
    s.ssh = old = Ssh(then)
    Health(lambda: [s])._check_one(s)
    assert old.asked == during and s.ssh is new and s.state == State.CONNECTED


def test_a_login_made_after_the_check_failed_is_not_marked_lost(s, monkeypatch):
    """Between the check's answer and the mark; and a login that is still the one checked is marked."""
    s.ssh, new, real = Ssh(), Ssh(), s.healthy

    def healthy():
        ok = real()
        s.ssh = new
        return ok
    monkeypatch.setattr(s, "healthy", healthy)
    Health(lambda: [s])._check_one(s)
    assert s.state == State.CONNECTED
    monkeypatch.setattr(s, "healthy", real)
    Health(lambda: [s])._check_one(s)
    assert s.state == State.ERROR


def test_a_job_list_that_failed_on_the_old_login_does_not_mark_the_new_one(s, monkeypatch):
    s.ssh, new = Ssh(), Ssh()
    monkeypatch.setattr(hub_mod, "_hub", SimpleNamespace(connected=lambda cluster: s))

    def fails(ssh, *a, **k):
        raise OSError("the connection broke")
    monkeypatch.setattr(jobs.jobs, "list_jobs", fails)

    def healthy():
        s.ssh = new
        return False
    monkeypatch.setattr(s, "healthy", healthy)
    with pytest.raises(OSError, match="the connection broke"):
        jobs.list_jobs("t")
    assert s.state == State.CONNECTED
    with pytest.raises(OSError, match="the connection broke"):  # now it is the new login's own list and check
        jobs.list_jobs("t")
    assert s.state == State.ERROR


class Lock:
    """The card's lock; `after` runs once, as soon as it is free again."""

    def __init__(self, after):
        self.lock, self.held, self.after = threading.RLock(), 0, [after]

    def __enter__(self):
        self.lock.acquire()
        self.held += 1

    def __exit__(self, *exc):
        self.held -= 1
        self.lock.release()
        if not self.held and self.after:
            self.after.pop()()


def test_a_disconnect_as_the_connection_is_marked_lost_stays(s):
    def disconnect():
        s.ssh = None
        s._set(State.DISCONNECTED)
    s.ssh = Ssh()
    s._changing = Lock(disconnect)
    s.mark_lost(s.ssh)
    assert s.state == State.DISCONNECTED


def test_a_check_says_that_no_command_was_answered(s):
    said = [ssh_mod.EXCUSED, ""]
    s.ssh = SimpleNamespace(alive=lambda: True,
                            on_login=lambda command, timeout: subprocess.CompletedProcess(command, 0, "", said.pop(0)))
    assert s.healthy() == ssh_mod.EXCUSED
    assert s.healthy() is True


def test_an_excused_check_stays_one_while_another_check_is_answered(s, monkeypatch):
    """A job list that failed checks the login at the same moment as the periodic check."""
    looked, answers = [], [ssh_mod.EXCUSED, ""]
    s.ssh = SimpleNamespace(alive=lambda: True, on_login=lambda command, timeout: subprocess.CompletedProcess(
        command, 0, "", answers.pop(0)))
    monkeypatch.setattr(s, "check_node", lambda: looked.append(1))
    real = s.healthy

    def healthy():
        ok = real()
        if answers:  # the other check, before this one's answer is used
            assert real()
        return ok
    monkeypatch.setattr(s, "healthy", healthy)
    Health(lambda: [s])._check_one(s)
    assert looked == []


class Ends(ClusterSession):
    """A session whose login is gone after it was read once."""
    ssh = property(lambda self: self.logins.pop() if self.logins else None, lambda self, value: None)
    is_server = False


def test_a_login_that_ends_during_the_steps_after_it_breaks_nothing():
    s = object.__new__(Ends)
    found = []
    s.logins, s.allocation = [SimpleNamespace(find_slurm=lambda: found.append(1))], None
    s.cfg = SimpleNamespace(key_login=True, request_node_on_connect=False)
    s._read_limits = lambda: None
    s._reuse_running_job = s._wait_for_earlier_request = lambda: False
    s._set = lambda *a: None
    s._after_login()  # its key step finds no login either
    assert found == [1]


def test_a_login_that_ends_while_the_account_is_read_breaks_nothing(monkeypatch):
    s = object.__new__(Ends)
    login = object()
    s.logins, s.default_account = [login], None
    monkeypatch.setattr("hpc_hub.connect.nodes.slurm.default_account", lambda ssh: {login: "lab"}[ssh])
    assert s._account() == "lab"


def test_the_limits_and_the_job_are_not_asked_for_without_a_login(monkeypatch):
    s, asked = object.__new__(Ends), []
    s.logins, s.limits, s.cfg, s._log = [], None, SimpleNamespace(id="t"), asked.append
    monkeypatch.setattr("hpc_hub.connect.nodes.limits.fetch", lambda *a: asked.append(a))
    s._read_limits()
    assert s._limits_reading.wait(60) and asked == [] and s.limits is None
    assert s._job_running("1659999") is None and asked == []


def test_a_node_is_asked_for_with_one_login_or_not_at_all(monkeypatch):
    s, asked, states = object.__new__(Ends), [], []
    s._reuse_running_job, s.fit, s._log = lambda: False, lambda profile: profile, asked.append
    s._cancel, s._set = threading.Event(), lambda state, detail="": states.append(state)
    monkeypatch.setattr("hpc_hub.connect.nodes.slurm.waiting_job", lambda ssh: asked.append(ssh))
    monkeypatch.setattr("hpc_hub.connect.nodes.salloc.allocate", lambda ssh, *a, **k: asked.append(ssh))
    s.logins, profile, login = [], SimpleNamespace(summary=lambda: ""), object()
    s._allocate_safely(profile)
    assert asked == [] and states == []  # it ended meanwhile: whoever ended it says so on the card
    s.logins = [login]
    s._allocate_safely(profile)
    assert asked == [login, login] and states == [State.ALLOCATING, State.CONNECTED]
