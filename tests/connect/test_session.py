import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_hub.compute.slurm import SlurmError
from hpc_hub.connect import prompts
from hpc_hub.connect.askpass_server import AskpassServer
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.credentials import Login
from hpc_hub.core.text import t

FAKE_BIN = Path(__file__).parent / "fake_bin"


class Recorder:
    def __init__(self):
        self.states, self.lines = [], []
        self.done = threading.Event()

    def state_changed(self, s):
        self.states.append(s.state)
        if s.state in (State.CONNECTED, State.ERROR, State.DISCONNECTED):
            self.done.set()

    def log(self, s, line):
        self.lines.append(line)

    def ask(self, s, prompt):
        return None


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", f"{FAKE_BIN}:" + __import__("os").environ["PATH"])
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "cmds.log"))
    made = []
    real_connect = ClusterSession.connect

    def connect_and_keep(self, *a, **kw):
        made.append(self)
        return real_connect(self, *a, **kw)

    monkeypatch.setattr(ClusterSession, "connect", connect_and_keep)
    server = AskpassServer()
    server.start()
    yield server, tmp_path
    end_left_open(made)
    server.stop()


def end_left_open(made):
    """Ends the ssh a test left connected. 2026-12-07: the Duo tests never disconnected, and each run left three fake
    ssh masters running for good (362 of them had piled up)."""
    for s in made:
        if s._thread:
            s._thread.join(timeout=20)
        if s.ssh:
            s.ssh.stop()


def connect(server, password):
    rec = Recorder()
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake"), server, rec)
    s.connect(Login("u", password), None)
    assert rec.done.wait(20)
    return s, rec


def test_full_flow(env):
    server, tmp = env
    s, rec = connect(server, "pw")
    assert s.state == State.CONNECTED, "\n".join(rec.lines)
    assert State.DUO in rec.states and State.ALLOCATING in rec.states
    assert s.allocation.job_id == "42" and s.allocation.node == "n0001"

    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)
    assert s.state == State.DISCONNECTED
    # 2026-12-01: Disconnect never ends your node; the job runs on and connecting again takes it back
    assert "scancel" not in (tmp / "cmds.log").read_text()
    assert any("Leaving your job 42 running on n0001" in line for line in rec.lines)


def test_wrong_password(env):
    server, _ = env
    s, rec = connect(server, "nope")
    assert s.state == State.ERROR
    assert "didn't accept your Username or password" in s.detail  # plain words on the card
    assert any("Permission denied" in line for line in rec.lines)  # the raw error stays in the log


def key_cluster():
    """A cluster that takes your SSH key from its key page (Yale's), and a password never."""
    return ClusterConfig(id="t", name="Test", host="fake", org="Example", username_label="NetID",
                         key_page="https://keys.example.edu/")


def connect_with_key(server, username):
    rec = Recorder()
    s = ClusterSession(key_cluster(), server, rec)
    s.connect(Login(username, ""), None)
    assert rec.done.wait(20)
    return s, rec


# 2026-12-16, twice from Windows: Connect said "Permission denied (publickey,keyboard-interactive,password)." right
# after the key went on the key page, which Yale takes up to 10 minutes to pick up
def test_a_key_refused_right_after_adding_it_says_to_wait(env):
    from hpc_hub.connect import key_added
    server, _ = env
    key_added.added("t")
    s, rec = connect_with_key(server, "jdoe")
    assert s.state == State.ERROR
    assert s.detail == ("Example may take up to 10 minutes to pick up your new SSH key. Wait a few minutes, then "
                        "click Try again.")
    assert any("Permission denied" in line for line in rec.lines)  # the cluster's own words stay in the log


def test_a_key_refused_long_after_adding_it_says_what_the_cluster_said(env):
    from hpc_hub.connect import key_added
    server, _ = env
    key_added.added("t", now=__import__("time").time() - key_added.WINDOW - 1)
    s, _ = connect_with_key(server, "jdoe")
    assert s.state == State.ERROR and "Permission denied" in s.detail


def test_a_key_added_outside_the_app_gets_the_clusters_words_and_the_possible_wait(env, monkeypatch):
    """Added in your own browser, or from another computer: HPC Hub has no note of it, so it can't say that is why,
    only that a new key takes a while there."""
    from hpc_hub.connect import key_added
    server, _ = env
    monkeypatch.setenv("FAKE_SSH_METHODS", "publickey,keyboard-interactive,password")
    assert not key_added.lately("t")
    s, rec = connect_with_key(server, "jdoe")
    assert s.state == State.ERROR and "Permission denied" in s.detail
    assert s.detail.endswith("Is your SSH key new? Example may take up to 10 minutes to pick it up.")
    assert s.detail.key == "backend.connect.keyMaybeNew"  # translated, not glued English
    key_added.added("t")  # then you press "I already added this key": the next refusal says it plainly
    rec.done.clear()
    s.connect(Login("jdoe", ""), None)
    assert rec.done.wait(20)
    assert s.detail.key == "backend.connect.keyNotYet"


def test_an_email_as_the_user_name_says_the_cluster_wants_its_own_id(env):
    server, _ = env
    s, _ = connect_with_key(server, "jdoe@example.edu")
    assert s.state == State.ERROR
    assert s.detail == ("Your Example user name is an email address. Open Settings and replace it with your "
                        "Example NetID.")


