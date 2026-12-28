"""The Tools sheet's methods, with the cluster's answers made up (no shell: these run on Windows too)."""

import shlex
import subprocess
from types import SimpleNamespace

import pytest

from hpc_hub.agents import newest
from hpc_hub.agents import research as scripts
from hpc_hub.api.methods import research
from hpc_hub.core.config import ClusterConfig

# What the check printed on a cluster like Wulver (the user and the address are made up)
WULVER = """arch=x86_64
conda.modules=Miniforge3/ Miniforge3/24.11.3-0
gh.path=/home/jdoe/.local/bin/gh
gh.version=gh version 2.96.0 (2026-07-02)
gh.user=jdoe
gh.token=yes
git.name=Jane Doe
git.email=1234567+jdoe@users.noreply.github.com
lean.elan=elan 4.2.4 (227caca13 2026-08-25)
lean.toolchain=leanprover/lean4:v4.36.0-rc2
conda.micromamba=2.8.1
conda.home=~/micromamba
agent.claude.path=/home/jdoe/.local/bin/claude
agent.claude.native=yes
agent.claude.version=2.1.333
agent.claude.signed=yes
agent.claude.chats=128
agent.codex.path=/home/jdoe/.local/bin/codex
agent.codex.native=yes
agent.codex.version=0.172.0
agent.codex.chats=46
agent.agy.path=
agent.agy.chats=0
agent.cursor.path=/usr/local/bin/cursor-agent
agent.cursor.version=
agent.cursor.chats=3
"""


class FakeSsh:
    def __init__(self, answer=""):
        self.answer, self.ran = answer, []

    def argv(self, command=None, tty=False):
        return ["ssh", *(["-tt"] if tty else []), "jdoe@cluster", *([command] if command else [])]

    def run(self, command, timeout=60, fast=None):
        self.ran.append(command)
        out = self.answer(command) if callable(self.answer) else self.answer
        return subprocess.CompletedProcess(command, 0, out, "")
    on_login = run

    def read(self, command, timeout=60, fast=None):  # the compute node when there is one (core/ssh.py)
        self.read_too = True
        return self.run(command, timeout, fast)

    def script(self):
        """The script the last call ran, as bash -c got it."""
        return shlex.split(self.ran[-1])[2]


@pytest.fixture
def ssh(monkeypatch):
    ssh = FakeSsh()
    s = SimpleNamespace(ssh=ssh, cfg=ClusterConfig(id="wulver", name="Wulver"), connected=True, said=[])
    s._log = s.said.append
    ssh.session = s
    monkeypatch.setattr(research, "hub", lambda: SimpleNamespace(connected=lambda c: s))
    # the newest versions: made up, never the real web
    monkeypatch.setattr(newest, "SOURCES", {k: (lambda v=v: v) for k, v in NEWEST.items()})
    newest.forget()
    yield ssh
    newest.forget()


NEWEST = {"claude": "2.1.348", "claude.stable": "2.1.345", "codex": "0.178.0", "agy": "1.5.32",
          "cursor": "2026.12.15", "gh": "2.97.0", "uv": "0.11.6"}


def test_check_gives_each_row(ssh):
    ssh.answer = WULVER
    got = research.check("wulver")
    assert ssh.ran[0].startswith("bash -c ") and ssh.ran[0].endswith("</dev/null")
    assert getattr(ssh, "read_too", False)  # a read: on your compute node when you have one, not the busy login node
    assert got["name"] == "Wulver" and got["arch"] == "x86_64"
    assert got["gh"] == {"installed": True, "path": "/home/jdoe/.local/bin/gh", "version": "2.96.0",
                         "signed_in": True, "user": "jdoe", "host": "github.com", "update": "2.97.0"}
    assert got["lean"]["installed"] and got["lean"]["version"] == "4.36.0-rc2" and got["lean"]["elan"] == "4.2.4"
    assert not got["uv"]["installed"]
    assert got["conda"] == {"found": ["micromamba 2.8.1"], "home": "~/micromamba", "modules": ["Miniforge3"]}
    a = {x["id"]: x for x in got["agents"]}
    assert a["claude"]["signed_in"] and a["claude"]["chats"] == 128 and a["claude"]["can_uninstall"]
    assert a["codex"]["installed"] and not a["codex"]["signed_in"] and not a["codex"]["can_sign_out"]
    assert not a["agy"]["installed"]
    # installed another way (not its own installer's copy): HPC Hub won't uninstall it
    assert a["cursor"]["installed"] and not a["cursor"]["can_uninstall"] and a["cursor"]["command"] == "cursor-agent"
    assert a["claude"]["layout"]["signin"] == ["~/.claude/.credentials.json"]
    assert a["claude"]["layout"]["chats"] == "~/.claude/projects"
    assert a["codex"]["layout"]["logout"] == "codex logout"


