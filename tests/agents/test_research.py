"""Research tools: the check, sign-out and uninstall scripts for real, in a made-up home with stand-in programs (the
local bash is the cluster). jdoe, 1234567 and the versions are made up."""

import os
import re
import subprocess

import pytest

from hpc_hub.agents import research
from tests.helpers import GNU_PATH, on_linux_cluster

# programs the check looks for: the stand-in cluster has only the ones a test puts in ~/.local/bin
THEIRS = {"gh", "claude", "codex", "agy", "cursor-agent", "agent", "elan", "lean", "lake", "uv", "uvx", "conda",
          "mamba", "micromamba", "module"}
TOKEN = "gho_madeUpTokenThatMustNeverShow0000"


@pytest.fixture
def cluster(tmp_path):
    """A home folder and a PATH with the system's tools but none of the ones the check looks for."""
    home, tools = tmp_path / "home", tmp_path / "tools"
    home.mkdir()
    tools.mkdir()
    for d in GNU_PATH + os.environ.get("PATH", "").split(os.pathsep):
        if os.path.isdir(d):
            for name in os.listdir(d):
                src = os.path.join(d, name)
                if name not in THEIRS and not (tools / name).exists() and os.access(src, os.X_OK):
                    (tools / name).symlink_to(src)

    def run(script):
        return subprocess.run(["bash", "-c", script], env={"HOME": str(home), "PATH": str(tools)},
                              capture_output=True, text=True, timeout=60)
    return home, run


def put(path, text="", mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text)
    path.chmod(mode)
    return path


def link(path, target):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)


def install_claude(home, signed=True):
    put(home / ".local/share/claude/versions/2.1.9", "#!/bin/sh\necho 2.1.9\n", 0o755)
    link(home / ".local/bin/claude", home / ".local/share/claude/versions/2.1.9")
    put(home / ".claude/projects/-home-jdoe-proj/a.jsonl", "{}\n")
    put(home / ".claude/projects/-home-jdoe-proj/b.jsonl", "{}\n")
    put(home / ".claude/projects/-home-jdoe-proj/b/subagents/agent-1.jsonl", "{}\n")  # part of chat b
    put(home / ".claude/settings.json", "{}")
    put(home / ".claude/history.jsonl", "{}\n")
    put(home / ".claude/downloads/claude-2.1.9-linux-x64", "x")
    put(home / ".claude.json", "{}")
    if signed:
        put(home / ".claude/.credentials.json", "{}", 0o600)


def install_codex(home, signed=True):
    rel = home / ".codex/packages/standalone/releases/0.170.1-x86_64-unknown-linux-musl"
    put(rel / "bin/codex", f"#!/bin/sh\necho \"$@\" >> {home}/codex-ran\n"
                           f"[ \"$1\" = logout ] && rm -f {home}/.codex/auth.json\nexit 0\n", 0o755)
    link(home / ".codex/packages/standalone/current", rel)
    link(home / ".local/bin/codex", home / ".codex/packages/standalone/current/bin/codex")
    put(home / ".codex/sessions/2026/12/01/rollout-2026-12-01T10-00-00-abc.jsonl", "{}\n")
    put(home / ".codex/config.toml", "")
    put(home / ".codex/history.jsonl", "{}\n")
    if signed:
        put(home / ".codex/auth.json", "{}", 0o600)


def install_agy(home):
    put(home / ".local/bin/agy", b"\x7fELF\x02\x01\x01made up", 0o755)
    put(home / ".gemini/antigravity-cli/conversations/c1.db", "x")
    put(home / ".gemini/antigravity-cli/conversation_summaries.db", "x")
    put(home / ".gemini/antigravity-cli/antigravity-oauth-token", "x", 0o600)
    put(home / ".gemini/antigravity-cli/bin/agentapi", "x", 0o755)
    put(home / ".gemini/antigravity-cli/updater/update_status.json", "{}")
    put(home / ".gemini/antigravity-cli/settings.json", "{}")
    put(home / ".gemini/antigravity/user_settings.pb", "x")  # the Antigravity editor's own


