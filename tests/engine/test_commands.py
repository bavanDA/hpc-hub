"""The engine's commands: what they ask of the engine, what they show, their exit codes, and how one starts or stops
the engine. No engine runs here: client.call is a stand-in."""

import io
import json
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

if not sys.platform.startswith("linux"):
    pytest.skip("the engine is for Linux servers", allow_module_level=True)

from hpc_hub.core.paths import ROOT, log_dir  # noqa: E402
from hpc_hub.engine import cli, client, place, serve, terminal  # noqa: E402


@pytest.fixture(autouse=True)
def pipes():
    """The command ends quietly when its reader goes (cli.to_pipe). This process must not."""
    was = signal.getsignal(signal.SIGPIPE)
    yield
    signal.signal(signal.SIGPIPE, was)


@pytest.fixture
def asked(monkeypatch):
    """What the engine is asked, in order. answers: what it says to each command, an error is raised."""
    def call(do, req=None, say=None, ask=None, wait=None):
        got.append((do, req) if req is not None else (do,))
        got.say, got.ask, got.wait = say, ask, wait
        for step in got.steps:
            say(step)
        answer = got.answers.get(do, {"name": "Wulver"})
        if isinstance(answer, BaseException):
            raise answer
        return answer

    class Asked(list):
        steps, answers = (), {}
    got = Asked()
    monkeypatch.setattr(terminal, "there", lambda: True)
    monkeypatch.setattr(place, "ends_at_logout", lambda: False)
    monkeypatch.setattr(client, "start", lambda: got.append("start"))
    monkeypatch.setattr(serve, "closed_to_others", lambda: got.append("closed"))
    monkeypatch.setattr(client, "call", call)
    return got


# -- connect ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("options,more", [
    ([], {}), (["--user", "jdoe"], {"user": "jdoe"}), (["--duo=phone"], {"duo": "phone"}),
    (["--remember"], {"remember": True}), (["--paste"], {"web": "paste"}), (["--forward"], {"web": "forward"})])
def test_connect_asks_for_just_what_was_typed(asked, options, more):
    """A password is saved, or a token's way back opened, only when the person said so."""
    asked.answers = {"connect": {"already": False, "name": "Wulver"}}
    assert cli.main(["connect", "wulver", *options]) == 0
    usual = {"cluster": "wulver", "user": "", "duo": "", "remember": False, "web": ""}
    assert asked == ["start", "closed", ("connect", {**usual, **more})]  # closed before a password is typed
    assert asked.ask is terminal.ask


def test_connect_without_a_terminal_starts_nothing(asked, monkeypatch, capsys):
    monkeypatch.setattr(terminal, "there", lambda: False)
    assert cli.main(["connect", "wulver"]) == 1
    assert asked == [] and "needs a person at a terminal" in capsys.readouterr().err


@pytest.mark.parametrize("already,ends", [(True, False), (False, True)])
def test_connect_says_whether_it_was_open_and_whether_it_stays(asked, monkeypatch, capsys, already, ends):
    asked.answers = {"connect": {"already": already, "name": "Wulver"}}
    monkeypatch.setattr(place, "ends_at_logout", lambda: ends)
    assert cli.main(["connect", "wulver"]) == 0
    said = capsys.readouterr().out
    assert ("Wulver is connected already." in said) is already and ("Connected to Wulver." in said) is not already
    assert ("enable-linger" in said) is ends and ("You can close this terminal" in said) is not ends


def test_each_step_of_a_sign_in_is_shown_once(asked, capsys):
    asked.answers = {"connect": {"already": False, "name": "Wulver"}}
    asked.steps = [{"detail": "Approve the push", "state": "Duo"}, {"detail": "Approve the push", "state": "Duo"},
                   {"detail": "", "state": "Signing in"}, {"detail": "Approve the push", "state": "Duo"},
                   {"page": {"name": "Wulver", "url": "https://sso.example.edu/x", "site": "sso.example.edu",
                             "port": 29786}}]
    assert cli.main(["connect", "wulver"]) == 0
    said = capsys.readouterr().err
    assert said.startswith("Approve the push\nSigning in\nApprove the push\nWulver's VPN signs in on a web page")
    assert "https://sso.example.edu/x" in said and '"29786:[::1]:29786"' in said


