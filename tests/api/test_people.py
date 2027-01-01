"""People on your server (api/methods/people.py): sudo -n over HPC Hub's own login when sudo needs no password,
else a Terminal tab where you type it to sudo (HPC Hub never sees it); never on yourself, a built-in cluster, or a
sign-in that can't use sudo. Nothing reaches a real host: the login is a stand-in that keeps what it was asked."""

import shlex
import subprocess

import pytest

from hpc_hub.api import hub as hub_mod
from hpc_hub.api.hub import Hub, session_json
from hpc_hub.api.methods import people
from hpc_hub.connect.session import ClusterSession
from hpc_hub.connect.state import State
from hpc_hub.core import config, ssh
from hpc_hub.core import people as core
from hpc_hub.core import people_scripts as p

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleOnlyAKeyForTheTests kpark@laptop"
LISTED = ("@me jdoe\n@groups jdoe sudo\n@u jdoe:x:1000:1000:Jane Doe:/home/jdoe:/bin/bash\n"
          "@u kpark:x:1003:1003:Kim Park:/home/kpark:/bin/bash\n@g sudo:x:27:jdoe\n@s kpark\t0\t0\n")


class Login(ssh.SshMaster):
    """HPC Hub's own login to the server, never started: argv is the real one, each command is kept and answered."""

    def __init__(self, cfg):
        super().__init__(cfg, "jdoe", {}, lambda line: None)
        self.ran, self.sudo, self.script, self.listing = [], 0, (0, "", ""), LISTED

    def on_login(self, command, timeout=60, fast=None):
        if "@@hpchub-req" in command:  # the Turbo mailbox reader of another test's hub, on a thread of its own
            return subprocess.CompletedProcess(command, 0, "0\n", "")
        self.ran.append(command)
        if command == "sudo -n true":
            return subprocess.CompletedProcess(command, self.sudo, "", "sudo: a password is required\n"
                                               if self.sudo == 1 else "")
        if command == core.LIST:
            return subprocess.CompletedProcess(command, 0, "Welcome!\n" + self.listing, "")
        code, out, err = self.script
        return subprocess.CompletedProcess(command, code, out, err)


@pytest.fixture
def h(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "clusters.toml")
    monkeypatch.setattr(config, "APP_FILE", tmp_path / "app.toml")
    events = []
    h = Hub(lambda name, data: events.append((name, data)))
    h.askpass = None
    srv = config.new_server("srv-lab", "Lab server")
    srv.host = "lab.example.edu"
    h.clusters = [c for c in config.default_clusters() if c.id == "wulver"] + [srv]
    h.sessions = {c.id: ClusterSession(c, None, h) for c in h.clusters}
    s = h.sessions["srv-lab"]
    s.ssh, s.state, s.admin = Login(srv), State.CONNECTED, True
    h.events = events
    monkeypatch.setattr(hub_mod, "_hub", h)
    return h


def _login(h) -> Login:
    return h.sessions["srv-lab"].ssh


# -- list -----------------------------------------------------------------------------------------------------------

def test_list_reads_the_people_without_sudo(h):
    got = people.list_people("srv-lab")
    assert got["you"] == "jdoe" and got["admin"] and got["group"] == "sudo"
    assert [(x["user"], x["you"], x["key"]) for x in got["people"]] == [("jdoe", True, None), ("kpark", False, False)]
    assert [x["home"] for x in got["people"]] == ["/home/jdoe", "/home/kpark"]  # shown when Remove deletes it
    assert _login(h).ran == [core.LIST]


def test_list_follows_a_change_of_your_groups(h):
    h.sessions["srv-lab"].admin = False
    assert people.list_people("srv-lab")["admin"]
    assert h.sessions["srv-lab"].admin and any(n == "session" and d["admin"] for n, d in h.events)


def test_list_says_when_nothing_came_back(h):
    _login(h).listing = ""
    with pytest.raises(RuntimeError, match="couldn't be read"):
        people.list_people("srv-lab")