def install_cursor(home):
    ver = home / ".local/share/cursor-agent/versions/2026.11.22-e9042b2"
    put(ver / "cursor-agent", f"#!/bin/sh\necho \"$@\" >> {home}/cursor-ran\n", 0o755)
    link(home / ".local/bin/cursor-agent", ver / "cursor-agent")
    link(home / ".local/bin/agent", ver / "cursor-agent")
    put(home / ".config/cursor/auth.json", "{}", 0o600)
    put(home / ".cursor/projects/home-jdoe-proj/agent-transcripts/c1/c1.jsonl", "{}\n")
    put(home / ".cursor/cli-config.json", "{}")


def fake_gh(home, signed=True):
    put(home / ".local/bin/gh", f"""#!/bin/sh
case "$*" in
  --version) echo "gh version 2.96.0 (2026-07-02)";;
  "config get user -h github.com") [ -f {home}/gh-in ] && echo jdoe;;
  "auth token -h github.com") [ -f {home}/gh-in ] && echo {TOKEN} && exit 0; exit 1;;
  *logout*) echo "$*" >> {home}/gh-ran; rm -f {home}/gh-in;;
  "api user"*) echo login=jdoe; echo id=1234567; echo "name=Jane Doe";;
  *--with-token*) echo "$*" >> {home}/gh-args; IFS= read -r tok
    case "$tok" in github_pat_good*) touch {home}/gh-in; echo "Logged in as jdoe";;
      *) echo "error validating token: HTTP 401: Bad credentials (https://api.github.com/)" >&2; exit 1;; esac;;
  "auth setup-git"*) echo "$*" >> {home}/gh-ran;;
  "auth login"*) echo "! First copy your one-time code: 8F3A-2C1D"
    echo "Open this URL to continue in your web browser: https://github.com/login/device"
    while [ ! -f {home}/gh-approve ]; do sleep 0.2; done; touch {home}/gh-in; echo "Logged in as jdoe";;
esac
""", 0o755)
    if signed:
        (home / "gh-in").touch()


@on_linux_cluster
def test_the_check_finds_everything_and_never_shows_a_token(cluster):
    home, run = cluster
    install_claude(home)
    install_codex(home, signed=False)
    install_agy(home)
    fake_gh(home)
    put(home / ".gitconfig", "[user]\n\tname = Jane Doe\n\temail = 1234567+jdoe@users.noreply.github.com\n")
    put(home / ".elan/bin/elan", "#!/bin/sh\ncase \"$*\" in --version) echo 'elan 4.2.4 (made up)';;\n"
                                 "'toolchain list') echo 'leanprover/lean4:v4.36.0 (default)';; esac\n", 0o755)
    put(home / ".local/bin/micromamba", "#!/bin/sh\necho 2.8.1\n", 0o755)
    res = run(research.check_script())
    assert res.returncode == 0, res.stderr
    assert TOKEN not in res.stdout + res.stderr
    got = research.summary(research.parse(res.stdout))
    assert got["gh"] == {"installed": True, "path": str(home / ".local/bin/gh"), "version": "2.96.0",
                         "signed_in": True, "user": "jdoe", "host": "github.com", "update": ""}
    assert got["git"]["name"] == "Jane Doe" and got["git"]["email"].startswith("1234567+jdoe@")
    assert got["lean"] == {"installed": True, "version": "4.36.0", "elan": "4.2.4",
                           "toolchain": "leanprover/lean4:v4.36.0"}
    assert got["uv"] == {"installed": False, "version": "", "update": ""}
    assert got["conda"]["found"] == ["micromamba 2.8.1"]
    a = {x["id"]: x for x in got["agents"]}
    assert a["claude"] | {"layout": None} == {
        "id": "claude", "name": "Claude", "command": "claude", "installed": True, "native": True, "version": "2.1.9",
        "update": "", "signed_in": True, "chats": 2, "can_uninstall": True, "can_sign_out": True, "layout": None}
    assert (a["codex"]["installed"], a["codex"]["native"], a["codex"]["version"], a["codex"]["signed_in"],
            a["codex"]["chats"]) == (True, True, "0.170.1", False, 1)
    assert (a["agy"]["installed"], a["agy"]["native"], a["agy"]["signed_in"], a["agy"]["chats"]) == (
        True, True, True, 1)
    assert not a["cursor"]["installed"] and not a["cursor"]["can_uninstall"]
    # wrote nothing (an empty ~/.cache may come from the system's login profile, which the Conda module look runs)
    assert sorted(set(os.listdir(home)) - {".cache"}) == sorted(
        [".local", ".claude", ".claude.json", ".codex", ".gemini", ".gitconfig", ".elan", "gh-in"])


