"""Install, Update, Sign in and Sign out in the Tools window: what the hidden session runs (with stand-ins for the
makers' installers, in a real bash and a real tmux), and how its words are read."""

import os
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from hpc_hub.agents import catalog, work
from hpc_hub.api.methods import research, terminals  # noqa: F401 - terminals: its methods are loaded as in the app
from hpc_hub.api.methods import work as methods
from hpc_hub.core.config import ClusterConfig
from hpc_hub.terminals import tmux

linux = pytest.mark.skipif(sys.platform != "linux" or not shutil.which("tmux"), reason="needs tmux on Linux")
INSTALLER = ("#!/bin/sh\necho 'mkdir -p ~/.local/bin; cp ~/stand-in ~/.local/bin/claude; "
             "chmod +x ~/.local/bin/claude; echo installed'\n")
# signs in with a code, as `claude auth login` does
CLAUDE = """#!/bin/bash
echo "$@" >> ~/ran
[ "$1" = auth ] || exit 0
echo "If the browser didn't open, visit:"
echo "https://claude.ai/oauth/authorize?code=true&state=LONG"
read -r -p 'Paste code here if prompted > ' code
[ "$code" = right-code ] || { echo 'OAuth error: bad code'; exit 1; }
mkdir -p ~/.claude; echo x > ~/.claude/.credentials.json
"""


class Here:
    """The "cluster": a shell on this computer with a home and a tmux of its own."""

    def __init__(self, home):
        self.env = {"HOME": str(home), "PATH": f"{home}/fake:/usr/bin:/bin", "TMUX_TMPDIR": str(home / "t"),
                    "LANG": "C.UTF-8", "TERM": "xterm-256color"}

    def _run(self, line, stdin=None):
        return subprocess.run(["bash", "-c", line], input=stdin, env=self.env, capture_output=True, text=True,
                              timeout=30)

    def on_login(self, line, timeout=20):
        return self._run(line)

    def fed(self, command, text, timeout=30):
        return self._run(command, text)


@pytest.fixture
def here(tmp_path, monkeypatch):
    for d in ("fake", "t"):
        (tmp_path / d).mkdir()
    (tmp_path / "stand-in").write_text(CLAUDE)
    (tmp_path / "fake/curl").write_text(INSTALLER)
    os.chmod(tmp_path / "fake/curl", 0o755)
    (tmp_path / ".bashrc").write_text("")
    ssh = Here(tmp_path)
    s = SimpleNamespace(ssh=ssh, cfg=ClusterConfig(id="wulver", name="Wulver"))
    monkeypatch.setattr(methods, "hub", lambda: SimpleNamespace(connected=lambda c: s))
    monkeypatch.setattr(methods, "_jobs", {})
    yield SimpleNamespace(home=tmp_path, ssh=ssh, s=s)
    if sys.platform == "linux":  # only the tests with a real tmux started one
        ssh.on_login("tmux kill-server")


def until(step, tool="claude"):
    for _ in range(80):
        got = methods.look("wulver", tool)
        if got["step"] in (step, "fail", "done"):
            return got
        time.sleep(0.1)
    raise AssertionError(got)


@linux
def test_install_goes_on_to_the_sign_in_and_ends_signed_in(here):
    methods.start("wulver", "claude", "install")
    got = until("signin")
    assert got["step"] == "signin" and got["kind"] == "signin" and got["paste"], got
    assert got["url"] == "https://claude.ai/oauth/authorize?code=true&state=LONG"
    assert got["lines"] == []  # its words hold the link
    assert not got["waiting"]
    methods.opened("wulver", "claude")
    assert methods.look("wulver", "claude")["waiting"]
    methods.code("wulver", "claude", " right-code ")
    assert methods.look("wulver", "claude")["paste"] is False  # the box is gone while the code is checked
    assert until("done")["step"] == "done"
    assert (here.home / ".claude/.credentials.json").exists()
    assert (here.home / ".bashrc").read_text().count(work.PATH_LINE) == 1  # a new shell finds it
    assert methods.look("wulver", "claude")["step"] == "done"  # asked again, it says the same
    assert here.ssh.on_login("tmux ls").returncode != 0  # and its session is gone


