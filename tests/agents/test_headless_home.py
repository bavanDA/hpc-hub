"""Codex, Antigravity and Cursor with nobody watching (Ask all, a schedule, a code ask, a run's watcher), started in
your home folder or in one that holds your programs: Codex reads there and writes its answers only, in a sandbox that is
tried first; the others start in a project folder only. bash runs the lines with stand-ins that keep what they got."""

import importlib.util
import os
import re
import subprocess

import pytest

from hpc_hub.agents import ask_all
from hpc_hub.agents.catalog import AGY, CODEX, CURSOR
from hpc_hub.core.config import AgentSettings
from tests.helpers import GNU_PATH, on_linux_cluster

tomllib = pytest.importorskip("tomllib")
pytestmark = on_linux_cluster

FAKE = r"""#!/bin/bash
name=$(basename "$0")
for a in "$@"; do printf '%s\0' "$a"; done > "$LOG/$name-$([ "$1" = sandbox ] && echo sandbox || echo run)"
if [ "$1" = sandbox ]; then
  [ -f "$LOG/no-sandbox" ] && { echo "error: unexpected argument '-P' found" >&2; exit 2; }
  [ -f "$LOG/open" ] || echo closed
  exit 0
fi
printf '%s' "$TMPDIR" > "$LOG/tmpdir"
cat > "$LOG/stdin"
"""


class World:
    def __init__(self, tmp_path):
        self.home, self.bin, self.log = tmp_path / "home", tmp_path / "bin", tmp_path / "log"
        self.project, self.out = self.home / "work" / "proj", self.home / ".hpc-hub" / "asks" / "a1"
        for d in (self.home / ".codex", self.project, self.bin, self.log, self.out):
            d.mkdir(parents=True)
        for name in ("codex", "agy", "cursor-agent"):
            (self.bin / name).write_text(FAKE)
            (self.bin / name).chmod(0o755)
        (self.out / "prompt.md").write_text("Why is the loss flat?\n")
        self.env = {"HOME": str(self.home), "OUT": str(self.out), "LOG": str(self.log), "TMPDIR": "/var/tmp",
                    "PATH": os.pathsep.join([str(self.bin), *GNU_PATH, "/usr/bin", "/bin"])}

    def run(self, cwd, agent=CODEX, shell="bash", s=None, **env):
        s = s or AgentSettings(command={AGY: "agy", CURSOR: "cursor-agent"}.get(agent, "codex"))
        return subprocess.run([shell, "-c", ask_all.headless(agent, s, '"$OUT/prompt.md"')], cwd=cwd, timeout=60,
                              env={**self.env, **env}, capture_output=True, text=True)

    def args(self, what="codex-run"):
        file = self.log / what
        return file.read_text().split("\0")[:-1] if file.exists() else None

    def profile(self, what="codex-run"):
        args = self.args(what)
        args = args[:args.index("--")] if "--" in args else args
        given = [args[i + 1] for i, a in enumerate(args) if a == "-c"]
        conf = tomllib.loads("\n".join(x for x in given if "effort" not in x))
        [(name, profile)] = conf["permissions"].items()
        return name, profile, conf


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_a_project_folder_is_as_it_was(world):
    assert world.run(world.project).returncode == 0
    assert world.args() == ["--no-daemon", "exec", "--skip-git-repo-check", "--add-dir", str(world.out),
                            "-s", "workspace-write", "-"]
    assert world.args("codex-sandbox") is None and (world.log / "stdin").read_text() == "Why is the loss flat?\n"
    assert world.run(world.project, AGY).returncode == 0 and world.run(world.project, CURSOR).returncode == 0
    assert "accept-edits" in world.args("agy-run") and "--trust" in world.args("cursor-agent-run")


@pytest.mark.parametrize("shell", ["bash", "sh"])
def test_in_the_home_folder_codex_writes_its_answers_only(world, shell):
    temporary = os.path.realpath("/var/tmp")  # on a Mac /var is a link
    for cwd in (world.home, world.home.parent):
        res = world.run(cwd, shell=shell, s=AgentSettings(command="codex", effort="high"))
        assert res.returncode == 0, res.stderr
        assert "pick a project folder" in res.stderr and str(world.out) in res.stderr
        name, profile, conf = world.profile()
        files = {k: v for k, v in profile["filesystem"].items()  # the stand-ins' folder is in PATH too, in /tmp
                 if not k.startswith(":slash") and not f"{world.bin}/".startswith(k + "/")}
        assert files == {":root": "read", str(world.out): "write", temporary: "write"}
        assert "network" in res.stderr and "MCP servers" in res.stderr and "rules" in res.stderr  # what is off, said
        assert profile["network"] == {"enabled": False} and conf["default_permissions"] == name
        assert conf["approval_policy"] == "never" and not any(conf["features"].values())
        args = world.args()
        assert "--ignore-user-config" in args and "--ignore-rules" in args and "model_reasoning_effort=high" in args
        assert not {"-s", "--sandbox", "--add-dir"} & set(args)
        assert (world.log / "stdin").read_text() == "Why is the loss flat?\n" and args[-1] == "-"
        tried = world.args("codex-sandbox")  # the same profile, before Codex starts
        assert world.profile("codex-sandbox")[:2] == (name, profile) and tried[tried.index("-P") + 1] == name


