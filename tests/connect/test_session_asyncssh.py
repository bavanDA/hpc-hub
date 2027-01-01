"""The whole connect flow on the asyncssh login (every system): password and Duo answered by the session, a compute
node from salloc (through the bridge), left running on disconnect. The cluster is tests/fake_sshd.py, its Slurm
three scripts."""

import errno
import os
import threading
from dataclasses import replace
from pathlib import Path

import pytest

asyncssh = pytest.importorskip("asyncssh")

from hpc_hub.connect.askpass_server import AskpassServer  # noqa: E402
from hpc_hub.connect.session import ClusterSession, State  # noqa: E402
from hpc_hub.core import my_key, ssh_async  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from hpc_hub.core.credentials import Login  # noqa: E402

SLURM = {
    "salloc": 'echo "$*" >> "$LOG"; echo "salloc: Pending job allocation 42"; echo "salloc: Granted job allocation 42"',
    "squeue": 'case "$*" in *%i*) ;; *%N*) echo n0001 ;; *%T*) echo RUNNING ;; esac',
    "scancel": 'echo "scancel $*" >> "$LOG"',
}


class Recorder:
    def __init__(self):
        self.states, self.lines, self.asked = [], [], []
        self.done = threading.Event()

    def state_changed(self, s):
        self.states.append(s.state)
        if s.state in (State.CONNECTED, State.ERROR, State.DISCONNECTED):
            self.done.set()

    def log(self, s, line):
        self.lines.append(line)

    def ask(self, s, prompt):
        self.asked.append(prompt)
        return None


@pytest.fixture
def cluster(sshd, tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in SLURM.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("LOG", str(tmp_path / "slurm.log"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    askpass = AskpassServer()
    askpass.start()
    yield ClusterConfig(id="t", name="Test", host="127.0.0.1", port=sshd.port), askpass, tmp_path
    askpass.stop()


def test_duo_login_node_and_disconnect(cluster, sshd, trace):
    cfg, askpass, tmp = cluster
    sshd.trace = trace
    rec = Recorder()
    s = ClusterSession(cfg, askpass, rec)
    with trace.user_action():  # you pressed Connect: its one push is yours
        s.connect(Login("u", "pw"), None)
        assert rec.done.wait(30)
    assert s.state == State.CONNECTED, "\n".join(rec.lines)
    assert isinstance(s.ssh, ssh_async.AsyncSshMaster)
    assert State.DUO in rec.states and sshd.duo == [["1"]] and not rec.asked
    assert (s.allocation.job_id, s.allocation.node) == ("42", "n0001")
    assert s.healthy()  # a check after connecting sends no push of its own (the trace says so at teardown)

    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(30)
    assert s.state == State.DISCONNECTED and s.ssh is None
    assert "scancel" not in (tmp / "slurm.log").read_text()  # Disconnect leaves the node running


def test_wrong_password_stops_asking(cluster):
    cfg, askpass, _ = cluster
    rec = Recorder()
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "nope"), None)
    assert rec.done.wait(30)
    assert s.state == State.ERROR and "didn't accept the password for u" in s.detail
    assert s.wrong_password  # the app asks for the password again, in a window that says so
    assert any("password asked again" in line for line in rec.lines)  # the session's lockout guard


# 2026-12-08: Wulver's Duo turned the owner's account off. The right password was taken, Duo said "Your account is
# disabled", the password was asked again, and the card said "didn't accept the password": they typed it over and
# over, and HPC Hub forgot the right one each time
def test_duo_account_disabled_is_not_a_wrong_password(cluster, sshd):
    cfg, askpass, _ = cluster
    sshd.duo_off = True
    rec = Recorder()
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(30)
    assert s.state == State.ERROR
    assert "didn't accept the password" not in s.detail
    assert "Duo" in s.detail and "disabled" in s.detail
    assert not s.wrong_password  # no window asking to type the password again


def test_duo_account_disabled_keeps_the_typed_password(cluster, sshd, monkeypatch):
    cfg, askpass, _ = cluster
    sshd.duo_off = True
    refused = []
    rec = Recorder()
    rec.password_refused = lambda s, kind: refused.append(kind)
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(30)
    assert refused == []  # the password was right: it isn't dropped


def test_duo_account_disabled_stays_in_the_log(cluster, sshd):
    cfg, askpass, _ = cluster
    sshd.duo_off = True
    rec = Recorder()
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(30)
    assert any("account is disabled" in line for line in rec.lines)  # the cluster's own words, for support
    assert sshd.duo == []  # no Duo push was tried


# 2026-12-08: after 2 unanswered Duo pushes in an hour, HPC Hub asks before sending another (the owner's pick)
def _two_unanswered():
    import time

    from hpc_hub.connect import duo_pushes
    duo_pushes.sent("t", now=time.time() - 600)
    duo_pushes.sent("t", now=time.time() - 300)


def test_after_two_unanswered_pushes_it_asks_and_no_sends_none(cluster, sshd):
    cfg, askpass, _ = cluster
    _two_unanswered()
    asked = []
    rec = Recorder()
    rec.confirm = lambda s, title, text, yes="": asked.append((title, text)) or False
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(30)
    assert len(asked) == 1 and "2" in asked[0][1]  # says how many went unanswered
    assert sshd.duo == []  # no push sent
    assert s.state == State.DISCONNECTED and not s.wrong_password  # as Stop signing in: no error, no password window


def test_after_two_unanswered_pushes_yes_sends_it_and_signing_in_clears_them(cluster, sshd):
    from hpc_hub.connect import duo_pushes
    cfg, askpass, _ = cluster
    _two_unanswered()
    rec = Recorder()
    rec.confirm = lambda s, title, text, yes="": True
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(30)
    assert sshd.duo == [["1"]]  # the push went out
    assert s.state == State.CONNECTED
    assert duo_pushes.unanswered("t") == 0
    s.disconnect()


def test_a_push_with_no_sign_in_after_it_counts(cluster, sshd):
    from hpc_hub.connect import duo_pushes
    cfg, askpass, _ = cluster
    sshd.duo_off = False
    rec = Recorder()
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(30)
    assert duo_pushes.unanswered("t") == 0  # approved: nothing counts
    s.disconnect()
    duo_pushes.sent("t")  # one that went out and nothing followed
    assert duo_pushes.unanswered("t") == 1


# 2026-12-08: Wulver's banner said it was out of service for maintenance, then refused the right password, and HPC
# Hub said the password was wrong and asked for it again
def test_maintenance_is_not_a_wrong_password(cluster, sshd):
    cfg, askpass, _ = cluster
    sshd.maintenance = True
    refused = []
    rec = Recorder()
    rec.password_refused = lambda s, kind: refused.append(kind)
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(30)
    assert s.state == State.ERROR
    assert "didn't accept the password" not in s.detail
    assert s.detail == "Test is down for maintenance 8:00 to 21:00 today."  # the owner's pick, hours from the notice
    assert s.detail_link == "https://hpc.example.edu/maintenance"  # Details
    assert any("out of service for scheduled maintenance from 8:00 to 21:00 today" in x for x in rec.lines)  # Log
    assert not s.wrong_password and refused == []  # no window to type it again, and the password is kept
    assert any("down for maintenance" in line for line in rec.lines)


def test_without_maintenance_a_wrong_password_is_still_one(cluster, sshd):
    cfg, askpass, _ = cluster
    rec = Recorder()
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "not it"), None)
    assert rec.done.wait(30)
    assert s.wrong_password and "didn't accept the password" in s.detail


