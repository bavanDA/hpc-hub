"""The engine's parts that the whole way (test_whole_way.py) doesn't reach: what is typed, shown and refused."""

import _thread
import getpass
import io
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import types
from contextlib import suppress

import pytest

if not sys.platform.startswith("linux"):
    pytest.skip("the engine is for Linux servers", allow_module_level=True)

from hpc_hub.connect import vpn_local  # noqa: E402
from hpc_hub.connect.askpass_server import AskpassServer  # noqa: E402
from hpc_hub.connect.vpn import VpnError  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from hpc_hub.core.paths import ASKPASS_BIN, log_dir  # noqa: E402
from hpc_hub.core.text import t  # noqa: E402
from hpc_hub.engine import calls, cli, client, listen, place, serve, terminal  # noqa: E402
from hpc_hub.engine import hub as engine_hub  # noqa: E402
from tests.engine.helpers import ROOT  # noqa: E402
from tests.helpers import until  # noqa: E402


@pytest.fixture(autouse=True)
def pipes():
    """The command ends quietly when its reader goes (cli.to_pipe). This process must not."""
    was = signal.getsignal(signal.SIGPIPE)
    yield
    signal.signal(signal.SIGPIPE, was)


# -- the command line ------------------------------------------------------------------------------------------
def test_the_words_after_the_cluster_are_the_commands_own():
    name, options, words = cli.parse(["run", "--timeout", "5", "wulver", "ls", "--json", "-n", "--", "x"])
    assert (name, options, words) == ("run", {"--timeout": "5"}, ["wulver", "ls", "--json", "-n", "--", "x"])
    assert cli.parse(["run", "wulver", "--timeout=5", "--", "--odd"])[1:] == ({"--timeout": "5"}, ["wulver", "--odd"])


@pytest.mark.parametrize("argv", [
    ["log", "../../etc/passwd"], ["log", "/etc/passwd"], ["connect"], ["connect", "a", "b"], ["run", "wulver"],
    ["connect", "wulver", "--paste", "--forward"], ["connect", "wulver", "--password", "x"],
    ["connect", "wulver", "--user"], ["log", "-n", "x"], ["nothing"],
    ["status", "--json=1"], ["log", "-n", "²"],
    ["run", "--timeout", "0", "wulver", "x"], ["run", "--timeout", "86401", "wulver", "x"]])
def test_words_that_make_no_sense_are_refused(argv, capsys):
    assert cli.main(argv) == cli.USAGE
    assert "--help" in capsys.readouterr().err


def test_a_log_of_more_lines_than_a_number_holds(capsys):
    assert cli.main(["log", "nosuchcluster", "-n", "9" * 20]) == cli.FAILED  # no log, and no traceback
    path = log_dir() / "wulver.log"
    path.write_text("one\ntwo\n")
    assert cli.main(["log", "wulver", "-n", "9" * 20]) == cli.OK
    assert "one\ntwo\n" in capsys.readouterr().out


def test_the_help_tells_the_exit_codes_apart(capsys):
    cli.main(["--help"])
    said = " ".join(capsys.readouterr().out.split())
    assert "253: it was not sent, so it is safe" in said and "254: it may have run, so check" in said
    assert (cli.NOT_SENT, cli.MAY_HAVE_RUN, cli.LATE) == (253, 254, 124)


def test_the_help_names_each_command(capsys):
    assert cli.main(["--help"]) == cli.OK
    said = capsys.readouterr().out
    assert all(f"  hpc-hub-engine {name}" in said for name in cli.COMMANDS if name != "serve")


# -- the terminal ----------------------------------------------------------------------------------------------
def test_what_a_server_says_cannot_steer_the_terminal():
    assert terminal.plain("a\x1b]0;title\x07b\x9b31m\r\u202ec\nd") == "a ]0;title b 31m  c\nd"


def test_a_password_is_never_read_where_it_would_show(monkeypatch):
    def shown(*_a, **_k):
        import warnings
        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
        return "typed in the open"
    monkeypatch.setattr(getpass, "getpass", shown)
    with pytest.raises(terminal.NoTerminal):
        terminal.hidden("Password")


@pytest.mark.parametrize("kind", ["ask", "code", "web-login"])
def test_what_may_be_a_secret_is_read_hidden(monkeypatch, kind):
    monkeypatch.setattr(terminal, "there", lambda: True)
    monkeypatch.setattr(terminal, "seen", lambda _p: pytest.fail("shown"))
    monkeypatch.setattr(terminal, "hidden", lambda _p: "secret")
    assert terminal.ask({"kind": kind, "name": "X", "prompt": "Odd question?", "url": "https://x", "cookie": "c",
                          "site": "x", "last": "y"}) \
        == "secret"


def test_the_port_is_forwarded_to_where_openconnect_listens():
    """Only on IPv6's loopback, and quoted for shells that read [ ] as a pattern."""
    said = t("backend.engine.webForward", name="X", url="https://x", site="x", port=engine_hub.BACK)
    assert "or other people use this server, press Ctrl+C and connect again with --paste" in said
    assert 'ssh -N -o ExitOnForwardFailure=yes -L "29786:[::1]:29786" YOU@' in said


ME = "me:x:4321:1::/home/me:/bin/bash\n"
SYSTEM = "root:x:0:0::/root:/bin/bash\nnobody:x:65534:65534::/:/bin/sh\nold:x:4000:1::/:/usr/sbin/nologin\n"


@pytest.mark.parametrize("accounts,shared", [
    (SYSTEM + ME, False), (SYSTEM + ME + "ann:x:4001:1::/home/ann:/bin/bash\n", True),
    (SYSTEM + ME + "first:x:1000:1::/home/first:/bin/bash\n", True),
    (SYSTEM + ME + "odd:x:-:1::/:/bin/bash\nshort:x:4001\n\n", False),
    (SYSTEM + ME + "j\udce9:x:4001:1::/home/j:/bin/bash\n", True),  # no UTF-8
    (SYSTEM, True),  # yours comes over the network, and so may others
    (None, True)])
