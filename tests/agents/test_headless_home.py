"""Codex, Antigravity and Cursor with nobody watching (Ask all, a schedule, a code ask, a run's watcher), started in
your home folder or in one that holds your programs: Codex reads there and writes its answers only, in a sandbox that is
tried first; the others start in a project folder only. bash runs the lines with stand-ins that keep what they got."""

import importlib.util
import os
import re
import subprocess
import sys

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


LOOKS = r"""#!@python
# Codex's sandbox, by the rules of the profile it is given: the look runs for real, only what can be written is worked
# out here. log/forget: a path whose rule this Codex doesn't keep
import os, subprocess, sys, tomllib
args, log = sys.argv[1:], os.environ["LOG"]
if args[0] != "sandbox":
    open(log + "/codex-run", "w").write("\0".join(args) + "\0"); sys.exit()
at = args.index("--")
[profile] = tomllib.loads(args[args.index("-c") + 1])["permissions"].values()
rules = {}
for path, may in profile["filesystem"].items():
    path = {":root": "/", ":slash_tmp": "/tmp", ":workspace_roots": os.getcwd()}.get(path, path)
    rules[os.path.realpath(path)] = may if isinstance(may, str) else may["."]
if os.path.exists(log + "/forget"):
    del rules[open(log + "/forget").read()]
def writable(path):
    real = os.path.realpath(path)
    over = [r for r in rules if real == r or real.startswith(r.rstrip("/") + "/")]
    return os.path.exists(real) and (real.startswith("/dev/") or rules[max(over, key=len)] == "write")
_, _, look, name, *paths = args[at + 1:]
own = '''[() {
  if test "$1" = -w; then grep -Fxq -e "$2" <<< "$W"; elif test "$1 $2" = "! -w"; then ! grep -Fxq -e "$3" <<< "$W"
  else test "${@:1:$#-1}"; fi; }
'''
env = {**os.environ, "W": "\n".join(p for p in paths if writable(p))}
sys.exit(subprocess.run(["bash", "-c", own + look, name, *paths], env=env).returncode)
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

    def closed(self):
        """The options for a run whose programs are in /tmp: the stand-ins are, where pytest's folders are there."""
        there = str(self.bin.resolve()).startswith(os.path.realpath("/tmp") + "/")
        return [x for name in ("slash_tmp", "tmpdir_env_var")
                for x in ("-c", f"sandbox_workspace_write.exclude_{name}=true")] if there else []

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
                            "-s", "workspace-write", *world.closed(), "-"]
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


@pytest.fixture
def linked(world, tmp_path):
    """A folder of programs that a link leads to: linked(at) puts the link there, and gives what PATH then is."""
    real = tmp_path / "elsewhere" / "venv"
    (real / "bin").mkdir(parents=True)

    def put(at, entry="bin"):
        at.parent.mkdir(parents=True, exist_ok=True)
        at.symlink_to(real)
        return f"{at / entry}:{world.env['PATH']}"
    return put


def test_a_link_further_down_in_the_project_is_kept_with_its_folder(world, linked):
    path = linked(world.project / "envs" / "venv")
    res = world.run(world.project, PATH=path)
    assert res.returncode == 0, res.stderr
    files = world.profile()[1]["filesystem"]
    assert files[f"{world.project}/envs"] == "read" and files[":workspace_roots"] == {".": "write"}
    tried = world.args("codex-sandbox")
    assert {f"{world.project}/envs", str(world.home.parent / "elsewhere/venv/bin")} \
        <= set(tried[tried.index("sh", tried.index("-c", tried.index("--"))):])


@pytest.mark.parametrize("agent", [CODEX, AGY, CURSOR])
def test_a_link_right_in_the_project_stops_the_start_and_is_named(world, linked, agent):
    res = world.run(world.project, agent, PATH=linked(world.project / "venv"))
    assert res.returncode == 1 and f"{world.project}/venv/bin is in your PATH" in res.stderr
    assert not [p for p in world.log.iterdir() if p.name.endswith("-run")]
    if agent is CODEX:  # and what to do about it
        assert f"write {world.home.parent}/elsewhere/venv/bin instead" in res.stderr


def test_a_linked_venv_that_is_not_in_path_changes_nothing(world, linked):
    linked(world.project / "venv")
    for agent in (CODEX, AGY, CURSOR):
        assert world.run(world.project, agent).returncode == 0
    assert "workspace-write" in world.args()