# -- changes with sudo -n -------------------------------------------------------------------------------------------

def test_add_with_sudo_n_runs_the_one_script_and_says_done(h):
    got = people.add("srv-lab", "kpark", "Kim Park", KEY, False)
    assert got == {"done": True, "text": "kpark added."}
    assert _login(h).ran == ["sudo -n true", "sudo -n sh -c " + shlex.quote(p.add_script("kpark", "Kim Park", KEY,
                                                                                         False))]
    assert not any(n == "pty-argv" for n, _ in h.events)


@pytest.mark.parametrize("call,command", [
    (lambda: people.add_key("srv-lab", "kpark", KEY), p.add_key_script("kpark", KEY)),
    (lambda: people.set_sudo("srv-lab", "kpark", True), p.sudo_script("kpark", True)),
    (lambda: people.set_sudo("srv-lab", "kpark", False), p.sudo_script("kpark", False)),
    (lambda: people.lock("srv-lab", "kpark"), p.lock_script("kpark", True)),
    (lambda: people.unlock("srv-lab", "kpark"), p.lock_script("kpark", False)),
    (lambda: people.remove("srv-lab", "kpark", False), p.remove_script("kpark", False)),
    (lambda: people.remove("srv-lab", "kpark", True), p.remove_script("kpark", True)),
])
def test_each_change_runs_its_own_script(h, call, command):
    assert call()["done"]
    assert _login(h).ran == ["sudo -n true", f"sudo -n sh -c {shlex.quote(command)}"]


def test_the_scripts_exit_code_in_words(h):
    login = _login(h)
    login.script = (p.EXISTS, "kpark is already on this server.\n", "")
    with pytest.raises(ValueError, match="already on this server"):
        people.add("srv-lab", "kpark", "", "", False)
    login.script = (1, "kpark wasn't changed.\n", "userdel: user kpark is currently used by process 4242\n")
    with pytest.raises(ValueError, match="currently used by process 4242"):
        people.remove("srv-lab", "kpark", True)
    login.script = (p.YOURSELF, "", "")
    with pytest.raises(ValueError, match="your own account"):
        people.lock("srv-lab", "ab12")  # the server knows better: you are ab12 there
    login.script = (p.NO_GROUP, "", "")
    with pytest.raises(ValueError, match="No group on this server gives sudo"):
        people.set_sudo("srv-lab", "kpark", True)
    login.script = (p.ALREADY, "", "")
    assert people.add_key("srv-lab", "kpark", KEY) == {"done": True, "text": "kpark has this key already."}
    login.script = (2, "", "")
    with pytest.raises(ValueError, match="exit code 2"):
        people.unlock("srv-lab", "kpark")


def test_the_new_refusals_in_words(h):
    login = _login(h)
    login.script = (p.HOME_SHARED, "", "")
    with pytest.raises(ValueError, match="kpark wasn't removed: their home folder isn't only theirs"):
        people.remove("srv-lab", "kpark", True)
    login.script = (p.HOME_OPEN, "", "")
    got = people.remove("srv-lab", "kpark", True)
    assert got["keep_home"] is True and got["done"] is False and "in a folder that others can change" in got["text"]
    login.script = (p.RUNNING, "", "")
    with pytest.raises(ValueError, match="A change for kpark is still running on the server. Refresh in a while."):
        people.unlock("srv-lab", "kpark")
    login.script = (p.HOME_THERE, "", "")
    with pytest.raises(ValueError, match="A folder named kpark is already where their home folder would go"):
        people.add("srv-lab", "kpark", "", "", False)
    login.script = (p.MAIN_GROUP, "", "")
    with pytest.raises(ValueError, match="kpark gets sudo from their main group. HPC Hub can't change that"):
        people.set_sudo("srv-lab", "kpark", False)