def test_the_profiles_name_is_new_each_time(world):
    names = []
    for _ in range(2):
        world.run(world.home)
        names.append(world.profile()[0])
    assert names[0] != names[1] and all(re.fullmatch(r"hpchub_[0-9a-f]+", n) for n in names)


@pytest.mark.parametrize("flag", ["no-sandbox", "open"])
def test_a_codex_that_does_not_keep_the_profile_is_not_started(world, flag):
    (world.log / flag).touch()
    res = world.run(world.home)
    assert res.returncode == 1 and world.args() is None
    assert "HPC Hub did not start the agent" in res.stderr and "pick a project folder" in res.stderr


def test_no_codex_on_the_node_is_said(world):
    res = world.run(world.home, s=AgentSettings(command="codex-that-is-not-there"))
    assert res.returncode == 1 and "HPC Hub did not start the agent" in res.stderr


@pytest.mark.parametrize("agent, name", [(AGY, "Antigravity"), (CURSOR, "Cursor")])
def test_the_others_start_in_a_project_folder_only(world, agent, name):
    for cwd in (world.home, world.home.parent, world.bin):
        res = world.run(cwd, agent)
        assert res.returncode == 1 and name in res.stderr and "pick a project folder" in res.stderr
    assert world.args("agy-run") is None and world.args("cursor-agent-run") is None


def test_your_programs_in_a_project_folder_stay_as_they_are(world):
    tools = world.project / "tools" / "bin"
    tools.mkdir(parents=True)
    res = world.run(world.project, PATH=f"{tools}:{world.env['PATH']}")
    assert res.returncode == 0, res.stderr
    files = world.profile()[1]["filesystem"]
    assert files[str(tools.parent)] == "read" and files[":workspace_roots"] == {".": "write"}
    assert files[str(world.out)] == "write"
    world.run(tools, PATH=f"{tools}:{world.env['PATH']}")
    assert ":workspace_roots" not in world.profile()[1]["filesystem"]


@pytest.mark.parametrize("cwd", [".hpc-hub", ".local", ".ssh", ".config", ".config/systemd/user", ".codex/rules"])
def test_a_folder_of_settings_counts_as_the_home_folder(world, cwd):
    (world.home / cwd).mkdir(parents=True, exist_ok=True)
    assert world.run(world.home / cwd).returncode == 0
    assert ":workspace_roots" not in world.profile()[1]["filesystem"]
    assert world.run(world.home / cwd, AGY).returncode == 1


