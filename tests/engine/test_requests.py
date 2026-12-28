"""What a request may do in the engine, before and during a sign-in: who may connect, what is refused, what is asked,
kept and told. Nothing here signs in: the session's own sign-in is a stand-in."""

import contextlib
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

if not sys.platform.startswith("linux"):
    pytest.skip("the engine is for Linux servers", allow_module_level=True)

from hpc_hub.api import hub as app_hub  # noqa: E402
from hpc_hub.connect import vpn_android, vpn_local  # noqa: E402
from hpc_hub.connect.state import State  # noqa: E402
from hpc_hub.connect.vpn import VpnError  # noqa: E402
from hpc_hub.core import config, credentials  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from hpc_hub.core.credentials import Login  # noqa: E402
from hpc_hub.engine import calls, place  # noqa: E402
from hpc_hub.engine import hub as engine_hub  # noqa: E402


class Caller:
    """The command's end: types answers (a dict, or anything else as the answer to the question), then goes away."""

    def __init__(self, *answers, goes=False):
        self.said, self.asked, self.goes = [], queue.Queue(), goes
        self.answers = list(answers)

    def send(self, said: dict) -> bool:
        self.said.append(said)
        if "ask" in said:
            self.asked.put(said["ask"]["id"])
        return True

    def read(self) -> dict | None:
        if not self.answers and self.goes:
            return None
        question = self.asked.get(timeout=60)
        return {"id": question, "answer": self.answers.pop(0)} if self.answers else None

    @property
    def questions(self) -> list[dict]:
        return [x["ask"] for x in self.said if "ask" in x]


@pytest.fixture
def engine(monkeypatch):
    cfg = ClusterConfig(id="fake", name="Fake", host="127.0.0.1", port=1)  # never another address
    cfg.vpn.enabled, cfg.vpn.gateway = False, "127.0.0.1"
    monkeypatch.setattr(config, "load", lambda *_a, **_k: [cfg])
    hub = engine_hub.EngineHub()
    assert [c.id for c in hub.clusters] == ["fake"]
    s = engine_hub.EngineSession(cfg, hub.askpass, hub)
    s.ssh = SimpleNamespace(stop=lambda: None, alive=lambda: True)  # so the state alone says "connected"
    hub.sessions = {"fake": s}
    monkeypatch.setattr(app_hub, "_hub", hub)
    made = SimpleNamespace(cfg=cfg, hub=hub, s=s, ended=threading.Event(), logins=[], kept=[], saved=Login("jdoe", ""),
                           asks=lambda: None)
    made.calls = calls.Calls(hub, made.ended)

    def connect(*logins):
        made.logins.append(logins)
        s.state, s._cancel = State.SIGNING_IN, threading.Event()

        def signs_in():
            made.typed = made.asks()
            s.state = State.DISCONNECTED if s._cancel.is_set() else State.CONNECTED
        s._thread = threading.Thread(target=signs_in, daemon=True)
        s._thread.start()
    monkeypatch.setattr(s, "connect", connect)
    monkeypatch.setattr(credentials, "keyring_missing", lambda: True)
    monkeypatch.setattr(credentials, "load",
                        lambda c, kind: made.saved if (c, kind) == ("fake", credentials.SSH) else None)

    def keeps(cluster, kind, name, *password, remember=True):
        made.kept.append((cluster, kind, name, *password, remember))
        made.saved = Login(name, "")
    monkeypatch.setattr(calls.logins, "set_login", keeps)
    monkeypatch.setattr(place, "others", lambda: False)
    made.connect = lambda caller=None, **req: made.calls.connect(caller or Caller(), {"cluster": "fake", **req})
    return made


# -- who may connect -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("server,key_page,password_too,only_keys", [
    (False, "", False, False), (False, "https://x", True, False), (False, "https://x", False, True),
    (True, "", False, True), (True, "https://x", True, True)])
def test_only_a_cluster_with_a_password_can_connect(monkeypatch, server, key_page, password_too, only_keys):
    cfg = SimpleNamespace(id="x", name="X", is_server=server, key_page=key_page, password_too=password_too,
                          duo_answer="push")
    monkeypatch.setattr(engine_hub.Hub, "__init__", lambda self, _emit: setattr(self, "clusters", [cfg]))
    hub = engine_hub.EngineHub()
    assert (hub.clusters, hub.key_only) == (([], {"x": "X"}) if only_keys else ([cfg], {}))
    hub.sessions = {}
    with pytest.raises(ValueError, match="takes SSH keys only" if only_keys else "no such cluster"):
        calls.Calls(hub, threading.Event()).connect(Caller(), {"cluster": "x"})