def test_skips_vpn_when_reachable(env, monkeypatch):
    import socket

    from hpc_hub.connect import session as session_mod

    def no_vpn(*_a, **_k):
        raise AssertionError("VPN should be skipped")

    monkeypatch.setattr(session_mod.Vpn, "is_active", lambda self: False)
    monkeypatch.setattr(session_mod.Vpn, "ensure_profile", no_vpn)
    server, _ = env
    with socket.create_server(("127.0.0.1", 0)) as listener:
        def greet():  # an SSH server says hello first (network.ssh_greets); an open port alone isn't one
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                with conn:
                    conn.sendall(b"SSH-2.0-made-up\r\n")

        threading.Thread(target=greet, daemon=True).start()
        cfg = ClusterConfig(id="t", name="Test", host="127.0.0.1", port=listener.getsockname()[1])
        cfg.vpn.enabled = True
        rec = Recorder()
        s = ClusterSession(cfg, server, rec)
        s.connect(Login("u", "pw"), Login("u", "pw"))
        assert rec.done.wait(20)
    assert s.state == State.CONNECTED, "\n".join(rec.lines)
    assert not s.vpn_used
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_phone_without_the_vpn_programs_says_so(env, monkeypatch, tmp_path):
    import socket

    from hpc_hub.connect import session as session_mod
    from hpc_hub.connect.vpn_android import NO_VPN

    monkeypatch.setattr(session_mod.sys, "platform", "android")
    monkeypatch.setenv("HPC_HUB_VPN_DIR", str(tmp_path / "no-vpn"))
    server, _ = env
    with socket.create_server(("127.0.0.1", 0)) as gateway:
        cfg = ClusterConfig(id="t", name="Test", host="unreachable.invalid")
        cfg.vpn.enabled = True
        cfg.vpn.gateway = f"127.0.0.1:{gateway.getsockname()[1]}"
        rec = Recorder()
        s = ClusterSession(cfg, server, rec)
        s.connect(Login("u", "pw"), Login("u", "pw"))
        assert rec.done.wait(20)
    assert s.state == State.ERROR and s.detail == NO_VPN


def test_borrows_hpc_hubs_running_agent_job(env, monkeypatch):
    server, tmp = env
    monkeypatch.setenv("FAKE_JOBS", "77|hpc-hub-claude|r05|devel;78|bash|r06|devel")
    cfg = ClusterConfig(id="t", name="Test", host="fake", reuse_running_job=True)
    rec = Recorder()
    s = ClusterSession(cfg, server, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(20)
    assert s.state == State.CONNECTED, "\n".join(rec.lines)
    assert (s.allocation.job_id, s.allocation.node, s.allocation.owned) == ("77", "r05", False)

    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)
    cmds = (tmp / "cmds.log").read_text()
    assert "salloc" not in cmds and "scancel" not in cmds


def test_extra_node(env):
    server, tmp = env
    s, rec = connect(server, "pw")
    got = {}
    done = threading.Event()
    s.extra_node("hpc-hub-claude", lambda a, err: (got.update(a=a, err=err), done.set()))
    assert done.wait(20)
    assert got["a"].job_id == "42" and not got["a"].owned
    assert "--job-name=hpc-hub-claude" in (tmp / "cmds.log").read_text()
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_vpn_only(env, monkeypatch):
    from hpc_hub.connect import session as session_mod
    calls = []
    monkeypatch.setattr(session_mod.Vpn, "is_active", lambda self: "up" in calls and "down" not in calls)
    monkeypatch.setattr(session_mod.Vpn, "ensure_profile", lambda self: None)
    monkeypatch.setattr(session_mod.Vpn, "authenticate", lambda self, *a, **k: {"COOKIE": "c"})
    monkeypatch.setattr(session_mod.Vpn, "up", lambda self, auth, cancelled=None: calls.append("up"))
    monkeypatch.setattr(session_mod.Vpn, "down", lambda self: calls.append("down"))
    monkeypatch.setattr(session_mod, "reachable", lambda *a, **k: True)
    monkeypatch.setattr(session_mod.vpn_helper, "needs_helper", lambda: False)  # Linux's tunnel, on any system
    server, _ = env
    cfg = ClusterConfig(id="t", name="Test", host="fake")
    cfg.vpn.enabled, cfg.vpn.gateway = True, "vpn.example"
    rec = Recorder()
    s = ClusterSession(cfg, server, rec)
    s.connect(Login("u", "pw"), Login("u", "pw"), vpn_only=True)
    assert rec.done.wait(20)
    assert s.state == State.CONNECTED and s.detail == "VPN only" and s.ssh is None, rec.lines
    s.ssh = SimpleNamespace()  # an SSH session left over from before must not bring back the node buttons
    assert not s.connected
    s.ssh = None
    assert calls == ["up"] and s.healthy()
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)
    assert calls == ["up", "down"]


def test_adopt_after_restart(env, monkeypatch):
    server, _ = env
    monkeypatch.setenv("FAKE_JOBS", "42|hpc-hub|n0001|")
    first, rec = connect(server, "pw")
    assert first.state == State.CONNECTED
    again = ClusterSession(first.cfg, server, Recorder())
    again.adopt("u")
    assert again.state == State.CONNECTED and again.ssh and not again.vpn_only
    assert (again.allocation.job_id, again.allocation.owned) == ("42", True)
    rec.done.clear()
    first.disconnect()
    assert rec.done.wait(20)


def test_after_a_restart_the_request_still_in_the_queue_shows_on_the_card(env, monkeypatch):
    server, _ = env
    monkeypatch.setenv("FAKE_JOBS", "")
    first, rec = connect(server, "pw")  # asks for a node: job 42
    first.allocation = None
    monkeypatch.setenv("FAKE_WAITING", "77|Priority")  # 77 waits since before the app restarted
    rec2 = Recorder()
    again = ClusterSession(first.cfg, server, rec2)
    again.adopt("u")
    again._thread.join(10)
    assert State.ALLOCATING in rec2.states, "the card shows it waiting, with Stop waiting"
    assert again.allocation and again.allocation.job_id == "77", "\n".join(rec2.lines)
    rec.done.clear()
    first.disconnect()
    assert rec.done.wait(20)


def test_unexpected_error_shows(env, monkeypatch):
    server, _ = env
    rec = Recorder()
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake"), server, rec)
    monkeypatch.setattr(s, "_connect", lambda *a: 1 / 0)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(10)
    assert s.state == State.ERROR and "Unexpected error" in s.detail