def test_wrong_password_has_no_details_link(cluster, sshd):
    cfg, askpass, _ = cluster
    rec = Recorder()
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "not it"), None)
    assert rec.done.wait(30)
    assert s.detail_link == ""


# 2026-12-11: "add option to resend the duo": on the real SSH login, the first push is left alone, a new one approved
def test_a_new_push_signs_in_again_with_the_same_password(cluster, sshd, monkeypatch, trace):
    from hpc_hub.connect import duo_resend
    monkeypatch.setattr(duo_resend, "STEP", 0.2)
    cfg, askpass, _ = cluster
    sshd.unanswered = 1
    sshd.trace = trace
    rec = Recorder()
    s = ClusterSession(cfg, askpass, rec)
    with trace.user_action():  # Connect, then Send a new push: both yours
        s.connect(Login("u", "pw"), None)
        deadline = threading.Event()
        for _ in range(300):
            if s.resend_duo()["sent"]:
                break
            deadline.wait(0.1)
        assert rec.done.wait(30)
    assert s.state == State.CONNECTED, "\n".join(rec.lines)
    assert sshd.duo == [["1"], ["1"]] and not s.wrong_password and not rec.asked
    assert State.ERROR not in rec.states and State.DISCONNECTED not in rec.states
    s.disconnect()


# -- the card says why the server's key was refused --------------------------------------------------------------------

def _unreadable(sshd, monkeypatch) -> None:
    def denied(self, path, strict=False, say=True):
        if strict:
            raise PermissionError(13, "Permission denied", str(path))
        return ""
    monkeypatch.setattr(ssh_async.AsyncSshMaster, "_read_known", denied)


def _slow_disk(sshd, monkeypatch, error=TimeoutError(errno.ETIMEDOUT, "Connection timed out")) -> None:
    def late(self, path, strict=False, say=True):
        if strict:
            error.filename = str(path)
            raise error
        return ""
    monkeypatch.setattr(ssh_async.AsyncSshMaster, "_read_known", late)


def _no_way_to_the_disk(sshd, monkeypatch) -> None:
    _slow_disk(sshd, monkeypatch, OSError(errno.EHOSTUNREACH, "No route to host"))


def _closed_folder(sshd, monkeypatch) -> None:
    """The computer's own list is in a folder you can't enter."""
    is_file = Path.is_file

    def closed(self, **kw):
        if self == ssh_async.SYSTEM_KNOWN_HOSTS:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return is_file(self, **kw)
    monkeypatch.setattr(Path, "is_file", closed)


