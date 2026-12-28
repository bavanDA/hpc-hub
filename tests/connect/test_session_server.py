"""A server you added (Add a server) connects with its key only, and without Slurm asks for no node and runs no
Slurm command: everything runs on the server itself."""

import subprocess
import threading

import pytest

from hpc_hub.api.hub import session_json
from hpc_hub.connect import session as session_mod
from hpc_hub.connect.askpass_server import AskpassServer
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.core import config, ssh, ssh_async
from hpc_hub.core.credentials import Login


class Recorder:
    def __init__(self):
        self.lines, self.saved = [], 0
        self.done = threading.Event()

    def state_changed(self, s):
        if s.state in (State.CONNECTED, State.ERROR, State.DISCONNECTED):
            self.done.set()

    def log(self, s, line):
        self.lines.append(line)

    def ask(self, s, prompt):
        pytest.fail(f"asked: {prompt}")

    def password(self, s, kind, username, ask):
        pytest.fail("a password was asked for")

    def save_clusters(self):
        self.saved += 1


class Master:
    """Signs in with the key (asks nothing), and has Slurm or not. Every command it is given is kept."""
    made: list = []
    groups = ""  # what id -nG says

    def __init__(self, cfg, username, env, log, ask=None, slurm=False):
        self.cfg, self.ask, self.slurm = cfg, ask, slurm
        self.work_node, self.has_slurm, self.commands, self.up = "", None, [], False
        Master.made.append(self)

    def start(self, cancelled=lambda: False):
        self.up = True

    def alive(self):
        return self.up

    def find_slurm(self):
        self.commands.append("find_slurm")
        self.has_slurm = self.slurm
        return True

    def _ran(self, command, *a, **k):
        self.commands.append(command)
        return subprocess.CompletedProcess(command, 0, Master.groups if command == "id -nG" else "", "")

    run = on_login = read = _ran

    def stop(self):
        self.up = False


def server(slurm=False):
    cfg = config.new_server("srv-lab", "Lab server")
    cfg.host, cfg.ssh_key, cfg.slurm = "lab.example.edu", "/home/jdoe/.ssh/hpchub_ed25519", slurm
    return cfg


@pytest.fixture
def connect(monkeypatch):
    Master.made = []
    monkeypatch.setattr(session_mod, "link_works", lambda live: False)
    monkeypatch.setattr(session_mod.ClusterSession, "_read_limits",
                        lambda self: pytest.fail("Slurm limits read on a server without Slurm"))
    askpass = AskpassServer()

    def run(cfg, has_slurm=False, auto=False, quiet=False):
        monkeypatch.setattr(session_mod, "new_master", lambda *a, **k: Master(*a, **k, slurm=has_slurm))
        rec = Recorder()
        s = ClusterSession(cfg, askpass, rec)
        s.connect(Login("jdoe", ""), None, auto=auto, quiet=quiet)
        assert rec.done.wait(20)
        return s, rec
    return run


def test_a_server_without_slurm_connects_with_no_slurm_calls_and_no_node(connect):
    s, rec = connect(server())
    assert s.state == State.CONNECTED, "\n".join(rec.lines)
    assert s.allocation is None and not s.pick_node and not s.runs_slurm
    master = Master.made[-1]
    assert master.commands == ["find_slurm", "id -nG"]  # Slurm, and sudo for People: no squeue, no salloc
    assert s.admin is False  # id -nG said nothing
    assert rec.saved == 0  # Check found no Slurm, and still none
    assert s.ssh.work_node == ""


@pytest.mark.parametrize("groups,admin", [("jdoe sudo docker\n", True), ("jdoe wheel", True), ("jdoe admin", True),
                                          ("jdoe users", False), ("jdoe sudoers", False)])
def test_sign_in_reads_whether_your_account_can_use_sudo(connect, monkeypatch, groups, admin):
    """People shows on a server's card only for an account in a sudo group there."""
    monkeypatch.setattr(Master, "groups", groups)
    s, rec = connect(server())
    assert s.state == State.CONNECTED and s.admin is admin
    assert session_json(s)["admin"] is admin


