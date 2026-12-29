"""The engine's hub, session and commands in this process, signed in to the stand-in SSH server (tests/fake_sshd.py):
what it leaves alone on the cluster, how often a command goes out, and what is left of the password."""

import asyncio
import gc
import os
import queue
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import asyncssh
import pytest

if not sys.platform.startswith("linux"):
    pytest.skip("the engine is for Linux servers", allow_module_level=True)

from hpc_hub.api import health, reconnect  # noqa: E402
from hpc_hub.api import hub as app_hub  # noqa: E402
from hpc_hub.connect.state import State  # noqa: E402
from hpc_hub.core import credentials, ssh, ssh_async  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from hpc_hub.core.credentials import Login  # noqa: E402
from hpc_hub.engine import calls as engine_calls  # noqa: E402
from hpc_hub.engine import listen  # noqa: E402
from hpc_hub.engine.hub import EngineHub, EngineSession  # noqa: E402
from tests.core.test_ssh_turns import Link  # noqa: E402
from tests.engine.helpers import ROOT  # noqa: E402
from tests.fake_sshd import PASSWORD  # noqa: E402
from tests.helpers import until  # noqa: E402

SQUEUE = """#!/bin/bash
echo "squeue $*" >> "$SLURM_LOG"
case "$*" in
  *"-j 4242"*) echo "PENDING|Priority|N/A" ;;
  *PENDING*) echo "4242|Priority|N/A" ;;
  *RUNNING*) [ -z "$RUNNING" ] || echo "4141|hpc-hub|n0001|general" ;;
esac
"""
NOTED = '#!/bin/bash\necho "${0##*/} $*" >> "$SLURM_LOG"\n'


class Terminal:
    """The command's end of the socket."""

    def __init__(self):
        self.said, self.answers = [], threading.Event()

    def send(self, said: dict) -> bool:
        self.said.append(said)
        if ask := said.get("ask"):
            self.reply = {"id": ask["id"], "answer": PASSWORD}
            self.answers.set()
        return True

    def read(self) -> dict | None:
        self.answers.wait()
        self.answers.clear()
        return self.reply


class Engine:
    def __init__(self, port: int, cfg: ClusterConfig):
        self.hub = EngineHub()
        self.hub.key_only = {}
        cfg.host, cfg.port, cfg.vpn.enabled = "127.0.0.1", port, False  # never another address
        self.hub.clusters = [cfg]
        self.hub.askpass.start()
        self.s = self.hub.Session(cfg, self.hub.askpass, self.hub)
        self.hub.sessions = {cfg.id: self.s}
        self.ended = threading.Event()
        self.calls = engine_calls.Calls(self.hub, self.ended)

    def connect(self) -> dict:
        return self.calls.connect(Terminal(), {"cluster": self.s.cfg.id, "user": "jdoe"})

    def run(self, command: str, timeout: float = 30) -> dict:
        return self.calls.run(None, {"cluster": self.s.cfg.id, "command": command, "timeout": timeout})


@pytest.fixture
def slurm(tmp_path, monkeypatch):
    """squeue, scancel, salloc and sbatch that write down how they were called."""
    tools = tmp_path / "slurm"
    tools.mkdir()
    for name, text in (("squeue", SQUEUE), ("scancel", NOTED), ("salloc", NOTED), ("sbatch", NOTED)):
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    monkeypatch.setenv("SLURM_LOG", str(tmp_path / "slurm.log"))
    (tmp_path / "slurm.log").touch()
    return tmp_path / "slurm.log"


@pytest.fixture
def engine(sshd, slurm, monkeypatch):
    monkeypatch.setenv("HPC_HUB_SSH_PERSIST", "0")
    monkeypatch.setattr(ssh_async, "BRIDGE", False)
    # as in the real engine: tests before this one may have loaded the app's methods, which add their own work here
    monkeypatch.setattr(app_hub, "CONNECTED", [])
    monkeypatch.setattr(credentials, "keyring_missing", lambda: True)
    monkeypatch.setattr(credentials, "load", lambda _c, kind: Login("jdoe", "") if kind == credentials.SSH else None)
    made = Engine(sshd.port, ClusterConfig(id="fake", name="Fake", host="127.0.0.1", port=sshd.port))
    monkeypatch.setattr(app_hub, "_hub", made.hub)
    yield made
    engine_calls.let_go(made.s, 20)
    made.hub.askpass.stop()


