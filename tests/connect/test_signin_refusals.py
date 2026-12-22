"""The password asked again is not always a wrong password: Duo denied the push, Duo turned the account off and
OpenSSH 9.6 said so only at debug level, the cluster wants an expired password changed, a wrong
authenticator code, and the first-start check of a typed password. Each must keep the saved password and
say what really happened, not "didn't accept the password". Driven with the repo's fake ssh (fake_bin/ssh) or a
stand-in SshMaster that plays the order of events the fake cluster records (tests/cluster/test_signin.py)."""

import os
import threading
from pathlib import Path

import pytest

from hpc_hub.connect import login_check, prompts
from hpc_hub.connect import session as session_mod
from hpc_hub.connect.askpass_server import AskpassServer
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.core.config import ClusterConfig, default_clusters
from hpc_hub.core.credentials import Login
from hpc_hub.core.ssh import SshError
from tests.helpers import on_linux_cluster

FAKE_BIN = Path(__file__).parent / "fake_bin"
MAINTENANCE = "Login1 is out of service for scheduled maintenance from 8:00 to 21:00 today."
DUO_OFF = "Your account is disabled and cannot access this application. Please contact your administrator."
EXPIRED = ("WARNING: Your password has expired.",
           "You are required to change your password immediately (administrator enforced)")


class Recorder:
    def __init__(self):
        self.states, self.lines, self.refused = [], [], []
        self.done = threading.Event()

    def state_changed(self, s):
        self.states.append(s.state)
        if s.state in (State.CONNECTED, State.ERROR, State.DISCONNECTED):
            self.done.set()

    def log(self, s, line):
        self.lines.append(line)

    def ask(self, s, prompt):
        return None

    def code(self, s, prompt, note="", auto=True):
        return "123456"

    def password_refused(self, s, kind):
        self.refused.append(kind)


@pytest.fixture
def askpass():
    server = AskpassServer()
    server.start()
    yield server
    server.stop()


@pytest.fixture
def fake_ssh(tmp_path, monkeypatch, askpass):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", f"{FAKE_BIN}:" + os.environ["PATH"])
    monkeypatch.setenv("FAKE_SSH_LOG", str(tmp_path / "cmds.log"))
    made = []
    yield made
    for s in made:
        if s._thread:
            s._thread.join(timeout=20)
        if s.ssh:
            s.ssh.stop()


def connect(askpass, made, cfg=None, password="pw"):
    rec = Recorder()
    s = ClusterSession(cfg or ClusterConfig(id="t", name="Test", host="fake"), askpass, rec)
    made.append(s)
    s.connect(Login("u", password), None)
    assert rec.done.wait(30)
    if s._thread:
        s._thread.join(timeout=20)
    return s, rec


def stand_in(monkeypatch, play):
    """SshMaster's place in the session: play(ask, log) is what the cluster asks and says, then the login fails."""
    class Master:
        def __init__(self, cfg, username, env, log, ask=None):
            self.log, self.ask, self._errors = log, ask, []

        def start(self, timeout=None, cancelled=lambda: False):
            play(self.ask, self.log)
            raise SshError("u@fake: Permission denied (keyboard-interactive).")

        def stop(self):
            pass

        def alive(self):
            return False

    monkeypatch.setattr(session_mod, "new_master", Master)
    monkeypatch.setattr(session_mod, "link_works", lambda ssh: False)
    monkeypatch.setattr(login_check, "new_master", Master)
    monkeypatch.setattr(login_check, "reachable", lambda host, port: True)


# -- a denied Duo push -----------------------------------------------------------------------------------------

@on_linux_cluster
def test_a_denied_push_is_not_a_wrong_password(fake_ssh, askpass, monkeypatch):
    monkeypatch.setenv("FAKE_DUO_AFTER", "deny")
    s, rec = connect(askpass, fake_ssh)
    assert s.state == State.ERROR
    assert not s.wrong_password and rec.refused == [], "\n".join([s.detail, *rec.lines])
    assert getattr(s.detail, "key", "") == "backend.connect.duoDenied", s.detail


def test_a_wrong_code_then_the_password_again_is_not_a_wrong_password(askpass, monkeypatch):
    def play(ask, log):
        assert ask("(u@fake) Password: ") == "pw"
        ask("Verification code: ")
        ask("(u@fake) Password: ")

    stand_in(monkeypatch, play)
    s, rec = connect(askpass, [], ClusterConfig(id="t", name="Test", host="fake", second_factor="code"))
    assert s.state == State.ERROR
    assert not s.wrong_password and rec.refused == [], "\n".join([s.detail, *rec.lines])
    assert getattr(s.detail, "key", "") == "backend.connect.codeRefused", s.detail


