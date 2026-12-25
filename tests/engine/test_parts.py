"""The engine's parts that the whole way (test_whole_way.py) doesn't reach: what is typed, shown and refused."""

import getpass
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
from hpc_hub.engine import cli, client, listen, place, terminal  # noqa: E402
from hpc_hub.engine import hub as engine_hub  # noqa: E402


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
    ["connect", "wulver", "--password", "x"], ["connect", "wulver", "--user"], ["log", "-n", "x"], ["nothing"],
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
    assert 'ssh -N -L "29786:[::1]:29786" YOU@' in said


def test_an_unknown_question_gets_no_answer(monkeypatch):
    monkeypatch.setattr(terminal, "there", lambda: True)
    assert terminal.ask({"kind": "from-a-newer-engine"}) is None


# -- the socket ------------------------------------------------------------------------------------------------
@pytest.fixture
def listener(tmp_path):
    got = []
    made = listen.Listener(tmp_path / "e.sock", {"hello": lambda _c, req: got.append(req) or {"ok": True}})
    made.open()
    made.got = got
    yield made
    made.close()


def said(path) -> bytes:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(10)
        s.connect(str(path))
        with suppress(BrokenPipeError):  # refused before it was read: the answer is there all the same
            s.sendall(b'{"do": "hello"}\n')
        try:
            return s.makefile("rb").read()
        except ConnectionResetError:
            return b""


def test_only_the_same_user_is_answered(listener, monkeypatch):
    assert json.loads(said(listener.path)) == {"done": {"ok": True}}
    assert stat.S_IMODE(listener.path.stat().st_mode) == 0o600
    monkeypatch.setattr(listen, "peer_uid", lambda _s: os.getuid() + 1)
    assert said(listener.path) == b"" and len(listener.got) == 1
    monkeypatch.setattr(listen, "peer_uid", lambda _s: None)  # it can't be told: refused too
    assert said(listener.path) == b"" and len(listener.got) == 1


def test_a_command_says_nothing_to_another_users_engine(listener, monkeypatch):
    monkeypatch.setattr(place, "socket_path", lambda: listener.path)
    assert client.call("hello") == {"ok": True}
    monkeypatch.setattr(client, "peer_uid", lambda _s: os.getuid() + 1)
    with pytest.raises(client.EngineError, match="another user"):
        client.call("hello", {"secret": "x"})
    assert len(listener.got) == 1


def test_too_many_commands_at_once_are_told_so_and_it_goes_on(listener, monkeypatch):
    monkeypatch.setattr(listener, "_room", threading.Semaphore(1))
    with socket.socket(socket.AF_UNIX) as first:
        first.connect(str(listener.path))
        end = time.monotonic() + 10
        while b"too many" not in said(listener.path):
            assert time.monotonic() < end
    end = time.monotonic() + 10
    while b"done" not in said(listener.path):
        assert time.monotonic() < end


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
    for made, reach in ((listen.Listener(tmp_path / "e.sock", {"hello": lambda _c, _r: {}}), "engine"),
                        (AskpassServer("full.sock"), "askpass")):
        real = threading.Thread.start
        threading.Thread.start = lambda t, made=made: (
            setattr(made, "_sock", Full(made._sock)) if isinstance(made._sock, socket.socket) else None, real(t))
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
            began = time.monotonic()
            assert app_hub.engine_holds() and time.monotonic() - began < 5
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
    made.sessions = {"x": types.SimpleNamespace(cfg=types.SimpleNamespace(id="x", name="X"))}
    return made


def web(hub, url="https://vpn.example.edu/login", typed="tok-123"):
    start = types.SimpleNamespace(login_url=url, token_cookie="acSamlv2Token", gateway_url="https://gw.example.edu/",
                                  final_url="https://last.example.edu/done")
    out = []
    with hub.signing_in("x", False) as mine:
        worker = threading.Thread(target=lambda: out.append(hub.web_login(hub.session("x"), start, None)))
        worker.start()
        if url.startswith("https://"):
            kind, data = mine.events.get(timeout=10)
            assert kind == "ask" and data["url"] == url and data["cookie"] == "acSamlv2Token"
            assert data["site"] == "vpn.example.edu" and data["last"] == "last.example.edu"
            hub.reply(mine, data, typed)
        worker.join(10)
    return out[0]


def test_the_web_sign_ins_token_is_pasted(hub):
    assert web(hub) == ("tok-123", "")
    assert web(hub, typed=" acSamlv2Token=tok-123\n") == ("tok-123", "")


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
            kind, page = mine.events.get(timeout=5)
            assert kind == "page" and (page["url"], page["site"], page["port"]) == (url, "sso.example.edu", 29786)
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