def test_double_click_starts_once(env):
    server, _ = env
    rec = Recorder()
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake"), server, rec)
    s.connect(Login("u", "pw"), None)
    first = s._thread
    s.connect(Login("u", "pw"), None)
    assert s._thread is first
    rec.done.wait(20)
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_no_node_then_get_and_release(env):
    server, tmp = env
    rec = Recorder()
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake", request_node_on_connect=False), server, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(20)
    assert s.state == State.CONNECTED and s.allocation is None
    log = tmp / "cmds.log"
    assert "salloc" not in (log.read_text() if log.exists() else "")

    rec.done.clear()
    s.request_node()
    assert rec.done.wait(20)
    assert s.allocation.job_id == "42"

    rec.done.clear()
    s.release_node()
    assert rec.done.wait(20)
    assert s.state == State.CONNECTED and s.allocation is None
    assert "scancel 42" in (tmp / "cmds.log").read_text()
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_ask_every_time_waits_for_your_pick(env):
    server, tmp = env
    rec = Recorder()
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake", ask_node=True), server, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(20)
    assert s.state == State.CONNECTED and s.allocation is None and s.pick_node
    log = tmp / "cmds.log"
    assert "salloc" not in (log.read_text() if log.exists() else "")

    rec.done.clear()
    s.request_node()  # what the node dialog sends
    assert not s.pick_node
    assert rec.done.wait(20)
    assert s.allocation.job_id == "42"
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_healthy_needs_working_link(env, monkeypatch):
    server, tmp = env
    s, rec = connect(server, "pw")
    assert s.healthy()
    run = s.ssh.on_login
    s.ssh.on_login = lambda *a, **k: __import__("subprocess").CompletedProcess([], 255, "", "")
    monkeypatch.setattr("hpc_hub.connect.session.time.sleep", lambda _s: None)
    assert not s.healthy()
    s.ssh.on_login = run
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def _connect_with_jobs(server, monkeypatch, jobs, **cfg):
    monkeypatch.setenv("FAKE_JOBS", jobs)
    rec = Recorder()
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake", **cfg), server, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(20)
    assert s.state == State.CONNECTED, "\n".join(rec.lines)
    return s, rec


def test_reuses_own_node_without_salloc(env, monkeypatch):
    server, tmp = env
    s, rec = _connect_with_jobs(server, monkeypatch, "55|hpc-hub|n0055|general;56|bash|n0099|general")
    assert (s.allocation.job_id, s.allocation.node, s.allocation.owned) == ("55", "n0055", True)
    assert "salloc" not in (tmp / "cmds.log").read_text()
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_reuses_agent_node_but_not_strangers(env, monkeypatch):
    server, tmp = env
    s, rec = _connect_with_jobs(server, monkeypatch, "70|hpc-hub-claude|n0070|general;71|bash|n0071|general")
    assert (s.allocation.job_id, s.allocation.owned) == ("70", False)
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)
    assert "scancel" not in (tmp / "cmds.log").read_text()  # not ours to cancel

    s, rec = _connect_with_jobs(server, monkeypatch, "70|hpc-hub-claude|n0070|general", reuse_running_job=False)
    assert s.allocation.job_id == "42"  # reuse off: only the app's own main node is picked up
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)

    s, rec = _connect_with_jobs(server, monkeypatch, "71|bash|n0071|general;72|hpc-hub-vscode|n0072|general",
                                reuse_running_job=False)
    assert s.allocation.job_id == "42"  # reuse off: a fresh node, your own jobs and VS Code are left alone
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_waits_for_the_node_asked_for_earlier_instead_of_asking_again(env, monkeypatch):
    server, tmp = env
    monkeypatch.setenv("FAKE_WAITING", "77|Priority")  # asked for before the connection dropped
    s, rec = _connect_with_jobs(server, monkeypatch, "")
    a = s.allocation
    assert a and (a.job_id, a.node, a.owned) == ("77", "n0001", True), "\n".join(rec.lines)
    assert "salloc" not in (tmp / "cmds.log").read_text(), "never a second request in the queue"
    assert any("Job 77 asked for a node earlier" in line for line in rec.lines)
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_switches_when_node_ends(env, monkeypatch):
    server, tmp = env
    s, rec = _connect_with_jobs(server, monkeypatch, "55|hpc-hub|n0055|general;70|hpc-hub-codex|n0070|general")
    assert s.allocation.job_id == "55"
    monkeypatch.setenv("FAKE_JOBS", "70|hpc-hub-codex|n0070|general")  # 55 hit its time limit
    s.check_node()
    assert (s.allocation.job_id, s.allocation.owned) == ("70", False)
    assert "Job 55 on n0055 has ended" in rec.lines
    s.check_node()
    assert s.allocation.job_id == "70"
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_reconnect_reuses_live_login(env):
    server, tmp = env
    s, rec = connect(server, "pw")
    s.state = State.ERROR  # e.g. marked lost, but the login still works
    rec.done.clear()
    s.connect(Login("u", "wrong password"), None)  # would fail if it logged in again
    assert rec.done.wait(20)
    assert s.state == State.CONNECTED, "\n".join(rec.lines)
    assert any("no Duo this time" in line for line in rec.lines)
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_code_cluster_without_authenticator_says_so():
    from hpc_hub.connect.session import ClusterSession
    from hpc_hub.core import config
    s = object.__new__(ClusterSession)
    s.cfg = next(c for c in config.default_clusters() if c.id == "sdsc")
    denied = "bd@login.expanse.sdsc.edu: Permission denied (gssapi-with-mic,keyboard-interactive,hostbased)."
    assert s._no_code_hint(denied, []) == t("backend.connect.noAuthenticatorAt", name="SDSC Expanse",
                                            page="https://passive.sdsc.edu")
    assert s._no_code_hint(denied, ["Verification code:"]) == denied  # it asked: a wrong code, not this
    s.cfg = config.default_clusters()[0]
    assert s._no_code_hint(denied, []) == denied


def test_default_account_is_named_on_requests():
    from hpc_hub.connect.session import ClusterSession
    from hpc_hub.core import config

    class Ssh:
        def run(self, cmd, timeout=60):
            import subprocess
            return subprocess.CompletedProcess(cmd, 0, "abc123\n" if "defaultaccount" in cmd else "", "")
        on_login = run
    s = object.__new__(ClusterSession)
    s.cfg, s.ssh, s.limits, s.default_account = config.default_clusters()[2], Ssh(), None, None
    s._log = lambda line: None
    assert s.fit(config.ComputeProfile()).account == "abc123"
    assert s.fit(config.ComputeProfile(account="other")).account == "other"


def test_the_queue_you_pick_is_the_one_asked_for():
    import subprocess

    from hpc_hub.connect.session import ClusterSession
    from hpc_hub.core import config
    ran = []

    class Ssh:
        def run(self, cmd, timeout=60):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "mygroup\n" if "defaultaccount" in cmd else "", "")
        on_login = run
    s = object.__new__(ClusterSession)
    s.cfg, s.ssh, s.limits, s.default_account = config.default_clusters()[0], Ssh(), None, None
    s._log = lambda line: None
    p = s.fit(config.ComputeProfile(partition="general", qos="standard", time="3-00:00:00"))
    assert (p.partition, p.qos, p.time, p.account) == ("general", "standard", "3-00:00:00", "mygroup")
    assert not any("--test-only" in c for c in ran)