def test_the_password_asked_again_after_duo_with_no_word_from_duo_blames_neither(askpass, monkeypatch):
    """pam_duo's words don't always get through (it gives up as "too many tries", which an sshd ends the question on
    without them). Then the password asked again may be a refused push, or a password refused by a cluster that asks
    Duo even after a wrong one: neither is called wrong, the message says both, and nothing is tried again."""
    def play(ask, log):
        assert ask("(u@fake) Password: ") == "pw"
        ask("Passcode or option (1-2): ")
        ask("(u@fake) Password: ")

    stand_in(monkeypatch, play)
    s, rec = connect(askpass, [])
    assert s.state == State.ERROR
    assert not s.wrong_password and rec.refused == [], "\n".join([str(s.detail), *rec.lines])
    assert getattr(s.detail, "key", "") == "backend.connect.duoOrPassword", s.detail


MENU = "Duo two-factor login for u\n\n 1. Duo Push to XXX-XXX-1234\n\nPasscode or option (1-1): "


@pytest.mark.parametrize(("menu", "key"), [
    ("Login request denied.\n\n" + MENU, "backend.connect.duoDenied"),  # an sshd that puts Duo's words in the question
    ("Login request timed out.\n\n" + MENU, "backend.connect.duoTooSlow"),
    (MENU, "backend.connect.duoOrPassword")])
def test_duos_menu_again_after_a_refused_push_is_not_a_wrong_password(askpass, monkeypatch, menu, key):
    """pam_duo asks up to three times by itself (its "prompts" setting): the menu again, not the password."""
    def play(ask, log):
        assert ask("(u@fake) Password: ") == "pw"
        assert ask(MENU) == "1"
        assert ask(menu) is None  # one push only

    stand_in(monkeypatch, play)
    s, rec = connect(askpass, [])
    assert not s.wrong_password and rec.refused == [], "\n".join([str(s.detail), *rec.lines])
    assert getattr(s.detail, "key", "") == key, s.detail


def test_a_sign_in_that_ends_after_duo_with_no_word_blames_neither(askpass, monkeypatch):
    def play(ask, log):
        assert ask("(u@fake) Password: ") == "pw"
        ask(MENU)

    stand_in(monkeypatch, play)
    s, rec = connect(askpass, [])
    assert not s.wrong_password and rec.refused == []
    assert getattr(s.detail, "key", "") == "backend.connect.duoOrPassword", s.detail


@pytest.mark.parametrize("line", ["Autopushing login request to phone...", "Calling your phone..."])
def test_an_automatic_push_then_the_password_again_blames_neither(askpass, monkeypatch, line):
    """pam_duo's autopush asks nothing: it says that it sends a push, and only then may you refuse it."""
    def play(ask, log):
        assert ask("(u@fake) Password: ") == "pw"
        log(line)
        ask("(u@fake) Password: ")

    stand_in(monkeypatch, play)
    s, rec = connect(askpass, [])
    assert not s.wrong_password and rec.refused == [], "\n".join([str(s.detail), *rec.lines])
    assert getattr(s.detail, "key", "") == "backend.connect.duoOrPassword", s.detail


def test_the_password_asked_again_after_duo_said_no_keeps_the_password(askpass, monkeypatch):
    def play(ask, log):
        assert ask("(u@fake) Password: ") == "pw"
        ask("Passcode or option (1-2): ")
        log("Login request denied.")
        ask("(u@fake) Password: ")

    stand_in(monkeypatch, play)
    s, rec = connect(askpass, [])
    assert not s.wrong_password and rec.refused == [], "\n".join([str(s.detail), *rec.lines])
    assert getattr(s.detail, "key", "") == "backend.connect.duoDenied", s.detail


# -- Duo's "account disabled" at OpenSSH's debug level ---------------------------------------------------------

@on_linux_cluster
def test_duo_account_disabled_said_only_at_debug_level_is_seen(fake_ssh, askpass, monkeypatch):
    monkeypatch.setenv("FAKE_DUO_AFTER", "off")
    s, rec = connect(askpass, fake_ssh)
    assert s.state == State.ERROR
    assert not s.wrong_password and rec.refused == [], "\n".join([s.detail, *rec.lines])
    assert getattr(s.detail, "key", "") == "backend.connect.duoAccountOff", s.detail