def test_a_home_that_is_a_link(world, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(world.home)
    out = link / ".hpc-hub" / "asks" / "a1"
    assert world.run(link, HOME=str(link), OUT=str(out)).returncode == 0
    files = world.profile()[1]["filesystem"]
    assert files[str(world.out)] == files[str(out)] == "write" and ":workspace_roots" not in files


def test_without_an_answers_folder_nothing_but_temporary_files(world):
    line = ask_all.headless(CODEX, AgentSettings(command="codex"), '"$DIR/prompt.md"')
    env = {**world.env, "DIR": str(world.out)}
    del env["OUT"]
    assert subprocess.run(["bash", "-c", line], cwd=world.home, env=env, timeout=60).returncode == 0
    files = world.profile()[1]["filesystem"]
    assert {k for k, v in files.items() if v == "write"} <= {":slash_tmp", os.path.realpath("/var/tmp")}


@pytest.mark.parametrize("agent", [CODEX, AGY])
def test_in_hpc_hubs_own_folder_only_the_agents_part_is_a_project(world, agent):
    """The backup scan's agent works in its own folder there; anything else there counts as the home folder."""
    own = world.out / "agent"
    (own / "context").mkdir(parents=True)
    (world.out / "other").mkdir()
    prompt = own / "prompt.md"
    prompt.write_text("Why?\n")
    for cwd, open_ in ((own / "context", True), (own, True), (world.out, False), (world.out / "other", False)):
        for f in world.log.iterdir():
            f.unlink()
        res = world.run(cwd, agent, OUT=str(own))
        if agent is AGY:
            assert (res.returncode == 0) == open_, (cwd, res.stderr)
        elif open_:
            assert "workspace-write" in world.args(), cwd
        else:
            assert ":workspace_roots" not in world.profile()[1]["filesystem"], cwd


@pytest.mark.parametrize("name", ["a[b]", "a*b", "a?b"])
def test_a_folder_whose_name_codex_reads_as_a_pattern_is_said(world, name):
    out = world.home / ".hpc-hub" / name
    out.mkdir()
    (out / "prompt.md").write_text("Why?\n")
    res = world.run(world.home, OUT=str(out))
    assert res.returncode == 1 and world.args() is None and "pattern" in res.stderr and name in res.stderr


def test_a_temporary_folder_in_the_home_folder_is_not_used(world):
    (world.home / "tmp").mkdir()
    assert world.run(world.home, TMPDIR=str(world.home / "tmp")).returncode == 0
    assert str(world.home / "tmp") not in world.profile()[1]["filesystem"]
    assert (world.log / "tmpdir").read_text() != str(world.home / "tmp")


def test_your_programs_in_the_temporary_folder_stay_as_they_are(world, tmp_path):
    temp = tmp_path / "temp"
    (temp / "env" / "bin").mkdir(parents=True)
    env = {"TMPDIR": str(temp), "PATH": f"{temp}/env/bin:{world.env['PATH']}"}
    assert world.run(world.home, **env).returncode == 0
    files = world.profile()[1]["filesystem"]
    assert files[str(temp)] == "write" and files[f"{temp}/env"] == "read"


@pytest.mark.parametrize("cwd, open_", [("home", True), ("disk/tmp", False), ("disk", False)])
def test_a_tmp_that_is_a_link_is_looked_at_where_it_leads(world, tmp_path, monkeypatch, cwd, open_):
    """/tmp is a link on a Mac, and on a cluster that has it on another disk: your programs there stay as they are,
    and where it leads into a folder that is held it isn't opened."""
    tools = tmp_path / "disk" / "tmp" / "env" / "bin"
    (tmp_path / "temp").mkdir()
    tools.mkdir(parents=True)
    spec = importlib.util.spec_from_file_location("headless", ask_all.HEADLESS_FILE)
    headless = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(headless)
    real, started = os.path.realpath, []
    monkeypatch.setattr(os.path, "realpath", lambda p, **kw: str(tools.parents[1]) if p == "/tmp" else real(p, **kw))
    monkeypatch.setattr(os, "execvp", lambda program, args: started.append(args))
    for name, value in {**world.env, "TMPDIR": str(tmp_path / "temp"),
                        "PATH": f"{tools}:{world.env['PATH']}"}.items():
        monkeypatch.setenv(name, value)
    if not open_:
        monkeypatch.setenv("HOME", str(tmp_path / cwd))
    headless.codex(str(tmp_path / cwd), "codex", ["-"])
    [args] = started
    [profile] = tomllib.loads(next(a for a in args if a.startswith("permissions.")))["permissions"].values()
    files = profile["filesystem"]
    assert not [p for p in files if ".." in p] and (":slash_tmp" in files) == open_
    if open_:
        assert files[str(tools.parent)] == "read"


@pytest.mark.parametrize("command", ["codex -s danger-full-access", "codex --add-dir / --yolo", "env X=1 codex"])
def test_only_the_program_of_your_command_is_used_there(world, command):
    assert world.run(world.home, s=AgentSettings(command=command)).returncode == 0
    assert not {"-s", "--add-dir", "--yolo", "danger-full-access", "X=1"} & set(world.args())


def test_your_model_counts_there_and_a_provider_of_your_own_stops_the_run(world):
    file = world.home / ".codex" / "config.toml"
    file.write_text('model = "gpt-5.5"  # mine\nsandbox_mode = "danger-full-access"\n[projects."/x"]\nmodel = "no"\n')
    assert world.run(world.home).returncode == 0
    conf = world.profile()[2]
    assert conf["model"] == "gpt-5.5" and "sandbox_mode" not in conf
    (world.log / "codex-run").write_text("")
    file.write_text('model_provider = "azure"\n[model_providers.azure]\nbase_url = "https://x.example.edu"\n')
    res = world.run(world.home)
    assert res.returncode == 1 and "model_provider" in res.stderr and world.args() == []