def test_a_priority_the_partition_refuses_never_reaches_slurm():
    import subprocess

    import pytest

    from hpc_hub.compute import limits
    from hpc_hub.compute.slurm import SlurmError
    from hpc_hub.connect.session import ClusterSession
    from hpc_hub.core import config
    from tests.compute.test_limits import WULVER

    class Ssh:
        def run(self, cmd, timeout=60):
            return subprocess.CompletedProcess(cmd, 0, "mygroup\n" if "defaultaccount" in cmd else "", "")
        on_login = run
    s = object.__new__(ClusterSession)
    s.cfg, s.ssh, s.default_account = config.default_clusters()[0], Ssh(), None
    s._log = lambda line: None
    s.limits = limits.parse(WULVER)
    s.limits.rules, s.limits.default_qos = {"debug": {"AllowQos": "debug"}}, "low"
    with pytest.raises(SlurmError, match="debug queue takes priority debug, not low"):
        s.fit(config.ComputeProfile(partition="debug", qos="low", time="01:00:00"))
    # your default is the one it refuses, and you named none: the one it takes
    assert s.fit(config.ComputeProfile(partition="debug", qos="", time="01:00:00")).qos == "debug"
    assert s.fit(config.ComputeProfile(partition="general", qos="low", time="01:00:00")).qos == "low"
    s.limits.gpu_only = ["gpu"]
    with pytest.raises(SlurmError, match="gpu queue is for GPU jobs"):
        s.fit(config.ComputeProfile(partition="gpu", qos="low", time="01:00:00"))
    assert s.fit(config.ComputeProfile(partition="gpu", qos="low", gpus=1, time="01:00:00")).gpus == 1


def test_a_group_with_no_default_priority_names_one_and_the_log_says_what_was_asked():
    """Wulver names no default priority: Slurm then guesses "normal", and a group without it gets "Invalid qos
    specification". Never course (the owner's rule)."""
    import subprocess

    from hpc_hub.compute import limits
    from hpc_hub.connect.session import ClusterSession
    from hpc_hub.core import config
    from tests.compute.test_limits import WULVER

    class Ssh:
        def run(self, cmd, timeout=60):
            return subprocess.CompletedProcess(cmd, 0, "lab\n" if "defaultaccount" in cmd else "", "")
        on_login = run
    s = object.__new__(ClusterSession)
    s.cfg, s.ssh, s.default_account = config.default_clusters()[0], Ssh(), None
    logged = []
    s._log = logged.append
    s.limits = limits.parse(WULVER)
    s.limits.account_qos = {"lab": ["low", "standard", "course"]}
    s.limits.rules = {"general": {"DenyQos": "debug"}}
    p = s.fit(config.ComputeProfile(cpus=4, mem_gb=16, time="01:00:00"))
    assert (p.qos, p.account) == ("standard", "lab")
    assert logged[-1] == "Asking Slurm for 4 cores, 16 GB, 01:00:00, account lab, priority standard"
    assert s.fit(config.ComputeProfile(cpus=4, mem_gb=16, time="01:00:00", qos="low")).qos == "low"  # yours stays
    s.limits.account_qos = {"lab": ["course"]}  # a group only for a course: HPC Hub never bills it on its own
    with pytest.raises(SlurmError, match="course group, and HPC Hub never picks one"):
        s.fit(config.ComputeProfile(cpus=4, mem_gb=16, time="01:00:00"))
    # you pick course yourself: yours to use
    s.limits.account_qos = {"lab": ["low", "course"]}
    s.limits.rules["course"] = {"AllowQos": "course"}
    p = s.fit(config.ComputeProfile(cpus=4, mem_gb=16, time="01:00:00", partition="course", qos="course",
                                    account="lab"))
    assert (p.partition, p.qos, p.account) == ("course", "course", "lab")


def test_a_refused_course_group_says_it_may_have_ended():
    from hpc_hub.compute.slurm import SlurmError
    from hpc_hub.connect.session import ClusterSession
    from hpc_hub.core import config
    s = object.__new__(ClusterSession)
    s.limits, s.default_account = None, "2020-spring-cs-100-jdoe"
    why = s._why(SlurmError("salloc: error: Invalid account"), config.ComputeProfile())
    assert why.startswith("salloc: error: Invalid account Your course group 2020-spring-cs-100-jdoe can't run jobs: "
                          "its term (spring 2020) is over.")
    assert s._why(SlurmError("x"), config.ComputeProfile(account="lab")) == "x"


def test_a_refused_node_request_says_why_on_every_path():
    """The queue checks in fit() must reach the card and the agent waiting for a node, never hang them."""
    import subprocess
    import threading

    from hpc_hub.compute import limits
    from hpc_hub.connect.session import ClusterSession
    from hpc_hub.connect.state import State
    from hpc_hub.core import config
    from tests.compute.test_limits import WULVER

    class Ssh:
        def run(self, cmd, timeout=60):
            return subprocess.CompletedProcess(cmd, 0, "mygroup\n" if "defaultaccount" in cmd else "", "")
        on_login = run
    s = object.__new__(ClusterSession)
    s.cfg, s.ssh, s.default_account, s.allocation = config.default_clusters()[0], Ssh(), None, None
    s._mine, s._cancel = threading.local(), threading.Event()
    s.limits = limits.parse(WULVER)
    s.limits.gpu_only = ["gpu"]
    states, logged = [], []
    s._set = lambda state, detail="": states.append((state, detail))
    s._log = logged.append
    s._reuse_running_job = lambda quiet=False: False
    s._allocate_safely(config.ComputeProfile(partition="gpu", time="01:00:00"))
    assert states[-1][0] == State.CONNECTED and "gpu queue is for GPU jobs" in states[-1][1]  # said on the card

    done = threading.Event()
    got = []
    s.extra_node("hpc-hub-claude", lambda a, err: (got.append((a, err)), done.set()),
                 config.ComputeProfile(partition="gpu", time="01:00:00"))
    assert done.wait(30), "the agent waiting for a node would hang"
    assert got[0][0] is None and "gpu queue is for GPU jobs" in got[0][1]