# -- compute nodes ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("running", ["", "1"])
def test_a_job_of_another_computer_is_neither_waited_for_nor_cancelled(engine, slurm, monkeypatch, running):
    monkeypatch.setenv("RUNNING", running)
    engine.connect()
    assert engine.s.state == State.CONNECTED and not engine.s.waiting_job and engine.s.allocation is None
    engine.calls.disconnect(None, {"cluster": "fake"})
    assert engine.s.state == State.DISCONNECTED
    assert not {line.split()[0] for line in slurm.read_text().splitlines()} & {"scancel", "salloc", "sbatch"}


@pytest.mark.parametrize("ask", [True, False])
def test_no_node_is_asked_for_whatever_the_settings_say(engine, slurm, monkeypatch, ask):
    monkeypatch.setattr("tests.engine.test_session.SQUEUE", "")
    engine.s.cfg.request_node_on_connect, engine.s.cfg.ask_node = True, ask
    engine.connect()
    time.sleep(0.5)
    assert engine.s.state == State.CONNECTED and not engine.s.pick_node and engine.s.detail == ""
    assert "salloc" not in slurm.read_text()


@pytest.mark.parametrize("how", ["never", "dies"])
def test_a_sign_in_whose_answers_cannot_be_read_ends_and_the_next_one_goes_on(engine, sshd, monkeypatch, how):
    def start(_begun, args):
        assert args[1].__name__ == "_listen"
        if how == "never":
            raise RuntimeError("can't start new thread")
    with monkeypatch.context() as m:
        m.setattr(listen, "BEGINS", 0.3 if how == "dies" else 60)
        m.setattr(listen, "_thread", SimpleNamespace(start_new_thread=start))
        with pytest.raises(RuntimeError, match="too little memory"):
            engine.connect()
    assert sshd.duo == [] and engine.s.state == State.DISCONNECTED
    assert engine.connect() == {"already": False, "name": "Fake"}