# -- status, and the ones that name a cluster --------------------------------------------------------------------
def clusters(**connected: bool) -> dict:
    return {"engine": {"running": True}, "clusters": [
        {"id": x, "connected": on, "state": "Connected" if on else "Error", "detail": "" if on else "\x1b[31mlost",
         "lost_why": "" if on else "The VPN is down"} for x, on in connected.items()]}


@pytest.mark.parametrize("words,code,shown", [
    ([], 0, ["wulver", "yale"]), (["wulver"], 0, ["wulver"]), (["yale"], 3, ["yale"]), (["sdsc"], 1, [])])
def test_status_answers_for_the_cluster_that_was_named(asked, capsys, words, code, shown):
    asked.answers = {"status": clusters(wulver=True, yale=False)}
    assert cli.main(["status", *words, "--json"]) == code
    out, err = capsys.readouterr()
    assert [c["id"] for c in json.loads(out)["clusters"]] == shown if shown else "doesn't know sdsc" in err and not out
    assert asked == [("status",)] and asked.wait == cli.STATUS_WAIT  # an agent doesn't wait for good
    assert cli.main(["status", *words]) == code
    lines = capsys.readouterr().out.splitlines()
    assert [x.split()[0] for x in lines] == shown
    assert "yale" not in shown or lines[-1] == "yale         Error:  [31mlost The VPN is down"


def test_status_without_an_engine_starts_none(asked, capsys):
    asked.answers = {"status": client.NotRunning("no")}
    assert cli.main(["status", "--json"]) == 0 and cli.main(["status", "wulver"]) == 3
    out = capsys.readouterr().out
    assert json.loads(out[:out.rindex("}") + 1]) == {"engine": {"running": False}, "clusters": []}
    assert "isn't running" in out and "start" not in asked


@pytest.mark.parametrize("do,first,says", [
    ("disconnect", [], "Wulver is disconnected."),
    ("forget", ["start"], "The saved user name and password for Wulver are gone.")])
def test_disconnect_and_forget_name_their_cluster(asked, capsys, do, first, says):
    assert cli.main([do, "wulver"]) == 0
    assert asked == [*first, (do, {"cluster": "wulver"})] and capsys.readouterr().out == f"{says}\n"
    asked.answers = {do: client.EngineError("it said \x1b[2Jno")}
    assert cli.main([do, "wulver"]) == 1
    out, err = capsys.readouterr()
    assert (out, err) == ("", "it said  [2Jno\n")


def test_ctrl_c_has_its_own_exit_code(asked, capsys):
    asked.answers = {"connect": KeyboardInterrupt()}
    assert cli.main(["connect", "wulver"]) == 130 and capsys.readouterr().err == "\n"


@pytest.mark.parametrize("argv,code,says", [
    ([], 2, "hpc-hub-engine connect"), (["-h"], 0, "hpc-hub-engine connect"), (["help"], 0, "hpc-hub-engine connect"),
    (["--version"], 0, "hpc-hub-engine ")])
def test_what_needs_no_engine_asks_none(asked, capsys, argv, code, says):
    assert cli.main(argv) == code
    assert says in capsys.readouterr().out and asked == []


def test_the_words_come_from_the_command_line(asked, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["hpc-hub-engine", "disconnect", "wulver"])
    assert cli.main() == 0 and asked == [("disconnect", {"cluster": "wulver"})]


def test_other_systems_are_told_so(asked, monkeypatch, capsys):
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    assert cli.main(["connect", "wulver"]) == 1
    out, err = capsys.readouterr()
    assert asked == [] and out == "" and "for Linux servers" in err