def test_commands_follow_the_running_job():
    from hpc_hub.compute.slurm import Allocation
    from hpc_hub.connect.session import ClusterSession
    s = object.__new__(ClusterSession)
    s.ssh = SimpleNamespace(work_node="")
    s.allocation = Allocation("7", "n7")
    assert s.ssh.work_node == "n7"
    s.ssh = SimpleNamespace(work_node="")  # logged in again, the job still running
    assert s.ssh.work_node == "n7"
    s.allocation = None
    assert s.ssh.work_node == ""



def test_ssh_waits_for_the_tunnel_to_reach_the_login_node(env, monkeypatch):
    """Windows and macOS route through the tunnel a moment after it is up: SSH waits until the login node answers,
    instead of a first try that leaves through the normal network and hangs."""
    from hpc_hub.connect import session as session_mod
    server, _ = env
    tries = []
    monkeypatch.setattr(session_mod, "reachable",
                        lambda host, port, timeout=3: tries.append((host, port)) or len(tries) > 2)
    monkeypatch.setattr(session_mod.time, "sleep", lambda s: None)
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), server, Recorder())
    s._wait_for_tunnel()
    assert tries == [("login.example.edu", 22)] * 3


def test_tunnel_wait_gives_up_and_lets_ssh_say_why(env, monkeypatch):
    from hpc_hub.connect import session as session_mod
    server, _ = env
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(session_mod, "reachable", lambda *a, **k: False)
    monkeypatch.setattr(session_mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(session_mod.time, "monotonic", lambda: next(clock))
    rec = Recorder()
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="login.example.edu"), server, rec)
    s._wait_for_tunnel()
    assert any("doesn't answer through the VPN yet" in line for line in rec.lines)


def test_stop_waiting_goes_straight_back_to_get_one(monkeypatch):
    """Stop waiting leaves nothing on the card: no compute node, Get one; the log says what happened."""
    import subprocess
    import threading

    from hpc_hub.compute import salloc
    from hpc_hub.compute.slurm import SlurmError
    from hpc_hub.connect.session import ClusterSession
    from hpc_hub.connect.state import State
    from hpc_hub.core import config

    class Ssh:
        def run(self, cmd, timeout=60):
            return subprocess.CompletedProcess(cmd, 0, "", "")
        on_login = run
    s = object.__new__(ClusterSession)
    s.cfg, s.ssh, s.default_account, s.allocation, s.limits = config.default_clusters()[0], Ssh(), "", None, None
    s._mine, s._cancel = threading.local(), threading.Event()
    states, logged = [], []
    s._set = lambda state, detail="": states.append((state, detail))
    s._log = logged.append
    s._reuse_running_job = lambda quiet=False: False

    def stopped(*a, **kw):
        s._cancel.set()  # you pressed Stop waiting while salloc waited
        raise SlurmError("Cancelled")
    monkeypatch.setattr(salloc, "allocate", stopped)
    s._allocate_safely(config.ComputeProfile(time="01:00:00"))
    assert states[-1] == (State.CONNECTED, "") and s.allocation is None
    assert "You stopped waiting for a node" in logged


def test_closing_the_code_window_stops_the_sign_in(env, monkeypatch):
    """ssh asks for the code again after an empty answer: that must not open the window again and again."""
    from hpc_hub.connect import session as session_mod
    from hpc_hub.core.ssh import SshError

    server, _ = env
    answers = []

    class Master:
        def __init__(self, *a, ask=None, **k):
            self.ask = ask

        def start(self, cancelled=lambda: False):
            for _ in range(3):  # NumberOfPasswordPrompts
                answers.append(self.ask("Verification code:"))
            raise SshError("Permission denied (keyboard-interactive)")

        def stop(self):
            pass

    monkeypatch.setattr(session_mod, "new_master", lambda *a, **k: Master(*a, **k))
    monkeypatch.setattr(session_mod, "link_works", lambda ssh: False)
    rec = Recorder()
    asked = []
    rec.code = lambda s, prompt: asked.append(prompt)  # the window closed: None
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake", second_factor="code"), server, rec)
    s.connect(Login("u", ""), None)
    assert rec.done.wait(20)
    assert asked == ["Verification code:"], "one window, not one per ssh retry"
    assert answers == [None, None, None]
    assert s.state != State.CONNECTED



# -- Remember password off (2026-12-03): no password is saved, so the sign-in asks for it when it wants one ----------

class PasswordRecorder(Recorder):
    """Answers the session's password question with typed (None: closed), and keeps what it was asked."""
    def __init__(self, typed):
        super().__init__()
        self.typed, self.asked, self.refused = typed, [], []

    def password(self, s, kind, username, ask):
        self.asked.append((kind, username, ask))
        return self.typed if ask else None

    def password_refused(self, s, kind):
        self.refused.append(kind)


def test_a_login_without_a_password_asks_for_it_once_when_the_cluster_wants_it(env):
    server, _ = env
    rec = PasswordRecorder("pw")
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake"), server, rec)
    s.connect(Login("u", ""), None)
    assert rec.done.wait(20)
    assert s.state == State.CONNECTED, "\n".join(rec.lines)
    assert rec.asked == [("ssh", "u", True)]
    assert not any("pw" in line for line in rec.lines)  # never in the log
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_a_key_login_asks_for_no_password(env, monkeypatch):
    from hpc_hub.connect import session as session_mod

    class Master:  # signs in with the key: ssh never asks for a password
        def __init__(self, *a, ask=None, **k):
            pass

        def start(self, cancelled=lambda: False):
            from hpc_hub.core.ssh import SshError
            raise SshError("stop here")

        def stop(self):
            pass

    monkeypatch.setattr(session_mod, "new_master", lambda *a, **k: Master(*a, **k))
    monkeypatch.setattr(session_mod, "link_works", lambda ssh: False)
    server, _ = env
    rec = PasswordRecorder("pw")
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake"), server, rec)
    s.connect(Login("u", ""), None)
    assert rec.done.wait(20)
    assert rec.asked == []


