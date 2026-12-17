import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.hub import Hub
from hpc_hub.api.methods import clusters, logins, slurm_limits
from hpc_hub.compute.limits import Limits
from hpc_hub.connect.state import State
from hpc_hub.core import config, credentials, my_key
from hpc_hub.core.credentials import Login


class FakeSession:
    """Stands in for ClusterSession: records what was asked, touches nothing."""

    def __init__(self, cfg, state=State.DISCONNECTED):
        self.cfg, self.state, self.limits, self.calls = cfg, state, None, []
        self.ssh = None

    @property
    def connected(self):
        return self.state == State.CONNECTED

    def connect(self, ssh, vpn, vpn_only=False):
        self.calls.append(("connect", ssh, vpn, vpn_only))

    def disconnect(self, on_done=None):
        self.calls.append(("disconnect",))
        if on_done:
            on_done()

    def cancel(self):
        self.calls.append(("cancel",))

    def request_node(self, profile=None):
        self.calls.append(("request_node", profile))

    def release_node(self):
        self.calls.append(("release_node",))

    def stopped_waiting(self):
        self.calls.append(("stopped_waiting",))

    def stop_again(self, job):
        self.calls.append(("stop_again", job))


@pytest.fixture
def hub(monkeypatch):
    h = Hub.__new__(Hub)  # no askpass socket, no config from disk
    h.clusters = config.default_clusters()
    h.sessions = {c.id: FakeSession(c) for c in h.clusters}
    monkeypatch.setattr(clusters.slurm, "waiting_job", lambda ssh: None)  # no node request waiting
    fake_key = my_key.MyKey("/fake/id_ed25519", "ed25519", "ssh-ed25519 AAAA", 0)
    monkeypatch.setattr(my_key, "find", lambda chosen="": fake_key)
    h.saved = 0
    h._questions = {}  # no sign-in waiting

    def save():
        h.saved += 1
    h.save_clusters = save
    monkeypatch.setattr(hub_mod, "_hub", h)
    return h


@pytest.fixture
def keyring(monkeypatch):
    store: dict[tuple[str, str], Login] = {}
    monkeypatch.setattr(credentials, "load", lambda c, k: store.get((c, k)))
    monkeypatch.setattr(credentials, "save", lambda c, k, login: store.__setitem__((c, k), login))
    monkeypatch.setattr(credentials, "clear", lambda c, k: store.pop((c, k), None))
    return store


def test_connect_needs_a_saved_login(hub, keyring):
    with pytest.raises(ValueError, match="settings"):
        clusters.connect("sdsc")
    assert hub.sessions["sdsc"].calls == []


def test_key_page_cluster_connect_requires_ssh_key(hub, keyring, monkeypatch):
    """Yale (key_page, no password_too) keeps asking to add an SSH key on Connect until a key exists, while
    vpn_only / setup still allows connecting the VPN first so the user can open Yale's key page."""
    keyring["yale", "ssh"] = Login("jdoe", "")
    monkeypatch.setattr(my_key, "find", lambda chosen="": None)
    with pytest.raises(ValueError, match="SSH key.*settings"):
        clusters.connect("yale")
    assert hub.sessions["yale"].calls == []
    # Connecting VPN only (or setup) still works before a key is created.
    assert clusters.connect("yale", vpn_only=True) is None
    assert len(hub.sessions["yale"].calls) == 1


def test_connect_uses_the_saved_logins(hub, keyring):
    keyring["wulver", "ssh"] = Login("jdoe", "pw")
    assert clusters.connect("wulver", vpn_only=True) is None
    _, ssh, vpn, only = hub.sessions["wulver"].calls[0]
    assert ssh == Login("jdoe", "pw") and vpn == ssh and only

    keyring["yale", "ssh"] = Login("jdoe", "pw")  # Yale's VPN has its own login, typed on its Microsoft page
    clusters.connect("yale")
    assert hub.sessions["yale"].calls[0][2] == Login("", "")  # none saved: nothing to fill in, the page asks
    hub.sessions["yale"].calls.clear()
    hub.sessions["yale"].state = State.DISCONNECTED
    keyring["yale", "vpn"] = Login("jane.doe@example.edu", "")
    hub.sessions["wulver"].state = State.DISCONNECTED
    clusters.connect("yale")
    assert hub.sessions["yale"].calls[0][2] == Login("jane.doe@example.edu", "pw")  # empty: the SSH password