def test_a_cluster_that_is_open_or_busy_gets_no_second_sign_in(engine):
    engine.s.state = State.CONNECTED
    assert engine.connect() == {"already": True, "name": "Fake"}
    engine.s.state = State.SIGNING_IN
    with pytest.raises(RuntimeError, match="A sign-in to Fake is going on already"):
        engine.connect()
    assert engine.logins == []


def test_a_vpn_that_would_end_another_ones_is_refused(engine, monkeypatch):
    monkeypatch.setattr(calls.clusters, "_blocker", lambda s: SimpleNamespace(cfg=SimpleNamespace(name="Other")))
    with pytest.raises(RuntimeError, match="Fake's VPN can't run beside Other's. Disconnect Other first"):
        engine.connect()
    assert engine.logins == []


@pytest.mark.parametrize("vpn,missing,port,greets,refused", [
    (True, "no openconnect", True, True, False), (True, "no openconnect", True, False, True),
    (True, "no openconnect", False, True, True), (True, "", False, False, False),
    (False, "no openconnect", False, False, False)])
def test_a_password_is_not_asked_for_a_vpn_that_cannot_run(engine, monkeypatch, vpn, missing, port, greets, refused):
    looked = []
    engine.cfg.vpn.enabled, engine.saved = vpn, None
    monkeypatch.setattr(vpn_local, "missing", lambda: missing)
    monkeypatch.setattr(calls, "reachable", lambda *to: looked.append(to) or port)
    monkeypatch.setattr(calls, "ssh_greets", lambda *to: looked.append(to) or greets)
    caller = Caller("jdoe")
    if refused:
        with pytest.raises(RuntimeError, match=r"Fake needs its VPN from here.*\(no openconnect\)"):
            engine.connect(caller)
    else:
        assert engine.connect(caller) == {"already": False, "name": "Fake"}
    assert bool(caller.said) is not refused and len(engine.logins) == (not refused)
    assert set(looked) <= {("127.0.0.1", 1)}


def test_an_engine_whose_folder_has_too_long_a_name_holds_no_cluster(engine, monkeypatch):
    monkeypatch.setattr(engine.hub.askpass, "too_deep", lambda: True)
    monkeypatch.setattr(app_hub.single, "take", lambda *_a: pytest.fail("it goes on"))
    engine.hub.sessions = {}
    engine.hub.start()
    assert engine.hub.blocked and str(engine.hub.askpass.path.parent) in engine.hub.why and not engine.hub.sessions


# -- saving a password, and Duo ----------------------------------------------------------------------------------
@pytest.mark.parametrize("remember,keyring,refused", [
    (True, False, True), (True, True, False), (False, False, False), ("yes", False, False), (None, False, False)])
def test_a_password_is_saved_only_when_asked_and_only_in_a_keyring(engine, monkeypatch, remember, keyring, refused):
    turns, signing_in = [], engine.hub.signing_in
    monkeypatch.setattr(credentials, "keyring_missing", lambda: not keyring)
    monkeypatch.setattr(engine.hub, "signing_in", lambda c, keep: turns.append((c, keep)) or signing_in(c, keep))
    if refused:
        with pytest.raises(RuntimeError, match="no keyring"):
            engine.connect(remember=remember)
    else:
        engine.connect(remember=remember)
    assert turns == [("fake", remember is True)] and len(engine.logins) == (not refused)


@pytest.mark.parametrize("typed,used", [("phone", "phone"), ("", "sms"), (None, "sms"), ("pushy", None)])
def test_duo_is_as_typed_for_one_sign_in_and_else_as_saved(engine, typed, used):
    engine.cfg.duo_answer = "sms"
    engine.calls = calls.Calls(engine.hub, engine.ended)
    if used:
        engine.connect(duo=typed)
        assert engine.cfg.duo_answer == used
        engine.s.state = State.DISCONNECTED
        engine.connect()
        assert engine.cfg.duo_answer == "sms"
    else:
        with pytest.raises(ValueError, match="--duo takes one of: push, phone, sms, passcode"):
            engine.connect(duo=typed)
        assert engine.logins == []


