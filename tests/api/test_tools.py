import json
import re
import subprocess
import time

import pytest

from hpc_hub.agents import catalog
from hpc_hub.api.methods import tools
from hpc_hub.compute.slurm import Allocation
from hpc_hub.core.config import ClusterConfig
from hpc_hub.core.ssh import SshError
from tests.helpers import on_linux_cluster


class FakeSsh:
    """Answers commands by a piece of their text, and records what would run on the cluster."""

    def __init__(self, answers=None):
        self.answers, self.ran = dict(answers or {}), []

    def argv(self, command=None, tty=False):
        return ["ssh", *(["-tt"] if tty else []), "jdoe@cluster", *([command] if command else [])]
    node_argv = argv

    def run(self, command, timeout=60, fast=None):
        self.ran.append(command)
        out = next((v for k, v in self.answers.items() if k in command), "")
        return subprocess.CompletedProcess(command, 0, out, "")
    on_login = run

    def forward(self, host, port):
        self.forwarded = (host, port)
        return 50123

    def open_stream(self, command):
        """The command's input and output, as a socket: here the cluster refuses, unless a test gives a stream."""
        self.streamed = [*getattr(self, "streamed", []), command]
        stream = getattr(self, "stream", None)
        if stream is None:
            raise SshError("channel open failed: administratively prohibited")
        return stream()


class FakeSession:
    def __init__(self, ssh, allocation=None):
        self.ssh, self.allocation, self.connected = ssh, allocation, True
        self.cfg = ClusterConfig(id="wulver", name="Wulver")
        self.asked, self.logged = [], []

    def ensure_node(self, on_done, profile=None):
        self.asked.append(("main", profile))
        self.allocation = self.allocation or Allocation("555", "n0100")
        on_done(self.allocation)

    def extra_node(self, job_name, on_done, profile=None):
        self.asked.append((job_name, profile))
        on_done(Allocation("777", "n0200", owned=False), "")

    def fit(self, profile):
        return profile

    def _log(self, line):
        self.logged.append(line)


class FakeHub:
    def __init__(self, session):
        self.s, self.events, self.saved = session, [], 0

    def session(self, cluster):
        if cluster != "wulver":
            raise ValueError(f"No cluster {cluster}")
        return self.s

    def connected(self, cluster):
        return self.session(cluster)

    def save_clusters(self):
        self.saved += 1

    def emit(self, name, data):
        self.events.append((name, data))


RUN_DIR = "/home/jdoe/.hpc-hub/ask-runs/Ab12Cd34Ef"


@pytest.fixture
def env(monkeypatch):
    ssh = FakeSsh({"type -t": "@t=file\n@node=/usr/bin/node\n", 'printf %s "$HOME"': "/home/jdoe"})
    s = FakeSession(ssh, Allocation("123", "n0042"))
    h = FakeHub(s)
    monkeypatch.setattr(tools, "hub", lambda: h)
    h.piped = []  # what would go to the cluster on stdin (a tab's task, Ask all's run.sh)
    monkeypatch.setattr(tools.remote_fs, "pipe", lambda ssh, script, args, data, timeout=300: h.piped.append(
        (script, args, data)) or (RUN_DIR + "\n" if "ask-runs" in script else ""))
    return h


def test_setup_gives_node_and_saved_choices(env):
    env.s.cfg.claude.model = "opus"
    got = tools.setup("wulver")
    assert got["node"] == "n0042" and got["job"] == "123" and got["name"] == "Wulver"
    assert got["vscode"]["open_in"] == "desktop" and got["vscode"]["profile"]["cpus"] == 2
    claude = next(a for a in got["agents"] if a["id"] == "claude")
    assert claude["settings"]["model"] == "opus" and claude["remote_label"] == "Remote control"
    assert ["opus", "Opus 5.6"] in next(o for o in claude["options"] if o["key"] == "model")["choices"]
    assert claude["profile"] == got["profile"]  # no own choice yet: the cluster's
    assert [a["id"] for a in got["agents"]] == ["claude", "codex", "agy", "cursor"]
    with pytest.raises(ValueError):
        tools.setup("nowhere")


def test_chats_of_a_folder_follow_links(env):
    found = [{"id": "a1", "cwd": "/mmfs1/project/thesis", "title": "Fix plots", "mtime": 5},
             {"id": "b2", "cwd": "/home/jdoe/other", "first": "hello", "mtime": 4},
             {"id": "c3", "cwd": "/home/jdoe/thesis/src", "first": "sub", "mtime": 3}]
    env.s.ssh.answers.update({"python3 -I -c": json.dumps(found), "readlink -f": "/mmfs1/project/thesis\n"})
    got = tools.chats("wulver", "claude", "~/thesis")
    assert [c["id"] for c in got["chats"]] == ["a1", "c3"] and got["home"] == "/home/jdoe"
    assert got["chats"][0]["name"] == "Fix plots"
    assert len(tools.chats("wulver", "claude")["chats"]) == 3
    with pytest.raises(ValueError):
        tools.chats("wulver", "rm")