@linux
def test_a_wrong_code_says_so_and_the_code_is_never_shown(here):
    methods.start("wulver", "claude", "install")
    until("signin")
    methods.code("wulver", "claude", "wrong-code-wrong-code-wrong-code-wrong-code-wrong")
    got = until("done")
    assert got["step"] == "fail" and "sign-in did not finish" in got["error"]
    assert "wrong-code" not in str(got) and "OAuth error: bad code" in got["lines"]


@linux
def test_signed_in_already_an_install_asks_for_no_sign_in(here):
    (here.home / ".claude").mkdir()
    (here.home / ".claude/.credentials.json").write_text("x")
    methods.start("wulver", "claude", "install")
    assert until("signin")["step"] == "done"
    assert not (here.home / "ran").exists()


@linux
def test_an_install_that_fails_says_why_and_changes_nothing(here):
    (here.home / "fake/curl").write_text("#!/bin/sh\necho 'curl: (6) Could not resolve host' >&2; exit 6\n")
    methods.start("wulver", "agy", "install")
    got = until("done", "agy")
    assert got["step"] == "fail" and "curl: (6) Could not resolve host" in got["lines"]
    assert got["error"].startswith("Wulver can't reach the internet right now")
    assert (here.home / ".bashrc").read_text() == ""


@linux
def test_cancel_ends_it_and_the_list_of_sessions_never_shows_it(here):
    methods.start("wulver", "claude", "install")
    until("signin")
    names = here.ssh.on_login("tmux ls -F '#{session_name}'").stdout.split()
    assert names == ["hpchub-work-claude"]
    row = tmux.SEP.join(["hpchub-work-claude", "1", "0", "", "", "bash", "1", "/", ""])
    mine = tmux.SEP.join(["hpchub-term-1", "1", "0", "", "", "bash", "1", "/", ""])
    assert [s.name for s in tmux.parse(f"login\nTMUX_OK\n{row}\n{mine}\nSCREEN_LIST\n").sessions] == ["hpchub-term-1"]
    methods.cancel("wulver", "claude")
    assert here.ssh.on_login("tmux ls").returncode != 0
    assert methods.look("wulver", "claude")["step"] == "fail"  # nothing of it is left


@linux
def test_a_session_that_is_gone_fails_instead_of_waiting(here):
    methods.start("wulver", "claude", "install")
    here.ssh.on_login("tmux kill-server")
    got = methods.look("wulver", "claude")
    assert got["step"] == "fail" and "no longer running" in got["error"]


@linux
def test_a_connection_that_breaks_is_not_a_failure(here, monkeypatch):
    methods.start("wulver", "claude", "install")
    until("signin")
    real = here.ssh.on_login
    monkeypatch.setattr(here.ssh, "on_login",
                        lambda *a, **k: subprocess.CompletedProcess([], 255, "", "Connection closed by 10.0.0.1"))
    assert methods.look("wulver", "claude")["step"] == "signin"
    monkeypatch.setattr(here.ssh, "on_login", real)
    methods.code("wulver", "claude", "right-code")
    assert until("done")["step"] == "done"


@linux
def test_signing_in_again_on_another_login_node_says_where_it_went_on(here):
    methods.start("wulver", "claude", "install")
    methods._jobs["wulver", "claude"].host = "login9"
    here.ssh.on_login("tmux kill-server")
    assert "login9" in until("fail")["error"]  # a server that is just ending can still look like a broken connection


@linux
def test_a_look_during_the_start_or_another_look_changes_nothing(here):
    with methods._turn("wulver", "claude"):
        methods._jobs["wulver", "claude"] = methods.Job(methods.Work("install"), True)
        assert methods.look("wulver", "claude")["step"] == "run"  # its session isn't there yet