# -- the user name -------------------------------------------------------------------------------------------------
def test_a_saved_user_name_is_not_asked_again(engine):
    caller = Caller()
    engine.connect(caller)
    assert caller.questions == [] and engine.kept == []
    assert engine.logins == [(Login("jdoe", ""), None)]
    engine.s.state = State.DISCONNECTED
    engine.connect(user="jdoe")
    assert engine.kept == []


def test_a_new_user_name_is_kept_without_a_password(engine):
    engine.connect(user=" other ")
    assert engine.kept == [("fake", credentials.SSH, "other", False)]
    assert engine.logins == [(Login("other", ""), None)]


@pytest.mark.parametrize("label", ["", "UCID"])
def test_a_missing_user_name_is_asked(engine, label):
    engine.saved, engine.cfg.username_label = None, label
    caller = Caller("jdoe")
    engine.connect(caller)
    assert caller.questions == [{"id": "username", "kind": "username", "name": "Fake", "label": label or "username"}]
    assert engine.kept == [("fake", credentials.SSH, "jdoe", False)]


@pytest.mark.parametrize("caller", [Caller(goes=True), Caller(None), Caller(""), Caller("  "), Caller(5)])
def test_no_user_name_is_no_sign_in(engine, caller):
    engine.saved = None
    with pytest.raises(RuntimeError, match="[Cc]ancel"):
        engine.connect(caller)
    assert engine.kept == [] and engine.logins == []


@pytest.mark.parametrize("name", ["-oProxyCommand=x", "j doe", "j\ndoe", "j\x1b[2Jdoe"])
@pytest.mark.parametrize("asked", [True, False])
def test_what_can_be_no_user_name_goes_nowhere(engine, name, asked):
    engine.saved = None
    with pytest.raises(ValueError, match="can't be a user name"):
        engine.connect(Caller(name)) if asked else engine.connect(user=name)
    assert engine.kept == [] and engine.logins == []


# -- while it signs in -----------------------------------------------------------------------------------------------
def test_steps_a_page_and_questions_reach_the_terminal_and_the_answers_come_back(engine):
    page = "https://sso.example.edu/login"

    def asks():
        engine.hub._told("session", {"id": "fake", "state": "Duo", "detail": "Approve it", "duo_for": "ssh",
                                     "job": "4242"})
        engine.hub._told("session", {"id": "other", "state": "Duo", "detail": "not this one's", "duo_for": "ssh"})
        assert engine.hub.open_page(engine.s, page)
        return [engine.hub.question("ask", {"cluster": "fake", "prompt": f"{n}?"}) for n in range(3)]
    engine.asks = asks
    caller = Caller("first", 5, "third")
    engine.connect(caller)
    assert engine.typed == ["first", None, "third"]  # what isn't text is no answer
    assert caller.said[:2] == [
        {"say": {"state": "Duo", "detail": "Approve it", "duo_for": "ssh"}},
        {"say": {"page": {"name": "Fake", "url": page, "site": "sso.example.edu", "port": engine_hub.BACK}}}]
    assert [x["prompt"] for x in caller.questions] == ["0?", "1?", "2?"] and len(caller.said) == 5


@pytest.mark.parametrize("remember", [True, False])
def test_a_password_goes_on_with_whether_to_keep_it(engine, remember):
    """Only an answer to the password's question: a passcode is never something to keep."""
    got = []
    engine.hub.answer = lambda _id, answer: got.append(answer)
    mine = engine_hub.SignIn(remember)
    engine.hub.reply(mine, {"id": 1, "remember": False}, "secret")
    engine.hub.reply(mine, {"id": 2}, "123456")
    engine.hub.reply(mine, {"id": 3, "remember": False}, "")
    assert got == ['{"password": "secret", "remember": %s}' % str(remember).lower(), "123456", None]


def test_a_terminal_that_goes_away_ends_the_sign_in(engine, monkeypatch):
    dropped = []
    engine.asks = lambda: engine.hub.question("ask", {"cluster": "fake", "prompt": "Password?"})
    monkeypatch.setattr(engine.s, "cancel", lambda: (dropped.append("cancel"), engine.s._cancel.set()))
    drop = engine.hub.drop_questions
    monkeypatch.setattr(engine.hub, "drop_questions", lambda c: (dropped.append(c), drop(c)))
    with pytest.raises(RuntimeError, match="isn't connected"):
        engine.connect()
    assert dropped == ["cancel", "fake"] and engine.typed is None and not engine.s._thread.is_alive()