def test_a_change_that_is_done_with_something_to_know(h):
    login = _login(h)
    for code, call, words in (
            (p.STILL_OPEN, lambda: people.lock("srv-lab", "kpark"), "can't sign in any more"),
            (p.STILL_OPEN, lambda: people.set_sudo("srv-lab", "kpark", False), "keeps it until it ends"),
            (p.NO_PASSWORD, lambda: people.set_sudo("srv-lab", "kpark", True), "sudo passwd kpark"),
            (p.NO_PASSWORD, lambda: people.add("srv-lab", "kpark", "", "", True), "sudo passwd kpark"),
            (p.HOME_PART, lambda: people.remove("srv-lab", "kpark", True), "couldn't be deleted")):
        login.script = (code, "", "")
        got = call()
        assert got["done"] and got["note"] is True and words in got["text"]
    login.script = (p.STILL_OPEN, "", "")
    with pytest.raises(ValueError, match="exit code 14"):  # not one of that change's codes
        people.add_key("srv-lab", "kpark", KEY)


def test_what_the_script_found_is_in_the_words(h):
    login = _login(h)
    login.script = (p.HOME_OTHERS, "Welcome!\nkpark wasn't removed: their home folder holds files of someone else "
                    "(3 in all, such as /home/kpark/a b). Nothing was deleted. You can remove kpark and keep the "
                    "folder.\n", "")
    got = people.remove("srv-lab", "kpark", True)
    assert got["done"] is False and got["keep_home"] is True
    assert got["text"].values == {"user": "kpark", "n": "3", "path": "/home/kpark/a b"}
    assert got["text"] == login.script[1].splitlines()[1]
    login.script = (p.NO_TOOL, "HPC Hub needs awk, which isn't installed on this server. Nothing was changed.\n", "")
    with pytest.raises(ValueError, match="needs awk, which"):
        people.lock("srv-lab", "kpark")
    login.script = (p.NO_TOOL, "", "")
    with pytest.raises(ValueError, match="exit code 21"):
        people.lock("srv-lab", "kpark")


def test_an_add_half_done_says_the_account_is_there_and_why(h):
    login = _login(h)
    login.script = (p.HALF, "kpark is on this server now, but not everything worked. The lines above say why.\n",
                    "usermod: cannot lock /etc/group\n")
    got = people.add("srv-lab", "kpark", "", KEY, True)
    assert got["done"] and got["note"] and "on this server now" in got["text"]
    assert got["text"].endswith("The server said: usermod: cannot lock /etc/group")


def test_no_answer_in_time_is_said_without_the_command(h, monkeypatch):
    login = _login(h)

    def slow(command, timeout=60, fast=None):
        if command == "sudo -n true":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise subprocess.TimeoutExpired(["ssh", command], timeout)
    monkeypatch.setattr(login, "on_login", slow)
    with pytest.raises(RuntimeError, match="No answer from Lab server for 180 seconds. The change may still"):
        people.remove("srv-lab", "kpark", True)


def test_a_failure_without_stderr_never_points_at_lines_above(h):
    login = _login(h)
    login.script = (1, "That didn't work for kpark. The lines above say why.\n", "")  # the script's own last line
    with pytest.raises(ValueError) as e:
        people.lock("srv-lab", "kpark")
    assert "lines above" not in str(e.value)
    assert str(e.value) == "That didn't work, and the server didn't say why (exit code 1)."
    login.script = (9, "usermod: user kpark is busy\nThat didn't work for kpark. The lines above say why.\n", "")
    with pytest.raises(ValueError) as e:
        people.lock("srv-lab", "kpark")
    assert str(e.value) == "That didn't work. The server said: usermod: user kpark is busy"


def test_no_sudo_or_no_server_is_said(h):
    _login(h).sudo = 127
    with pytest.raises(RuntimeError, match="sudo isn.t installed"):
        people.lock("srv-lab", "kpark")
    _login(h).sudo = 255
    with pytest.raises(RuntimeError, match="Can't reach Lab server"):
        people.lock("srv-lab", "kpark")