@on_linux_cluster
def test_signed_out_gh_and_nothing_installed(cluster):
    home, run = cluster
    fake_gh(home, signed=False)
    got = research.summary(research.parse(run(research.check_script()).stdout))
    assert got["gh"]["installed"] and not got["gh"]["signed_in"] and got["gh"]["user"] == ""
    assert not got["git"]["name"] and not got["lean"]["installed"]
    assert [x["installed"] for x in got["agents"]] == [False] * 4


NEWEST = {"claude": "2.1.12", "claude.stable": "2.1.10", "codex": "0.178.0", "agy": "1.5.32",
          "cursor": "2026.12.15", "gh": "2.97.0", "uv": "0.11.6"}


@on_linux_cluster
def test_the_check_offers_updates_for_the_copies_it_can_update(cluster):
    """2026-12-16, the owner: "if a new version comes up it should have option to show the update"."""
    home, run = cluster
    install_claude(home)
    install_codex(home)
    install_cursor(home)
    fake_gh(home)
    put(home / ".local/bin/uv", "#!/bin/sh\necho 'uv 0.11.4 (made up)'\n", 0o755)
    put(home / ".config/uv/uv-receipt.json", "{}")  # uv's own installer leaves it: uv self update works
    raw = research.parse(run(research.check_script()).stdout)
    got = research.summary(raw, newest=NEWEST)
    a = {x["id"]: x["update"] for x in got["agents"]}
    assert a == {"claude": "2.1.12", "codex": "0.178.0", "agy": "", "cursor": "2026.12.15"}
    assert got["gh"]["update"] == "2.97.0" and got["uv"]["update"] == "0.11.6"
    # nothing newer, or nothing known: no update
    same = research.summary(raw, newest={**NEWEST, "claude": "2.1.9", "codex": "", "gh": "2.96.0"})
    assert [x["update"] for x in same["agents"]][:2] == ["", ""] and same["gh"]["update"] == ""
    assert research.summary(raw)["agents"][0]["update"] == ""


def move_cursor_to_grok(home):
    """What Cursor's own background switch left on a cluster (2026-12-16): its commands point at Grok Build 2.0."""
    agent_host = home / ".grok/downloads/agent-host-2.0.21-linux-x86_64"
    put(agent_host, "#!/bin/sh\necho grok\n", 0o755)
    (home / ".grok/bin").mkdir(parents=True)
    os.symlink("../downloads/agent-host-2.0.21-linux-x86_64", home / ".grok/bin/agent-host")
    for name in ("cursor-agent", "agent", "grok"):
        (home / ".local/bin" / name).unlink(missing_ok=True)
        link(home / ".local/bin" / name, home / ".grok/bin/agent-host")


@on_linux_cluster
def test_cursor_moved_to_grok_build_is_not_signed_in_by_the_old_sign_in(cluster):
    """2026-12-16, the owner: a Cursor tab asked to sign in to Grok Build, "because I already logged in to the last
    version". Cursor's CLI switched itself to Grok Build 2.0, which has its own sign-in: the Cursor CLI's auth.json
    still on disk no longer counts, and the version is Grok Build's, not "bin"."""
    home, run = cluster
    install_cursor(home)
    move_cursor_to_grok(home)
    got = research.summary(research.parse(run(research.check_script()).stdout), newest=NEWEST)
    cursor = {x["id"]: x for x in got["agents"]}["cursor"]
    assert cursor["installed"] and cursor["version"] == "Grok Build 2.0.21"
    assert not cursor["signed_in"] and not cursor["can_sign_out"]
    # not Cursor's own copy any more: no Cursor update or uninstall offered for it
    assert not cursor["native"] and cursor["update"] == "" and not cursor["can_uninstall"]


@on_linux_cluster
def test_cursor_s_own_copy_still_reads_its_version_and_sign_in(cluster):
    home, run = cluster
    install_cursor(home)
    cursor = {x["id"]: x for x in research.summary(research.parse(run(research.check_script()).stdout))["agents"]}
    assert (cursor["cursor"]["version"], cursor["cursor"]["signed_in"], cursor["cursor"]["native"]) == (
        "2026.11.22", True, True)