def test_each_link_on_the_way_counts(world, tmp_path):
    """PATH has a link outside the project that leads through one in it."""
    (tmp_path / "far" / "bin").mkdir(parents=True)
    (world.project / "hop").symlink_to("../../../far")
    (tmp_path / "start").symlink_to(world.project / "hop" / "bin")
    res = world.run(world.project, PATH=f"{tmp_path}/start:{world.env['PATH']}")
    assert res.returncode == 1 and f"{world.project}/hop ({tmp_path}/start is in your PATH)" in res.stderr


@pytest.mark.parametrize("where", ["a link in it", "itself"])
def test_a_temporary_folder_that_leads_to_programs_is_not_opened(world, linked, tmp_path, where):
    temp = tmp_path / "temp"
    path = linked(temp / "venv") if where == "a link in it" else f"{temp}:{world.env['PATH']}"
    temp.mkdir(exist_ok=True)
    assert world.run(world.home, TMPDIR=str(temp), PATH=path).returncode == 0
    assert str(temp) not in world.profile()[1]["filesystem"]
    assert (world.log / "tmpdir").read_text() != str(temp)


def test_beside_a_project_the_temporary_folders_are_closed_when_programs_are_there(world, tmp_path):
    temp = tmp_path / "temp"
    (temp / "env" / "bin").mkdir(parents=True)
    env = {"TMPDIR": str(temp), "PATH": f"{temp}/env/bin:{world.env['PATH']}"}
    assert world.run(world.project, **env).returncode == 0
    args = world.args()
    assert "sandbox_workspace_write.exclude_slash_tmp=true" in args and "workspace-write" in args
    assert "sandbox_workspace_write.exclude_tmpdir_env_var=true" in args
    assert (world.log / "tmpdir").read_text() == str(world.out)


def test_the_trial_names_the_entry_of_path_that_is_not_kept(world, linked, tmp_path):
    path = linked(world.project / "envs" / "venv")
    codex = world.bin / "codex"
    codex.write_text(codex.read_text().replace("echo closed", f"echo 'open: {world.project}/envs/venv'"))
    res = world.run(world.project, PATH=path)
    assert res.returncode == 1 and f"{world.project}/envs/venv/bin is in your PATH" in res.stderr
    assert world.args() is None


@pytest.fixture
def looks(world):
    (world.bin / "codex").write_text(LOOKS.replace("@python", sys.executable))
    return world


@pytest.mark.parametrize("case", ["the project", "TMPDIR", "a cache in TMPDIR", "a history that is /dev/null",
                                  "that beside a venv", "a folder in the project"])
def test_a_link_to_a_folder_that_is_open_is_no_reason_to_stop(looks, linked, tmp_path, case):
    """What can be written behind a link says nothing of the link: the folder it lies in does."""
    home, project, temp, path = looks.home, looks.project, tmp_path / "temp", looks.env["PATH"]
    (temp / "u" / "bin").mkdir(parents=True)
    (project / ".venv" / "bin").mkdir(parents=True)
    cwd = home
    if case == "the project":
        (home / "myproj").symlink_to(project)
        cwd, path = project, f"{home}/myproj/.venv/bin:{path}"
    elif case == "TMPDIR":
        (tmp_path / "t").symlink_to(temp)
        path = f"{tmp_path}/t/u/bin:{path}"
    elif case == "a cache in TMPDIR":
        (home / ".cache").symlink_to(temp / "u")
    elif case == "a folder in the project":
        cwd, path = project, linked(project / "envs" / "venv")
    else:
        (home / ".bash_history").symlink_to("/dev/null")
        if case == "that beside a venv":
            cwd, path = project, f"{project}/.venv/bin:{path}"
    res = looks.run(cwd, TMPDIR=str(temp), PATH=path)
    assert res.returncode == 0 and looks.args(), res.stderr
    assert looks.profile()[1]["filesystem"][str(temp)] == "write"


def test_the_look_finds_a_folder_that_is_not_kept(looks, linked):
    path = linked(looks.project / "envs" / "venv")
    (looks.log / "forget").write_text(f"{looks.project}/envs")
    res = looks.run(looks.project, PATH=path)
    assert res.returncode == 1 and looks.args() is None
    assert f"does not keep {looks.project}/envs" in res.stderr and "no reason given" not in res.stderr