def test_a_failed_sudo_check_counts_as_no_and_is_logged(connect, monkeypatch):
    def broken(self, command, *a, **k):
        if command == "id -nG":
            raise OSError("ssh went away")
        return subprocess.CompletedProcess(command, 0, "", "")
    monkeypatch.setattr(Master, "on_login", broken)
    s, rec = connect(server())
    assert s.state == State.CONNECTED and s.admin is False
    assert any("can use sudo" in line and "ssh went away" in line for line in rec.lines)


def test_slurm_found_at_sign_in_is_kept(connect, monkeypatch):
    monkeypatch.setattr(session_mod.ClusterSession, "_read_limits", lambda self: None)
    monkeypatch.setattr(session_mod.ClusterSession, "_reuse_running_job", lambda self, quiet=False: False)
    monkeypatch.setattr(session_mod.ClusterSession, "_wait_for_earlier_request", lambda self: False)
    cfg = server(slurm=False)
    s, rec = connect(cfg, has_slurm=True)
    assert s.state == State.CONNECTED and s.runs_slurm and cfg.slurm and rec.saved == 1
    assert s.allocation is None  # with Slurm it works like a cluster, without asking for a node by itself


def test_a_quiet_try_signs_a_server_in_again_by_itself(connect):
    """No Duo to send by surprise: a server's key asks nothing, so a quiet reconnect doesn't wait for you."""
    s, rec = connect(server(), auto=True, quiet=True)
    assert s.state == State.CONNECTED and not s.held


def test_a_server_logs_in_with_its_key_only(monkeypatch):
    started = []

    def popen(argv, **kw):
        started.append(argv)
        raise OSError("stop here")
    monkeypatch.setattr(ssh.subprocess, "Popen", popen)
    for cfg in (server(), config.default_clusters()[1]):
        with pytest.raises(ssh.SshError):
            ssh.SshMaster(cfg, "jdoe", {}, lambda line: None).start(timeout=1)
    srv, cluster = started
    for option in ("PreferredAuthentications=publickey", "IdentitiesOnly=yes", "BatchMode=yes"):
        assert option in srv and option not in cluster
    assert srv[srv.index("-i") + 1] == "/home/jdoe/.ssh/hpchub_ed25519"
    m = ssh_async.AsyncSshMaster.__new__(ssh_async.AsyncSshMaster)
    m.cfg = server()
    assert m._auth == "publickey"
    m.cfg = config.default_clusters()[0]
    assert "password" in m._auth


def test_find_slurm_tells_whether_slurm_is_there(monkeypatch):
    m = ssh.SshMaster(server(), "jdoe", {}, lambda line: None)
    answers = iter([subprocess.CompletedProcess("", 0, "@none\n", ""), subprocess.CompletedProcess("", 0, "@ok\n", "")])
    monkeypatch.setattr(m, "_run_plain", lambda command, timeout: next(answers))
    assert m.has_slurm is None
    assert m.find_slurm() and m.has_slurm is False
    assert m.find_slurm() and m.has_slurm is True


def test_a_slurm_node_that_is_the_server_itself_reads_on_the_server(monkeypatch):
    from hpc_hub.compute.slurm import Allocation
    cfg = server(slurm=True)
    cfg.machine.hostname = "n0042"
    s = ClusterSession(cfg, None, Recorder())
    s.ssh = Master(cfg, "jdoe", {}, None, slurm=True)
    s.allocation = Allocation("42", "n0042")
    assert s.ssh.work_node == ""
    s.allocation = Allocation("43", "n0043")
    assert s.ssh.work_node == "n0043"


def test_a_refused_key_is_said_as_a_key_never_a_password_or_duo():
    from hpc_hub.connect.messages import plain
    said = plain("jdoe@lab.example.edu: Permission denied (publickey).", server())
    assert "SSH key" in said and "password" not in said.lower()
    assert "Duo" not in plain("SSH login timed out", server())