@on_linux_cluster
def test_claude_on_the_stable_channel_is_offered_stable(cluster):
    home, run = cluster
    install_claude(home)
    put(home / ".claude/settings.json", '{\n  "autoUpdatesChannel": "stable",\n  "model": "opus"\n}\n')
    raw = research.parse(run(research.check_script()).stdout)
    assert raw["agent.claude.channel"] == "stable"
    claude = research.summary(raw, newest=NEWEST)["agents"][0]
    assert claude["update"] == "2.1.10"


@on_linux_cluster
def test_no_update_for_a_copy_that_is_not_its_installers_own(cluster):
    home, run = cluster
    put(home / "elsewhere/bin/gh", "#!/bin/sh\necho 'gh version 2.90.0 (made up)'\n", 0o755)
    put(home / ".local/bin/uv", "#!/bin/sh\necho 'uv 0.11.4'\n", 0o755)  # no receipt: a pip or module copy
    put(home / "npm/bin/claude", "#!/bin/sh\necho 2.1.1\n", 0o755)
    res = run(f'PATH="{home}/elsewhere/bin:{home}/npm/bin:$PATH"; ' + research.check_script())
    got = research.summary(research.parse(res.stdout), newest=NEWEST)
    assert got["gh"]["installed"] and got["gh"]["update"] == ""
    assert got["uv"]["installed"] and got["uv"]["update"] == ""
    assert got["agents"][0]["installed"] and not got["agents"][0]["native"] and got["agents"][0]["update"] == ""


@on_linux_cluster
@pytest.mark.parametrize("signin", [False, True])
def test_uninstall_claude_keeps_its_chats(cluster, signin):
    home, run = cluster
    install_claude(home)
    res = run(research.uninstall_script("claude", signin))
    assert res.returncode == 0, res.stderr
    done = research.done_lists(res.stdout)
    assert "~/.local/bin/claude" in done["removed"] and "~/.local/share/claude" in done["removed"]
    assert not (home / ".local/bin/claude").exists() and not (home / ".local/share/claude").exists()
    assert not (home / ".claude/downloads").exists()
    assert (home / ".claude/.credentials.json").exists() != signin
    for kept in (".claude/projects/-home-jdoe-proj/a.jsonl",
                 ".claude/projects/-home-jdoe-proj/b/subagents/agent-1.jsonl", ".claude/settings.json",
                 ".claude/history.jsonl", ".claude.json"):
        assert (home / kept).exists(), kept


@on_linux_cluster
def test_uninstall_codex_stops_its_server_signs_out_and_keeps_sessions(cluster):
    home, run = cluster
    install_codex(home)
    res = run(research.uninstall_script("codex", signin=True))
    assert res.returncode == 0, res.stderr
    assert (home / "codex-ran").read_text().split("\n")[:2] == ["remote-control stop", "logout"]
    assert not (home / ".codex/packages").exists() and not (home / ".local/bin/codex").exists()
    assert not (home / ".codex/auth.json").exists()
    assert (home / ".codex/sessions/2026/12/01/rollout-2026-12-01T10-00-00-abc.jsonl").exists()
    assert (home / ".codex/config.toml").exists() and (home / ".codex/history.jsonl").exists()


@on_linux_cluster
def test_uninstall_antigravity_only_its_program(cluster):
    home, run = cluster
    install_agy(home)
    run(research.uninstall_script("agy"))
    assert not (home / ".local/bin/agy").exists() and not (home / ".gemini/antigravity-cli/bin").exists()
    assert not (home / ".gemini/antigravity-cli/updater").exists()
    for kept in ("conversations/c1.db", "conversation_summaries.db", "antigravity-oauth-token", "settings.json"):
        assert (home / ".gemini/antigravity-cli" / kept).exists(), kept
    assert (home / ".gemini/antigravity/user_settings.pb").exists()


