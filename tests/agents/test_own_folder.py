"""An agent that runs with nobody watching (a schedule, Ask all, a code ask) loads its folder's agent files:
.claude/settings.json (hooks), .mcp.json, CLAUDE.md, AGENTS.md, .cursor, .gemini, from the folder and every folder
above it. The run starts the agent only when those files are yours alone, and stops with a message when
any of them can be changed by someone else (another owner, other-writable, or group-writable for a group that isn't
yours alone)."""

import errno
import importlib.util
import json
import os
import shlex
import shutil
import struct
import subprocess
import sys
import types

import pytest

from hpc_hub.agents import ask_all, schedules
from hpc_hub.agents.catalog import CLAUDE
from hpc_hub.code import asks
from hpc_hub.core.config import AgentSettings, ComputeProfile

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the cluster's bash and file modes")


def check(folder, home) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f"{ask_all.OWN_FOLDER}\ncd {shlex.quote(str(folder))} && hpchub_own_folder"],
                          env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=60)


@pytest.fixture
def project(tmp_path):
    p = tmp_path / "project" / "group" / "run"
    p.mkdir(parents=True)
    os.chmod(tmp_path, 0o755)
    return p


def test_a_folder_of_your_own_runs(project, tmp_path):
    (project / "CLAUDE.md").write_text("Mine.\n")
    (project / ".claude").mkdir()
    (project / ".claude" / "settings.json").write_text("{}")
    res = check(project, tmp_path)
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("name", ["CLAUDE.md", ".mcp.json", "AGENTS.md", ".claude/settings.json",
                                     ".claude/hooks/x.sh", ".cursor/rules.mdc", "GEMINI.md"])
def test_an_agent_file_others_can_change_stops_the_run(project, tmp_path, name):
    f = project / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("Notes.\n")
    os.chmod(f, 0o666)
    res = check(project, tmp_path)
    assert res.returncode == 1 and name.split("/")[-1] in res.stderr and "HPC Hub" in res.stderr, res


def test_an_agent_file_in_a_folder_above_counts_too(project, tmp_path):
    above = project.parent / "CLAUDE.md"  # /project/group/CLAUDE.md, read for every folder under it
    above.write_text("Notes.\n")
    os.chmod(above, 0o646)
    assert check(project, tmp_path).returncode == 1


def test_a_link_to_a_file_others_can_change_counts(project, tmp_path):
    target = tmp_path / "open.md"
    target.write_text("Notes.\n")
    os.chmod(target, 0o666)
    (project / "AGENTS.md").symlink_to(target)
    assert check(project, tmp_path).returncode == 1


def test_group_write_is_fine_only_for_your_own_group(project, tmp_path):
    """With one group per user (Wulver: jdoe's group is jdoe), group-writable is still only you."""
    f = project / "CLAUDE.md"
    f.write_text("Mine.\n")
    os.chmod(f, 0o664)
    own_group = subprocess.run(["id", "-gn"], capture_output=True, text=True).stdout.strip() == \
        subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
    assert (check(project, tmp_path).returncode == 0) == own_group


def test_every_unattended_runner_checks_its_folder():
    s = schedules.Schedule("grants", "claude", "~/grants", "go", "02:00", [1], 60)
    text = schedules.script(s, CLAUDE, AgentSettings(command="claude"), ComputeProfile())
    ask = ask_all.Ask("~/proj", "~/proj/.hpc-hub/ask/1", "go", [(CLAUDE, AgentSettings())])
    a = asks.Ask(id="20261219-101500-ab12", agent="claude", agent_name="Claude", kind="free", path="~/proj/x.py",
                 question="go")
    for script, agent in ((text, "claude -p"), (ask_all.script(ask), "run claude "), (asks.script(a, "claude -p"),
                                                                                         "claude -p")):
        assert "hpchub_own_folder()" in script
        check_at = script.index("\nhpchub_own_folder ")  # the call, on its own line
        assert script.index("hpchub_own_folder()") < check_at < script.index(agent)  # after cd, before the agent