@on_linux_cluster
def test_ssh_debug_lines_stay_out_of_the_log(fake_ssh, askpass):
    s, rec = connect(askpass, fake_ssh)
    assert s.state == State.CONNECTED, "\n".join(rec.lines)
    assert not any("debug1" in line for line in rec.lines), rec.lines


# -- an expired password ------------------------------------------------------------------------------------

@pytest.mark.parametrize("prompt", ["Current password: ", "(current) UNIX password: ", "New password: ",
                                    "Retype new password: ", "Enter new password: ", "Old Password: "])
def test_password_change_questions_are_their_own_kind(prompt):
    assert prompts.classify(prompt) == prompts.CHANGE


def test_the_login_password_is_still_a_password():
    for prompt in ("Password: ", "(u@fake) Password: ", "jdoe@login.example.edu's password: ", "Password:"):
        assert prompts.classify(prompt) == prompts.PASSWORD, prompt


def test_an_expired_password_is_not_a_wrong_password(askpass, monkeypatch):
    def play(ask, log):
        assert ask("(u@fake) Password: ") == "pw"
        for line in EXPIRED:
            log(f"ssh: {line}")
        ask("Current password: ")
        ask("New password: ")

    stand_in(monkeypatch, play)
    s, rec = connect(askpass, [])
    assert s.state == State.ERROR
    assert not s.wrong_password and rec.refused == [], "\n".join([s.detail, *rec.lines])
    assert getattr(s.detail, "key", "") == "backend.connect.passwordExpired", s.detail


def test_the_first_start_check_does_not_call_an_expired_password_wrong(askpass, monkeypatch):
    def play(ask, log):
        assert ask("Password: ") == "right-password"
        ask("Current password: ")

    stand_in(monkeypatch, play)
    got = login_check.check(default_clusters()[0], askpass, "jdoe", "right-password")
    assert got["ok"] is not False and getattr(got["text"], "key", "") == "backend.connect.passwordExpired", got


# -- the first-start check sees what the cluster said -------------------------------------------------------

@pytest.mark.parametrize("said, key", [(MAINTENANCE, "backend.connect.maintenanceHours"),
                                       (DUO_OFF, "backend.connect.duoAccountOff")])
def test_the_first_start_check_hears_why_the_password_was_asked_again(askpass, monkeypatch, said, key):
    def play(ask, log):
        assert ask("Password: ") == "right-password"
        log(said)
        ask("Password: ")

    stand_in(monkeypatch, play)
    got = login_check.check(default_clusters()[0], askpass, "jdoe", "right-password")
    assert got["ok"] is None and getattr(got["text"], "key", "") == key, got


def test_the_first_start_check_still_says_a_wrong_password(askpass, monkeypatch):
    def play(ask, log):
        assert ask("Password: ") == "typo"
        assert ask("Password: ") is None

    stand_in(monkeypatch, play)
    got = login_check.check(default_clusters()[0], askpass, "jdoe", "typo")
    assert got["ok"] is False, got


@pytest.mark.parametrize("line", ["debug1: input_userauth_info_req: kbd int inst:  1. Duo Push to XXX-XXX-1234",
                                  "debug1: input_userauth_info_req: kbd int name: Phone call to xxx-xxx-9876 (iOS)"])
def test_duos_menu_is_logged_without_the_phones_last_digits(line):
    from hpc_hub.core.ssh import said_by_server
    kept = said_by_server(line)
    assert kept and ("Duo Push" in kept or "Phone call" in kept)
    assert not any(d in kept for d in ("1234", "9876")), kept


def test_why_the_phones_key_couldnt_be_limited_is_logged_whole(askpass):
    """A login's own greetings come first: the command's last line, with a file's name in it, is what counts."""
    import subprocess
    last = "/home/u/.ssh/authorized_keys.hpchub.AbC123 has all of the keys: " + "x" * 150 + " the end"

    class Ssh:
        def run(self, command, timeout):
            return subprocess.CompletedProcess(command, 1, "", "Welcome to the cluster. " * 30 + "\n" + last + "\n")
    rec = Recorder()
    s = ClusterSession(ClusterConfig(id="t", name="Test", host="fake"), askpass, rec)
    s.ssh = Ssh()
    s._limit_phone_key()
    assert any(line.endswith(last) for line in rec.lines), rec.lines