@linux
def test_your_own_command_signs_in(here):
    (here.home / "opt").mkdir()
    shutil.copy(here.home / "stand-in", here.home / "opt/claude")
    os.chmod(here.home / "opt/claude", 0o755)
    here.s.cfg.claude.command = "~/opt/claude --verbose"
    methods.start("wulver", "claude", "signin")
    assert until("signin")["step"] == "signin"
    assert (here.home / "ran").read_text() == "auth login\n"


@linux
@pytest.mark.parametrize("shell", ["tcsh", "fish", "zsh", "sh"])
def test_any_login_shell(here, shell):
    path = shutil.which(shell)
    if not path:
        pytest.skip(f"no {shell} here")
    (here.home / ".tmux.conf").write_text(f"set -g default-shell {path}\n")
    methods.start("wulver", "claude", "install")
    assert until("signin")["step"] == "signin"


@linux
def test_a_restart_whose_stop_does_not_get_through_keeps_the_old_one(here, monkeypatch):
    methods.start("wulver", "claude", "install")
    until("signin")
    old = methods._jobs["wulver", "claude"]

    def no(ssh, line):
        raise RuntimeError("connection closed")
    monkeypatch.setattr(tmux, "run", no)
    with pytest.raises(RuntimeError):
        methods.start("wulver", "claude", "install")
    assert methods._jobs["wulver", "claude"] is old


def test_without_tmux_it_says_what_to_run_yourself(here, monkeypatch):
    def no(ssh, line):
        raise RuntimeError(methods.t("backend.terminals.noTmux"))
    monkeypatch.setattr(tmux, "run", no)
    with pytest.raises(RuntimeError, match="astral.sh/uv/install.sh"):
        methods.start("wulver", "uv", "install")
    assert not methods._jobs


@pytest.mark.parametrize("tool", catalog.INSTALL)
def test_every_agent_installs_with_its_makers_line_then_signs_in(tool):
    script = work.script(tool, "install")
    assert script.index(catalog.INSTALL[tool]) < script.index("hh login") < script.index(catalog.LOGIN[tool])
    assert f'"$HOME/.local/bin/{work.research.agent_bin(tool)}" update' in work.script(tool, "update")
    assert "hh login" not in work.script(tool, "update")


def test_lean_and_uv():
    assert "astral.sh/uv/install.sh" in work.script("uv", "install")
    assert "uv self update" in work.script("uv", "update")
    lean = work.script("lean", "install")
    assert "elan-init.sh" in lean and "added by HPC Hub" not in lean  # elan puts itself on PATH
    assert "hh login" not in lean


@pytest.mark.parametrize("tool, kind", [("rm", "install"), ("claude", "remove"), ("lean", "signin"), ("uv", "signout"),
                                        ("lean", "update")])
def test_only_what_it_knows(here, tool, kind):
    with pytest.raises(ValueError):
        methods.start("wulver", tool, kind)


def said(*lines):
    return "\n".join(["", work.MARK + "run", "", work.MARK + "login", *lines])


def test_chatgpts_code_is_read():
    got = work.read("codex", said("1. Open this link in your browser and sign in to your account",
                                  "   https://auth.openai.com/codex/device", "2. Enter this one-time code",
                                  "   Y0QM-BL0PC", "If a website or another person gave you this code, cancel."))
    assert (got["step"], got["url"], got["code"], got["paste"]) == (
        "signin", "https://auth.openai.com/codex/device", "Y0QM-BL0PC", False)


def test_antigravity_asks_for_a_code_and_cursor_for_neither():
    url = "https://accounts.google.com/o/oauth2/auth?code_challenge=AAAA-BBBB&state=x"
    got = work.read("agy", said("  " + url, "Paste the authorization code (or full callback URL) and press enter:"))
    assert got["url"] == url and got["paste"] and got["code"] == ""
    got = work.read("cursor", said("https://cursor.com/loginDeepControl?challenge=x"))
    assert got["step"] == "signin" and not got["paste"] and not got["code"]


GROK = ("Choose a sign-in method", "", "  ▶ Sign in with Grok Build", "    Sign in with Grok", "",
        "Select ↑/↓ | Continue Enter | Cancel Esc")