def test_who_else_has_an_account_decides_how_a_web_sign_in_comes_back(tmp_path, monkeypatch, accounts, shared):
    path = tmp_path / "passwd"
    if accounts is not None:
        path.write_text(accounts, errors="surrogateescape")
    monkeypatch.setattr(place, "ACCOUNTS", path)
    monkeypatch.setattr(os, "getuid", lambda: 4321)
    assert place.others() is shared
    paste, why = calls.Calls._web_way({"web": ""})
    assert paste is shared and ("--forward" in why) is shared
    assert calls.Calls._web_way({"web": "paste"}) == (True, "")
    assert calls.Calls._web_way({"web": "forward"}) == (False, "")


@pytest.mark.parametrize("why,said", [
    ("Address already in use", "Port 29786 on this server is in use, maybe by another"),
    ("Permission denied", "to port 29786 on this server (Permission denied)"),
    ("Cannot assign requested address", "IPv6 is off")])
def test_a_sign_in_without_its_port_goes_on_by_pasting_and_says_why(hub, monkeypatch, why, said):
    cfg = ClusterConfig(id="x", name="X", host="127.0.0.1", port=1)
    s = engine_hub.EngineSession(cfg, AskpassServer("no.sock"), hub)
    monkeypatch.setattr(engine_hub.ClusterSession, "vpn", types.SimpleNamespace())
    monkeypatch.setattr(vpn_local, "is_local", lambda _v: True)
    s.vpn.without_port(why)
    assert said in s.paste_why and "--paste" in s.paste_why
    s.paste, s.paste_why = True, ""
    s.vpn.without_port(why)
    assert s.paste_why == ""  # it was asked for


def test_why_the_token_is_pasted_is_shown_before_the_steps(monkeypatch):
    lines = []
    monkeypatch.setattr(terminal, "there", lambda: True)
    monkeypatch.setattr(terminal, "show", lines.append)
    monkeypatch.setattr(terminal, "hidden", lambda _p: "x")
    terminal.ask({"kind": "web-login", "name": "X", "url": "https://x", "cookie": "c", "site": "x", "last": "y",
                  "why": "the reason"})
    assert lines[0] == "the reason" and "https://x" in lines[1]


@pytest.mark.parametrize("shown", [True, False])
def test_a_web_sign_in_that_failed_says_to_close_what_leads_there(monkeypatch, capsys, shown):
    def call(_do, _req, say, _ask):
        if shown:
            say({"page": {"name": "X", "url": "https://x", "site": "x", "port": 1}})
        raise client.EngineError("it failed")
    monkeypatch.setattr(terminal, "there", lambda: True)
    monkeypatch.setattr(client, "start", lambda: None)
    monkeypatch.setattr(client, "call", call)
    monkeypatch.setattr(serve, "closed_to_others", lambda: None)
    assert cli.main(["connect", "wulver"]) == cli.FAILED
    assert ("stop the ssh command" in capsys.readouterr().err) is shown


def test_the_engines_line_stands_on_its_own(capsys):
    cli.ours("text", "Connection lost")
    cli.ours("text", "Connection lost\n")
    assert capsys.readouterr().err == "\nhpc-hub-engine: text\nhpc-hub-engine: text\n"
    assert cli.sentence(" Not connected \n") == "Not connected." and cli.sentence("Is it?") == "Is it?"


def test_an_unknown_question_gets_no_answer(monkeypatch):
    monkeypatch.setattr(terminal, "there", lambda: True)
    assert terminal.ask({"kind": "from-a-newer-engine"}) is None


# -- the socket ------------------------------------------------------------------------------------------------
@pytest.fixture
def listener(tmp_path, monkeypatch):
    """A busy computer may need long for what takes no time here: no test ends well or badly by these two."""
    monkeypatch.setattr(listen, "BEGINS", 60)
    monkeypatch.setattr(listen, "FIRST", 60)
    got = []
    made = listen.Listener(tmp_path / "e.sock", {"hello": lambda _c, req: got.append(req) or {"ok": True}})
    made.open()
    made.got = got
    yield made
    made.close()


def said(path, do="hello") -> bytes:
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(str(path))  # without a time limit it waits for a place in the queue
        s.settimeout(60)
        with suppress(BrokenPipeError):  # refused before it was read: the answer is there all the same
            s.sendall(json.dumps({"do": do}).encode() + b"\n")
        try:
            return s.makefile("rb").read()
        except ConnectionResetError:
            return b""


# -- 253 only for what certainly wasn't sent -------------------------------------------------------------------
@pytest.fixture
def ran(listener, monkeypatch, capsys):
    """Runs `run`, whose engine is the listener: its exit code, and what it says."""
    monkeypatch.setattr(place, "socket_path", lambda: listener.path)
    result = {"ran": "yes", "exit": 0, "late": False, "cut": False, "stdout": "x", "stderr": ""}

    def go(call=lambda _c, _r: result) -> tuple[int, str]:
        monkeypatch.setitem(listener.calls, "run", call)
        code = cli.main(["run", "wulver", "true"])
        return code, capsys.readouterr().err
    go.result = result
    return go


def raises(error: Exception):
    def call(_conn, _req):
        raise error
    return call


def no_memory(_said) -> str:
    raise MemoryError


@pytest.mark.parametrize("do", [no_memory, lambda said: json.JSONEncoder().encode(object())])
def test_an_answer_that_cannot_be_made_is_no_never_sent(ran, monkeypatch, do):
    """The command ran, and its output was too much for the memory that was left: that was told as "not sent"."""
    real, did = json.dumps, []
    monkeypatch.setattr(listen.json, "dumps", lambda said, **k: do(said) if "done" in said else real(said, **k))
    code, err = ran(lambda _c, _r: did.append(1) or ran.result)
    assert code == 254 and "may have run" in err and "not sent" not in err and did == [1]