# -- sudo asks for a password: a Terminal tab -----------------------------------------------------------------------

def test_a_password_for_sudo_goes_to_a_terminal_tab_never_to_hpc_hub(h):
    login = _login(h)
    login.sudo = 1
    got = people.add("srv-lab", "kpark", "Kim Park", KEY, True)
    script = p.add_script("kpark", "Kim Park", KEY, True)
    assert got["needs_password"] is True and got["title"] == "People on Lab server" and "done" not in got
    argv = got["argv"]
    assert argv[0] == "ssh" and "-tt" in argv and "BatchMode=yes" in argv  # rides the login: asks nothing itself
    assert argv[argv.index("--") + 1:] == ["lab.example.edu", f"sudo sh -c {shlex.quote(script)}"]
    assert argv[argv.index("-l") + 1] == "jdoe"
    assert ("pty-argv", {"argv": argv}) in h.events  # the window starts only an argv the backend made
    assert login.ran == ["sudo -n true"]  # the script didn't run: the tab runs it
    assert not any("password" in a.lower() for a in argv[:-1])
    assert "-S" in argv  # HPC Hub's own login's socket: no new sign-in


# -- refused --------------------------------------------------------------------------------------------------------

def test_never_on_yourself(h):
    for call in (lambda: people.lock("srv-lab", "jdoe"), lambda: people.remove("srv-lab", " jdoe ", True),
                 lambda: people.set_sudo("srv-lab", "jdoe", False), lambda: people.add_key("srv-lab", "jdoe", KEY)):
        with pytest.raises(ValueError, match="your own account"):
            call()
    assert _login(h).ran == []


def test_never_on_a_built_in_cluster(h):
    with pytest.raises(ValueError, match="built-in cluster"):
        people.lock("wulver", "kpark")
    with pytest.raises(ValueError, match="built-in cluster"):
        people.list_people("wulver")


def test_never_without_sudo_there(h):
    h.sessions["srv-lab"].admin = False
    with pytest.raises(ValueError, match="can't use sudo"):
        people.add("srv-lab", "kpark", "", "", False)
    assert _login(h).ran == []


def test_not_connected(h):
    h.sessions["srv-lab"].state = State.DISCONNECTED
    with pytest.raises(RuntimeError, match="Connect to Lab server first"):
        people.lock("srv-lab", "kpark")


@pytest.mark.parametrize("call", [
    lambda: people.add("srv-lab", "root", "", "", False),
    lambda: people.add("srv-lab", "Kpark", "", "", False),
    lambda: people.add("srv-lab", "kpark", "Kim:Park", "", False),
    lambda: people.add("srv-lab", "kpark", "", "not a key", False),
    lambda: people.add_key("srv-lab", "kpark", ""),
    lambda: people.lock("srv-lab", "$(id)"),
    lambda: people.remove("srv-lab", "-r", True),
    lambda: people.set_sudo("srv-lab", None, True),
])
def test_bad_values_never_reach_the_server(h, call):
    with pytest.raises(ValueError):
        call()
    assert _login(h).ran == []


def test_the_methods_are_there_and_may_take_their_time():
    from hpc_hub.api import methods
    from hpc_hub.api.server import METHODS, SLOW
    methods.load_all()
    for name in ("people.list", "people.add", "people.add_key", "people.set_sudo", "people.lock", "people.unlock",
                 "people.remove"):
        assert name in METHODS and name in SLOW


# -- the session's admin flag ---------------------------------------------------------------------------------------

def test_session_json_says_admin_for_a_server_only(h):
    assert session_json(h.sessions["srv-lab"])["admin"] is True
    h.sessions["srv-lab"].admin = False
    assert session_json(h.sessions["srv-lab"])["admin"] is False
    h.sessions["wulver"].admin = True  # a cluster never shows People
    assert session_json(h.sessions["wulver"])["admin"] is False