@pytest.mark.parametrize("agent", [CODEX, AGY])
def test_an_entry_of_path_that_leads_round_in_a_circle_is_to_go(world, agent):
    (world.project / "a").symlink_to("b")
    (world.project / "b").symlink_to("a")
    res = world.run(world.project, agent, PATH=f"{world.project}/a/bin:{world.env['PATH']}")
    assert res.returncode == 1 and "instead" not in res.stderr
    assert f"{world.project}/a/bin leads nowhere: take it out of your PATH" in res.stderr


@pytest.mark.parametrize("where", ["in the project", "elsewhere"])
def test_a_codex_that_finds_no_program_past_a_circle_in_path_says_which_entry(world, tmp_path, where):
    """Codex's own search for sh ends at links that lead round in a circle, and its last words are a hint for its
    developers."""
    codex, sub = world.bin / "codex", (world.project if where == "in the project" else tmp_path) / "sub"
    codex.write_text(codex.read_text().replace(
        "echo closed", "{ echo 'note: run with `RUST_BACKTRACE=1` to display a backtrace' >&2; exit 101; }"))
    (world.project / ".venv" / "bin").mkdir(parents=True)
    sub.mkdir()
    (sub / "a").symlink_to("b")
    (sub / "b").symlink_to("a")
    path = f"{world.project}/.venv/bin:{world.env['PATH']}"
    res = world.run(world.project, PATH=f"{sub}/a/bin:{path}")
    assert res.returncode == 1 and world.args() is None
    assert f"{sub}/a/bin leads nowhere: take it out of your PATH" in res.stderr
    assert "BACKTRACE" not in res.stderr and "pick a project folder" not in res.stderr
    res = world.run(world.project, PATH=f"{path}:{sub}/a/bin")  # sh is found before it: something else is wrong
    assert res.returncode == 1 and "leads nowhere" not in res.stderr and "BACKTRACE" in res.stderr


def chain(folder, name, to, n=45):
    """A link at folder/name that leads to `to` over n links: more than a computer follows."""
    for i in range(n):
        (folder / (f"{name}{i}" if i else name)).symlink_to(f"{name}{i + 1}" if i < n - 1 else to)


@pytest.mark.parametrize("case, said", [
    ("sh in a circle", "{0}/tools/sh leads nowhere: remove it, or take {0}/tools out of your PATH"),
    ("sh over many links", "{0}/tools/sh goes over too many links: take {0}/tools out of your PATH"),
    ("the folder over many links", "{0}/far goes over too many links: in your PATH, write {0}/tools instead"),
    ("both over some links", "{0}/far goes over too many links: in your PATH, write {0}/tools instead"),
])
def test_a_codex_that_finds_no_program_says_what_to_change_in_path(world, tmp_path, case, said):
    codex, top = world.bin / "codex", tmp_path / "x"
    codex.write_text(codex.read_text().replace("echo closed", "exit 101"))
    (top / "tools").mkdir(parents=True)
    (world.project / ".venv" / "bin").mkdir(parents=True)  # held, so what this Codex keeps is looked at first
    entry = top / ("far" if "far" in said else "tools")
    if case == "sh in a circle":
        (top / "tools" / "sh").symlink_to("sh")
    elif case == "sh over many links":
        chain(top / "tools", "sh", "/bin/sh")
    elif case == "the folder over many links":
        chain(top, "far", "tools")
    else:
        chain(top, "far", "tools", 25)
        chain(top / "tools", "sh", "/bin/sh", 25)
    res = world.run(world.project, PATH=f"{entry}:{world.project}/.venv/bin:{world.env['PATH']}")
    assert res.returncode == 1 and world.args() is None
    assert f"Codex can't find its programs, as {said.format(top)}" in res.stderr


def test_an_agent_without_a_sandbox_is_told_what_to_change(world, linked):
    res = world.run(world.project, AGY, PATH=linked(world.project / "venv"))
    assert f"write {world.home.parent}/elsewhere/venv/bin instead" in res.stderr
    (world.project / "own" / "bin").mkdir(parents=True)
    res = world.run(world.project, AGY, PATH=f"{world.project}/own/bin:{world.env['PATH']}")
    assert res.returncode == 1 and f"Take {world.project}/own/bin out of your PATH" in res.stderr
    assert "pick a project folder" not in res.stderr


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