def test_an_error_line_becomes_the_error(ssh):
    ssh.answer = "error=gh is not installed\n"
    with pytest.raises(RuntimeError, match="gh is not installed"):
        research.gh_signout("wulver")


def test_gh_sign_in_answers_the_code(ssh):
    ssh.answer = ("! First copy your one-time code: 8F3A-2C1D\n"
                  "Open this URL to continue in your web browser: https://github.com/login/device\n")
    assert research.gh_login_start("wulver") == {"code": "8F3A-2C1D", "url": "https://github.com/login/device"}
    assert "gh auth login -h github.com -p https -w" in ssh.script()
    ssh.answer = "running=yes\nuser=\n"
    assert research.gh_login_poll("wulver") == {"state": "waiting"}
    ssh.answer = "user=jdoe\ntoken=yes\nlast=✓ Logged in as jdoe\n"
    assert research.gh_login_poll("wulver") == {"state": "done", "user": "jdoe"}
    ssh.answer = "user=\nlast=error: expired_token gho_abcdef\n"
    got = research.gh_login_poll("wulver")
    assert got["state"] == "failed" and "gho_" not in got["message"]


def test_gh_sign_in_without_a_code(ssh):
    ssh.answer = "some trouble\n"
    with pytest.raises(RuntimeError, match="some trouble"):
        research.gh_login_start("wulver")


def test_gh_install_reuses_the_checked_install(ssh):
    ssh.answer = "version=2.96.0\npath=added\n"
    assert research.gh_install("wulver") == {"version": "2.96.0", "path_added": True}
    script = ssh.script()
    assert "sha256sum -c" in script and "gh_${v}_checksums.txt" in script and ".local/bin/gh" in script


def test_git_name_and_email_from_github(ssh):
    ssh.answer = "login=jdoe\nid=1234567\nname=\n"
    assert research.git_suggest("wulver") == {"name": "jdoe", "email": "1234567+jdoe@users.noreply.github.com",
                                              "login": "jdoe"}
    ssh.answer = "saved=yes\n"
    assert research.git_identity("wulver", " Jane Doe ", "jdoe@example.org") == {"name": "Jane Doe",
                                                                                "email": "jdoe@example.org"}
    assert "git config --global user.name 'Jane Doe'" in ssh.script()


def test_lean_and_uv_install_in_a_terminal(ssh):
    tab = research.tool_install("wulver", "uv")
    line = tab["argv"][-1]
    assert tab["title"] == "Install uv" and "astral.sh/uv/install.sh" in line and "UV_NO_MODIFY_PATH=1" in line
    lean = research.tool_install("wulver", "lean")["argv"][-1]
    assert "elan-init.sh" in lean and "added by HPC Hub" not in lean  # elan puts itself on PATH
    with pytest.raises(ValueError):
        research.tool_install("wulver", "rm")


def test_agent_sign_out_and_uninstall(ssh):
    ssh.answer = "removed=~/.claude/.credentials.json\n"
    assert research.agent_signout("wulver", "claude") == {"removed": ["~/.claude/.credentials.json"], "kept": []}
    ssh.answer = "removed=~/.local/bin/codex\nremoved=~/.codex/packages\n"
    assert research.agent_uninstall("wulver", "codex")["removed"] == ["~/.local/bin/codex", "~/.codex/packages"]
    script = ssh.script()
    assert "remote-control stop" in script and "auth.json" not in script  # the sign-in stays unless asked
    research.agent_uninstall("wulver", "codex", signin=True)
    assert "auth.json" in ssh.script() and "logout" in ssh.script()
    with pytest.raises(ValueError):
        research.agent_uninstall("wulver", "nope")