@on_linux_cluster
def test_a_program_that_is_not_the_agents_own_stays(cluster):
    home, run = cluster
    put(home / ".local/bin/agy", "#!/bin/sh\necho some other agy\n", 0o755)  # a script, not Antigravity's program
    put(home / "elsewhere/agent", "#!/bin/sh\n", 0o755)
    install_cursor(home)
    (home / ".local/bin/agent").unlink()
    link(home / ".local/bin/agent", home / "elsewhere/agent")  # someone else's `agent`
    done = research.done_lists(run(research.uninstall_script("cursor")).stdout)
    assert done["kept"] == ["~/.local/bin/agent"] and (home / ".local/bin/agent").is_symlink()
    assert not (home / ".local/bin/cursor-agent").exists() and not (home / ".local/share/cursor-agent").exists()
    assert (home / ".config/cursor/auth.json").exists()
    assert (home / ".cursor/projects/home-jdoe-proj/agent-transcripts/c1/c1.jsonl").exists()
    done = research.done_lists(run(research.uninstall_script("agy")).stdout)
    assert done["kept"] == ["~/.local/bin/agy"] and (home / ".local/bin/agy").exists()


@on_linux_cluster
def test_sign_out_keeps_the_program_and_chats(cluster):
    home, run = cluster
    install_cursor(home)
    install_claude(home)
    run(research.signout_script("cursor"))
    assert (home / "cursor-ran").read_text().strip() == "logout"
    assert not (home / ".config/cursor/auth.json").exists() and (home / ".local/bin/cursor-agent").exists()
    done = research.done_lists(run(research.signout_script("claude")).stdout)
    assert done == {"removed": ["~/.claude/.credentials.json"], "kept": []}
    assert (home / ".local/bin/claude").exists() and (home / ".claude/projects/-home-jdoe-proj/a.jsonl").exists()


@on_linux_cluster
def test_codex_sign_out_stops_server_runs_logout_and_clears_auth_and_daemon_state(cluster):
    """Signing out of ChatGPT stops Codex's background server, runs codex logout (even if installed outside
    ~/.local/bin), clears auth.json + locks + model cache + daemon sockets, and keeps chats/config."""
    home, run = cluster
    install_codex(home)
    put(home / ".codex/auth.json.lock", "")
    put(home / ".codex/models_cache.json", '{"models": []}')
    put(home / ".codex/app-server-daemon/daemon.lock", "")
    put(home / ".codex/app-server-control/app-server-startup.lock", "")
    put(home / ".config/codex/auth.json", "{}", 0o600)

    res = run(research.signout_script("codex"))
    assert res.returncode == 0, res.stderr
    assert (home / "codex-ran").read_text().splitlines() == ["remote-control stop", "logout"]
    for gone in (".codex/auth.json", ".codex/auth.json.lock", ".codex/models_cache.json",
                 ".codex/app-server-daemon", ".codex/app-server-control", ".config/codex/auth.json"):
        assert not (home / gone).exists(), gone
    # Program, chats, config, and history stay intact
    assert (home / ".local/bin/codex").exists()
    assert (home / ".codex/sessions/2026/12/01/rollout-2026-12-01T10-00-00-abc.jsonl").exists()
    assert (home / ".codex/config.toml").exists() and (home / ".codex/history.jsonl").exists()
    # Tools check now reports ChatGPT as signed out
    got = research.summary(research.parse(run(research.check_script()).stdout))
    codex = {x["id"]: x for x in got["agents"]}["codex"]
    assert codex["installed"] and not codex["signed_in"] and not codex["can_sign_out"]

    # Also works when codex lives on PATH (e.g. npm) instead of ~/.local/bin
    (home / ".local/bin/codex").unlink()
    (home / "codex-ran").unlink()
    put(home / "npm/bin/codex", f"#!/bin/sh\necho \"$@\" >> {home}/codex-ran\nexit 0\n", 0o755)
    put(home / ".codex/auth.json", '{"tokens": {}}', 0o600)
    res = run(f'PATH="{home}/npm/bin:$PATH"; ' + research.signout_script("codex"))
    assert res.returncode == 0, res.stderr
    assert (home / "codex-ran").read_text().splitlines() == ["remote-control stop", "logout"]
    assert not (home / ".codex/auth.json").exists()


@on_linux_cluster
def test_gh_sign_in_gives_the_code_then_finishes(cluster):
    home, run = cluster
    fake_gh(home, signed=False)
    out = run(research.gh_login_start_script()).stdout
    assert research.device_code(out) == ("8F3A-2C1D", "https://github.com/login/device")
    assert oct((home / ".hpc-hub").stat().st_mode & 0o777) == "0o700"
    assert research.parse(run(research.gh_login_poll_script()).stdout).get("running") == "yes"
    (home / "gh-approve").touch()
    for _ in range(50):
        got = research.parse(run(research.gh_login_poll_script()).stdout)
        if got.get("running") != "yes":
            break
    assert got.get("token") == "yes" and got.get("user") == "jdoe"
    assert TOKEN not in str(got)