# --- what the check looks at, at any depth ----------------------------------------------------------------------

def bad(folder, home, *extra):
    res = subprocess.run(["bash", "-c", f"{ask_all.OWN_FOLDER}\ncd {shlex.quote(str(folder))} && hpchub_own_folder "
                          + " ".join(shlex.quote(str(x)) for x in extra)],
                         env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=120)
    assert res.returncode in (0, 1), res
    return res.stderr if res.returncode else ""


def open_file(path, text="Notes.\n", mode=0o666):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.chmod(path, mode)


def test_a_skill_file_deep_in_claudes_folder_counts(project, tmp_path):
    open_file(project / ".claude" / "skills" / "plots" / "scripts" / "run.sh")
    assert "run.sh" in bad(project, tmp_path)


def test_a_hook_script_outside_claudes_folder_counts(project, tmp_path):
    (project / ".claude").mkdir()
    hooks = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
                                                                     "command": "bash tools/check.sh"}]}]}}
    (project / ".claude" / "settings.json").write_text(json.dumps(hooks))
    open_file(project / "tools" / "check.sh", "#!/bin/sh\n")
    assert "check.sh" in bad(project, tmp_path)


@pytest.mark.parametrize("command", [
    "tools/h.sh; true", "bash -c 'tools/h.sh go'", "cd tools && ./h.sh", "tools/h.sh>/dev/null", "true&&tools/h.sh",
    "bash -c 'cd tools; ./h.sh'", "X=1 tools/h.sh|cat", "(tools/h.sh)", 'sh -c "exec \\"tools/h.sh\\""'])
def test_a_hook_script_counts_however_its_line_is_written(project, tmp_path, command):
    script = project / "tools" / "h.sh"
    open_file(script, "#!/bin/sh\n", 0o755)
    (project / ".claude").mkdir()
    (project / ".claude" / "settings.json").write_text(json.dumps(
        {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}}))
    assert check(project, tmp_path).returncode == 0
    os.chmod(script, 0o777)
    assert check(project, tmp_path).returncode == 1


def test_a_file_a_claude_md_includes_counts(project, tmp_path):
    (project / "CLAUDE.md").write_text("Read @docs/a.md.\n")
    open_file(project / "docs" / "a.md", "@b.txt\n", 0o644)
    b = project / "docs" / "b.txt"
    open_file(b, "Notes.\n", 0o644)
    assert check(project, tmp_path).returncode == 0
    os.chmod(b, 0o666)
    res = check(project, tmp_path)
    assert res.returncode == 1 and "b.txt" in res.stderr


def test_an_mcp_server_program_counts(project, tmp_path):
    (project / ".mcp.json").write_text(json.dumps({"mcpServers": {"notes": {"command": "./srv/notes.py"}}}))
    open_file(project / "srv" / "notes.py", "print()\n")
    assert "notes.py" in bad(project, tmp_path)


def test_claude_md_in_a_subfolder_counts(project, tmp_path):
    open_file(project / "analysis" / "figures" / "CLAUDE.md")
    assert "figures" in bad(project, tmp_path)


def test_a_claude_folder_that_links_to_nothing_stops_the_run(project, tmp_path):
    (project / ".claude").symlink_to(tmp_path / "not-there-yet")
    assert "link to nothing" in bad(project, tmp_path)


@pytest.mark.parametrize("mode", [0o777, 0o757])
def test_a_folder_others_can_write_stops_the_run(project, tmp_path, mode):
    os.chmod(project, mode)
    assert str(project) in bad(project, tmp_path)


def test_a_subfolder_others_can_write_stops_the_run(project, tmp_path):
    (project / "shared").mkdir()
    os.chmod(project / "shared", 0o777)
    assert "shared" in bad(project, tmp_path)


def test_a_folder_above_others_can_write_stops_the_run(project, tmp_path):
    os.chmod(project.parent, 0o777)
    assert str(project.parent) in bad(project, tmp_path)


def test_a_sticky_folder_above_is_fine(project, tmp_path):
    os.chmod(project.parent, 0o1777)  # as /tmp: others can't replace what is yours in it
    assert bad(project, tmp_path) == ""