def test_a_caller_does_not_wait_for_an_answer_that_cannot_be_made_while_something_still_reads(ran, monkeypatch):
    """A sign-in has a thread that reads what the terminal types: it holds the connection open."""
    real = json.dumps
    monkeypatch.setattr(listen.json, "dumps", lambda said, **k: no_memory(said) if "done" in said else real(said, **k))

    def call(conn, _req):
        threading.Thread(target=conn.read, daemon=True).start()
        return ran.result
    assert ran(call)[0] == 254


@pytest.mark.parametrize("error", [RuntimeError("odd"), ValueError("odd"), OSError("odd"), MemoryError()])
def test_an_error_that_does_not_say_so_is_no_never_sent(ran, error):
    """Also one of an older engine, which knew no such word."""
    code, err = ran(raises(error))
    assert code == 254 and "may have run" in err and "not sent" not in err
    error.not_sent = True
    code, err = ran(raises(error))
    assert code == 253 and "safe to run it again" in err and "may have run" not in err


@pytest.mark.parametrize("answer", [{"error": "odd", "not_sent": "no"}, {"done": {}}, {"done": None}, {"other": 1}])
def test_an_answer_that_makes_no_sense_is_no_never_sent(ran, monkeypatch, answer):
    monkeypatch.setattr(listen.Listener, "_answer", staticmethod(lambda *_a: answer))
    code, err = ran()
    assert code == 254 and "may have run" in err


def test_what_breaks_in_the_command_after_it_was_sent_is_no_never_sent(ran, monkeypatch):
    read = client.Conn.read

    def broken(conn, limit=listen.LINE):
        if limit == -1:
            raise MemoryError
        return read(conn, limit)
    monkeypatch.setattr(client.Conn, "read", broken)
    code, err = ran()
    assert code == 254 and "may have run" in err