def test_full_tunnel_asks_before_switching(hub, keyring):
    keyring["yale", "ssh"] = keyring["yale", "vpn"] = keyring["wulver", "ssh"] = Login("jdoe", "pw")
    hub.clusters[0].vpn.split_tunnel = False
    hub.sessions["wulver"].state = State.CONNECTED
    assert clusters.connect("yale") == {"switch": {"id": "wulver", "name": "Wulver (NJIT)"}}
    assert hub.sessions["yale"].calls == []
    clusters.connect("yale", switch=True)
    assert hub.sessions["wulver"].calls == [("disconnect",)] and hub.sessions["yale"].calls[0][0] == "connect"


@pytest.mark.parametrize("helper", [False, True], ids=["linux", "windows-macos"])
def test_split_vpns_run_side_by_side(hub, keyring, monkeypatch, helper):
    from hpc_hub.connect import vpn_helper
    keyring["yale", "ssh"] = keyring["yale", "vpn"] = keyring["wulver", "ssh"] = Login("jdoe", "pw")
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: helper)
    hub.sessions["wulver"].state = State.CONNECTED  # both split tunnel with routes and domains, the default
    assert clusters.connect("yale") is None
    assert hub.sessions["wulver"].calls == [] and hub.sessions["yale"].calls[0][0] == "connect"


def test_a_vpn_without_split_dns_asks_first_where_the_helper_runs_it(hub, keyring, monkeypatch):
    from hpc_hub.connect import vpn_helper
    keyring["yale", "ssh"] = keyring["yale", "vpn"] = keyring["wulver", "ssh"] = Login("jdoe", "pw")
    hub.clusters[0].vpn.domains = ""  # Wulver's DNS would take over every name
    hub.sessions["wulver"].state = State.CONNECTED
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: True)
    assert clusters.connect("yale") == {"switch": {"id": "wulver", "name": "Wulver (NJIT)"}}
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: False)  # Linux: NetworkManager keeps DNS per tunnel
    assert clusters.connect("yale") is None


def test_disconnect_cancel_and_nodes(hub):
    s = hub.sessions["sdsc"]
    clusters.disconnect("sdsc")
    clusters.cancel("sdsc")
    with pytest.raises(RuntimeError, match="Connect to SDSC Expanse first"):
        clusters.request_node("sdsc")
    s.state = State.CONNECTED
    clusters.request_node("sdsc")
    clusters.request_node("sdsc", {"cpus": 8, "time": "02:00:00"}, remember=True)
    clusters.release_node("sdsc")
    assert [c[0] for c in s.calls] == ["disconnect", "cancel", "request_node", "request_node", "release_node"]
    assert s.calls[2][1] is None and s.calls[3][1].cpus == 8
    assert s.cfg.profile.cpus == 8 and s.cfg.profile.mem_gb == 16 and hub.saved == 1
    with pytest.raises(ValueError, match="No cluster"):
        clusters.cancel("nope")


def test_a_second_node_request_while_one_waits_is_refused(hub, monkeypatch):
    from hpc_hub.compute import slurm
    s = hub.sessions["sdsc"]
    s.state, s.ssh, s._log = State.CONNECTED, object(), lambda line: s.calls.append(("log", line))
    waiting = [slurm.Waiting("55735758", "Priority")]
    cancelled = []
    monkeypatch.setattr(slurm, "waiting_job", lambda ssh: waiting[0] if waiting else None)
    monkeypatch.setattr(slurm, "cancel", lambda ssh, job: cancelled.append(job))
    with pytest.raises(clusters.AlreadyWaiting, match="job 55735758 is still waiting") as e:
        clusters.request_node("sdsc")
    assert e.value.kind == "already-waiting" and not any(c[0] == "request_node" for c in s.calls)
    assert clusters.waiting_node("sdsc") == {"job": "55735758", "reason": "Priority"}
    clusters.request_node("sdsc", keep_waiting=True)  # keep waiting: the session follows that one
    assert ("request_node", None) in s.calls
    with pytest.raises(RuntimeError, match="isn't waiting"):
        clusters.cancel_waiting("sdsc", "123")  # only the waiting request itself
    clusters.cancel_waiting("sdsc", "55735758")
    assert cancelled == ["55735758"] and ("cancel",) in s.calls
    waiting.clear()
    assert clusters.waiting_node("sdsc") is None
    clusters.request_node("sdsc")