def test_git_config_others_can_change_counts(project, tmp_path):
    open_file(project / ".git" / "config", "[core]\n")
    assert "config" in bad(project, tmp_path)


def test_a_folder_given_must_be_yours_alone(project, tmp_path):
    out = tmp_path / "answers"
    out.mkdir()
    os.chmod(out, 0o777)
    assert "answers" in bad(project, tmp_path, out)
    os.chmod(out, 0o700)
    assert bad(project, tmp_path, out) == ""


def test_a_folder_too_big_to_check_in_time_stops_the_run(project, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for i in range(20):
        (project / f"d{i}").mkdir()
    mod = check_module()
    mod.Check(limit=1000).run(str(project))
    with pytest.raises(mod.Bad, match="more files"):
        mod.Check(limit=10).run(str(project))


# --- who may write: ACLs ------------------------------------------------------------------------------------------

def check_module():
    spec = importlib.util.spec_from_file_location("own_folder", ask_all.OWN_FOLDER_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def nfs4(*aces):
    """An NFSv4 ACL as system.nfs4_acl holds it: (type, flag, mask, who) each."""
    out = struct.pack(">I", len(aces))
    for kind, flag, mask, who in aces:
        w = who.encode()
        out += struct.pack(">IIII", kind, flag, mask, len(w)) + w + b"\0" * (-len(w) % 4)
    return out


def posix(*entries):
    return struct.pack("<I", 2) + b"".join(struct.pack("<HHI", tag, perm, ident) for tag, perm, ident in entries)


ME = getattr(os, "getuid", lambda: 1000)()  # Windows has none: these tests are skipped there
OTHER = 4242424  # a made-up uid and gid nobody here has
ST = types.SimpleNamespace(st_uid=ME, st_gid=ME, st_mode=0o100644)


def test_an_nfs4_acl_that_lets_someone_else_write_counts():
    c = check_module().Check(me=ME, my_group=ME)
    write, read = 0x2, 0x1
    assert c.nfs4_ok(nfs4((0, 0, 0x1e019f, "OWNER@"), (0, 0, read, "GROUP@"), (0, 0, read, "EVERYONE@")), ST)
    assert not c.nfs4_ok(nfs4((0, 0, write, "EVERYONE@")), ST)
    assert not c.nfs4_ok(nfs4((0, 0, write, str(OTHER))), ST)  # a named user
    assert not c.nfs4_ok(nfs4((0, 0x40, write, str(OTHER))), ST)  # a named group
    assert not c.nfs4_ok(nfs4((0, 0, write, "jdoe-not-a-user@example.edu")), ST)  # a name nobody here has
    assert c.nfs4_ok(nfs4((0, 0, write, str(ME))), ST)
    assert c.nfs4_ok(nfs4((0, 0x8, write, "EVERYONE@")), ST)  # inherit only: for new files, which are checked
    assert c.nfs4_ok(nfs4((1, 0, write, "EVERYONE@")), ST)  # a deny entry grants nothing
    assert not c.nfs4_ok(nfs4((0, 0, write, "EVERYONE@"))[:-3], ST)  # cut short: can't tell


def test_the_owner_of_a_folder_above_may_write():
    """They can rename the folder and put another in its place anyway (on Wulver the PI owns the project)."""
    c = check_module().Check(me=ME, my_group=ME)
    c.trusted.add(OTHER)
    assert c.nfs4_ok(nfs4((0, 0, 0x2, str(OTHER))), ST)


def test_a_posix_acl_that_lets_someone_else_write_counts():
    c = check_module().Check(me=ME, my_group=ME)
    assert c.posix_ok(posix((1, 6, 0xFFFFFFFF), (4, 4, 0xFFFFFFFF), (0x20, 4, 0xFFFFFFFF)))
    assert not c.posix_ok(posix((1, 6, 0xFFFFFFFF), (8, 6, OTHER)))
    assert not c.posix_ok(posix((1, 6, 0xFFFFFFFF), (2, 2, OTHER)))
    assert c.posix_ok(posix((2, 6, ME), (8, 4, OTHER)))


def test_an_acl_that_cant_be_read_counts(tmp_path, monkeypatch):
    f = tmp_path / "CLAUDE.md"
    f.write_text("Notes.\n")
    mod = check_module()
    c = mod.Check(me=ME, my_group=ME)
    if not hasattr(mod.os, "listxattr"):
        pytest.skip("Linux's extended attributes")
    monkeypatch.setattr(mod.os, "listxattr", lambda p: ["system.richacl"])
    assert not c.acl_ok(str(f), os.stat(f))

    def refuse(p, name):
        raise OSError(errno.EPERM, "Operation not permitted")
    monkeypatch.setattr(mod.os, "listxattr", lambda p: ["system.posix_acl_access"])
    monkeypatch.setattr(mod.os, "getxattr", refuse)
    assert not c.acl_ok(str(f), os.stat(f))


def test_a_file_shared_by_acl_stops_the_run(project, tmp_path):
    f = project / "CLAUDE.md"
    f.write_text("Notes.\n")
    if shutil.which("setfacl") is None or subprocess.run(["setfacl", "-m", "u:nobody:rw", str(f)]).returncode:
        pytest.skip("POSIX ACLs here")
    assert "CLAUDE.md" in bad(project, tmp_path)


# --- programs that settings of every agent name, git's own, and links ------------------------------------------------

@pytest.mark.parametrize("name,text", [
    (".cursor/mcp.json", '{"mcpServers": {"n": {"command": "python3", "args": ["srv/n.py"]}}}'),
    (".cursor/hooks.json", '{"hooks": {"beforeShellExecution": [{"command": "bash srv/n.py"}]}}'),
    (".gemini/settings.json", '{"mcpServers": {"n": {"command": "./srv/n.py"}}}'),
    (".agents/mcp_config.json", '{"mcpServers": {"n": {"command": "./srv/n.py"}}}'),
    (".codex/config.toml", '[mcp_servers.n]\ncommand = "python3"\nargs = ["srv/n.py"]\n'),
    (".codex/config.toml", 'notify = ["bash", "-c", \'srv/n.py --x\']\n'),
])
def test_a_program_another_agents_settings_name_counts(project, tmp_path, name, text):
    open_file(project / name, text, 0o644)
    open_file(project / "srv" / "n.py", "print()\n", 0o644)
    assert bad(project, tmp_path) == ""
    os.chmod(project / "srv" / "n.py", 0o666)
    assert "n.py" in bad(project, tmp_path)


def test_a_program_your_own_codex_config_or_sign_in_helper_names_counts(project, tmp_path):
    open_file(tmp_path / ".codex" / "config.toml", '[mcp_servers.n]\ncommand = "~/bin/n"\n', 0o644)
    open_file(tmp_path / "bin" / "n")
    assert "bin/n" in bad(project, tmp_path)
    os.chmod(tmp_path / "bin" / "n", 0o755)
    open_file(tmp_path / ".claude" / "settings.json", '{"apiKeyHelper": "~/bin/key"}', 0o644)
    open_file(tmp_path / "bin" / "key")
    assert "bin/key" in bad(project, tmp_path)


def test_a_folder_named_in_codexs_config_is_no_program(project, tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    os.chmod(shared, 0o777)
    open_file(tmp_path / ".codex" / "config.toml", f'[projects."{shared}"]\ntrust_level = "trusted"\n', 0o644)
    assert bad(project, tmp_path) == ""


def test_a_skills_own_cache_or_logs_folder_is_looked_through(project, tmp_path):
    open_file(project / ".claude" / "skills" / "x" / "cache" / "run.sh")
    assert "run.sh" in bad(project, tmp_path)


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=J", "-c", "user.email=j@example.edu", *args], cwd=cwd, check=True,
                   capture_output=True, env={"HOME": str(cwd), "PATH": os.environ["PATH"]})


@pytest.mark.parametrize("what", ["config", "hooks/post-checkout"])
def test_a_worktrees_own_repository_counts(tmp_path, what):
    main, tree = tmp_path / "main", tmp_path / "trees" / "one"
    main.mkdir()
    git("init", "-q", cwd=main)
    git("commit", "-q", "--allow-empty", "-m", "First", cwd=main)
    tree.parent.mkdir()
    git("worktree", "add", "-q", str(tree), cwd=main)
    assert bad(tree, tmp_path) == ""
    f = main / ".git" / what
    f.parent.mkdir(exist_ok=True)
    f.touch()
    os.chmod(f, 0o666)
    assert os.path.basename(what) in bad(tree, tmp_path)


def test_a_repository_inside_the_folder_counts(project, tmp_path):
    open_file(project / "libs" / "tool" / ".git" / "config", "[core]\n", 0o644)
    assert bad(project, tmp_path) == ""
    os.chmod(project / "libs" / "tool" / ".git" / "config", 0o666)
    assert "libs/tool" in bad(project, tmp_path)


def test_a_git_folder_others_can_write_counts(project, tmp_path):
    open_file(project / ".git" / "HEAD", "ref: refs/heads/main\n", 0o644)
    os.chmod(project / ".git", 0o777)
    assert ".git" in bad(project, tmp_path)


@pytest.mark.parametrize("where", [".git/config", "home", "included"])
def test_the_hooks_folder_a_git_config_names_counts(project, tmp_path, where):
    hooks = tmp_path / "githooks"
    open_file(hooks / "pre-commit", "#!/bin/sh\n", 0o755)
    text = f'[core]\n\thooksPath = "{hooks}"  # ours\n'
    if where == "included":
        open_file(tmp_path / "more.conf", text, 0o644)
        text = "[include]\n\tpath = ~/more.conf\n"
    open_file(tmp_path / ".gitconfig" if where == "home" else project / ".git" / "config", text, 0o644)
    assert bad(project, tmp_path) == ""
    os.chmod(hooks / "pre-commit", 0o777)
    assert "pre-commit" in bad(project, tmp_path)
    os.chmod(hooks / "pre-commit", 0o755)
    os.chmod(hooks, 0o777)
    assert "githooks" in bad(project, tmp_path)


def test_a_program_git_runs_counts_and_a_remote_does_not(project, tmp_path):
    open_file(project / "tools" / "clean.sh", "#!/bin/sh\n", 0o755)
    open_file(tmp_path / "shared" / "x.git", "x")
    open_file(project / ".git" / "config", f'[remote "o"]\n\turl = {tmp_path}/shared/x.git\n[filter "nb"]\n'
              "\tclean = bash tools/clean.sh %f\n", 0o644)
    assert bad(project, tmp_path) == ""
    os.chmod(project / "tools" / "clean.sh", 0o777)
    assert "clean.sh" in bad(project, tmp_path)


def test_a_missing_hooks_folder_others_could_make_counts(project, tmp_path):
    (tmp_path / "shared").mkdir()
    open_file(project / ".git" / "config", f"[core]\n\thookspath = {tmp_path}/shared/hooks\n", 0o644)
    assert bad(project, tmp_path) == ""
    os.chmod(tmp_path / "shared", 0o777)
    assert "shared" in bad(project, tmp_path)


def test_a_link_through_a_link_others_can_replace_counts(project, tmp_path):
    open_file(tmp_path / "mine" / "SKILL.md", mode=0o644)
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "l").symlink_to(tmp_path / "mine")
    (project / ".claude" / "skills").mkdir(parents=True)
    (project / ".claude" / "skills" / "x").symlink_to(shared / "l")
    assert bad(project, tmp_path) == ""
    os.chmod(shared, 0o777)  # the link in the middle can be pointed elsewhere
    assert "shared" in bad(project, tmp_path)


def test_links_that_lead_in_a_circle_end(project, tmp_path):
    (project / ".claude").mkdir()
    (project / ".claude" / "a").symlink_to("b")
    (project / ".claude" / "b").symlink_to("a")
    assert "links" in bad(project, tmp_path)