def test_closing_the_password_question_stops_signing_in(env):
    server, _ = env
    rec = PasswordRecorder(None)
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake"), server, rec)
    s.connect(Login("u", ""), None)
    assert rec.done.wait(20)
    assert s.state == State.DISCONNECTED and rec.asked == [("ssh", "u", True)]


def test_reconnecting_by_itself_without_a_password_asks_nobody_and_says_so(env):
    """After a drop, the sign-in HPC Hub starts by itself never opens a question: with no password kept it stops,
    and the card says Reconnect needs your password (no loop: it was the one try for this drop)."""
    server, _ = env
    rec = PasswordRecorder("pw")
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake"), server, rec)
    s.connect(Login("u", ""), None, auto=True)
    assert rec.done.wait(20)
    assert rec.asked == [("ssh", "u", False)]  # looked in memory only
    assert s.state == State.ERROR and s.detail == "Reconnect needs your password."
    assert s.needs_password


# -- Duo without a push: phone call, text message, passcode (2026-11-19: some users have no Duo Push) ---------

class CodeRecorder(Recorder):
    """Answers a code question with code, and keeps what it was asked."""
    def __init__(self, code):
        super().__init__()
        self.answer, self.asked = code, []

    def code(self, s, prompt, note="", auto=True):
        self.asked.append((note, auto))
        return self.answer


CLOSED = object()  # the code question closed without an answer


def duo_connect(server, method, code=None):
    rec = CodeRecorder(None if code is CLOSED else code) if code is not None else Recorder()
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake", duo_answer=method), server, rec)
    s.connect(Login("u", "pw"), None)
    assert rec.done.wait(20)
    return s, rec


def duo_answers(tmp):
    log = tmp / "cmds.log"
    lines = log.read_text().splitlines() if log.exists() else []  # no log: ssh never got as far as an answer
    return [line.split(" ", 1)[1] for line in lines if line.startswith("duo ")]


def test_duo_push_picks_the_push_line(env, monkeypatch):
    server, tmp = env
    monkeypatch.setenv("FAKE_DUO_MENU", "1")
    s, rec = duo_connect(server, "push")
    assert s.state == State.CONNECTED and duo_answers(tmp) == ["1"] and State.DUO in rec.states


def test_duo_phone_call_picks_the_call_line(env, monkeypatch):
    server, tmp = env
    monkeypatch.setenv("FAKE_DUO_MENU", "1")
    s, rec = duo_connect(server, "phone")
    assert s.state == State.CONNECTED and duo_answers(tmp) == ["2"]


def test_duo_text_message_asks_for_the_texted_code(env, monkeypatch):
    server, tmp = env
    monkeypatch.setenv("FAKE_DUO_MENU", "1")
    monkeypatch.setenv("FAKE_DUO_CODE", "1234567")  # Duo's texted codes are 7 digits
    s, rec = duo_connect(server, "sms", code="1234567")
    assert s.state == State.CONNECTED, "\n".join(rec.lines)
    assert duo_answers(tmp) == ["3", "1234567"]
    assert rec.asked == [(prompts.ASK_SMS, False)]  # no sending on 6 digits: the 7th would be lost


def test_a_session_a_test_leaves_connected_is_ended_afterwards(env, monkeypatch):
    server, _ = env
    monkeypatch.setenv("FAKE_DUO_MENU", "1")
    s, _ = duo_connect(server, "push")
    proc = s.ssh.proc
    assert proc.poll() is None  # the master runs while connected
    end_left_open([s])
    assert proc.poll() is not None


def test_duo_passcode_is_typed_once(env, monkeypatch):
    server, tmp = env
    monkeypatch.setenv("FAKE_DUO_MENU", "1")
    monkeypatch.setenv("FAKE_DUO_CODE", "246810")
    s, rec = duo_connect(server, "passcode", code="246810")
    assert s.state == State.CONNECTED and duo_answers(tmp) == ["246810"]
    assert rec.asked == [(prompts.ASK_DUO_CODE, False)] and State.DUO not in rec.states  # no push dialog


def test_duo_passcode_closed_stops_signing_in(env, monkeypatch):
    server, tmp = env
    monkeypatch.setenv("FAKE_DUO_MENU", "1")
    s, rec = duo_connect(server, "passcode", code=CLOSED)
    assert s.state != State.CONNECTED
    assert duo_answers(tmp) == [] and len(rec.asked) == 1  # asked once, nothing guessed for you


def test_a_wrong_passcode_is_not_retried(env, monkeypatch):
    server, tmp = env
    monkeypatch.setenv("FAKE_DUO_MENU", "1")
    monkeypatch.setenv("FAKE_DUO_CODE", "246810")
    s, rec = duo_connect(server, "passcode", code="999999")
    assert s.state == State.ERROR and duo_answers(tmp) == ["999999"]  # one try: no lockout


def test_vpn_text_message_signs_in_again_with_the_texted_code(env, monkeypatch):
    """A VPN gateway fails the sign-in on "sms" and texts the codes: the session asks for one and signs in again."""
    from hpc_hub.connect import session as session_mod
    from hpc_hub.connect.vpn import VpnError
    server, tmp = env
    calls = []

    class Gateway:
        sms_sent = False
        def is_active(self): return False
        def ensure_profile(self): pass
        def resume(self, cancelled=None): return False  # no sign-in from before to go on with
        def up(self, auth, cancelled=None): calls.append(("up", auth["COOKIE"]))
        def authenticate(self, username, password, ask, on_duo, cancelled, env, duo):
            reply = duo("Second Password:", 1)
            calls.append(("duo", reply))
            if reply == "sms":
                self.sms_sent = True
                raise VpnError("VPN login failed: Login failed.")
            self.sms_sent = False
            return {"COOKIE": "c-" + reply}

    gw = Gateway()
    monkeypatch.setattr(ClusterSession, "vpn", property(lambda self: gw))
    monkeypatch.setattr(session_mod, "reachable", lambda *a, **k: True)
    rec = CodeRecorder("7654321")
    cfg = ClusterConfig(id="t", name="Test", host="", duo_answer="sms")
    cfg.vpn.enabled, cfg.vpn.gateway = True, "vpn.example.edu"
    s = ClusterSession(cfg, server, rec)
    s.vpn_only = True
    s._bring_up_vpn(Login("u", "pw"), server.register(lambda p: None))
    assert calls == [("duo", "sms"), ("duo", "7654321"), ("up", "c-7654321")]
    assert rec.asked == [(prompts.ASK_SMS, False)]  # "Duo texted you passcodes", not a general passcode question