def test_stop_waiting_waits_for_the_answer_and_try_again_names_the_job(hub):
    s = hub.sessions["sdsc"]
    clusters.stop_waiting("sdsc")  # signing in, not waiting for a node: only stopped
    assert s.calls == [("cancel",)]
    s.state, s.calls = State.ALLOCATING, []
    clusters.stop_waiting("sdsc")
    assert s.calls == [("cancel",), ("stopped_waiting",)]
    s.state, s.calls = State.CONNECTED, []
    clusters.stop_waiting("sdsc", job="12345")  # Try again
    assert s.calls == [("stop_again", "12345")]


def test_cancel_waiting_whose_scancel_fails_says_so(hub, monkeypatch):
    from hpc_hub.compute import slurm
    s = hub.sessions["sdsc"]
    s.state, s.ssh, s._log = State.CONNECTED, object(), lambda line: s.calls.append(("log", line))
    monkeypatch.setattr(slurm, "waiting_job", lambda ssh: slurm.Waiting("12345", "Priority"))

    def fails(ssh, job):
        raise slurm.StopFailed(job)
    monkeypatch.setattr(slurm, "cancel", fails)
    with pytest.raises(slurm.StopFailed, match="^Couldn't stop job 12345. It may still be running.$"):
        clusters.cancel_waiting("sdsc", "12345")
    assert not any(c[0] == "log" and "Cancelled job" in c[1] for c in s.calls)


class _Quiet:
    def __getattr__(self, name):
        return lambda *a, **k: None


@pytest.fixture
def own_node(hub, monkeypatch):
    """Wulver connected for real (a ClusterSession), on HPC Hub's own node n0042, job 812399. What it does to
    Slurm goes in did: scancel <job>, or salloc for a new node (n0043, job 812400)."""
    from hpc_hub.compute import salloc, slurm
    from hpc_hub.compute.slurm import Allocation
    from hpc_hub.connect.session import ClusterSession
    s = ClusterSession(hub.sessions["wulver"].cfg, None, _Quiet())
    s.state, s.ssh = State.CONNECTED, type("Ssh", (), {})()  # takes the node it works on (work_node)
    s.allocation = Allocation("812399", "n0042", owned=True)
    hub.sessions["wulver"] = s
    did = []
    monkeypatch.setattr(slurm, "cancel", lambda ssh, job: did.append(("scancel", job)))
    monkeypatch.setattr(s, "fit", lambda p: p)
    monkeypatch.setattr(s, "_reuse_running_job", lambda *a, **k: did.append(("reuse",)) or True)

    def allocate(*a, **k):
        did.append(("salloc",))
        return Allocation("812400", "n0043", owned=True)
    monkeypatch.setattr(salloc, "allocate", allocate)

    def finish():
        if s._thread:
            s._thread.join(timeout=5)
        return did
    s.finish, s.did = finish, did
    return s


def test_give_back_ends_only_the_tracked_job_then_asks_for_a_new_node(own_node):
    clusters.request_node("wulver", give_back="812399")
    assert own_node.finish() == [("scancel", "812399"), ("salloc",)]  # that job alone, then a new node
    assert (own_node.allocation.job_id, own_node.allocation.node) == ("812400", "n0043")


