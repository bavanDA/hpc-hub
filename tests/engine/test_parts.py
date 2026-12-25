"""The engine's parts that the whole way (test_whole_way.py) doesn't reach: what is typed, shown and refused."""

import getpass
import json
import os
import socket
import stat
import sys
import threading
import types

import pytest

if not sys.platform.startswith("linux"):
    pytest.skip("the engine is for Linux servers", allow_module_level=True)

from hpc_hub.connect import vpn_local  # noqa: E402
from hpc_hub.connect.askpass_server import AskpassServer  # noqa: E402
from hpc_hub.connect.vpn import VpnError  # noqa: E402
from hpc_hub.core.config import ClusterConfig  # noqa: E402
from hpc_hub.engine import cli, client, listen, place, terminal  # noqa: E402
from hpc_hub.engine import hub as engine_hub  # noqa: E402


# -- the command line ------------------------------------------------------------------------------------------
def test_the_words_after_the_cluster_are_the_commands_own():
    name, options, words = cli.parse(["run", "--timeout", "5", "wulver", "ls", "--json", "-n", "--", "x"])
    assert (name, options, words) == ("run", {"--timeout": "5"}, ["wulver", "ls", "--json", "-n", "--", "x"])
    assert cli.parse(["run", "wulver", "--timeout=5", "--", "--odd"])[1:] == ({"--timeout": "5"}, ["wulver", "--odd"])


@pytest.mark.parametrize("argv", [
    ["log", "../../etc/passwd"], ["log", "/etc/passwd"], ["connect"], ["connect", "a", "b"], ["run", "wulver"],
    ["connect", "wulver", "--password", "x"], ["connect", "wulver", "--user"], ["log", "-n", "x"], ["nothing"],
    ["status", "--json=1"], ["log", "-n", "²"]])
def test_words_that_make_no_sense_are_refused(argv, capsys):
    assert cli.main(argv) == cli.USAGE
    assert "--help" in capsys.readouterr().err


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
    assert terminal.ask({"kind": kind, "name": "X", "prompt": "Odd question?", "url": "https://x", "cookie": "c"}) \
        == "secret"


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


# -- the sign-in's questions -----------------------------------------------------------------------------------
@pytest.fixture
def hub(monkeypatch):
    made = engine_hub.EngineHub()
    made.sessions = {"x": types.SimpleNamespace(cfg=types.SimpleNamespace(id="x", name="X"))}
    return made


def web(hub, url="https://vpn.example.edu/login", typed="tok-123"):
    start = types.SimpleNamespace(login_url=url, token_cookie="acSamlv2Token")
    out = []
    with hub.signing_in("x", False) as mine:
        worker = threading.Thread(target=lambda: out.append(hub.web_login(hub.session("x"), start, None)))
        worker.start()
        if url.startswith("https://"):
            kind, data = mine.events.get(timeout=10)
            assert kind == "ask" and data["url"] == url and data["cookie"] == "acSamlv2Token"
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


def test_a_command_that_breaks_is_not_in_what_is_said_or_logged(monkeypatch):
    from hpc_hub.engine import calls

    def on_login(command, **_k):
        raise OSError(f"broke: {command}")
    made = calls.Calls.__new__(calls.Calls)
    s = types.SimpleNamespace(cfg=types.SimpleNamespace(id="x", name="X"), connected=True,
                              ssh=types.SimpleNamespace(on_login=on_login))
    made.hub = types.SimpleNamespace(sessions={"x": s})
    with pytest.raises(RuntimeError) as e:
        made.run(None, {"cluster": "x", "command": "export TOKEN=secret", "timeout": 5})
    assert "secret" not in str(e.value) and "OSError" in str(e.value)