def test_installed_agents(env):
    env.s.ssh.answers = {"for c in": "claude\ncursor-agent\n"}
    assert tools.installed("wulver") == ["claude", "cursor"]


def test_agent_on_the_same_node_saves_choices(env):
    got = tools.agent_start("wulver", "claude", "~/thesis", task="Fix the plots", options={"model": "sonnet"},
                            remote_control=True)
    c = env.s.cfg.claude
    assert c.model == "sonnet" and c.remote and c.workdir == "~/thesis" and env.saved == 1
    assert got["node"] == "n0042" and got["name"].startswith("hpchub-claude-123-") and got["title"] == "Claude · thesis"
    line = got["argv"][-1]
    assert got["argv"][:2] == ["ssh", "-tt"] and "n0042" in line and "--model sonnet" in line
    # a new chat's id is chosen here, and the tmux name ends in its start: the Chat view finds its file from it
    m = re.search(r"--session-id ([0-9a-f-]{36})", line)
    assert m and got["name"].endswith("-" + m.group(1)[:8])
    assert "remoteControlAtStartup" in " ".join(env.s.ssh.ran)  # set in settings.json before it starts
    # hpchub-size, and the note about it in the agents' instructions, before the agent reads them
    assert any(".local/bin/hpchub-size" in c and "CLAUDE.md" in c for c in env.s.ssh.ran)
    assert env.s.asked == [("main", None)]
    assert any(e[0] == "tools-progress" for e in env.events)
    # the task waits in a private file the agent is told to read: not on its command line
    [(script, [name], data)] = env.piped
    assert data == b"Fix the plots" and script == tools.TASK_WRITE and "Fix the plots" not in line
    assert f".hpc-hub/agent-tasks/{name}" in line


def test_a_new_cursor_chat_gets_its_id_in_the_tab_name(env):
    """The Chat view finds a Cursor tab's file by the id's start in its tmux name (agents/chat_cursor.py)."""
    got = tools.agent_start("wulver", "cursor", "~/survey")
    m = re.search(r"\$hpchub_new ([0-9a-f-]{36})", got["argv"][-1])
    assert m and got["name"] == f"hpchub-cursor-123-{m.group(1)[:8]}"
    again = tools.agent_start("wulver", "cursor", "~/survey", chat_id="0ebb16f4-0000-4000-8000-000000000001")
    assert again["name"] == "hpchub-cursor-123-0ebb16f4"
    assert "--resume 0ebb16f4-0000-4000-8000-000000000001" in again["argv"][-1]


def test_an_antigravity_tab_logs_where_its_chat_view_looks(env):
    got = tools.agent_start("wulver", "agy", "~/survey")
    tag = re.fullmatch(r"hpchub-agy-123-([0-9a-f]{8})", got["name"])
    assert tag, got["name"]  # its own tag: agy picks the chat's id itself
    line = got["argv"][-1]
    assert f".hpc-hub/agy/{tag.group(1)}.log" in line and "--log-file" in line
    again = tools.agent_start("wulver", "agy", "~/survey", chat_id="ab12cd34-0000-4000-8000-000000000001")
    assert again["name"] == "hpchub-agy-123-ab12cd34" and ".hpc-hub/agy/ab12cd34.log" in again["argv"][-1]
    assert "--log-file" not in tools.agent_start("wulver", "cursor", "~/survey")["argv"][-1]


def test_agent_resumes_a_chat_on_a_new_node(env):
    profile = {"cpus": 8, "mem_gb": 32, "time": "02:00:00", "partition": "gpu", "gpus": 1}
    got = tools.agent_start("wulver", "codex", "/home/jdoe/x", chat_id="019a-abc", label="Old chat", new_node=True,
                            profile=profile)
    assert got["node"] == "n0200" and got["name"] == "hpchub-codex-777-019a-abc"
    assert got["title"] == "ChatGPT · Old chat"
    assert "resume --no-daemon 019a-abc" in got["argv"][-1]
    job, asked = env.s.asked[0]
    assert job == "hpc-hub-codex" and asked.cpus == 8 and asked.gpus == 1
    assert env.s.cfg.codex.compute.cpus == 8 and env.s.cfg.codex.workdir == "~"  # a resumed chat keeps the folder