def test_keep_leaves_the_running_node_and_a_later_give_back_never_ends_it(own_node):
    clusters.request_node("wulver", fresh=True)  # Keep n0042 too
    assert own_node.finish() == [("salloc",)]  # no scancel: n0042 keeps running, on the Jobs page
    assert own_node.allocation.node == "n0043"
    own_node.did.clear()
    clusters.request_node("wulver", give_back="812400")  # later, Give back n0043
    assert own_node.finish() == [("scancel", "812400"), ("salloc",)]  # the kept 812399 is never ended


@pytest.mark.parametrize("tracked", [("812401", True), ("812399", False)], ids=["another-job", "your-own-job"])
def test_give_back_never_ends_a_job_the_session_does_not_own(own_node, tracked):
    """The app asked about 812399, but the session now tracks another job, or 812399 is a job you started yourself
    that it borrowed: nothing is ended and no node is asked for."""
    from hpc_hub.compute.slurm import Allocation
    job, owned = tracked
    own_node.allocation = Allocation(job, "n0042", owned=owned)
    with pytest.raises(ValueError, match="did not end job 812399"):
        clusters.request_node("wulver", give_back="812399")
    assert own_node.finish() == [] and own_node.allocation.job_id == job


def test_give_back_of_a_node_already_gone_just_asks_for_a_new_one(own_node):
    own_node.allocation = None  # ended meanwhile: nothing live, nothing to end
    clusters.request_node("wulver", give_back="812399")
    assert own_node.finish() == [("salloc",)]


def test_give_back_whose_scancel_fails_asks_for_nothing(own_node, monkeypatch):
    from hpc_hub.compute import slurm

    def fails(ssh, job):
        raise slurm.StopFailed(job)
    monkeypatch.setattr(slurm, "cancel", fails)
    with pytest.raises(slurm.StopFailed):
        clusters.request_node("wulver", give_back="812399")
    assert own_node.finish() == [] and own_node.allocation.job_id == "812399"  # it stays on the card


def test_update_saves_only_safe_settings(hub):
    out = clusters.update("wulver", {"request_node_on_connect": False, "ask_node": True,
                                     "profile": {"cpus": 6, "partition": "debug"},
                                     "vpn": {"same_login_as_ssh": False}})
    cfg = hub.sessions["wulver"].cfg
    assert not cfg.request_node_on_connect and cfg.ask_node and cfg.profile.cpus == 6
    assert cfg.profile.partition == "debug"
    assert not cfg.vpn.same_login_as_ssh and out["profile"]["cpus"] == 6 and hub.saved == 1
    for bad in ({"host": "evil"}, {"profile": {"extra_args": "--x"}}, {"profile": {"cpus": 0}},
                {"profile": {"cpus": "4"}}, {"profile": {"partition": "a;b"}}, {"profile": {"time": "soon"}},
                {"vpn": {"gateway": "x"}}):
        with pytest.raises(ValueError):
            clusters.update("wulver", bad)
    assert cfg.profile.cpus == 6 and hub.saved == 1  # a refused change saves nothing


def test_logins_go_in_but_passwords_never_come_out(hub, keyring):
    assert logins.login("sdsc") == {"ssh": {"username": "", "password": False},
                                      "vpn": {"username": "", "password": False}}
    logins.set_login("sdsc", "ssh", " jdoe ", "secret")
    assert keyring["sdsc", "ssh"] == Login("jdoe", "secret")
    logins.set_login("sdsc", "ssh", "jdoe2", "")  # empty keeps the saved password
    assert keyring["sdsc", "ssh"] == Login("jdoe2", "secret")
    assert logins.login("sdsc")["ssh"] == {"username": "jdoe2", "password": True}
    with pytest.raises(ValueError):
        logins.set_login("sdsc", "ftp", "jdoe", "x")
    with pytest.raises(ValueError):
        logins.set_login("sdsc", "vpn", " ", "x")
    logins.forget_logins("sdsc")
    assert not keyring