# 2026-11-19 report: a VS Code job was billed to an old course group (2025-spring-...), Slurm's default for that
# student, and Slurm refused it (AssocGrpBillingMinutes). HPC Hub never picks a course group on its own.
def fitter(default, account_qos, monkeypatch, tmp_path, hidden=""):
    import subprocess as sp

    from hpc_hub.compute import limits
    from hpc_hub.core import config
    from tests.compute.test_limits import WULVER
    monkeypatch.setattr(config, "APP_FILE", tmp_path / "app.toml")
    if hidden:
        config.save_app(config.AppSettings(hidden_groups=hidden), config.APP_FILE)

    class Ssh:
        def run(self, cmd, timeout=60):
            return sp.CompletedProcess(cmd, 0, default + "\n" if "defaultaccount" in cmd else "", "")
        on_login = run
    s = object.__new__(ClusterSession)
    s.cfg, s.ssh, s.default_account = config.default_clusters()[0], Ssh(), None
    s.logged = []
    s._log = s.logged.append
    s.limits = limits.parse(WULVER)
    s.limits.account_qos = account_qos
    s.limits.rules = {}
    return s


def test_an_old_course_default_group_is_not_billed(monkeypatch, tmp_path):
    from hpc_hub.core import config
    course = "2025-spring-ds-100-ab12-jdoe"
    s = fitter(course, {course: ["course"], "ab12": ["low", "standard"]}, monkeypatch, tmp_path)
    p = s.fit(config.ComputeProfile(cpus=2, mem_gb=8, time="01:00:00"))
    assert p.account == "ab12"
    assert any("is a course group or hidden: billing ab12" in line for line in s.logged)


def test_a_course_group_you_pick_yourself_is_yours(monkeypatch, tmp_path):
    from hpc_hub.core import config
    s = fitter("ab12", {"2025-spring-ds-100-ab12-jdoe": ["course"], "ab12": ["standard"]}, monkeypatch, tmp_path)
    p = s.fit(config.ComputeProfile(cpus=2, mem_gb=8, time="01:00:00", account="2025-spring-ds-100-ab12-jdoe"))
    assert p.account == "2025-spring-ds-100-ab12-jdoe"


def test_a_normal_default_group_stays_and_a_hidden_one_is_passed_over(monkeypatch, tmp_path):
    from hpc_hub.core import config
    s = fitter("ab12", {"ab12": ["standard", "course"], "cd34": ["standard"]}, monkeypatch, tmp_path)
    assert s.fit(config.ComputeProfile(cpus=2, mem_gb=8, time="01:00:00")).account == "ab12"  # may use course qos
    s = fitter("ab12", {"ab12": ["standard"], "cd34": ["standard"]}, monkeypatch, tmp_path, hidden="wulver/ab12")
    assert s.fit(config.ComputeProfile(cpus=2, mem_gb=8, time="01:00:00")).account == "cd34"


def test_deltas_noalloc_default_is_passed_over_for_your_allocation(monkeypatch, tmp_path):
    # 2026-12-01: "salloc: error: Jobs cannot be submitted using the noalloc account"
    from hpc_hub.core import config
    s = fitter("noalloc", {"noalloc": [], "ab12-delta-cpu": ["ab12-delta-cpu"]}, monkeypatch, tmp_path)
    p = s.fit(config.ComputeProfile(cpus=4, mem_gb=16, time="04:00:00", partition="cpu"))
    assert p.account == "ab12-delta-cpu"
    assert any("noalloc can't run jobs: billing ab12-delta-cpu" in line for line in s.logged)
    s = fitter("noalloc", {"noalloc": []}, monkeypatch, tmp_path)
    with pytest.raises(SlurmError, match="can't run jobs, and you have no other group"):
        s.fit(config.ComputeProfile(cpus=4, mem_gb=16, time="04:00:00", partition="cpu"))


def test_only_course_groups_asks_you_to_pick(monkeypatch, tmp_path):
    from hpc_hub.core import config
    s = fitter("2025-fall-cs-100-jdoe", {"2025-fall-cs-100-jdoe": ["course"]}, monkeypatch, tmp_path)
    with pytest.raises(SlurmError, match="Pick a group to bill"):
        s.fit(config.ComputeProfile(cpus=2, mem_gb=8, time="01:00:00"))


@pytest.fixture
def nm_vpn(monkeypatch):
    """Linux's VPN, made up: up or down by `calls`, the login node answering when `answers` says so."""
    from hpc_hub.connect import session as session_mod
    calls, answers = [], {"now": False}
    monkeypatch.setattr(session_mod.Vpn, "is_active", lambda self: calls.count("up") > calls.count("down"))
    monkeypatch.setattr(session_mod.Vpn, "ensure_profile", lambda self: None)
    monkeypatch.setattr(session_mod.Vpn, "authenticate",
                        lambda self, *a, **k: calls.append("sign in") or {"COOKIE": "c"})

    def up(self, auth, cancelled=None):
        calls.append("up")
        answers["now"] = True

    monkeypatch.setattr(session_mod.Vpn, "up", up)
    monkeypatch.setattr(session_mod.Vpn, "down", lambda self: calls.append("down"))
    monkeypatch.setattr(session_mod.vpn_helper, "needs_helper", lambda: False)
    monkeypatch.setattr(session_mod.vpn_local, "used", lambda cfg: False)
    monkeypatch.setattr(session_mod, "VPN_CHECKS", 1)

    def reachable(host, port, timeout=3.0):
        return host != "fake" or answers["now"]  # the gateway always; the login node only through a live tunnel

    monkeypatch.setattr(session_mod, "reachable", reachable)
    return calls, answers


def vpn_cluster() -> ClusterConfig:
    cfg = ClusterConfig(id="t", name="Test", host="fake", request_node_on_connect=False)
    cfg.vpn.enabled, cfg.vpn.gateway = True, "vpn.example"
    return cfg


def connect_vpn(server) -> tuple[ClusterSession, Recorder]:
    rec = Recorder()
    s = ClusterSession(vpn_cluster(), server, rec)
    s.connect(Login("u", "pw"), Login("u", "pw"))
    assert rec.done.wait(20)
    return s, rec