def test_agent_checks_what_you_send(env):
    with pytest.raises(ValueError):
        tools.agent_start("wulver", "claude", chat_id="x; rm -rf ~")
    with pytest.raises(ValueError):
        tools.agent_start("wulver", "claude", options={"model": "--dangerous"})
    with pytest.raises(ValueError):
        tools.agent_start("wulver", "agy", options={"model": "--dangerous"})
    assert "--model fable" in tools.agent_start("wulver", "claude", options={"model": "fable"})["argv"][-1]
    assert "--model gemini-4.5-pro-high" in tools.agent_start(
        "wulver", "agy", options={"model": "gemini-4.5-pro-high"})["argv"][-1]
    with pytest.raises(ValueError):
        tools.agent_start("wulver", "claude", profile={"cpus": 0})
    env.s.ssh.answers["type -t"] = ""
    with pytest.raises(catalog.NotInstalled, match="Claude isn't installed on") as missing:
        tools.agent_start("wulver", "claude")
    assert missing.value.kind == "not-installed"  # the app offers Install
    env.s.cfg.claude.command = "my-claude"  # a command of your own: HPC Hub can't install that one
    with pytest.raises(RuntimeError, match="not found") as custom:
        tools.agent_start("wulver", "claude")
    assert not isinstance(custom.value, catalog.NotInstalled)


def test_an_npm_agent_without_node_runs_its_installed_copy_or_offers_one(env):
    """codex from npm stops at "/usr/bin/env: 'node': No such file or directory" when Node.js isn't there."""
    env.s.ssh.answers["type -t"] = "@t=file\n@l=#!/usr/bin/env node\n@node=\n@native=/home/jdoe/.local/bin/codex\n"
    assert "/home/jdoe/.local/bin/codex --no-daemon" in tools.agent_start("wulver", "codex")["argv"][-1]
    assert env.s.cfg.codex.command == "codex"  # only this start: nothing of yours is changed
    env.s.ssh.answers["type -t"] = "@t=file\n@l=#!/usr/bin/env node\n@node=\n"
    with pytest.raises(catalog.NotInstalled, match="Node.js version"):
        tools.agent_start("wulver", "codex")


def test_agent_without_a_node_says_so(env, monkeypatch):
    env.s.allocation = None
    env.s.ensure_node = lambda on_done, profile=None: on_done(None)
    with pytest.raises(RuntimeError, match="Could not get a compute node"):
        tools.agent_start("wulver", "agy")


def test_ask_all_asks_for_a_node_with_your_choice(env):
    env.s.allocation = None
    got = tools.ask_start("wulver", "~/thesis", "~/thesis/.hpc-hub/ask/1", "Which plot is best?\nmore",
                          ["claude", "cursor"], discuss=True, profile={"cpus": 4}, remember=True)
    assert got["node"] == "n0100" and got["title"] == "Ask all · thesis" and got["out"].endswith("/1")
    assert env.s.cfg.profile.cpus == 4 and env.s.asked[0][1].cpus == 4
    assert f"{RUN_DIR}/run.sh" in got["argv"][-1] and "Which plot" not in got["argv"][-1] and got["color"] == "#9141ac"
    assert "~/thesis/.hpc-hub/ask/1" not in env.piped[0][0]  # run.sh waits in a private folder of its own
    assert "base64 -d" in env.piped[0][2].decode()  # run.sh, sent on stdin
    with pytest.raises(ValueError):
        tools.ask_start("wulver", "~", "~/a", "  ", ["claude"])
    with pytest.raises(ValueError):
        tools.ask_start("wulver", "~", "~/a", "hi", [])


def test_ask_all_refuses_a_run_folder_it_did_not_make(env, monkeypatch):
    monkeypatch.setattr(tools.remote_fs, "pipe", lambda *a, **k: "/tmp/x; touch y\n")
    with pytest.raises(RuntimeError):
        tools.ask_start("wulver", "~", "~/a", "hi", ["claude"])


def test_install_opens_the_official_installer_on_the_login_node(env):
    got = tools.agent_install("wulver", "codex")
    line = got["argv"][-1]
    assert got["title"] == "Install ChatGPT" and got["node"] == "" and got["name"].startswith("hpchub-install-codex-")
    assert "chatgpt.com/codex/install.sh" in line and "srun" not in line  # the login node: no job needed
    with pytest.raises(ValueError):
        tools.agent_install("wulver", "nope")