def test_a_ucid_typed_as_an_email_is_saved_as_the_ucid(hub, keyring):
    logins.set_login("wulver", "ssh", "ab123@njit.edu", "secret")
    assert keyring["wulver", "ssh"] == Login("ab123", "secret")
    logins.set_login("wulver", "ssh", "AB123@NJIT.EDU", None, remember=False)
    assert keyring["wulver", "ssh"] == Login("ab123", "")
    with pytest.raises(ValueError):
        logins.set_login("wulver", "ftp", "ab123", "x", remember=False)


def test_a_login_saved_as_an_email_connects_as_the_ucid(hub, keyring):
    keyring["wulver", "ssh"] = Login("ab123@njit.edu", "secret")  # saved by an older version
    assert logins.for_connect(hub.sessions["wulver"].cfg)[0].username == "ab123"


def test_partitions_and_longest_time(hub):
    assert slurm_limits.partitions("wulver")["known"] is False
    hub.sessions["wulver"].limits = Limits(partitions={"general": 4320, "debug": 480}, default_partition="general",
                                           qos={"low": 1440}, allowed_qos=["low"], default_qos="low")
    got = slurm_limits.partitions("wulver", partition="debug")
    assert got["known"] and got["partitions"] == ["general", "debug"] and got["qos"] == ["low"]
    assert (got["longest"], got["why"]) == (480, "partition debug")
    assert slurm_limits.partitions("wulver")["longest"] == 1440


def test_with_no_default_priority_the_one_a_request_names_is_shown(hub):
    # Wulver: no DefaultQOS for your groups; a job naming none gets standard (2026-12-01, the owner: "still show
    # Default"). The window shows the priority HPC Hub's request names (Limits.qos_to_name), not "Default".
    hub.sessions["wulver"].limits = Limits(partitions={"general": 4320}, default_partition="general",
                                           qos={"debug": 480, "low": 4320, "standard": 4320},
                                           allowed_qos=["debug", "low", "standard"], default_qos="")
    assert slurm_limits.partitions("wulver")["default_qos"] == "standard"
    hub.sessions["wulver"].limits.default_qos = "low"  # a group's own default still wins
    assert slurm_limits.partitions("wulver")["default_qos"] == "low"


def test_the_priorities_offered_follow_the_partition(hub):
    hub.sessions["wulver"].limits = Limits(partitions={"general": 4320, "debug": 480}, default_partition="general",
                                           qos={"low": 1440, "debug": 480}, allowed_qos=["low", "debug"],
                                           default_qos="low", rules={"debug": {"AllowQos": "debug"}})
    got = slurm_limits.partitions("wulver", partition="debug", qos="low")
    assert got["qos"] == ["debug"] and got["qos_fix"] == "debug"
    assert got["qos_refused"] == "The debug queue takes priority debug, not low."
    ok = slurm_limits.partitions("wulver", partition="general", qos="low")
    assert ok["qos"] == ["low", "debug"] and ok["qos_fix"] == "" and ok["qos_refused"] == "" and ok["qos_note"] == ""
    assert got["qos_note"] == "The debug queue takes priority debug only."
    hub.sessions["wulver"].limits.gpu_only = ["gpu"]
    assert slurm_limits.partitions("wulver", partition="gpu")["needs_gpu"] is True
    assert slurm_limits.partitions("wulver", partition="general")["needs_gpu"] is False
    hub.sessions["wulver"].limits.partitions["gpu"] = 4320
    assert slurm_limits.partitions("wulver")["gpu_queues"] == ["gpu"]  # a CPU size leaves these out of the list


def test_queues_for_other_groups_are_not_offered(hub):
    hub.sessions["wulver"].limits = Limits(partitions={"general": 4320, "course": 4320}, default_partition="general",
                                           allowed_qos=["low", "course"], account_qos={"mygroup": ["low", "course"]},
                                           rules={"course": {"AllowQos": "course", "AllowAccounts": "courses"}})
    got = slurm_limits.partitions("wulver")
    assert got["partitions"] == ["general"] and got["default_partition"] == "general"  # course: the courses group