def test_a_sign_in_that_is_quiet_for_a_while_is_still_followed(engine):
    """Longer than one look for news: Duo can take minutes."""
    def asks():
        time.sleep(1.5)
        return engine.hub.question("ask", {"cluster": "fake", "prompt": "Code?"})
    engine.asks = asks
    engine.connect(Caller("123456"))
    assert engine.typed == "123456"


@pytest.mark.parametrize("gone", [False, True])
def test_a_command_does_not_wait_for_good_for_a_sign_in_to_end(engine, monkeypatch, gone):
    joined = []

    def connect(*_logins):
        engine.s._thread = SimpleNamespace(join=joined.append)
        engine.s.state = State.SIGNING_IN if gone else State.CONNECTED
    monkeypatch.setattr(engine.s, "connect", connect)
    monkeypatch.setattr(engine.s, "cancel", lambda: None)
    if gone:
        with pytest.raises(RuntimeError, match="isn't connected"):
            engine.connect(Caller(goes=True))
    else:
        engine.connect()
    assert joined == [calls.STOPPED] * (2 if gone else 1)


@pytest.mark.parametrize("url", ["http://sso.example.edu/", "https://sso.example.edu/a b", "https://sso.example.edu/\n",
                                 "https://sso.example.edu/\x1b[2J", "file:///etc/passwd"])
def test_an_address_that_is_no_web_page_is_not_shown(engine, url):
    logged = []
    engine.s._log = logged.append
    with engine.hub.signing_in("fake", False) as mine:
        assert engine.s.askpass._opened("https://sso.example.edu/") == "" and logged == []
        assert mine.events.get(timeout=60)[0] == "page"
        assert engine.s.askpass._opened(url) is None and mine.events.empty()
    assert logged == ["The VPN's sign-in page could not be shown"]  # without the address: a token may be in it


def test_openconnect_speaks_english_to_the_engine(engine):
    """Its words say why the web page can't come back."""
    env = engine.s.askpass.env("t")
    assert (env["LC_ALL"], env["LANGUAGE"]) == ("C.UTF-8", "")


@pytest.mark.parametrize("breaks", [False, True])
def test_the_vpns_own_login_is_used_and_then_let_go(engine, monkeypatch, breaks):
    used = []

    def connect(self, *logins):
        used.extend((x.username, x.password) for x in logins if x)
        if breaks:
            raise OSError("it broke")
    monkeypatch.setattr(engine_hub.ClusterSession, "_connect", connect)
    given = Login("jdoe", "one"), Login("j.doe", "two")
    with contextlib.suppress(OSError):
        engine_hub.EngineSession._connect(engine.s, *given)
    assert used == [("jdoe", "one"), ("j.doe", "two")] and [x.password for x in given] == ["", ""]
    assert engine.s.ssh.ask is None  # what answered the login's questions


# -- what is told, and letting go --------------------------------------------------------------------------------------
@pytest.mark.parametrize("state,why", [(State.CONNECTED, ""), (State.ERROR, "The VPN is down")])
def test_status_tells_the_state_and_no_login(engine, monkeypatch, state, why):
    monkeypatch.setattr(place, "ends_at_logout", lambda: why == "")
    monkeypatch.setattr(calls, "_look", lambda _s: None)
    engine.s.state, engine.s.detail, engine.s.lost_why = state, "words", "The VPN is down"
    got = engine.calls.status(None, {})
    about = got["engine"]
    assert (about.pop("pid"), about.pop("version")) == (os.getpid(), calls.app_version())
    assert about == {"running": True, "since": int(engine.calls.since), "stays_after_logout": why != ""}
    assert got["clusters"] == [{"id": "fake", "name": "Fake", "host": "127.0.0.1", "port": 1,
                                "connected": state == State.CONNECTED, "state": state.value, "detail": "words",
                                "lost_why": why, "reconnecting": False}]


def test_each_command_has_its_call_and_forget_forgets_one_cluster(engine, monkeypatch):
    c, forgot = engine.calls, []
    assert c.table() == {"status": c.status, "connect": c.connect, "disconnect": c.disconnect, "run": c.run,
                         "forget": c.forget, "stop": c.stop}
    monkeypatch.setattr(calls.logins, "forget_logins", forgot.append)
    assert c.forget(None, {"cluster": "fake"}) == {"name": "Fake"} and forgot == ["fake"]
    assert c.disconnect(None, {"cluster": "fake"}) == {"name": "Fake"}  # it wasn't connected