@on_linux_cluster  # the script runs on the cluster: a real bash, not Windows' WSL stub
@pytest.mark.parametrize("found_after", [True, False])
def test_the_install_script_installs_then_puts_local_bin_on_path(tmp_path, found_after):
    """The real script, with curl standing in for the installer: it writes ~/.local/bin/claude. When a new shell
    can't find it, ~/.local/bin goes on PATH in ~/.bashrc, once."""
    home, fake = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    fake.mkdir()
    (fake / "curl").write_text("#!/bin/sh\necho 'mkdir -p ~/.local/bin; printf \"#!/bin/sh\\necho RAN:\\$@\\n\" > "
                               "~/.local/bin/claude; chmod +x ~/.local/bin/claude; echo installed'\n")
    (fake / "curl").chmod(0o755)
    path = f"{fake}:/usr/bin:/bin" + (f":{home}/.local/bin" if found_after else "")
    (home / ".bashrc").write_text(f"export PATH={path}\n")
    script = tools.install_script(catalog.BY_ID["claude"]).replace("exec bash -l", "true")
    run = subprocess.run(["bash", "-c", script], env={"HOME": str(home), "PATH": path}, capture_output=True,
                         text=True, timeout=30)
    assert "Claude is installed" in run.stdout, run.stdout + run.stderr
    assert "RAN:auth login" in run.stdout, run.stdout + run.stderr
    assert (home / ".local/bin/claude").exists()
    rc = (home / ".bashrc").read_text()
    assert (tools.PATH_LINE in rc) is (not found_after)


def test_every_agent_install_script_runs_sign_in_after_install():
    for a in catalog.AGENTS:
        script = tools.install_script(a)
        assert catalog.LOGIN[a.id] in script
        assert 'export PATH="$HOME/.local/bin:$PATH"' in script


@on_linux_cluster  # the script runs on the cluster: a real bash, not Windows' WSL stub
def test_an_install_that_fails_says_so(tmp_path):
    home, fake = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    fake.mkdir()
    (fake / "curl").write_text("#!/bin/sh\necho 'curl: (6) Could not resolve host' >&2; exit 6\n")
    (fake / "curl").chmod(0o755)
    script = tools.install_script(catalog.BY_ID["agy"]).replace("exec bash -l", "true")
    run = subprocess.run(["bash", "-c", script], env={"HOME": str(home), "PATH": f"{fake}:/usr/bin:/bin"},
                         capture_output=True, text=True, timeout=30)
    assert "Antigravity did not install" in run.stdout and "installed." not in run.stdout
    assert not (home / ".bashrc").exists()


@pytest.mark.parametrize("label", ["survey", "Claude · survey", "Claude · Claude · survey"])
def test_a_chat_saved_under_its_tabs_title_isnt_named_claude_twice(env, label):
    """2026-12-09 report: a tab said "Claude · Claude · …" after its chat was resumed from the list of chats."""
    got = tools.agent_start("wulver", "claude", "~/survey", chat_id="3f2a9c1e-0000-4000-8000-000000000001", label=label)
    assert got["title"] == "Claude · survey"


@pytest.fixture
def one_second(monkeypatch):
    """Every clock reading in the same second (two clicks, or the laptop and the phone, which share the cluster's
    tmux)."""
    monkeypatch.setattr(time, "strftime", lambda fmt, *a: "141500")


def test_two_codex_tabs_started_in_one_second_are_two_sessions(env, one_second):
    """Each new Codex chat gets its own tag and tmux session."""
    a, b = tools.agent_start("wulver", "codex"), tools.agent_start("wulver", "codex")
    assert a["name"] != b["name"]
    assert all(tools.AGENT_TAB.match(x["name"]) for x in (a, b))  # Restart and the Chat view still know them


def test_two_installs_or_asks_started_in_one_second_are_two_sessions(env, one_second):
    """Install and Ask all tabs started in the same second get different names."""
    a, b = tools.agent_install("wulver", "codex"), tools.agent_install("wulver", "codex")
    assert a["name"] != b["name"]
    x = tools.ask_start("wulver", "~", "~/a", "hi", ["claude"])
    y = tools.ask_start("wulver", "~", "~/b", "hi", ["claude"])
    assert x["name"] != y["name"]
    assert all(re.fullmatch(r"hpchub-ask-123-[0-9a-z]+", n["name"]) for n in (x, y))  # nodeJob.ts reads the job
def test_tabs_started_in_the_same_second_are_two_sessions(env, monkeypatch):
    monkeypatch.setattr(time, "strftime", lambda fmt, *a: "141500")  # every clock reading in one second
    a = tools.agent_start("wulver", "codex", "~/survey")
    b = tools.agent_start("wulver", "codex", "~/survey")
    assert a["name"] != b["name"] and a["name"].startswith("hpchub-codex-123-")
    i, j = (tools.install_tab(env.s, "claude", "Install Claude", "true") for _ in range(2))
    assert i["name"] != j["name"]
    x, y = (tools.ask_start("wulver", "~/survey", "~/survey/.hpc-hub/ask/1", "Why is the loss flat?", ["claude"])
            for _ in range(2))
    assert x["name"] != y["name"] and x["name"].startswith("hpchub-ask-")