def test_course_groups_are_yours_to_pick_and_hide(hub, monkeypatch, tmp_path):
    from hpc_hub.core import config
    monkeypatch.setattr(config, "APP_FILE", tmp_path / "app.toml")
    hub.sessions["wulver"].limits = Limits(partitions={"general": 4320}, default_partition="general",
                                           allowed_qos=["low", "standard", "course"],
                                           account_qos={"lab": ["low", "standard"],
                                                        "2020-spring-cs-100-jdoe": ["course"]})
    got = slurm_limits.partitions("wulver", account="lab")
    assert got["accounts"] == ["lab", "2020-spring-cs-100-jdoe"]
    assert got["account_notes"] == {"2020-spring-cs-100-jdoe": "Ended (spring 2020)"}
    assert slurm_limits.hide_group("wulver", "2020-spring-cs-100-jdoe") == ["2020-spring-cs-100-jdoe"]
    got = slurm_limits.partitions("wulver", account="lab")
    assert got["accounts"] == ["lab"] and got["hidden_accounts"] == ["2020-spring-cs-100-jdoe"]
    assert slurm_limits.hide_group("wulver", "2020-spring-cs-100-jdoe", hide=False) == []
    assert slurm_limits.partitions("wulver")["accounts"] == ["lab", "2020-spring-cs-100-jdoe"]


def test_log_tail(hub, monkeypatch, tmp_path):
    monkeypatch.setattr(clusters, "log_dir", lambda: tmp_path)
    assert clusters.log("wulver") == []
    (tmp_path / "wulver.log").write_text("2026-01-02 10:00:00 VPN up\n2026-01-02 10:00:05 Signed in as jdoe\n")
    assert clusters.log("wulver", lines=1) == ["10:00:05  Signed in as jdoe"]


def test_password_not_remembered_is_asked_once_and_kept_in_memory(monkeypatch):
    m = logins
    from hpc_hub.core import config, credentials
    cfg = config.default_clusters()[2]  # no VPN
    saved = {}
    monkeypatch.setattr(credentials, "save", lambda c, k, login: saved.__setitem__((c, k), login))
    monkeypatch.setattr(credentials, "load", lambda c, k: saved.get((c, k)))
    monkeypatch.setattr(credentials, "clear", lambda c, k: saved.pop((c, k), None))
    asked = []
    fake = type("H", (), {"save_clusters": lambda self: None,
                          "question": lambda self, kind, data: asked.append(data["prompt"]) or "secret",
                          "session": lambda self, c: type("S", (), {"cfg": cfg})()})()
    monkeypatch.setattr(m, "hub", lambda: fake)
    m.set_login(cfg.id, "ssh", "jdoe", "typed-now", remember=False)
    assert saved[(cfg.id, "ssh")] == credentials.Login("jdoe", "")  # no password kept
    assert m.for_connect(cfg)[0].password == "typed-now" and asked == []  # typed in settings: no need to ask
    m.forget_logins(cfg.id)
    m.set_login(cfg.id, "ssh", "jdoe", None, remember=False)
    assert m.for_connect(cfg)[0].password == "" and asked == []  # asked only when the sign-in wants it
    assert m.password_for(cfg, "ssh", "jdoe") == "secret" and m.password_for(cfg, "ssh", "jdoe") == "secret"
    assert len(asked) == 1  # once per run
    assert m.for_connect(cfg)[0].password == "secret" and saved[(cfg.id, "ssh")] == credentials.Login("jdoe", "")


def test_forget_can_keep_the_username(monkeypatch):
    m = logins
    from hpc_hub.core import config, credentials
    cfg = config.default_clusters()[0]
    saved = {(cfg.id, "ssh"): credentials.Login("jdoe", "pw"), (cfg.id, "vpn"): credentials.Login("jdoe", "vpw")}
    monkeypatch.setattr(credentials, "save", lambda c, k, login: saved.__setitem__((c, k), login))
    monkeypatch.setattr(credentials, "load", lambda c, k: saved.get((c, k)))
    monkeypatch.setattr(credentials, "clear", lambda c, k: saved.pop((c, k), None))
    monkeypatch.setattr(m, "hub", lambda: type("H", (), {"session": lambda self, c: type("S", (), {"cfg": cfg})()})())
    m.forget_logins(cfg.id, keep_username=True)
    assert saved == {(cfg.id, "ssh"): credentials.Login("jdoe", ""), (cfg.id, "vpn"): credentials.Login("jdoe", "")}
    m.forget_logins(cfg.id)
    assert saved == {}