@on_linux_cluster
def test_gh_sign_out_and_git_identity(cluster):
    home, run = cluster
    fake_gh(home)
    assert run(research.gh_signout_script()).returncode == 0
    assert (home / "gh-ran").read_text().strip() == "auth logout -h github.com -u jdoe"
    assert (home / ".local/bin/gh").exists()
    got = research.parse(run(research.gh_user_script()).stdout)
    assert research.noreply(got["login"], got["id"]) == "1234567+jdoe@users.noreply.github.com"
    assert "saved=yes" in run(research.git_identity_script("Jane Doe", "1234567+jdoe@users.noreply.github.com")).stdout
    text = (home / ".gitconfig").read_text()
    assert "name = Jane Doe" in text and "email = 1234567+jdoe@users.noreply.github.com" in text


def test_no_script_removes_chats_or_history():
    for agent, lay in research.LAYOUTS.items():
        for path in lay.program + lay.signin + lay.signin_extra:
            assert not research.protected(path), path
        assert research.protected(lay.chats)
        commands = {f'"$HOME/.local/bin/{n}"' for n, _ in lay.links} | ({f'"$HOME/.local/bin/{lay.plain}"'}
                                                                         if lay.plain else set())
        for signin in (False, True):
            gone = set(re.findall(r"rm -r?f (\S+)", research.uninstall_script(agent, signin)))
            extra = (lay.signin + lay.signin_extra) if signin else ()
            fallback = {'"$HOME/.codex/auth.json"'} if (signin and agent == "codex") else set()
            allowed = commands | fallback | {research.sh(p) for p in lay.program + extra}
            assert gone == allowed, agent


def test_a_layout_that_reaches_chats_is_refused(monkeypatch):
    bad = research.Layout(links=(), program=("~/.claude",), signin=(), chats="~/.claude/projects", stays="",
                          count="", version="")
    monkeypatch.setitem(research.LAYOUTS, "claude", bad)
    with pytest.raises(ValueError, match="never removes"):
        research.uninstall_script("claude")


def test_git_identity_is_checked():
    with pytest.raises(ValueError):
        research.git_identity_script("", "a@b")
    with pytest.raises(ValueError):
        research.git_identity_script("Jane", "not an email")
    assert "'Jane O'\"'\"'Doe'" in research.git_identity_script("Jane O'Doe", "j@example.org")


def test_tokens_are_hidden():
    assert research.clean(f"oops {TOKEN} there") == "oops [hidden] there"


GOOD = "github_pat_good0000000000madeUp0000000000"


@on_linux_cluster
def test_gh_token_sign_in_reads_the_token_from_stdin(cluster):
    home, run = cluster
    fake_gh(home, signed=False)
    res = subprocess.run(["bash", "-c", research.gh_token_script()], input=GOOD + "\n", capture_output=True,
                         text=True, timeout=60, env={"HOME": str(home), "PATH": os.environ["PATH"]})
    assert research.parse(res.stdout) == {"user": "jdoe"}, res.stderr
    assert GOOD not in (home / "gh-args").read_text()  # never on gh's command line, so never in ps
    assert "auth setup-git -h github.com" in (home / "gh-ran").read_text()
    assert GOOD not in res.stdout + res.stderr


@on_linux_cluster
def test_gh_token_sign_in_says_plainly_when_github_refuses(cluster):
    home, run = cluster
    fake_gh(home, signed=False)
    bad = "github_pat_wrong000000000000madeUp00000000"
    res = subprocess.run(["bash", "-c", research.gh_token_script()], input=bad + "\n", capture_output=True,
                         text=True, timeout=60, env={"HOME": str(home), "PATH": os.environ["PATH"]})
    got = research.parse(res.stdout)
    assert research.token_error(got["error"]).startswith("GitHub did not accept this token")
    assert bad not in res.stdout and not (home / "gh-in").exists()


def test_token_errors_are_plain_and_never_hold_a_token():
    assert "fine-grained" in research.token_error("error validating token: missing required scope 'read:org'")
    assert "ghp_" not in research.token_error("something odd ghp_abcdefghijklmnop")