def test_layouts_cover_every_agent():
    from hpc_hub.agents import catalog
    assert set(scripts.LAYOUTS) == {a.id for a in catalog.AGENTS}


def test_gh_token_goes_on_stdin_never_in_the_command(ssh, monkeypatch):
    seen = {}

    def fake_run(argv, input=None, **kw):
        seen.update(argv=argv, input=input)
        return subprocess.CompletedProcess(argv, 0, "user=jdoe\n", "")
    monkeypatch.setattr(research.subprocess, "run", fake_run)
    tok = "github_pat_11AAAAAAA0madeUp0000000000000000"
    assert research.gh_token("wulver", "  " + tok + "\n") == {"user": "jdoe"}
    assert seen["input"] == tok + "\n" and tok not in " ".join(seen["argv"])
    assert "--with-token" in seen["argv"][-1]


def test_gh_token_refuses_what_is_not_a_token(ssh, monkeypatch):
    monkeypatch.setattr(research.subprocess, "run", lambda *a, **k: pytest.fail("nothing may run"))
    for bad in ("", "my password", "gho_fromAnotherApp000000000000000", "github_pat_x; rm -rf ~"):
        with pytest.raises(ValueError, match="github_pat_"):
            research.gh_token("wulver", bad)


def test_gh_token_refused_by_github_is_said_plainly(ssh, monkeypatch):
    monkeypatch.setattr(research.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(
        argv, 4, "error=GitHub did not take the token: HTTP 401: Bad credentials\n", ""))
    with pytest.raises(RuntimeError, match="did not accept this token"):
        research.gh_token("wulver", "github_pat_11AAAAAAA0madeUp0000000000000000")


def test_the_check_says_how_long_it_took_and_where(ssh):
    # 2026-12-08: Tools felt slow while the check took 0.3 to 2 s on a node; the log now says which it was
    ssh.answer = WULVER
    ssh.work_node = ""
    research.check("wulver")
    ssh.work_node = "n0042"
    research.check("wulver")
    said = [x for x in ssh.session.said if x.startswith("Tools check took")]
    assert len(said) == 2
    assert said[0].endswith("(on the login node)") and said[1].endswith("(on n0042)")


def test_the_check_offers_each_newer_version(ssh):
    ssh.answer = WULVER
    a = {x["id"]: x for x in research.check("wulver")["agents"]}
    assert a["claude"]["update"] == "2.1.348" and a["codex"]["update"] == "0.178.0"
    assert a["agy"]["update"] == ""  # not installed
    assert a["cursor"]["update"] == ""  # installed another way (/usr/local/bin): its own update isn't HPC Hub's


def test_the_check_shows_no_update_when_the_newest_cant_be_read(ssh, monkeypatch):
    monkeypatch.setattr(newest, "SOURCES", {k: (lambda: (_ for _ in ()).throw(OSError("offline"))) for k in NEWEST})
    ssh.answer = WULVER
    got = research.check("wulver")
    assert got["gh"]["update"] == "" and all(x["update"] == "" for x in got["agents"])


@pytest.mark.parametrize("agent, line", [
    ("claude", '"$HOME/.local/bin/claude" update'), ("codex", '"$HOME/.local/bin/codex" update'),
    ("agy", '"$HOME/.local/bin/agy" update'), ("cursor", '"$HOME/.local/bin/cursor-agent" update')])
def test_update_runs_the_agents_own_update_in_a_terminal(ssh, agent, line):
    tab = research.agent_update("wulver", agent)
    assert tab["argv"][:2] == ["ssh", "-tt"] and tab["node"] == ""  # the login node, like Install
    assert tab["name"].startswith(f"hpchub-install-update-{agent}-") and tab["title"].startswith("Update ")
    assert line in tab["argv"][-1] and "exec bash -l" in tab["argv"][-1]
    with pytest.raises(ValueError):
        research.agent_update("wulver", "nope")


def test_update_gh_and_uv(ssh):
    gh = research.tool_update("wulver", "gh")
    assert gh["title"] == "Update GitHub CLI" and "sha256sum -c" in gh["argv"][-1]
    uv = research.tool_update("wulver", "uv")
    assert uv["title"] == "Update uv" and "uv self update" in uv["argv"][-1]
    with pytest.raises(ValueError, match="update lean"):
        research.tool_update("wulver", "lean")