def test_check_login_cleans_the_username_and_uses_the_saved_password(hub, keyring, monkeypatch):
    from hpc_hub.connect import login_check
    asked = []
    monkeypatch.setattr(login_check, "check", lambda cfg, askpass, user, password: asked.append((user, password))
                        or {"ok": True, "text": ""})
    keyring["wulver", "ssh"] = Login("ab123", "saved")
    hub.askpass = object()  # the real hub's askpass server; the check itself is the stand-in above
    assert logins.check_login("wulver", "ab123@njit.edu", "typed")["ok"] is True
    assert logins.check_login("wulver", "ab123", "") == {"ok": True, "text": ""}
    assert asked == [("ab123", "typed"), ("ab123", "saved")]
    with pytest.raises(ValueError):
        logins.check_login("wulver", " ", "x")


def test_the_app_gets_each_clusters_own_ways_as_data(hub):
    from hpc_hub.api.methods import app
    got = {c["id"]: c for c in app.clusters()}
    assert got["wulver"]["help_email"] == "hpc@njit.edu" and got["wulver"]["code_sign_in"] == ""
    assert "ACCESS" in got["sdsc"]["code_sign_in"] and got["sdsc"]["help_email"] == ""
    assert clusters.update("yale", {"ask_node": True})["help_email"] == ""  # every answer that sends a cluster


# -- Connect Yale VPN in setup (2026-11-22, "connect Yale VPN doesn't work"; "why do you ask for username when you
# don't need that") ------------------------------------------------------------------------------------------------
# Setup brings the VPN up for Yale's key page in step 2, before step 3 saves the NetID; Yale's VPN login is typed
# on its own Microsoft page. Connect refused both missing logins, and the button hid why.

def test_yales_vpn_starts_in_setup_with_nothing_saved(hub, keyring):
    assert clusters.connect("yale", vpn_only=True) is None
    _, ssh, vpn, only = hub.sessions["yale"].calls[0]
    assert only and ssh == Login("", "") and vpn == Login("", "")
    assert keyring == {}  # nothing asked, nothing saved


def test_a_saved_vpn_login_still_fills_the_page(hub, keyring):
    keyring["yale", "vpn"] = Login("jane.doe@example.edu", "")
    clusters.connect("yale", vpn_only=True)
    assert hub.sessions["yale"].calls[0][2].username == "jane.doe@example.edu"


def test_a_full_connect_still_needs_the_username_and_a_vpn_on_the_ssh_login_too(hub, keyring):
    with pytest.raises(ValueError, match="username"):
        clusters.connect("yale")
    with pytest.raises(ValueError, match="username"):  # Wulver's VPN signs in with the SSH login
        clusters.connect("wulver", vpn_only=True)
    assert hub.sessions["yale"].calls == [] and hub.sessions["wulver"].calls == []


def test_a_username_typed_in_setup_is_saved_but_never_replaces_a_saved_one(hub, keyring):
    clusters.connect("wulver", vpn_only=True, username="jdoe")
    assert keyring["wulver", "ssh"].username == "jdoe"
    keyring["yale", "ssh"] = Login("ab12", "")
    clusters.connect("yale", vpn_only=True, username="other")
    assert keyring["yale", "ssh"].username == "ab12"