def test_the_engine_brings_none_of_the_apps_own_work_to_a_connection():
    """The app's methods add what runs when a cluster connects, as sharing the list of projects: files and shells on
    the cluster that nobody asked the engine for."""
    look = ("import hpc_hub.engine.cli, hpc_hub.engine.serve, hpc_hub.engine.calls\n"
            "from hpc_hub.api import health, hub\nprint(len(hub.CONNECTED))\n")
    assert subprocess.run([sys.executable, "-W", "ignore", "-c", look], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout == "0\n"
    more = look.replace("print", "from hpc_hub.api import methods\nmethods.load_all()\nprint")
    assert subprocess.run([sys.executable, "-W", "ignore", "-c", more], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout != "0\n"  # the control: there is something to bring


# -- a command goes out once -----------------------------------------------------------------------------------
def test_a_line_is_sent_once_when_slurm_is_found_only_later(engine, tmp_path, monkeypatch):
    engine.connect()
    master = engine.s.ssh
    master.slurm_path, master._slurm_next = "", 0.0

    def found(waits=()):
        master.slurm_path = os.environ["PATH"]
        return True
    monkeypatch.setattr(master, "find_slurm", found)
    line = f"echo x >> {tmp_path}/did; echo 'bash: sbatch: command not found' >&2; exit 127"
    got = engine.run(line)
    assert (got["ran"], got["exit"]) == ("yes", 127) and (tmp_path / "did").read_text() == "x\n"
    assert master.slurm_path  # and the next command has it
    # the control: HPC Hub's own commands are still sent again
    master.slurm_path, master._slurm_next = "", 0.0
    master.on_login(line, 30, fast=False)
    assert (tmp_path / "did").read_text() == "x\n" * 3


def test_what_is_known_of_a_command_without_an_exit_code(engine, sshd, monkeypatch, tmp_path):
    engine.connect()
    assert engine.run("exit 255")["exit"] == 255
    master = engine.s.ssh
    monkeypatch.setattr(engine_calls, "_look", lambda _s: None)  # it ends just after the look
    monkeypatch.setattr(master, "alive", lambda: False)
    got = engine.run(f"touch {tmp_path}/never")
    assert (got["ran"], got["exit"]) == ("no", None) and not (tmp_path / "never").exists()
    monkeypatch.undo()


@pytest.mark.parametrize("req", [{"cluster": "other"}, {"command": ""}, {"command": "\ud800"}, {"timeout": 0}, {}])
def test_an_error_before_the_command_is_sent_says_so(engine, req):
    """{}: nobody has connected."""
    with pytest.raises((ValueError, RuntimeError)) as e:
        engine.calls.run(None, {"cluster": "fake", "command": "true", "timeout": 5, **req})
    assert e.value.not_sent


@pytest.mark.parametrize("req,says", [
    ({"command": None}, "no command"), ({"command": ["ls"]}, "no command"), ({"command": " \n"}, "no command"),
    ({"command": "a\0b"}, "no command"), ({"command": "\ud800"}, "surrogates"),
    *(({"timeout": x}, "--timeout takes") for x in (
        None, True, "5", 0, 0.9, float("nan"), float("inf"), engine_calls.LONGEST + 1)),
    ({"cluster": None}, "no such cluster"), ({"cluster": ["fake"]}, "no such cluster"),
    ({"cluster": "keys"}, "Keys")])
def test_what_makes_no_sense_never_goes_to_a_connected_cluster(engine, monkeypatch, req, says):
    engine.connect()
    engine.hub.key_only["keys"] = "Keys"
    monkeypatch.setattr(engine.s.ssh, "once", lambda *_a: pytest.fail("it was sent"))
    with pytest.raises(ValueError, match=says) as e:
        engine.calls.run(None, {"cluster": "fake", "command": "true", "timeout": 5, **req})
    assert e.value.not_sent


def test_the_longest_and_the_shortest_time_are_taken(engine):
    engine.connect()
    for timeout in (1, engine_calls.LONGEST):
        assert engine.calls._ready({"cluster": "fake", "command": "true", "timeout": timeout})[2:] == ("true", timeout)


def test_a_command_that_reads_gets_the_end_of_its_input_at_once(engine):
    """Nobody can type for it: it would hang until its time is over."""
    engine.connect()
    got = engine.run("cat; echo done", timeout=60)
    assert (got["ran"], got["exit"], got["stdout"], got["late"]) == ("yes", 0, "done\n", False)


def test_output_of_just_the_kept_length_is_whole(engine, monkeypatch):
    monkeypatch.setattr(engine_calls, "OUTPUT", 200)
    engine.connect()
    whole = engine.run("true; printf %0100d 0")
    assert not whole["cut"] and whole["stdout"] == "0" * 100
    # letters that are none in UTF-8 break nothing
    assert engine.run("printf 'a\\377b'")["stdout"] == "a\ufffdb"


def test_a_command_without_an_exit_code_never_counts_as_done(engine, monkeypatch):
    engine.connect()

    sent = []

    async def ended(*_a, **_k):  # the connection closed in good order, and no exit code came
        sent.append(1)
        return None, b"half", b""
    monkeypatch.setattr(engine.s.ssh, "_exec", ended)
    got = engine.run("true")
    assert (got["ran"], got["exit"], got["stdout"]) == ("maybe", None, "half") and "no exit code" in got["stderr"]
    assert sent == [1]  # and it isn't sent again


@pytest.mark.parametrize("limit,held,more", [(6, b"123456", False), (5, b"12345", True), (3, b"123", True)])
def test_only_what_is_over_the_limit_is_cut(limit, held, more):
    class Out:
        def __init__(self, *parts):
            self.parts = list(parts)

        async def read(self, _most):
            return self.parts.pop(0) if self.parts else b""

    async def closed():
        """It has ended."""
    kept = ssh_async.Kept(limit)
    proc = SimpleNamespace(stdout=Out(b"1234", b"56"), stderr=Out(), wait_closed=closed)
    assert asyncio.run(ssh_async._up_to(proc, kept)) == (held, b"") and kept.more is more


def test_a_connection_that_ends_while_the_command_runs_says_so(engine, sshd, tmp_path):
    engine.connect()
    got = []
    run = threading.Thread(target=lambda: got.append(engine.run(
        f"touch {tmp_path}/on; until [ -e {tmp_path}/off ]; do sleep 0.1; done", timeout=60)))
    run.start()
    assert until((tmp_path / "on").exists)
    sshd.drop()
    run.join(30)
    (tmp_path / "off").touch()
    assert [(x["ran"], x["exit"], x["late"]) for x in got] == [("maybe", None, False)] and got[0]["stderr"]


def test_an_error_after_it_was_sent_does_not_say_that_it_was_not(engine, monkeypatch):
    engine.connect()

    def full(*_a):
        raise MemoryError
    monkeypatch.setattr(engine.s.ssh, "slurm_found_late", full)  # it ran, and this comes after
    monkeypatch.setattr(engine_calls.applog, "note", full)  # and not even that can be written down
    with pytest.raises(MemoryError) as e:
        engine.run("true")
    assert not hasattr(e.value, "not_sent")


def test_a_command_that_breaks_may_have_run_and_is_not_repeated_anywhere(engine, monkeypatch):
    engine.connect()
    lines = []
    monkeypatch.setattr(engine_calls.applog, "note", lines.append)

    def broke(command, *_a):
        raise OSError(f"broke: {command}")
    monkeypatch.setattr(engine.s.ssh, "once", broke)
    got = engine.run("export TOKEN=secret")
    unknown = {"ran": "maybe", "exit": None, "late": False, "cut": False, "stdout": "", "stderr": ""}
    assert got == {**unknown, "stderr": "OSError"} and "secret" not in str(lines) and "OSError" in str(lines)
    monkeypatch.setattr(engine.s.ssh, "once", lambda c, *_a: (_ for _ in ()).throw(subprocess.TimeoutExpired(c, 1)))
    got = engine.run("export TOKEN=secret")
    assert got == {**unknown, "late": True}


@pytest.fixture
def link(engine, sshd):
    """The engine's login goes over a Link."""
    made = Link(sshd.port)
    engine.s.cfg.port = made.port
    engine.connect()
    yield made
    made.close()


def held(link, monkeypatch) -> None:
    """The next session opens, and its command stays on the way."""
    ask = asyncssh.channel.SSHClientChannel._make_request

    async def make(chan, request, *args):
        if request == b"exec":
            link.let(0)
        return await ask(chan, request, *args)
    monkeypatch.setattr(asyncssh.channel.SSHClientChannel, "_make_request", make)


def test_a_command_whose_session_did_not_open_in_time_was_not_sent(engine, link, tmp_path):
    link.let(0)  # nothing reaches the server
    got = engine.run(f"echo ran >> {tmp_path}/ran", timeout=1)
    assert (got["ran"], got["exit"], got["late"]) == ("no", None, False) and "no session in 1 s" in got["stderr"]
    channels = engine.s.ssh._conn._channels
    late = [c for c in channels.values() if c._open_waiter and c._open_waiter.cancelled()]
    assert len(late) == 1  # the command's, which nobody waits for any more
    link.let(None)
    assert until(lambda: late[0] not in channels.values()), late[0]._send_state
    assert not until((tmp_path / "ran").exists, 1)
    assert engine.run("echo ok")["stdout"] == "ok\n"


def test_a_command_that_went_out_without_an_answer_may_have_run(engine, link, tmp_path, monkeypatch):
    held(link, monkeypatch)
    got = engine.run(f"echo ran >> {tmp_path}/ran", timeout=5)  # it has to open in this time
    assert (got["ran"], got["late"]) == ("maybe", True)
    link.let(None)
    assert until((tmp_path / "ran").exists)  # it did


def test_what_a_refused_attempt_left_says_nothing_of_the_next(engine, monkeypatch):
    engine.connect()

    async def stuck(*_a, **_k):
        raise TimeoutError
    monkeypatch.setattr(engine.s.ssh, "_exec", stuck)
    with pytest.raises(subprocess.TimeoutExpired):
        engine.s.ssh._try_plain("true", 1, kept=ssh_async.Kept(10, sent=False))


@pytest.mark.parametrize("ran", ["no", "maybe"])
def test_a_connection_that_breaks_before_the_command_started(engine, link, sshd, monkeypatch, ran):
    if ran == "no":
        link.let(0)
    else:
        held(link, monkeypatch)
    asked, before, got = engine.s.ssh._conn._channels, len(engine.s.ssh._conn._channels), []
    run = threading.Thread(target=lambda: got.append(engine.run("true", timeout=60)))
    run.start()
    assert until(lambda: len(asked) > before if ran == "no" else link.left == 0)
    sshd.drop()
    run.join(30)
    assert [(x["ran"], x["late"]) for x in got] == [(ran, False)], got


# -- a login that ends or is made anew meanwhile ---------------------------------------------------------------
def test_a_login_made_during_the_look_at_the_old_one_is_not_lost(engine, monkeypatch):
    engine.connect()
    new, old = engine.s.ssh, SimpleNamespace(alive=lambda: False, stop=lambda: None)
    engine.s.ssh = old

    def healthy():
        engine.s.ssh = new
        return False
    monkeypatch.setattr(engine.s, "healthy", healthy)
    assert engine.run("echo hi")["stdout"] == "hi\n" and engine.s.state == State.CONNECTED


def test_a_check_that_is_excused_keeps_the_login_in_status(engine, monkeypatch):
    """No answer yet, but data moves: that isn't a lost login, and status says connected, in its own words."""
    engine.connect()
    monkeypatch.setattr(engine.s.ssh, "on_login", lambda command, timeout: subprocess.CompletedProcess(
        command, 0, "", ssh.EXCUSED))
    health.Health(lambda: [engine.s])._check_one(engine.s)
    said = engine.calls.status(None, {})
    assert engine.s.state == State.CONNECTED and ssh.EXCUSED not in str(said) and "'connected': True" in str(said)


def test_a_login_that_ends_during_the_steps_after_it_breaks_nothing(monkeypatch):
    class Ends(EngineSession):
        ssh = property(lambda self: self.logins.pop() if self.logins else None, lambda self, value: None)
    s, found = object.__new__(Ends), []
    s.logins, s._set = [SimpleNamespace(find_slurm=lambda: found.append(1))], lambda *a: None
    s._after_login()
    login = SimpleNamespace(ask="asks")
    s.logins, s._go_on = [login], lambda: None
    monkeypatch.setattr(EngineSession.__mro__[1], "_connect", lambda *a: None)
    s._connect(Login("jdoe", "x"), None)
    assert found == [1] and login.ask is None


def test_long_output_is_cut_and_the_command_runs_to_its_end(engine, monkeypatch, tmp_path):
    monkeypatch.setattr(engine_calls, "OUTPUT", 100_000)
    engine.connect()
    got = engine.run(f"head -c 3000000 /dev/zero | tr '\\0' a; echo done > {tmp_path}/end; exit 4")
    assert got["cut"] and got["exit"] == 4 and (tmp_path / "end").read_text() == "done\n"
    assert 99_000 < len(got["stdout"]) <= 100_000 and set(got["stdout"]) == {"a"}
    got = engine.run("echo short; echo err >&2")
    assert (got["cut"], got["stdout"], got["stderr"]) == (False, "short\n", "err\n")


# -- the password ----------------------------------------------------------------------------------------------
def test_no_object_holds_the_password_once_the_sign_in_ended(engine, sshd, monkeypatch):
    """Only this test's own: an earlier test may have left an app session signed in, and the app's open login keeps
    what answered its questions."""
    gc.collect()
    before = [x for x in gc.get_objects() if isinstance(x, Login) and x.password]  # kept, so no new one gets its id
    held, given, connect = [], [], engine.s.connect
    monkeypatch.setattr(engine.s, "connect", lambda *logins: (given.extend(x for x in logins if x), connect(*logins)))
    for right in (True, False):
        sshd.maintenance = not right
        if right:
            engine.connect()
            assert engine.s.ssh.ask is None
        else:
            engine.calls.disconnect(None, {"cluster": "fake"})
            with pytest.raises(RuntimeError):
                engine.connect()
        gc.collect()
        held += [x for x in gc.get_objects()
                 if isinstance(x, Login) and x.password and not any(x is old for old in before)]
        assert given and not any(x.password for x in given)  # also while something else still refers to one
        assert held == [] and engine.hub.passwords == {}


# -- a drop and the end ----------------------------------------------------------------------------------------
def test_after_a_drop_no_push_goes_out_by_itself(engine, sshd, monkeypatch):
    engine.connect()
    assert len(sshd.duo) == 1
    sshd.drop()
    end = time.monotonic() + 20
    while engine.s.ssh.alive():
        assert time.monotonic() < end
        time.sleep(0.05)
    assert not engine.s.healthy()
    engine.s.mark_lost()
    end = time.monotonic() + 30
    while engine.s.waiting or engine.s.state.busy or not engine.s.held:
        assert time.monotonic() < end, (engine.s.state, engine.s.detail)
        time.sleep(0.05)
    assert engine.s.state == State.ERROR and len(sshd.duo) == 1 and len(sshd.users) == 1
    assert "fake" not in reconnect._waiting
    engine.connect()  # a person can
    assert engine.s.connected and len(sshd.duo) == 2


@pytest.mark.parametrize("first", ["status", "run"])
def test_status_and_run_find_out_together_that_the_login_ended(engine, sshd, first):
    engine.connect()
    assert engine.calls.status(None, {})["clusters"][0]["connected"]
    sshd.drop()
    end = time.monotonic() + 20
    while engine.s.ssh.alive():
        assert time.monotonic() < end
        time.sleep(0.02)
    if first == "run":
        with pytest.raises(RuntimeError, match="isn't connected"):
            engine.run("true")
    assert not engine.s.connected if first == "run" else engine.s.connected
    assert not engine.calls.status(None, {})["clusters"][0]["connected"]
    end = time.monotonic() + 30
    while engine.s.waiting or engine.s.state.busy or not engine.s.held:  # it asks the old login
        assert time.monotonic() < end
        time.sleep(0.02)
    assert engine.s.state == State.ERROR and len(sshd.duo) == 1


def test_too_little_memory_does_not_end_the_wait_for_the_end():
    """The engine would then end without closing its connections."""
    ended, left = engine_calls.Ended(), [MemoryError, queue.Empty, MemoryError]

    def get(timeout):
        if left:
            raise left.pop()
        ended.set()
    ended._said = SimpleNamespace(get=get, put=lambda _x: None)
    ended.wait()
    assert ended.is_set() and left == []


def test_no_sign_in_begins_once_the_engine_ends(engine, sshd):
    engine.calls.stop(None, {})
    with pytest.raises(RuntimeError, match="stopping"):
        engine.connect()
    engine.ended.clear()
    began = []

    class Late(Terminal):  # the stop comes while the user name is typed
        def send(self, said):
            engine.ended.set()
            began.append(said)
            return super().send(said)
    real, credentials.load = credentials.load, lambda *_a: None
    try:
        with pytest.raises(RuntimeError, match="stopping"):
            engine.calls.connect(Late(), {"cluster": "fake"})
    finally:
        credentials.load = real
    assert began and sshd.users == []


def test_the_openssh_login_has_no_way_to_send_a_line_once():
    """The engine never signs in with it (serve.py takes HPC_HUB_SSH away): it couldn't promise that."""
    assert not hasattr(ssh.SshMaster, "once")