def _forgotten(sshd, monkeypatch) -> None:
    """Nothing is known of the server any more, and nobody is there to be asked."""
    ssh_async.KNOWN_HOSTS.write_text("")


def _changed(sshd, monkeypatch) -> None:
    ssh_async.KNOWN_HOSTS.parent.mkdir(parents=True, exist_ok=True)
    other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    ssh_async.KNOWN_HOSTS.write_text(f"[127.0.0.1]:{sshd.port} {other}")


REASONS = [(_unreadable, "you have no access to it"), (_slow_disk, "its disk doesn't answer"),
           (_no_way_to_the_disk, "its disk doesn't answer"), (_closed_folder, "you have no access to it"),
           (_forgotten, "doesn't know 127.0.0.1's key"), (_changed, "is not the server it was before")]


@pytest.mark.parametrize("factor", ["duo", "code"])
@pytest.mark.parametrize("refuse,said", REASONS)
def test_the_card_says_why_the_servers_key_was_refused(cluster, sshd, monkeypatch, refuse, said, factor):
    """In its own words: never as a password the cluster refused, or a cluster that can't be reached."""
    cfg, askpass, _ = cluster
    refuse(sshd, monkeypatch)
    rec = Recorder()
    s = ClusterSession(replace(cfg, second_factor=factor), askpass, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(30)
    assert s.state == State.ERROR and said in s.detail, s.detail
    assert not s.wrong_password and not rec.asked and sshd.duo == []


@pytest.mark.parametrize("refuse,said", REASONS)
def test_the_key_test_says_why_the_servers_key_was_refused(cluster, sshd, monkeypatch, refuse, said):
    cfg, _, tmp = cluster
    refuse(sshd, monkeypatch)
    got = my_key.test_asyncssh(my_key.MyKey(str(tmp / "id"), "ed25519", "", 0.0), "u", cfg)
    if refuse in (_changed, _forgotten):
        assert got.reason == ("host_key" if refuse is _changed else "new_key"), got
    else:
        assert got.reason == "unfinished" and said in got.last and said in got.text, got


def test_the_key_test_names_a_jump_host_that_isnt_known(cluster, monkeypatch):
    """The cluster itself wasn't reached, so nothing is said of its key."""
    cfg, _, tmp = cluster

    async def refused(*_a, **_k):
        raise asyncssh.HostKeyNotVerifiable("Host key is not trusted for host jump.example")
    monkeypatch.setattr(asyncssh, "create_connection", refused)
    got = my_key.test_asyncssh(my_key.MyKey(str(tmp / "id"), "ed25519", "", 0.0), "u", cfg)
    assert got.reason == "unfinished" and "jump host jump.example" in got.last and got.last in got.text, got


# -- a server whose key isn't known yet --------------------------------------------------------------------------------

class Trusting(Recorder):
    """Somebody is there to be shown a new server's key."""

    def __init__(self, answer: bool, sshd):
        super().__init__()
        self.answer, self.sshd, self.shown = answer, sshd, []

    def trust_server(self, cfg, key):
        self.shown.append((cfg.id, key.fingerprint, list(self.sshd.users)))
        return self.answer


@pytest.mark.parametrize("answer", [True, False], ids=["trusted", "cancelled"])
def test_connect_shows_a_new_servers_key_before_it_sends_anything(cluster, sshd, answer):
    cfg, askpass, _ = cluster
    ssh_async.KNOWN_HOSTS.write_text("")
    rec = Trusting(answer, sshd)
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(30)
    assert rec.shown == [("t", sshd.key.get_fingerprint(), [])]  # once, and no user name had gone out by then
    if answer:
        assert s.state == State.CONNECTED, s.detail
        assert sshd.public() in ssh_async.KNOWN_HOSTS.read_text()
        s.disconnect()
    else:
        assert s.state == State.ERROR and "didn't trust" in s.detail and not s.wrong_password
        assert sshd.users == [] and sshd.duo == [] and ssh_async.KNOWN_HOSTS.read_text() == ""


def test_a_reconnect_by_itself_never_asks(cluster, sshd):
    """Nobody may be there: it stops, and the card says what to press."""
    cfg, askpass, _ = cluster
    ssh_async.KNOWN_HOSTS.write_text("")
    rec = Trusting(True, sshd)
    s = ClusterSession(cfg, askpass, rec)
    s.connect(Login("u", "pw"), None, auto=True)
    assert rec.done.wait(30)
    assert s.state == State.ERROR and "Press Connect" in s.detail, s.detail
    assert rec.shown == [] and sshd.users == [] and ssh_async.KNOWN_HOSTS.read_text() == ""


def test_a_password_is_not_checked_at_a_server_whose_key_is_new(cluster, sshd):
    from hpc_hub.connect import login_check
    cfg, askpass, _ = cluster
    ssh_async.KNOWN_HOSTS.write_text("")
    got = login_check.check(cfg, askpass, "u", "pw")
    assert got["ok"] is None and "key first" in got["text"] and sshd.users == []