def test_a_menu_of_ways_to_sign_in_is_offered():
    got = work.read("cursor", said(*GROK))
    assert got["choices"] == ["Sign in with Grok Build", "Sign in with Grok"]
    assert got["step"] == "run" and not got["lines"]
    assert work.read("cursor", said(*GROK, "Opening your browser"))["choices"] == []  # picked already
    assert work.read("cursor", said("Select ↑/↓"))["choices"] == []


@linux
def test_the_way_you_pick_is_the_one_that_goes_on(here):
    (here.home / "fake/cursor-agent").write_text(r"""#!/bin/bash
at=0
while :; do
  printf '\033[H\033[2J'; echo "Choose a sign-in method"
  for i in 0 1; do
    [ $i = $at ] && m='▶' || m=' '; [ $i = 0 ] && n='Grok Build' || n=Grok; echo "$m Sign in with $n"
    [ $i = 0 ] && echo "  For teams"
  done
  echo "Select ↑/↓ | Continue Enter | Cancel Esc"
  IFS= read -rsn1 k
  [ -z "$k" ] && break
  read -rsn2 k; [ "$k" = '[B' ] && at=1; [ "$k" = '[A' ] && at=0
done
echo "picked $at"; echo "Open https://accounts.x.ai/device?picked=$at"; sleep 30
""")
    os.chmod(here.home / "fake/cursor-agent", 0o755)
    methods.start("wulver", "cursor", "signin")
    for _ in range(80):
        if got := methods.look("wulver", "cursor")["choices"]:
            break
        time.sleep(0.1)
    assert got == ["Sign in with Grok Build", "For teams", "Sign in with Grok"]  # a line of words looks like one
    with pytest.raises(RuntimeError):
        methods.pick("wulver", "cursor", "Something else")
    with pytest.raises(RuntimeError):
        methods.pick("wulver", "cursor", "For teams")  # the arrow never stands there: no Enter
    methods.pick("wulver", "cursor", "Sign in with Grok")
    assert methods.pick("wulver", "cursor", "Sign in with Grok") == {}  # clicked twice
    got = until("signin", "cursor")
    assert got["url"] == "https://accounts.x.ai/device?picked=1" and got["choices"] == []
    assert here.ssh.on_login("tmux kill-server").returncode == 0


@linux
@pytest.mark.parametrize("how", ["draws late", "loses the first key"])
def test_a_slow_menu_is_waited_for_and_no_line_is_passed(here, how):
    (here.home / "fake/cursor-agent").write_text(r"""#!/bin/bash
at=0; lost=LOST
while :; do
  printf '\033[H\033[2J'; echo "Choose a sign-in method"
  for i in 0 1 2; do [ $i = $at ] && m='▶' || m=' '; echo "$m Way $i"; done
  echo "Select ↑/↓ | Continue Enter | Cancel Esc"
  IFS= read -rsn1 k
  [ -z "$k" ] && break
  read -rsn2 k; [ $lost = 1 ] && { lost=0; continue; }
  sleep 0.8; [ "$k" = '[B' ] && [ $at -lt 2 ] && at=$((at+1)); [ "$k" = '[A' ] && at=0
done
echo "picked $at"; echo "Open https://accounts.x.ai/device?picked=$at"; sleep 30
""".replace("LOST", str(int(how != "draws late"))))
    os.chmod(here.home / "fake/cursor-agent", 0o755)
    methods.start("wulver", "cursor", "signin")
    for _ in range(80):
        if methods.look("wulver", "cursor")["choices"]:
            break
        time.sleep(0.1)
    methods.pick("wulver", "cursor", "Way 1")
    assert until("signin", "cursor")["url"] == "https://accounts.x.ai/device?picked=1"
    assert here.ssh.on_login("tmux kill-server").returncode == 0


@pytest.mark.parametrize("url", ["https://evil.example/claude.ai", "https://claude.ai.evil.example/x",
                                 "https://notclaude.ai/x", "http://claude.ai/x", "https://claude.ai@evil.example/",
                                 "https://evil.example\\@claude.ai/"])