def test_a_vpn_that_wants_a_username_first_says_so(monkeypatch):
    """A VPN with its own login that asks for a username before any web page: the message says where to add it."""
    from hpc_hub.connect import vpn as vpn_mod
    cfg = next(c for c in config.default_clusters() if c.id == "yale")
    v = vpn_mod.Vpn(cfg, lambda _: None)

    def run(argv, answer, log, **kw):
        assert answer("Username:") is None  # nothing typed for it
        return 1, [], ["Failed to obtain WebVPN cookie"]
    monkeypatch.setattr(vpn_mod, "run_interactive", run)
    monkeypatch.setattr(vpn_mod, "end_stale_sign_ins", lambda: None)  # pkill: Linux and macOS only
    with pytest.raises(vpn_mod.VpnError, match="asks for a username first: add your VPN login"):
        v.authenticate("", "", ask=lambda p: None, on_duo=lambda: None)


def test_reset_forgets_the_sign_in_and_puts_the_shipped_settings_back(hub, keyring):
    """The card's Reset… (2026-12-16, the owner): disconnect, forget the saved sign-in, the shipped settings back.
    Another cluster's login and settings stay; nothing on the cluster or in ~/.ssh is asked for."""
    from hpc_hub.api.methods import logins as logins_mod
    keyring["wulver", "ssh"] = Login("jdoe", "pw")
    keyring["wulver", "vpn"] = Login("jdoe", "vpw")
    keyring["sdsc", "ssh"] = Login("jdoe", "other")
    logins_mod._memory()[("wulver", "ssh")] = "typed-now"
    cfg, other = hub.sessions["wulver"].cfg, hub.sessions["sdsc"].cfg
    shipped = next(c for c in config.default_clusters() if c.id == "wulver")
    clusters.update("wulver", {"request_node_on_connect": False, "profile": {"cpus": 6, "partition": "debug"}})
    clusters.update("sdsc", {"profile": {"cpus": 3}})
    cfg.vpn.domains, cfg.profile.account = "lab.example.edu", "ab12"
    hub.sessions["wulver"].state = State.CONNECTED
    hub.saved = 0

    out = clusters.reset("wulver")

    assert hub.sessions["wulver"].calls == [("disconnect",)]  # Disconnect: the node and your jobs run on
    assert ("wulver", "ssh") not in keyring and ("wulver", "vpn") not in keyring
    assert ("wulver", "ssh") not in logins_mod._memory()
    assert cfg == shipped and hub.sessions["wulver"].cfg is cfg  # the session keeps the same object
    assert out["profile"]["cpus"] == shipped.profile.cpus and out["request_node_on_connect"]
    assert hub.saved == 1
    assert keyring["sdsc", "ssh"] == Login("jdoe", "other") and other.profile.cpus == 3  # other clusters kept
    assert hub.sessions["sdsc"].calls == []


def test_reset_of_a_disconnected_cluster_does_not_disconnect_it_again(hub, keyring):
    keyring["sdsc", "ssh"] = Login("jdoe", "pw")
    clusters.reset("sdsc")
    assert hub.sessions["sdsc"].calls == [] and ("sdsc", "ssh") not in keyring


def test_reset_waits_for_the_disconnect_and_changes_nothing_when_it_never_ends(hub, keyring, monkeypatch):
    keyring["wulver", "ssh"] = Login("jdoe", "pw")
    cfg = hub.sessions["wulver"].cfg
    cfg.profile.cpus = 6
    session = hub.sessions["wulver"]
    session.state = State.CONNECTED
    session.disconnect = lambda on_done=None: None  # still disconnecting
    monkeypatch.setattr(clusters, "RESET_WAIT", 0.01)
    with pytest.raises(RuntimeError, match="took too long to disconnect"):
        clusters.reset("wulver")
    assert keyring["wulver", "ssh"] == Login("jdoe", "pw") and cfg.profile.cpus == 6 and hub.saved == 0


def test_a_server_you_added_has_no_reset(hub, keyring):
    server = config.new_server("srv-lab-server", "Lab server")
    server.host = "lab.example.edu"
    hub.clusters.append(server)
    hub.sessions[server.id] = FakeSession(server)
    keyring[server.id, "ssh"] = Login("jdoe", "")
    with pytest.raises(ValueError, match="Remove server"):
        clusters.reset(server.id)
    assert keyring[server.id, "ssh"] == Login("jdoe", "") and server.host == "lab.example.edu" and hub.saved == 0