# -- log ---------------------------------------------------------------------------------------------------------
def test_the_log_shows_its_end_and_steers_no_terminal(capsys):
    path = log_dir() / "wulver.log"
    path.write_bytes(b"".join(b"line %dX\n" % n for n in range(150)) + b"caf\xc3\xa9 \xff \x1b]0;title\x07\n")
    assert cli.main(["log", "wulver"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 100 and lines[0] == "line 51X" and lines[-1] == "café \ufffd  ]0;title "
    assert cli.main(["log", "wulver", "-n", "2"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "line 149X"
    path.unlink()
    assert cli.main(["log", "wulver"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and str(path) in " ".join(err.split())
    (log_dir() / "hpc-hub.log").write_text("the engine's own\n")
    assert cli.main(["log"]) == 0 and capsys.readouterr().out == "the engine's own\n"


# -- the questions -----------------------------------------------------------------------------------------------
@pytest.fixture
def typing(monkeypatch):
    """Types the lines of .lines, and notes how each question was asked."""
    noted = SimpleNamespace(lines=[], how=[])

    def reads(how):
        def read(prompt):
            noted.how.append((how, prompt))
            if not noted.lines:
                raise EOFError
            return noted.lines.pop(0)
        return read
    monkeypatch.setattr(terminal, "there", lambda: True)
    monkeypatch.setattr(terminal, "seen", reads("seen"))
    monkeypatch.setattr(terminal, "hidden", reads("hidden"))
    return noted


WEB = {"kind": "web-login", "name": "Wulver", "url": "https://vpn.example.edu/s", "site": "first.example.edu",
       "last": "last.example.edu", "cookie": "acSaml"}


@pytest.mark.parametrize("question,how,prompt", [
    ({"kind": "username", "label": "UCID", "name": "Wulver"}, "seen", "UCID on Wulver:"),
    ({"kind": "ask", "prompt": "Password for jdoe"}, "hidden", "Password for jdoe"),
    ({"kind": "code", "note": "Duo sent a text"}, "hidden", "Code (not shown)"),
    (WEB, "hidden", "Value of acSaml (not shown)")])
def test_a_question_is_asked_as_it_came_and_no_answer_is_none(typing, capsys, question, how, prompt):
    typing.lines = ["typed", ""]
    assert [terminal.ask(question) for _ in range(3)] == ["typed", None, None]  # a line, an empty one, Ctrl+D
    assert typing.how == [(how, prompt)] * 3
    said = capsys.readouterr().err
    assert question.get("note", "") in said and "typed" not in said
    assert question is not WEB or all(WEB[x] in said for x in ("name", "url", "site", "last", "cookie"))


@pytest.mark.parametrize("typed,answer", [
    ("y", "yes"), ("YES", "yes"), ("", None), ("n", None), ("no", None), ("yep", None), (None, None)])
def test_only_a_yes_goes_on(typing, capsys, typed, answer):
    typing.lines = [] if typed is None else [typed]
    assert terminal.ask({"kind": "confirm", "title": "A new host key", "prompt": "Trust it?"}) == answer
    assert "A new host key\nTrust it?\n" in capsys.readouterr().err and typing.how == [("seen", "Go on? (y/N)")]


def test_nobody_at_a_terminal_is_asked_nothing(monkeypatch):
    monkeypatch.setattr(terminal, "there", lambda: False)
    with pytest.raises(terminal.NoTerminal, match="needs a person at a terminal"):
        terminal.ask({"kind": "ask", "prompt": "Password"})


def test_a_prompt_steers_no_terminal_and_stays_off_the_output(monkeypatch, capsys):
    """The output may go into a file or a program."""
    asked = []
    monkeypatch.setattr(terminal.getpass, "getpass", lambda *a, **k: asked.append((a, k)) or "secret")
    assert terminal.hidden("Pass\x1bword: ") == "secret"
    assert asked == [(("Pass word: ",), {"stream": sys.stderr})]
    monkeypatch.setattr(sys, "stdin", io.StringIO(" jdoe \n"))
    assert terminal.seen("Na\x1bme:") == "jdoe"
    with pytest.raises(EOFError):
        terminal.seen("Name:")
    out, err = capsys.readouterr()
    assert out == "" and err == "Na me: Name: "


# -- starting and stopping the engine -----------------------------------------------------------------------------
@pytest.fixture
def start(monkeypatch):
    """client._start with nothing that really starts. up: what running() says, in turn, and then the last one."""
    made = SimpleNamespace(up=[False, True], ran=[], begun=[], free=True, code=None, slept=0, now=0.0)

    def sleep(seconds):
        made.slept += 1
        made.now += seconds
        assert made.now < 200, "it waits for good"
    monkeypatch.setattr(client, "time", SimpleNamespace(sleep=sleep, monotonic=lambda: made.now))
    monkeypatch.setattr(client, "running", lambda: made.up.pop(0) if len(made.up) > 1 else made.up[0])
    monkeypatch.setattr(client.single, "take", lambda wait: made.free)
    monkeypatch.setattr(client.single, "release", lambda: made.begun.append("released"))
    monkeypatch.setattr(place, "service", lambda: False)
    monkeypatch.setattr(client.subprocess, "Popen", lambda argv, **how: made.begun.append((argv, how))
                        or SimpleNamespace(poll=lambda: made.code))
    monkeypatch.setattr(client.subprocess, "run", lambda argv, **how: made.ran.append((argv, how))
                        or SimpleNamespace(returncode=made.code or 0, stderr=" no such unit \n" + "x" * 900))
    return made


@pytest.mark.parametrize("frozen", [False, True])
def test_an_engine_that_a_command_starts_is_on_its_own(start, monkeypatch, frozen):
    """It holds nothing of the command's: not its terminal, not its output, not its unpacked files."""
    if frozen:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    client._start()
    released, (argv, how) = start.begun
    assert released == "released" and start.ran == []  # it needs the lock itself
    assert argv == [sys.executable, *(["--engine"] if frozen else ["-m", "hpc_hub.engine"]), "serve"]
    assert how["cwd"] == ("/" if frozen else ROOT) and how["start_new_session"] is True
    assert [how[x] for x in ("stdin", "stdout", "stderr")] == [subprocess.DEVNULL] * 3
    assert how["env"].pop("PYINSTALLER_RESET_ENVIRONMENT") == "1"
    assert how["env"] == {k: v for k, v in client.os.environ.items() if k != "PYINSTALLER_RESET_ENVIRONMENT"}


def test_an_installed_engine_is_started_by_its_service(start, monkeypatch):
    monkeypatch.setattr(place, "service", lambda: True)
    client._start()
    (argv, how), = start.ran
    assert argv == ["systemctl", "--user", "start", place.UNIT] and start.begun == ["released"]
    assert how["timeout"] == client.START and how["capture_output"] is True and how["text"] is True
    start.code = 5
    with pytest.raises(client.EngineError, match="couldn't start: no such unit") as e:
        client._start()
    assert len(str(e.value)) < 400


def test_no_engine_starts_beside_the_app(start):
    start.free = False
    with pytest.raises(client.EngineError, match="only one can hold the connections"):
        client._start()
    assert start.begun == [] and start.ran == []


@pytest.mark.parametrize("code,least,most", [(3, 0, 0), (None, client.START, client.START + 1)])
def test_an_engine_that_does_not_come_up_is_waited_for_only_so_long(start, code, least, most):
    start.up, start.code = [False], code  # 3: it has ended already
    with pytest.raises(client.EngineError, match="The engine didn't start"):
        client._start()
    assert least <= start.now <= most


def test_stop_is_done_once_the_engine_is_gone(start, asked, monkeypatch, capsys):
    monkeypatch.setattr(client.fcntl, "flock", lambda *_: None)
    start.up = [True, True, False]
    assert cli.main(["stop"]) == 0
    assert asked == [("stop",)] and asked.wait == client.REACH and start.slept == 2
    assert "The engine has ended" in capsys.readouterr().out
    start.up, start.now = [True], 0.0
    assert cli.main(["stop"]) == 1
    out, err = capsys.readouterr()
    assert client.STOP <= start.now <= client.STOP + 1 and "still closing" in err and "ended" not in out