def test_what_the_engine_never_took_is_safe_to_run_again(ran, listener, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(listener, "_room", threading.Semaphore(0))
        code, err = ran()
        assert code == 253 and "too many" in err
    with monkeypatch.context() as m:
        m.setattr(listener, "calls", {})
        with pytest.raises(client.NotSent):
            client.call("run")
    with monkeypatch.context() as m:
        m.setattr(client, "peer_uid", lambda _s: os.getuid() + 1)
        assert ran()[0] == 253

    def broken():
        raise PermissionError("no folder")
    for path in (lambda: listener.path.with_name("none.sock"), broken):  # no engine, and no way to one
        monkeypatch.setattr(place, "socket_path", path)
        code, err = ran()
        assert code == 253 and "safe to run it again" in err


@pytest.mark.parametrize("got,code,out,says", [
    ({"exit": 7, "stderr": "err\n"}, 7, "x", "err\n"),
    ({"ran": "no", "exit": None, "stdout": "", "stderr": "no session"}, 253, "", "hpc-hub-engine: no session. The"),
    ({"ran": "maybe", "exit": None, "stderr": "half"}, 254, "x", "half\nhpc-hub-engine: The connection broke"),
    ({"ran": "maybe", "exit": None, "late": True, "stderr": "half"}, 124, "x", "half\nhpc-hub-engine: The command"),
    ({"exit": 3, "cut": True, "stderr": "err"}, 3, "x", "err\nhpc-hub-engine: Only the first")])
def test_each_end_of_a_command_has_its_own_exit_code_and_words(listener, monkeypatch, capsys, got, code, out, says):
    monkeypatch.setattr(place, "socket_path", lambda: listener.path)
    done = {"ran": "yes", "exit": 0, "late": False, "cut": False, "stdout": "x", "stderr": "", **got}
    monkeypatch.setitem(listener.calls, "run", lambda _c, _r: done)
    assert cli.main(["run", "wulver", "true"]) == code
    said = capsys.readouterr()
    assert said.out == out and said.err.startswith(says)
    assert ("hpc-hub-engine:" in said.err) is (says != "err\n")
    assert ("may have run" in said.err) is (code == 254) and ("safe to run it again" in said.err) is (code == 253)


@pytest.mark.parametrize("argv,line,timeout", [
    (["a", "echo $HOME; ls"], "echo $HOME; ls", cli.TIMEOUT),
    (["a", "echo", "$HOME; ls"], "echo '$HOME; ls'", cli.TIMEOUT),
    (["--timeout", "1", "a", "x"], "x", 1), (["--timeout", str(cli.LONGEST), "a", "x"], "x", cli.LONGEST)])
def test_the_engine_gets_the_line_and_the_time_as_they_were_typed(ran, listener, monkeypatch, argv, line, timeout):
    got = []
    monkeypatch.setitem(listener.calls, "run", lambda _c, req: got.append(req) or ran.result)
    assert cli.main(["run", *argv]) == 0
    assert got == [{"cluster": "a", "command": line, "timeout": timeout}]


def test_letters_that_the_servers_language_lacks_cost_no_exit_code(ran, monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    monkeypatch.setattr(sys, "stdout", out)
    assert ran(lambda _c, _r: {**ran.result, "exit": 4, "stdout": "a\u00e9\n"})[0] == 4
    assert out.buffer.getvalue() == b"a?\n"


def test_ctrl_c_says_that_the_command_may_have_run(monkeypatch, capsys):
    def stopped(*_a, **_k):
        raise KeyboardInterrupt
    monkeypatch.setattr(client, "call", stopped)
    assert cli.main(["run", "a", "x"]) == cli.STOPPED == 130 and "may have run" in capsys.readouterr().err


def once(monkeypatch, how: str) -> list:
    """The next thread for a command can't be started, dies before it begins, or only seems not to have started."""
    real, failed = _thread.start_new_thread, []

    def start(begun, args):
        listen.BEGINS = 60
        if failed or args[1].__name__ != "_serve":
            return real(begun, args)
        failed.append(how)
        if how == "dies":  # it had too little memory to begin
            listen.BEGINS = 0.3
            return 0
        if how == "read":
            real(begun, args)
            assert until(_thread.read.is_set, 60)
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(listen, "BEGINS", 60)
    monkeypatch.setattr(listen, "_thread", types.SimpleNamespace(start_new_thread=start))
    return failed


@pytest.mark.parametrize("how", ["never", "dies"])
def test_a_command_that_gets_no_thread_is_not_sent_and_the_next_one_is_taken(ran, listener, monkeypatch, how):
    did, failed = [], once(monkeypatch, how)
    code, err = ran(lambda _c, _r: did.append(1) or ran.result)
    assert code == 253 and "too little memory" in err and "safe to run it again" in err
    assert len(failed) == 1 and did == [] and not listener._unread
    assert ran(lambda _c, _r: did.append(1) or ran.result)[0] == 0 and did == [1]


def test_a_command_whose_thread_started_after_all_is_never_told_as_not_sent(ran, monkeypatch):
    read = threading.Event()
    monkeypatch.setattr(_thread, "read", read, raising=False)
    once(monkeypatch, "read")
    code, err = ran(lambda _c, _r: read.set() or time.sleep(0.5) or ran.result)
    assert code == 0 and "not sent" not in err


class HeldBetween:
    """The listener's lock. The command's thread stands still as soon as it first gives it back, until the thread that
    takes callers has looked whether the request was read."""

    def __init__(self, read: threading.Event):
        self.lock, self.read, self.looked = threading.Lock(), read, threading.Event()

    def __enter__(self):
        self.lock.acquire()

    def __exit__(self, *_exc):
        self.lock.release()
        if threading.current_thread().name == "engine-socket":
            if self.read.is_set():
                self.looked.set()
        elif not self.read.is_set():
            self.read.set()
            assert self.looked.wait(60)


def test_a_request_is_read_and_taken_in_one_step(ran, listener, monkeypatch):
    """Between two steps its caller was told "not sent", and then it ran."""
    did, read = [], threading.Event()
    monkeypatch.setattr(_thread, "read", read, raising=False)
    monkeypatch.setattr(listener, "_lock", HeldBetween(read))
    once(monkeypatch, "read")
    code, err = ran(lambda _c, _r: did.append(1) or ran.result)
    assert until(lambda: did) and listener._lock.looked.is_set()
    assert code == 0 and "not sent" not in err


def test_a_caller_does_not_wait_when_its_error_cannot_be_told(ran, monkeypatch):
    def call(conn, _req):
        threading.Thread(target=conn.read, daemon=True).start()  # as a sign-in's: it holds the connection open
        raise OSError("odd")
    monkeypatch.setattr(listen.traceback, "format_exc", lambda: no_memory(""))
    monkeypatch.setattr(sys, "unraisablehook", lambda _e: None)
    code, err = ran(call)
    assert code == 254 and "may have run" in err


def test_a_thread_that_begins_as_its_caller_is_hung_up_on_leaves_the_last_word_to_that(ran, listener, monkeypatch):
    """It closed the connection first, so the caller was told nothing: "may have run" for what was never sent."""
    did, late, tell = [], [], listener._hang_up

    def hang_up(conn):
        while late:
            begun, args = late.pop()
            begun(*args)  # to its end
        tell(conn)
    monkeypatch.setattr(listener, "_hang_up", hang_up)
    with monkeypatch.context() as m:
        m.setattr(listen, "BEGINS", 0.1)
        m.setattr(listen, "_thread", types.SimpleNamespace(start_new_thread=lambda *begun: late.append(begun)))
        code, err = ran(lambda _c, _r: did.append(1) or ran.result)
    assert code == 253 and "safe to run it again" in err and did == []
    assert until(lambda: listener._hanging_up is None)
    assert ran()[0] == 0


@pytest.mark.parametrize("reading", [False, True])
def test_a_caller_is_hung_up_on_when_there_is_no_memory_even_to_begin_that(ran, listener, monkeypatch, reading):
    """reading: its thread began after all, and waits for the request at that moment."""
    in_read, begun = threading.Event(), []
    if reading:
        real = listen.Conn.read
        monkeypatch.setattr(listen.Conn, "read", lambda c, *a: (in_read.set(), real(c, *a))[1])

    def start(call, args):
        if reading:
            begun.append(_thread.start_new_thread(call, args))
            assert in_read.wait(60)
        raise RuntimeError("can't start new thread")
    with monkeypatch.context() as m, socket.socket(socket.AF_UNIX) as s:
        m.setattr(listen, "_thread", types.SimpleNamespace(start_new_thread=start))
        m.setattr(listener, "_hang_up", no_memory)
        s.settimeout(30)
        s.connect(str(listener.path))
        assert s.recv(100) == b""
        assert until(lambda: listener._hanging_up is None) and not listener._unread
    assert ran()[0] == 0 and listener.got == []


def test_a_request_that_was_hung_up_on_while_it_was_read_is_not_taken(listener):
    ours, theirs = socket.socketpair()
    with ours, theirs:
        ours.sendall(b'{"do": "hello"}\n')
        listener._serve(theirs)  # nobody waits under its name any more
        assert listener.got == [] and ours.recv(10) == b""


def test_a_thread_that_begins_too_late_does_nothing(listener, monkeypatch):
    notes = []
    monkeypatch.setattr(listen.applog, "note", notes.append)
    ours, theirs = socket.socketpair()
    ours.close()
    theirs.close()
    listener._serve(theirs)
    assert notes == [] and listener.got == []


def test_a_caller_that_can_be_told_nothing_is_hung_up_on(ran, monkeypatch):
    once(monkeypatch, "never")
    real = json.dumps
    monkeypatch.setattr(listen.json, "dumps",
                        lambda said, **k: no_memory(said) if "not_sent" in said else real(said, **k))
    code, err = ran()
    assert code == 254 and "may have run" in err
    assert ran()[0] == 0


# Linux puts a file number by for the next caller when accept begins to wait, not when the caller comes. So "fill" is
# done once every earlier caller's thread has ended and one number is neither open nor to be had: until then the
# engine is still on its way back to accept, or between two tries, and all the numbers would be taken from it.
FULL = """
import _thread, os, resource, sys, threading, time
from pathlib import Path
from hpc_hub.engine import listen
ran, free = [], threading.Event()
def hold(conn, _req):
    conn.send({"say": "held"})
    return {"freed": free.wait(60)}
made = listen.Listener(Path(sys.argv[1]), {"run": lambda _c, _r: ran.append(1) or {"ran": len(ran)}, "hold": hold})
made.open()
resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
threads = _thread._count()
print("ready", flush=True)
def closed(n):
    try:
        os.fstat(n)
    except OSError:
        return True
def fill():
    try:
        while True:
            files.append(os.open("/dev/null", os.O_RDONLY))
    except OSError:
        return
for line in sys.stdin:
    if line == "fill\\n":
        free.clear()
        while True:
            files = []
            if _thread._count() == threads:
                fill()
                if len([n for n in range(64) if closed(n)]) == 1:
                    had = len(files)
                    fill()
                    if len(files) == had:
                        break
            for f in files:
                os.close(f)
            time.sleep(0.01)
    else:
        for f in files:
            os.close(f)
        free.set()
    print(len(ran), time.process_time(), flush=True)
"""


def test_an_engine_without_file_numbers_says_so_and_goes_on(tmp_path, monkeypatch):
    path = tmp_path / "e.sock"
    monkeypatch.setattr(place, "socket_path", lambda: path)
    with subprocess.Popen([sys.executable, "-c", FULL, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, cwd=ROOT) as engine:
        def asks(what: str) -> list[str]:
            engine.stdin.write(f"{what}\n")
            engine.stdin.flush()
            return engine.stdout.readline().split()
        try:
            assert engine.stdout.readline() == "ready\n"
            assert client.call("run", wait=60) == {"ran": 1}
            for _ in range(2):
                began = float(asks("fill")[1])
                held, freed = threading.Event(), []  # this caller gets the number that is put by
                last = threading.Thread(target=lambda h=held, f=freed: f.append(
                    client.call("hold", say=lambda _s: h.set())), daemon=True)
                last.start()
                assert held.wait(60)
                for _ in range(3):  # its spare file number is there again each time
                    with pytest.raises(client.NotSent, match="too many open files"):
                        client.call("run", wait=60)
                time.sleep(1)
                ran, now = asks("free")
                assert float(now) - began < 0.5  # it waits between its tries
                last.join(60)
                assert freed == [{"freed": True}]
            assert ran == "1" and client.call("run", wait=60) == {"ran": 2}
        finally:
            engine.kill()


def test_only_the_same_user_is_answered(listener, monkeypatch):
    assert json.loads(said(listener.path)) == {"done": {"ok": True}}
    assert stat.S_IMODE(listener.path.stat().st_mode) == 0o600
    monkeypatch.setattr(listen, "peer_uid", lambda _s: os.getuid() + 1)
    assert said(listener.path) == b"" and len(listener.got) == 1
    monkeypatch.setattr(listen, "peer_uid", lambda _s: None)  # it can't be told: refused too
    assert said(listener.path) == b"" and len(listener.got) == 1
    assert until(lambda: not listener._unread)  # it takes no place from others


def test_half_a_request_is_not_taken(listener, monkeypatch):
    """Its sender ended while it wrote, so nobody waits for what it asks."""
    broke = []
    monkeypatch.setattr(sys, "unraisablehook", broke.append)
    for line in (b'{"do": "hello"}', b'{"do": "hello"', b'["do", "hello"]\n', b'"hello"\n', b"hello\n", b"\n",
                 b"[" * 100_000 + b"\n"):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            s.connect(str(listener.path))
            s.sendall(line)
            s.shutdown(socket.SHUT_WR)
            assert s.recv(100) == b"" and listener.got == [], line[:20]
    assert json.loads(said(listener.path)) == {"done": {"ok": True}} and broke == []


def test_a_caller_that_says_nothing_is_hung_up_on_and_one_that_was_heard_has_all_the_time(listener, monkeypatch):
    monkeypatch.setattr(place, "socket_path", lambda: listener.path)
    with monkeypatch.context() as m, socket.socket(socket.AF_UNIX) as s:
        m.setattr(listen, "FIRST", 0.3)
        s.settimeout(30)
        s.connect(str(listener.path))
        assert s.recv(1) == b""
        assert until(lambda: not listener._unread)

    def asks(conn, _req):  # as a sign-in does
        conn.send({"say": "one moment"})
        conn.send({"ask": {"id": 5, "prompt": "?"}})
        return {"got": conn.read(), "limit": conn.sock.gettimeout()}
    monkeypatch.setitem(listener.calls, "asks", asks)
    steps = []
    answer = client.call("asks", say=steps.append, ask=lambda q: f"typed for {q['prompt']}")
    assert answer == {"got": {"id": 5, "answer": "typed for ?"}, "limit": None} and steps == ["one moment"]


def test_no_answer_in_time_is_told_from_an_engine_that_ended(listener, monkeypatch):
    monkeypatch.setattr(place, "socket_path", lambda: listener.path)
    monkeypatch.setitem(listener.calls, "ends", lambda _c, _r: no_memory(""))
    with monkeypatch.context() as m:
        m.setattr(listener, "_end", lambda _conn, _said: None)
        for wait, words in ((None, "ended, or could not answer"), (60, "doesn't answer")):
            with pytest.raises(client.Unanswered, match=words):
                client.call("ends", wait=wait)
    over = threading.Event()
    monkeypatch.setitem(listener.calls, "slow", lambda _c, _r: {"over": over.wait(30)})
    with pytest.raises(client.EngineError, match="doesn't answer"):
        client.call("slow", wait=0.3)
    over.set()
    assert client.running()
    listener.close()
    assert not client.running()


def test_another_users_program_is_noted_and_an_ordinary_error_is_not(listener, monkeypatch):
    notes = []
    monkeypatch.setattr(listen.applog, "note", notes.append)
    for error in (ValueError("odd"), RuntimeError("odd")):
        monkeypatch.setitem(listener.calls, "breaks", raises(error))
        assert json.loads(said(listener.path, "breaks")) == {"error": "odd"}
    assert notes == []  # a person is told
    monkeypatch.setitem(listener.calls, "breaks", raises(KeyError("odd")))
    assert b"error" in said(listener.path, "breaks") and "KeyError" in notes.pop()
    monkeypatch.setattr(listen, "peer_uid", lambda _s: os.getuid() + 1)
    assert said(listener.path) == b"" and "another user" in notes.pop() and notes == []


def test_only_the_oldest_silent_caller_makes_room_for_one_more(listener, monkeypatch):
    monkeypatch.setattr(listen, "MOST", 2)
    monkeypatch.setattr(listen, "FIRST", 60)
    with socket.socket(socket.AF_UNIX) as a, socket.socket(socket.AF_UNIX) as b, socket.socket(socket.AF_UNIX) as c:
        for n, s in enumerate((a, b), 1):
            s.settimeout(30)
            s.connect(str(listener.path))
            assert until(lambda n=n: len(listener._unread) == n)
        with pytest.raises(TimeoutError):
            a.settimeout(0.3)
            a.recv(1)
        c.settimeout(30)
        c.connect(str(listener.path))
        a.settimeout(30)
        assert a.recv(1) == b""
        for s in (b, c):
            s.sendall(b'{"do": "hello"}\n')
            assert b"done" in s.recv(100)
    assert not listener._unread


def test_the_spare_file_is_given_up_only_for_a_caller_and_taken_again(tmp_path, monkeypatch):
    made = listen.Listener(tmp_path / "e.sock", {})
    made._keep_spare()
    spare = made._spare
    made._hang_up(None)
    with socket.socket(socket.AF_UNIX) as sock, socket.socket(socket.AF_UNIX) as caller:
        sock.bind(str(made.path))
        sock.listen(4)
        assert made._spared(sock) is None and made._spare == spare  # nobody waits
        caller.connect(str(made.path))

        def full():
            raise OSError(24, "Too many open files")
        gone = types.SimpleNamespace(fileno=sock.fileno, accept=full)
        assert made._spared(gone) is None and made._spare is not None  # for the next try
        made._sock, spare, closed, close = sock, made._spare, [], os.close
        with monkeypatch.context() as m:
            m.setattr(listen.os, "close", lambda fd: closed.append(fd) or close(fd))
            conn = made._spared(sock)
        assert conn and made._spare is None and closed == [spare]
        made._hang_up(conn)
        assert conn.fileno() < 0 and b"not_sent" in caller.recv(1000)
        spare = made._spare
        assert spare is not None
        ours, theirs = socket.socketpair()
        with ours:
            made._hang_up(theirs)
        assert made._spare == spare
        made.path.unlink()
        made._sock = None
    made.close()


def test_another_users_program_is_told_nothing_when_it_cannot_be_served(listener, monkeypatch):
    monkeypatch.setattr(listen, "peer_uid", lambda _s: os.getuid() + 1)
    ours, theirs = socket.socketpair()
    with ours:
        listener._hang_up(theirs)
        assert ours.recv(100) == b""


@pytest.mark.parametrize("do", [["hello"], {"a": 1}, None, 5, "nothing"])
def test_a_request_for_nothing_it_knows_is_not_sent(listener, do):
    got = json.loads(said(listener.path, do))
    assert got["not_sent"] is True and "another version" in got["error"] and listener.got == []


def test_a_request_without_an_end_is_not_kept_in_memory(listener):
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(str(listener.path))
        s.settimeout(60)
        with suppress(BrokenPipeError, ConnectionResetError):  # hung up on, before all of it was read
            s.sendall(b" " * (listen.LINE + 65536))
            assert s.recv(1) == b""
    assert listener.got == [] and said(listener.path)


def test_a_socket_that_is_gone_already_does_not_stop_the_end(tmp_path):
    made = listen.Listener(tmp_path / "e.sock", {})
    made.open()
    made.path.unlink()
    made.close()


def test_a_closed_listener_leaves_no_socket_and_no_open_file(tmp_path):
    made = listen.Listener(tmp_path / "e.sock", {})
    made.open()
    spare = made._spare
    assert os.path.samestat(os.fstat(spare), os.stat(os.devnull)) and made.path.exists()
    made.close()
    assert made._spare is None and not made.path.exists()
    made.close()  # again, as after an error


def test_a_command_says_nothing_to_another_users_engine(listener, monkeypatch):
    monkeypatch.setattr(place, "socket_path", lambda: listener.path)
    assert client.call("hello") == {"ok": True}
    monkeypatch.setattr(client, "peer_uid", lambda _s: os.getuid() + 1)
    with pytest.raises(client.EngineError, match="another user"):
        client.call("hello", {"secret": "x"})
    assert len(listener.got) == 1


def test_too_many_commands_at_once_are_told_so_and_it_goes_on(listener, monkeypatch):
    began, over = threading.Event(), threading.Event()
    monkeypatch.setattr(listener, "_room", threading.Semaphore(1))
    monkeypatch.setitem(listener.calls, "slow", lambda _c, _r: {"ok": not began.set() and over.wait(60)})
    first = threading.Thread(target=said, args=(listener.path, "slow"))
    first.start()
    try:
        assert began.wait(60) and b"too many" in said(listener.path)
    finally:
        over.set()
        first.join()
    assert until(lambda: b"done" in said(listener.path), 60)  # its answer goes out just before its room is free


def test_stop_gets_through_when_no_other_command_does(listener, monkeypatch):
    monkeypatch.setattr(listener, "_room", threading.Semaphore(0))
    monkeypatch.setattr(listener, "calls", {do: lambda _c, _r: {} for do in ("hello", *listen.ALWAYS)})
    assert "stop" in listen.ALWAYS and b"too many" in said(listener.path)
    for do in listen.ALWAYS:
        assert b"done" in said(listener.path, do)
    assert b"too many" in said(listener.path)  # and those gave no room to others


def test_callers_that_say_nothing_hold_nobody_up(listener, monkeypatch):
    monkeypatch.setattr(listener, "calls", {do: lambda _c, _r: {} for do in ("hello", *listen.ALWAYS)})
    silent = [socket.socket(socket.AF_UNIX) for _ in range(listen.MOST + 20)]
    began = time.monotonic()
    try:
        for s in silent:
            s.connect(str(listener.path))
            s.settimeout(listen.FIRST / 2)
        for do in ("hello", *listen.ALWAYS):
            assert b"done" in said(listener.path, do)
        assert time.monotonic() - began < listen.FIRST / 2
        assert silent[0].recv(1) == b""  # the oldest are hung up on
        silent[-1].sendall(b'{"do": "hello"}\n')  # and the newest are still heard
        assert b"done" in silent[-1].recv(100)
    finally:
        for s in silent:
            s.close()


def test_a_command_that_cannot_be_taken_does_not_end_the_socket(tmp_path):
    """Too many open files, say: accept fails, and works again once some are closed."""
    class Full:
        fails = 3

        def __init__(self, sock):
            self.sock = sock

        def accept(self):
            conn = self.sock.accept()
            if self.fails:
                self.fails -= 1
                conn[0].close()
                raise OSError(24, "Too many open files")
            return conn

        def close(self):
            self.sock.close()

        def shutdown(self, how):
            self.sock.shutdown(how)

    def start(thread, made):  # its listener gets the full one instead of its own
        if isinstance(made._sock, socket.socket):
            made._sock = Full(made._sock)
            if thread._args:
                thread._args = (made._sock,)
        real(thread)
    for made, reach in ((listen.Listener(tmp_path / "e.sock", {"hello": lambda _c, _r: {}}), "engine"),
                        (AskpassServer("full.sock"), "askpass")):
        real = threading.Thread.start
        threading.Thread.start = lambda t, made=made: start(t, made)
        try:
            made.open() if reach == "engine" else made.start()
        finally:
            threading.Thread.start = real
        if reach == "askpass":
            token = made.register(lambda _p: "yes")
        for _ in range(3):
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(str(made.path))
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            s.connect(str(made.path))
            s.sendall(b'{"do": "hello"}\n' if reach == "engine" else
                      json.dumps({"token": token, "prompt": "x"}).encode() + b"\n")
            assert s.makefile("rb").readline(), reach
        made.close() if reach == "engine" else made.stop()


def test_the_app_knows_an_engine_that_runs(monkeypatch):
    from hpc_hub.api import hub as app_hub
    made = listen.Listener(place.socket_path(), {})
    made.open()
    try:
        assert app_hub.engine_holds()
    finally:
        made.close()
    assert not app_hub.engine_holds()


def test_the_app_never_waits_for_an_engine_that_is_stuck(monkeypatch):
    from hpc_hub.api import hub as app_hub
    path = place.socket_path()
    path.unlink(missing_ok=True)
    assert not app_hub.engine_holds()
    with socket.socket(socket.AF_UNIX) as stuck:
        stuck.bind(str(path))
        stuck.listen(0)
        waiting = []
        try:
            while len(waiting) < 5:  # its queue is full
                s = socket.socket(socket.AF_UNIX)
                s.settimeout(0.2)
                waiting.append(s)
                try:
                    s.connect(str(path))
                except OSError:
                    break
            limits = []

            class Seen(socket.socket):
                def settimeout(self, seconds):
                    limits.append(seconds)
                    super().settimeout(seconds)
            with monkeypatch.context() as m:
                m.setattr(socket, "socket", Seen)
                assert app_hub.engine_holds() and limits == [1]
            monkeypatch.setattr(client, "REACH", 0.5)
            with pytest.raises(client.EngineError, match="doesn't answer"):
                client.call("status")
        finally:
            for s in waiting:
                s.close()
            path.unlink()


def test_a_service_that_hangs_is_said(monkeypatch):
    def hangs(argv, **_how):
        raise subprocess.TimeoutExpired(argv, 30)
    monkeypatch.setattr(place, "service", lambda: True)
    monkeypatch.setattr(client.subprocess, "run", hangs)
    with pytest.raises(client.EngineError, match="TimeoutExpired"):
        client.start()


# -- the sign-in's questions -----------------------------------------------------------------------------------
@pytest.fixture
def hub(monkeypatch):
    made = engine_hub.EngineHub()
    made.sessions = {"x": types.SimpleNamespace(cfg=types.SimpleNamespace(id="x", name="X"), paste_why="as told")}
    return made


def web(hub, url="https://vpn.example.edu/login", typed="tok-123"):
    start = types.SimpleNamespace(login_url=url, token_cookie="acSamlv2Token", gateway_url="https://gw.example.edu/",
                                  final_url="https://last.example.edu/done")
    out = []
    with hub.signing_in("x", False) as mine:
        worker = threading.Thread(target=lambda: out.append(hub.web_login(hub.session("x"), start, None)), daemon=True)
        worker.start()
        if url.startswith("https://"):
            kind, data = mine.events.get(timeout=60)
            assert (kind, data["kind"], data["url"]) == ("ask", "web-login", url)
            assert data["cookie"] == "acSamlv2Token"
            assert (data["cluster"], data["name"], data["why"]) == ("x", "X", "as told")
            assert data["site"] == "vpn.example.edu" and data["last"] == "last.example.edu"
            hub.reply(mine, data, typed)
        worker.join(60)
    return out[0]


def test_the_web_sign_ins_token_is_pasted(hub):
    assert web(hub) == ("tok-123", "")
    assert web(hub, typed=" acSamlv2Token=tok-123\n") == ("tok-123", "")
    longest = "X" * engine_hub.TOKEN_MAX
    assert web(hub, typed=longest) == (longest, "") and web(hub, typed=longest + "X")[0] == ""


@pytest.mark.parametrize("typed", [None, "", "a b", "a;b", 'a"b', "é", "x" * 5000])
def test_what_is_no_token_goes_nowhere(hub, typed):
    token, why = web(hub, typed=typed)
    assert token == "" and why


def test_a_sign_in_page_without_tls_is_not_shown(hub):
    token, why = web(hub, url="http://vpn.example.edu/login")
    assert token == "" and "secure" in why


def test_a_question_nobody_waits_for_is_answered_no(hub):
    assert hub.question("ask", {"cluster": "x", "prompt": "Password?"}) is None


def test_one_sign_in_at_a_time_and_its_password_is_forgotten(hub):
    with hub.signing_in("x", False):
        hub.passwords[("x", "ssh")] = "secret"
        hub.passwords[("y", "ssh")] = "another cluster's sign-in"
        with pytest.raises(RuntimeError, match="going on already"), hub.signing_in("x", False):
            pass
    assert list(hub.passwords) == [("y", "ssh")]


def test_openconnects_page_goes_to_the_terminal_and_is_never_a_question(hub):
    """An address with the word password in it was once enough to look like a question for it."""
    askpass = AskpassServer("page.sock")
    askpass.start()
    cfg = ClusterConfig(id="x", name="X", host="127.0.0.1", port=1)
    s = engine_hub.EngineSession(cfg, askpass, hub)
    token = s.askpass.register(lambda _p: pytest.fail("asked"))
    url = "https://sso.example.edu/login?next=password:"

    def opens(address):
        return subprocess.run([ASKPASS_BIN, address], env=s.askpass.env(token), capture_output=True, timeout=30)
    try:
        with hub.signing_in("x", False) as mine:
            assert opens(url).returncode == 0
            kind, page = mine.events.get(timeout=60)
            assert (kind, page["name"]) == ("page", "X")
            assert (page["url"], page["site"], page["port"]) == (url, "sso.example.edu", 29786)
            assert opens("http://sso.example.edu/").returncode == 1 and opens("Password:").returncode == 1
        assert opens(url).returncode == 1  # nobody is signing in
    finally:
        askpass.stop()


# -- the VPN ---------------------------------------------------------------------------------------------------
def test_the_servers_own_vpn_is_never_touched(monkeypatch):
    cfg = ClusterConfig(id="x", name="X", host="127.0.0.1", port=1)
    cfg.vpn.enabled, cfg.vpn.gateway = True, "127.0.0.1"
    monkeypatch.setattr(vpn_local, "used", lambda *_a, **_k: False)
    vpn = engine_hub.EngineSession(cfg, AskpassServer(), types.SimpleNamespace(log=lambda *_: None)).vpn
    assert isinstance(vpn, engine_hub.NoSystemVpn) and not vpn.is_active()
    with pytest.raises(VpnError, match="openconnect"):
        vpn.ensure_profile()


# -- the place -------------------------------------------------------------------------------------------------
def test_whether_a_logout_ends_it(monkeypatch, tmp_path):
    import pwd
    monkeypatch.setattr(place, "SYSTEMD", tmp_path)
    monkeypatch.setattr(place, "LINGER", tmp_path / "linger")
    assert place.ends_at_logout()
    (tmp_path / "linger").mkdir()
    (tmp_path / "linger" / pwd.getpwuid(os.getuid()).pw_name).touch()
    assert not place.ends_at_logout()


def test_the_folder_of_a_usual_login_is_found_without_being_told(monkeypatch, tmp_path):
    folder = tmp_path / "run"
    monkeypatch.setattr(place, "Path", lambda p: folder if p == f"/run/user/{os.getuid()}" else pytest.fail(p))
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    place.settle()
    assert "XDG_RUNTIME_DIR" not in os.environ  # there is none
    folder.mkdir()
    with monkeypatch.context() as m:
        m.setattr(place.os, "getuid", lambda uid=os.getuid(): uid + 1)
        place.settle()
    assert "XDG_RUNTIME_DIR" not in os.environ  # another user's
    place.settle()
    assert os.environ["XDG_RUNTIME_DIR"] == str(folder)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/told")
    place.settle()
    assert os.environ["XDG_RUNTIME_DIR"] == "/told"


def test_the_installed_service_is_found(monkeypatch, tmp_path):
    monkeypatch.setattr(place, "SYSTEMD", tmp_path / "systemd")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "set"))
    unit = tmp_path / "set/systemd/user" / place.UNIT
    unit.parent.mkdir(parents=True)
    unit.touch()
    assert not place.service()  # no systemd runs here
    place.SYSTEMD.mkdir()
    assert place.service()
    unit.unlink()
    assert not place.service()
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    unit = tmp_path / "home/.config/systemd/user" / place.UNIT
    unit.parent.mkdir(parents=True)
    unit.touch()
    assert place.service()


def test_only_old_unpacked_files_of_the_engines_own_are_removed(monkeypatch, tmp_path):
    from hpc_hub.engine import serve
    for lib in ("hpc-hub-engine", "other"):
        folder = tmp_path / lib / "tmp"
        for name in ("_MEI_mine", "_MEI_old", "_MEI_new", "else"):
            (folder / name).mkdir(parents=True)
            if name != "_MEI_new":
                os.utime(folder / name, (1, 1))
        monkeypatch.setattr(sys, "_MEIPASS", str(folder / "_MEI_mine"), raising=False)
        serve.tidy()
    assert not (tmp_path / "hpc-hub-engine/tmp/_MEI_old").exists()
    assert len(list(tmp_path.glob("*/tmp/*"))) == 7