def test_only_the_makers_own_page_is_opened(url):
    assert "evil" not in work.page("claude", url) and "not" not in work.page("claude", url)
    assert work.page("claude", "see http://claude.ai/x") == ""


@pytest.mark.parametrize("line,is_it", [
    ("curl: (7) Failed to connect to claude.ai port 443 after 2 ms: Couldn't connect to server", True),
    ("curl: (7) Couldn't connect to server", True), ("curl: (6) Could not resolve host: astral.sh", True),
    ("Error: getaddrinfo ENOTFOUND claude.ai", True), ("curl: (22) The requested URL returned error: 404", False),
    ("No space left on device", False)])
def test_no_internet_is_told_from_other_failures(line, is_it):
    assert work.offline(["Installing", line]) is is_it


def test_codes_and_tokens_are_not_in_the_details():
    lines = work.shown("token ghp_" + "a" * 36 + "\nhttps://claude.ai/oauth/authorize?code_challenge=" + "b" * 50)
    assert "ghp_a" not in str(lines) and "bbbb" not in str(lines)


@pytest.mark.parametrize("text", ["Paste code here if prompted > short#state",
                                  "Paste code here if prompted >\nshort#state",
                                  "enter Y0QM-BL0PC"])
def test_a_short_code_is_not_in_the_details(text):
    assert "short" not in str(work.shown(text)) and "Y0QM" not in str(work.shown(text))


@pytest.mark.parametrize("text", ["https://[docs]", "https://[::", "https://claude.ai[x"])
def test_an_odd_address_is_passed_over(text):
    assert work.page("claude", text + " https://claude.ai/x") == "https://claude.ai/x"


@pytest.mark.parametrize("code", ["", "two words", "a\nb", "x" * 5000, "a\x1b[A"])
def test_only_one_plain_word_is_typed(here, code):
    with pytest.raises(ValueError):
        methods.code("wulver", "claude", code)


def test_no_code_is_typed_when_nothing_asks_for_one(here):
    with pytest.raises(RuntimeError):
        methods.code("wulver", "claude", "abc")


def done(tool):
    for _ in range(50):
        got = methods.look("wulver", tool)
        if got["step"] != "run":
            return got
        time.sleep(0.02)
    raise AssertionError(got)


def test_github_installs_signs_in_with_its_code_and_signs_out(here, monkeypatch):
    ran = []
    monkeypatch.setattr(research, "gh_install", lambda c: ran.append("install"))
    monkeypatch.setattr(research, "gh_login_start", lambda c: {"code": "AB12-CD34",
                                                               "url": "https://github.com/login/device"})
    monkeypatch.setattr(research, "gh_login_poll", lambda c: {"state": "done", "user": "jdoe"})
    monkeypatch.setattr(research, "gh_login_cancel", lambda c: ran.append("cancel"))
    monkeypatch.setattr(research, "gh_signout", lambda c: ran.append("signout"))
    methods.start("wulver", "gh", "install")
    job = methods._jobs["wulver", "gh"]
    while job.work.step == "run":
        time.sleep(0.01)
    assert (job.work.code, job.work.kind) == ("AB12-CD34", "signin")
    methods.cancel("wulver", "gh")
    assert ran == ["install", "cancel"]
    methods.start("wulver", "gh", "signin")
    while methods._jobs["wulver", "gh"].work.step == "run":
        time.sleep(0.01)
    assert methods.look("wulver", "gh")["step"] == "done"
    methods.start("wulver", "gh", "signout")
    assert done("gh")["step"] == "done" and ran[-1] == "signout"
    methods.start("wulver", "gh", "update")  # the newest release again, and no sign-in after it
    assert done("gh")["step"] == "done" and ran[-1] == "install"


def test_a_sign_out_that_fails_says_why(here, monkeypatch):
    def no(c, a):
        raise RuntimeError("No home folder")
    monkeypatch.setattr(research, "agent_signout", no)
    methods.start("wulver", "claude", "signout")
    got = done("claude")
    assert got["step"] == "fail" and got["error"] == "No home folder"