def test_a_disconnect_that_hangs_is_said(engine, monkeypatch):
    monkeypatch.setattr(calls, "LET_GO", 0.05)
    engine.s.state = State.CONNECTED
    late = threading.Timer(20, lambda: late.on_done())
    monkeypatch.setattr(engine.s, "disconnect", lambda on_done: (setattr(late, "on_done", on_done), late.start()))
    try:
        with pytest.raises(RuntimeError, match="Fake is still disconnecting"):
            engine.calls.disconnect(None, {"cluster": "fake"})
    finally:
        late.cancel()


class Runs:
    """An openconnect that this engine started."""

    def poll(self):
        return None


class Ended:
    def poll(self):
        return 1


@pytest.mark.parametrize("began,noted,stuck,downs", [
    (Runs(), False, True, 1),  # the sign-in hadn't said yet that it is up
    (Runs(), True, True, 1), (None, True, False, 1),  # the sign-in used it, whoever started it
    (None, False, False, 0),  # nobody signed in here: it is the app's, which left it up
    (None, False, True, 0),  # a sign-in that is stuck before its VPN: still the app's
    (Ended(), False, True, 0)])
def test_only_a_vpn_of_the_engines_own_is_logged_out(engine, monkeypatch, began, noted, stuck, downs):
    ended, go = [], threading.Event()
    vpn = SimpleNamespace(is_active=lambda: True, down=lambda: ended.append("down"))
    monkeypatch.setattr(engine_hub.ClusterSession, "vpn", vpn)
    monkeypatch.setattr(vpn_android, "_started", {"other": Runs(), **({"fake": began} if began else {})})
    monkeypatch.setattr("hpc_hub.connect.session.END_WAIT", 0.05)
    engine.cfg.vpn.enabled, engine.s.vpn_used = True, noted
    if stuck:
        engine.s.state, engine.s._thread = State.VPN, threading.Thread(target=go.wait, daemon=True)
        engine.s._thread.start()
    try:
        assert calls.let_go(engine.s, 60)
        assert ended == ["down"] * downs and engine.s.state == State.DISCONNECTED
        assert not stuck or engine.s._thread.is_alive()
    finally:
        go.set()


def test_an_openconnect_that_a_stuck_sign_in_started_is_ended(engine, monkeypatch):
    """With a program that really runs, in the real up(): it is known as the engine's own from its start."""
    inside, go, made = threading.Event(), threading.Event(), []
    vpn = vpn_android.AndroidVpn(engine.cfg, lambda _line: None)

    def spawn(_argv):
        made.append(subprocess.Popen(["sleep", "300"], stdin=subprocess.PIPE, stderr=subprocess.PIPE))
        return made[-1]

    def answers(*_a, **_k):
        inside.set()
        go.wait()
        return False
    monkeypatch.setattr(vpn, "_spawn", spawn)
    monkeypatch.setattr(vpn_android, "ssh_answers", answers)
    monkeypatch.setattr(engine_hub.ClusterSession, "vpn", vpn)
    monkeypatch.setattr("hpc_hub.connect.session.END_WAIT", 0.05)

    def signs_in():
        with contextlib.suppress(VpnError):
            vpn.up({"COOKIE": "not-a-real-one", "HOST": "127.0.0.1", "FINGERPRINT": "pin-sha256:" + "A" * 43 + "="},
                   cancelled=go.is_set)
    engine.cfg.vpn.enabled, engine.s.state = True, State.VPN
    engine.s._thread = threading.Thread(target=signs_in, daemon=True)
    engine.s._thread.start()
    try:
        assert inside.wait(60) and made[0].poll() is None and not engine.s.vpn_used
        assert calls.let_go(engine.s, 60)
        assert made[0].wait(60) == -signal.SIGTERM and engine.s._thread.is_alive()
    finally:
        go.set()
        engine.s._thread.join(60)
        for proc in made:
            proc.kill()


def test_no_node_is_taken_up_or_waited_for(engine):
    assert engine.s._reuse_running_job() is False and engine.s._wait_for_earlier_request() is False
    assert engine.s._allocate_safely() is None and engine.s.allocation is None
    assert engine.hub.pick_browser(engine.s) == ""