def test_a_vpn_that_is_up_and_works_is_kept(env, nm_vpn):
    calls, answers = nm_vpn
    calls.append("up")
    answers["now"] = True
    s, rec = connect_vpn(env[0])
    assert s.state == State.CONNECTED, rec.lines
    assert calls == ["up"] and "VPN already up" in rec.lines and s.vpn_used


def test_a_vpn_that_is_up_but_carries_nothing_signs_in_again_once(env, nm_vpn):
    """2026-11-27: the VPN stayed "up" after the network dropped, the cluster never answered through it, and each
    Connect said "VPN already up" and failed the same way. Now it goes down and signs in again, once."""
    calls, _ = nm_vpn
    calls.append("up")  # up, but nothing answers through it
    s, rec = connect_vpn(env[0])
    assert s.state == State.CONNECTED, rec.lines
    assert calls == ["up", "down", "sign in", "up"]
    assert "VPN already up" not in rec.lines and any("doesn't answer through it" in line for line in rec.lines)


def test_a_dead_vpn_whose_sign_in_you_stop_is_not_asked_again(env, nm_vpn, monkeypatch):
    from hpc_hub.connect import session as session_mod
    from hpc_hub.connect.vpn import VpnError
    calls, _ = nm_vpn

    def stopped(self, *a, **k):
        calls.append("sign in")
        raise VpnError("VPN login cancelled")

    monkeypatch.setattr(session_mod.Vpn, "authenticate", stopped)
    calls.append("up")
    s, rec = connect_vpn(env[0])
    assert s.state == State.ERROR and calls == ["up", "down", "sign in"], rec.lines


def test_a_vpn_that_starts_again_by_itself_needs_no_sign_in(env, nm_vpn, monkeypatch):
    from hpc_hub.connect import session as session_mod
    calls, answers = nm_vpn

    def resume(self, cancelled=None):
        calls.append("resume")
        answers["now"] = True
        return True

    monkeypatch.setattr(session_mod.Vpn, "resume", resume)
    calls.append("up")
    s, rec = connect_vpn(env[0])
    assert s.state == State.CONNECTED, rec.lines
    assert calls == ["up", "resume"] and s.vpn_used


def test_the_login_node_gets_two_tries_before_the_vpn_is_started_again(env, nm_vpn, monkeypatch):
    from hpc_hub.connect import session as session_mod
    calls, _ = nm_vpn
    tries = []

    def reachable(host, port, timeout=3.0):
        if host == "fake":
            tries.append(host)
            return len(tries) > 1  # a slow first answer after waking up is not a dead tunnel
        return True

    monkeypatch.setattr(session_mod, "VPN_CHECKS", 2)
    monkeypatch.setattr(session_mod, "reachable", reachable)
    calls.append("up")
    s, rec = connect_vpn(env[0])
    assert s.state == State.CONNECTED and calls == ["up"] and len(tries) == 2, rec.lines


# 2026-12-08: with "Reuse a node you already have" on (the default), the app moved onto the owner's own benchmark
# jobs on SDSC (two runs of a benchmark) and ran its reads there. A job you started is never HPC Hub's.
@pytest.mark.parametrize("jobs", [
    "71|bash|n0071|general",
    "73|bench_b|n0073|general;74|bench_a|n0074|general",
    "75|claude|n0075|general",  # a job you named claude yourself is still yours
    "76|hpc-hubby|n0076|general",  # only hpc-hub and hpc-hub-…
    "77|my-hpc-hub-run|n0077|general",
    "78|hpc-hub-run-r3fa91c-g07|n0078|general",  # a job of a run on several clusters runs your script
    "79|hpc-hub-run-r3fa91c-watch|n0079|general",  # and its watcher is that run's
])
def test_never_moves_onto_a_job_you_started(env, monkeypatch, jobs):
    server, tmp = env
    s, rec = _connect_with_jobs(server, monkeypatch, jobs)
    assert (s.allocation.job_id, s.allocation.owned) == ("42", True), "\n".join(rec.lines)  # its own fresh node
    assert not any("Reusing running job" in line for line in rec.lines)
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)
    assert "scancel 7" not in (tmp / "cmds.log").read_text()  # and yours are never cancelled


def test_when_its_node_ends_it_does_not_move_onto_yours(env, monkeypatch):
    server, tmp = env
    s, rec = _connect_with_jobs(server, monkeypatch, "73|bench_b|n0073|general")
    assert s.allocation.job_id == "42"
    s.allocation = None  # its node ended
    assert s._reuse_running_job() is False
    assert s.allocation is None
    rec.done.clear()
    s.disconnect()
    assert rec.done.wait(20)


def test_a_node_asked_for_while_the_first_limits_read_runs_waits_for_them(monkeypatch):
    """With no limits kept from before, they are read on a thread of their own; a node asked for meanwhile waits for
    them, so it names a QoS (Wulver's groups have no default one)."""
    import subprocess
    import time

    from hpc_hub.compute import limits
    from hpc_hub.core import config
    from tests.compute.test_limits import WULVER

    class Ssh:
        def run(self, cmd, timeout=60):
            return subprocess.CompletedProcess(cmd, 0, "lab\n" if "defaultaccount" in cmd else "", "")
        on_login = run

    def slow(ssh, cluster_id):  # sinfo and sacctmgr slow to answer (a busy login node)
        time.sleep(1.5)
        got = limits.parse(WULVER)
        got.account_qos = {"lab": ["low", "standard"]}
        got.rules = {"general": {"DenyQos": "debug"}}
        return got
    monkeypatch.setattr(limits, "fetch", slow)
    s = object.__new__(ClusterSession)
    s.cfg, s.ssh, s.default_account, s.limits = config.default_clusters()[0], Ssh(), None, None
    s._log = lambda line: None
    s._read_limits()  # a first sign-in on this computer: none kept
    p = s.fit(config.ComputeProfile(cpus=4, mem_gb=16, time="01:00:00"))
    assert p.qos == "standard"


def test_the_stand_in_cluster_says_it_has_slurm(env):
    """As a real one does: with no answer HPC Hub asks again for 4 seconds, in every test here."""
    s, rec = connect(env[0], "pw")
    assert s.state == State.CONNECTED and s.ssh.has_slurm is True
    assert not any("check where Slurm is" in line for line in rec.lines)
