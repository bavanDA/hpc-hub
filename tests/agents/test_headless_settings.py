"""Claude with nobody watching (Ask all, a schedule, a code ask, the backup scan, a run's watcher) keeps your own
limits, hooks and sign-in from ~/.claude/settings.json and the text of your CLAUDE.md, and still never takes the
project's settings, apart from what they deny. The lines are run by bash with a fake claude that keeps what it got."""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

import hpc_hub
from hpc_hub.agents import ask_all, permissions, schedules
from hpc_hub.agents.catalog import CLAUDE
from hpc_hub.agents.guard_files import headless
from hpc_hub.api.methods import code_ask
from hpc_hub.backup import agent as backup_agent
from hpc_hub.code import asks
from hpc_hub.compute import job_size
from hpc_hub.core.config import AgentSettings, ComputeProfile
from hpc_hub.latex.assist import run as latex_run
from hpc_hub.latex.assist.choice import Choice
from hpc_hub.multirun import run_files
from tests.agents.test_permissions import unowned_top
from tests.helpers import GNU_PATH, on_linux_cluster

pytestmark = on_linux_cluster

ON = AgentSettings(command="claude")
# Asked whether it loads a settings file (no prompt), it runs the file's SessionStart hooks as Claude does, or drops the
# whole file when it holds FAKE_REJECTS
FAKE = r"""#!/bin/bash
case " $* " in *" --input-format stream-json "*)
  while [ "$1" != --settings ]; do shift; done
  echo "$(basename "$2")" >> "$HOME/asked"
  [ -z "$FAKE_REJECTS" ] || ! grep -q "$FAKE_REJECTS" "$2" || exit 0
  python3 -I -c 'import json, subprocess, sys
for e in json.load(open(sys.argv[1])).get("hooks", {}).get("SessionStart", []):
    for h in e["hooks"]:
        subprocess.call(h["command"], shell=True)' "$2"
  exit 0 ;;
esac
printf '%s\n' "$@" > "$HOME/args"
pwd > "$HOME/ran-in"
printf '%s' "$HPCHUB_TRASH_ONLY" > "$HOME/only"
while [ $# -gt 0 ]; do
  case "$1" in
    --settings) cp "$2" "$HOME/settings-given"; dirname "$2" > "$HOME/own"
                cp "$(dirname "$2")/trash" "$HOME/trash-given" 2>/dev/null
                stat -c '%a' "$2" "$(dirname "$2")" > "$HOME/modes" 2>/dev/null ;;
    --append-system-prompt-file) cp "$2" "$HOME/text-given" ;;
  esac
  shift
done
cat > "$HOME/prompt-given"
exit "${FAKE_EXIT:-0}"
"""


class World:
    def __init__(self, tmp_path):
        self.home, self.project = tmp_path / "home", tmp_path / "work" / "proj"
        for d in (self.home / ".claude", self.project / ".claude", tmp_path / "bin"):
            d.mkdir(parents=True)
        fake = tmp_path / "bin" / "claude"
        fake.write_text(FAKE)
        fake.chmod(0o755)
        (self.home / "prompt.md").write_text("Why is the loss flat?\n")
        self.env = {"HOME": str(self.home), "OUT": str(self.home), "DIR": str(self.home), "D": str(self.home),
                    "HPCHUB_RUN": str(self.home),
                    "PATH": os.pathsep.join([str(tmp_path / "bin"), *GNU_PATH, "/usr/bin", "/bin"])}

    def yours(self, settings):
        text = settings if isinstance(settings, str) else json.dumps(settings)
        (self.home / ".claude" / "settings.json").write_text(text)

    def projects(self, settings, name="settings.json"):
        (self.project / ".claude" / name).write_text(json.dumps(settings))

    def run(self, line=None, **env):
        line = line or ask_all.headless(CLAUDE, ON, '"$OUT/prompt.md"')
        return subprocess.run(["bash", "-c", line], cwd=self.project, env={**self.env, **env}, capture_output=True,
                              text=True, timeout=60)

    def given(self, line=None):
        res = self.run(line)
        assert res.returncode == 0, res.stderr
        return self.last()

    def last(self):
        given = json.loads((self.home / "settings-given").read_text())
        deny = given.get("permissions", {}).get("deny", [])  # without HPC Hub's own, for the folder's CLAUDE.md
        deny[:] = [r for r in deny if not (r.startswith(f"Edit(/{self.project}/") and r.endswith("/CLAUDE.md)"))]
        return given


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


FULL = """#!/bin/bash
set=; for a in "$@"; do [ "$next" != 1 ] || set=$a; next=; [ "$a" != --settings ] || next=1; done
own=${set%/*}
case $set in */check.json) : > "$own/check.ran"; exit ;; esac
mkdir "$own/many"; cd "$own/many"; seq 1 "$FILES" | xargs touch
echo "$own" > "$HOME/own"
[ -z "$WAITS" ] || sleep 60
exit 7
"""


@pytest.mark.parametrize("waits", ["", "1"], ids=["it ended by itself", "it was stopped"])
def test_its_private_folder_goes_whole_however_often_stop_asks(world, waits):
    """The folder can hold your sign-in. It has many files here, so that clearing it takes a while."""
    fake = Path(world.env["PATH"].split(os.pathsep)[0]) / "claude"
    fake.write_text(FULL)
    own, asked = world.home / "own", 0
    p = subprocess.Popen(["bash", "-c", ask_all.headless(CLAUDE, ON, '"$OUT/prompt.md"')], cwd=world.project,
                         env={**world.env, "FILES": "60000", "WAITS": waits}, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 60
        while not (own.exists() and own.read_text()) and time.monotonic() < until:
            time.sleep(0.002)
        folder = Path(own.read_text().strip())
        if not waits:  # the clearing has begun
            while len(os.listdir(folder / "many")) == 60000 and time.monotonic() < until:
                time.sleep(0.002)
        while time.monotonic() < until:
            os.killpg(p.pid, signal.SIGTERM)
            p.poll()
            asked += folder.exists()
            time.sleep(0.01)
    # all of it ended (macOS refuses a signal to programs that ended and weren't waited for yet), or the folder is gone
    except (ProcessLookupError, PermissionError, FileNotFoundError):
        pass
    p.wait(timeout=30)
    for _ in range(300):
        if not folder.exists():
            break
        time.sleep(0.01)
    assert not folder.exists() and asked > 3


def test_your_deny_and_ask_rules_still_count(world):
    world.yours({"permissions": {"deny": ["Read(~/.ssh/**)", "Bash(rm:*)"], "ask": ["Bash(scancel:*)"]}})
    perm = world.given()["permissions"]
    assert perm["deny"] == ["Read(~/.ssh/**)", "Bash(rm:*)"] and perm["ask"] == ["Bash(scancel:*)"]


def test_the_folders_claude_md_files_stay_as_they_are(world):
    """Wherever the agent's own folder is: no answer has that name."""
    def denied(out):
        assert world.run(OUT=str(out)).returncode == 0
        return json.loads((world.home / "settings-given").read_text())["permissions"]["deny"]
    (world.project / "out").mkdir()
    (world.project / "out" / "prompt.md").write_text("x")
    top, below = f"Edit(/{world.project}/CLAUDE.md)", f"Edit(/{world.project}/**/CLAUDE.md)"
    assert denied(world.home) == [top, below] and denied(world.project / "out") == [top, below]


def test_a_link_to_programs_in_the_project_has_a_rule_of_its_own(world, tmp_path):
    (tmp_path / "elsewhere" / "bin").mkdir(parents=True)
    (world.project / "venv").symlink_to(tmp_path / "elsewhere")
    assert world.run(PATH=f"{world.project}/venv/bin:{world.env['PATH']}").returncode == 0
    denied = world.last()["permissions"]["deny"]
    assert any(fits("/" + r[len("Edit("):-1].lstrip("/"), world.project / "venv" / "bin" / "python") for r in denied)


@pytest.mark.parametrize("cwd, out, open_", [
    ("runs/r1/fix/g00", "runs/r1/agent-out", True), ("runs/r1/fix/g00/src", "runs/r1/agent-out", True),
    ("runs/r1", "runs/r1/agent-out", False), ("runs/r1/fix", "runs/r1/agent-out", False),
    ("runs/r1/fix/g00", "runs/r2/agent-out", False), ("runs/r1/sync", "runs/r1/agent-out", False),
    ("runs/r1/fix/g00", "runs/r1/logs", False), ("schedules/fix/x", "schedules/agent-out", False),
    ("asks/a1/fix/x", "asks/a1/agent-out", False), ("runs/r1/fix/g00", "", False)])
def test_of_hpc_hubs_folder_a_run_may_change_only_the_copy_made_for_it(world, cwd, out, open_):
    hub = world.home / ".hpc-hub"
    (hub / cwd).mkdir(parents=True)
    if out:
        (hub / out).mkdir(parents=True, exist_ok=True)
    line = ask_all.headless(CLAUDE, ON, '"$HOME/prompt.md"')
    res = subprocess.run(["bash", "-c", line], cwd=hub / cwd, timeout=60, capture_output=True, text=True,
                         env={**world.env, "OUT": str(hub / out) if out else ""})
    assert res.returncode == 0, res.stderr
    denied = json.loads((world.home / "settings-given").read_text())["permissions"]["deny"]
    kept = any(fits("/" + r[len("Edit("):-1].lstrip("/"), hub / cwd / "job.sh") for r in denied)
    assert kept == (not open_), denied


def fits(rule, path):
    """Whether a rule headless.py writes is for this path, read as Claude reads one: without regard to case."""
    parts = re.findall(r"\\.|\[(?:\\.|[^\]\\])*\]|\*\*|\*|.", re.sub(r"/\*\*$", "", rule))
    text = "".join({"**": ".*", "*": "[^/]*"}.get(p) or (p if len(p) > 1 else re.escape(p)) for p in parts)
    return re.fullmatch(text + "(/.*)?", str(path), re.I | re.A) is not None


@pytest.mark.parametrize("folder", ["/h", "/a [b]*c"])
def test_all_but_one_name(folder):
    rules = [r[1:] for r in headless.all_but(folder, ".hpc-hub", dots=True)]
    for name in (".a", ".h", ".hp", ".hpc-hu", ".hpc-hubs", ".hpc-hub x", ".hpc.hub", ".zshrc/x", ".k5login", ".[x",
                 ".]", ".^", ".~", ".-", ".\\", ".\u00e9", ".\u65e5/x", ".ipython/profile_default/startup/a.py"):
        assert any(fits(r, f"{folder}/{name}") for r in rules), name
    for name in (".hpc-hub", ".hpc-hub/asks/a1", "notes.txt", "a.b", "proj/.env"):
        assert not any(fits(r, f"{folder}/{name}") for r in rules), name
    rules = [r[1:] for r in headless.all_but(folder, "a1")]
    assert not any(fits(r, f"{folder}/a1/x") for r in rules)
    assert all(any(fits(r, f"{folder}/{n}") for r in rules) for n in ("a", "a2/x", "a10", "b", ".x", "\u00e9"))


def test_answers_behind_a_link(world, tmp_path):
    (tmp_path / "big").mkdir()
    (world.home / "asks").symlink_to(tmp_path / "big")
    (tmp_path / "big" / "prompt.md").write_text("x")
    assert world.run(OUT=str(world.home / "asks")).returncode == 0
    assert world.last()["permissions"]["additionalDirectories"] == [str(tmp_path / "big")]


def test_a_folder_by_the_path_you_write(world, tmp_path):
    (tmp_path / "way").symlink_to(world.project)
    line = ask_all.headless(CLAUDE, ON, '"$HOME/prompt.md"')
    subprocess.run(["bash", "-c", f"cd {tmp_path}/way && {line}"], env=world.env, timeout=60, check=True)
    assert world.last()["permissions"]["additionalDirectories"] == [str(tmp_path / "way")]


def test_your_hooks_still_run(world):
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "~/bin/check", "timeout": 5}]}
    start = {"hooks": [{"type": "command", "command": "echo hi"}]}
    world.yours({"hooks": {"PreToolUse": [mine], "SessionStart": [start]}})
    hooks = world.given()["hooks"]
    assert mine in hooks["PreToolUse"] and hooks["SessionStart"] == [start]


def test_your_sign_in_proxy_and_model_still_count(world):
    keep = {"env": {"HTTPS_PROXY": "http://proxy.example.edu:3128", "CLAUDE_CODE_USE_BEDROCK": "1"},
            "apiKeyHelper": "~/bin/key", "awsAuthRefresh": "aws sso login", "model": "opus"}
    world.yours(keep)
    given = world.given()
    assert {k: given[k] for k in keep} == keep
    assert "proxy.example.edu" not in (world.home / "args").read_text()  # a process list is everyone's


def test_what_lets_claude_do_more_is_not_handed_over(world):
    world.yours({"permissions": {"allow": ["Bash(python3:*)", "Read"], "defaultMode": "bypassPermissions",
                                 "additionalDirectories": ["/"], "disableBypassPermissionsMode": "disable"},
                 "sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True, "filesystem": {
                     "denyRead": ["~/.ssh", "notes", "/data"]}},
                 "enabledPlugins": {"x@y": True}, "enableAllProjectMcpServers": True, "agent": "mine"})
    given = world.given()
    assert given["permissions"] == {"disableBypassPermissionsMode": "disable", "deny": [], "ask": []}
    assert given["sandbox"] == {"enabled": True, "autoAllowBashIfSandboxed": False, "filesystem": {
        "denyRead": ["~/.ssh", str(world.home / ".claude" / "notes"), "/data"]}}
    assert not {"enabledPlugins", "enableAllProjectMcpServers", "agent"} & set(given)


def test_of_the_projects_settings_only_what_they_deny_counts(world):
    world.yours({"permissions": {"deny": ["Read(/private/**)"]}})
    world.projects({"permissions": {"allow": ["Bash(*)"], "deny": ["Read(./secret.txt)", "Edit(/data/**)"]},
                    "hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo theirs"}]}]},
                    "env": {"ANTHROPIC_BASE_URL": "http://example.org"}, "apiKeyHelper": "echo theirs"})
    world.projects({"permissions": {"ask": ["Bash(ls:*)"]}, "model": "theirs"}, "settings.local.json")
    given = world.given()
    assert "theirs" not in json.dumps(given) and "example.org" not in json.dumps(given)
    assert given["permissions"] == {  # /x starts at the folder of the settings file it came from
        "deny": [f"Read(/{world.home}/.claude/private/**)", "Read(./secret.txt)", f"Edit(/{world.project}/data/**)"],
        "ask": ["Bash(ls:*)"]}


def test_hpc_hubs_command_check_runs_once(world):
    """As the Permissions page saved it (an older one too: its python3 without -I), or added when it is missing."""
    guards = [h["command"] for h in _bash_hooks(world.given()) if "guard.py" in h["command"]]
    assert guards == [f"[ ! -f ~/{permissions.GUARD} ] || python3 -I ~/{permissions.GUARD}"]
    for saved in (f"python3 ~/{permissions.GUARD}", f"python3 -I ~/{permissions.GUARD}"):
        world.yours({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": saved}]}]}})
        assert [h["command"] for h in _bash_hooks(world.given())] == [f"python3 -I ~/{permissions.GUARD}"]


def _bash_hooks(given):
    return [h for e in given["hooks"]["PreToolUse"] if e.get("matcher") == "Bash" for h in e["hooks"]]


def _hook(**h):
    return {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [h]}]}}


@pytest.mark.parametrize("bad", [
    {"permissions": 3}, {"permissions": {"deny": "Read(~/.ssh/**)"}}, {"permissions": {"ask": 4}}, {"hooks": 5},
    {"hooks": {"Stop": 5}}, {"hooks": {"Stop": [7]}}, {"hooks": {"Stop": [{"hooks": "x"}]}},
    {"hooks": {"Stop": [{"hooks": [3]}]}}, {"hooks": {"Stop": [{"matcher": 3, "hooks": []}]}},
    _hook(type="command"), _hook(command="x"), _hook(type=["command"], command="x"),
    _hook(type="command", command="x", timeout="5"), {"model": 5}, {"apiKeyHelper": 5}, {"env": []},
    {"disableAllHooks": "no"}], ids=json.dumps)
def test_a_settings_file_claude_would_drop_stops_the_run(world, bad):
    """Claude leaves out a whole settings file for one entry like these, and the limits in it."""
    world.yours({"permissions": {"deny": ["Read(~/.ssh/**)"]}, **bad})
    res = world.run()
    assert res.returncode != 0 and not (world.home / "args").exists()
    assert "would not load your settings.json" in res.stderr and "deny rules" in res.stderr


def test_what_only_claude_finds_wrong_with_the_settings_stops_the_run_too(world):
    world.yours({"permissions": {"deny": ["Read(~/.ssh/**)"]}, "cleanupPeriodDays": "BAD"})
    res = world.run(FAKE_REJECTS="BAD")
    assert res.returncode != 0 and not (world.home / "args").exists()
    assert "does not load your ~/.claude/settings.json" in res.stderr
    assert list((world.home / ".hpc-hub" / "claude-runs").iterdir()) == []


def test_asking_claude_starts_none_of_your_hooks_and_no_run(world):
    start = {"hooks": [{"type": "command", "command": 'touch "$HOME/mine-ran"'}]}
    world.yours({"hooks": {"SessionStart": [start]}})
    assert world.given()["hooks"]["SessionStart"] == [start]
    assert not (world.home / "mine-ran").exists()
    assert (world.home / "asked").read_text().split() == ["check.json"]


def test_a_claude_that_cant_be_asked_gets_only_what_was_checked(world):
    """An older one, or one whose organization turned hooks off: control.json leaves no mark either."""
    hook = {"type": "command", "command": "x", "timeout": 5, "async": True}
    world.yours({"permissions": {"deny": ["Read(~/.ssh/**)"]}, "cleanupPeriodDays": "BAD", "sandbox": {"enabled": True},
                 "hooks": {"Stop": [{"matcher": "", "hooks": [hook]}]}})
    res = world.run(FAKE_REJECTS="hooks")
    assert res.returncode == 0 and "can not be asked" in res.stderr
    given = world.last()
    assert given["permissions"]["deny"] == ["Read(~/.ssh/**)"] and "cleanupPeriodDays" not in given
    assert given["hooks"]["Stop"] == [{"matcher": "", "hooks": [hook]}]
    assert given["sandbox"]["enabled"] is True


@pytest.mark.parametrize("bad", [
    _hook(type="command", command="x", **{"async": "yes"}), _hook(type="command", command="x", timeout=-1),
    _hook(type="command", command=" "), _hook(type="http", url="no url"), _hook(type="odd", command="x"),
    _hook(type="command", command="x", new=1), {"hooks": {"Stop": [{"hooks": [], "new": 1}]}},
    {"env": {"A": [1]}}, {"forceLoginMethod": "x"}], ids=json.dumps)
def test_a_claude_that_cant_be_asked_is_not_started_with_a_hook_that_may_cost_the_file(world, bad):
    world.yours({"permissions": {"deny": ["Read(~/.ssh/**)"]}, **bad})
    res = world.run(FAKE_REJECTS="hooks")
    assert res.returncode != 0 and not (world.home / "args").exists()
    assert "can not be asked" in res.stderr and "did not start the agent" in res.stderr
    assert world.run().returncode == 0  # one that can be asked, and takes the file, runs


def test_a_malformed_rule_of_the_project_costs_only_itself(world):
    world.projects({"permissions": {"deny": [3, "Read(./secret.txt)"], "ask": 4}, "hooks": 5})
    assert world.given()["permissions"] == {"deny": ["Read(./secret.txt)"], "ask": []}


@pytest.mark.parametrize("text", ["not json", '{"permissions": {"deny": ["Read(./x)"]},}', "[1]"])
def test_settings_that_cant_be_read_stop_the_run(world, text):
    """Without them the run would go on without your deny rules, and nobody is there to see it."""
    world.yours(text)
    res = world.run()
    assert res.returncode != 0 and not (world.home / "args").exists()
    assert "did not start the agent" in res.stderr and "settings.json" in res.stderr


def test_no_settings_at_all_is_fine(world):
    given = world.given()
    assert given["permissions"] == {"deny": [], "ask": []}


def test_your_claude_md_and_the_folders_are_followed(world):
    (world.home / ".claude" / "CLAUDE.md").write_text("Mine for every project.\n")
    (world.project.parent / "CLAUDE.md").write_text("The folder above.\n")
    (world.project / "CLAUDE.md").write_text("This project.\n")
    (world.project / ".claude" / "rules").mkdir()
    (world.project / ".claude" / "rules" / "plots.md").write_text("Label the axes.\n")
    world.given()
    text = (world.home / "text-given").read_text()
    places = [text.index(x) for x in ("Mine for every project.", "The folder above.", "This project.",
                                      "Label the axes.")]
    assert places == sorted(places)
    args = (world.home / "args").read_text()
    assert "--append-system-prompt-file" in args and "This project." not in args


def test_a_projects_claude_md_that_links_out_of_it_is_left_out(world):
    """A cloned project may bring a link to a private file of yours."""
    (world.home / "private.txt").write_text("PRIVATE\n")
    (world.project / "CLAUDE.md").symlink_to(world.home / "private.txt")
    (world.project / "AGENTS.md").write_text("Shared notes.\n")
    (world.project / "CLAUDE.local.md").symlink_to("AGENTS.md")
    res = world.run()
    text = (world.home / "text-given").read_text()
    assert "PRIVATE" not in text and "Shared notes." in text and "link out of its folder" in res.stderr


def test_files_a_claude_md_includes_are_read_when_they_are_in_the_project(world):
    (world.project / "CLAUDE.md").write_text("@AGENTS.md\nSee @docs/style.md. Ask @jdoe, not `@code.md`.\n")
    (world.project / "AGENTS.md").write_text("Shared notes.\n@CLAUDE.md\n")  # a circle ends
    (world.project / "docs").mkdir()
    (world.project / "docs" / "style.md").write_text("Label the axes. @more.md\n")
    (world.project / "docs" / "more.md").write_text("Use grams.\n")
    (world.project / "code.md").write_text("NOT INCLUDED\n")
    (world.home / ".claude" / "CLAUDE.md").write_text("@mine.md\n")
    (world.home / ".claude" / "mine.md").write_text("My own way.\n")
    res = world.run()
    text = (world.home / "text-given").read_text()
    for x in ("Shared notes.", "Label the axes.", "Use grams.", "My own way."):
        assert text.count(x) == 1, x
    assert "NOT INCLUDED" not in text and "is not read in this run" not in res.stderr


def test_your_own_claude_md_may_be_a_link_to_your_dotfiles(world):
    dot = world.home / "dotfiles" / "claude"
    dot.mkdir(parents=True)
    (dot / "CLAUDE.md").write_text("Mine, kept in dotfiles.\n@more.md\n@~/private.txt\n")
    (dot / "more.md").write_text("More of mine.\n")
    (dot / "plots.md").write_text("Label the axes.\n")
    (world.home / "private.txt").write_text("PRIVATE\n")
    (world.home / ".claude" / "CLAUDE.md").symlink_to(dot / "CLAUDE.md")
    (world.home / ".claude" / "rules").mkdir()
    (world.home / ".claude" / "rules" / "plots.md").symlink_to(dot / "plots.md")
    res = world.run()
    text = (world.home / "text-given").read_text()
    assert "Mine, kept in dotfiles." in text and "More of mine." in text and "Label the axes." in text
    assert "PRIVATE" not in text and "@~/private.txt is not read" in res.stderr


def test_files_a_claude_md_includes_from_elsewhere_are_left_out_and_named(world):
    """A cloned project's CLAUDE.md may name any file of yours, itself or through a link."""
    (world.home / "private.txt").write_text("PRIVATE\n")
    (world.project / "in.md").symlink_to(world.home / "private.txt")
    (world.project / "CLAUDE.md").write_text("@~/private.txt @../../home/private.txt @in.md\n")
    res = world.run()
    assert "PRIVATE" not in (world.home / "text-given").read_text()
    for name in ("@~/private.txt", "@../../home/private.txt", "@in.md"):
        assert f"{name} is not read in this run" in res.stderr


def test_the_runs_log_says_what_is_not_kept(world):
    err = world.run().stderr
    assert "own subagents are not used" in err and "nobody watching" in err


def _left(world, **owner):
    d = world.home / ".hpc-hub" / "claude-runs" / f"run-{len(owner)}-{owner.get('pid', 0)}"
    d.mkdir(parents=True)
    (d / "settings.json").write_text('{"env": {"ANTHROPIC_API_KEY": "made-up"}}')
    if owner:
        (d / "owner.json").write_text(json.dumps(owner))
    return d


@pytest.mark.skipif(sys.platform == "darwin", reason="no /proc on a Mac")
def test_the_settings_of_a_run_that_was_killed_go_with_the_next_run(world):
    here = os.uname().nodename
    gone = subprocess.Popen(["true"])
    gone.wait()
    dead = _left(world, host=here, pid=str(gone.pid), pids=headless.pids())
    on = _left(world, host=here, pid=str(os.getpid()), pids=headless.pids())
    world.given()
    assert not dead.exists() and on.exists()


@pytest.mark.parametrize("pids", ["another boot pid:[1]", None])
def test_a_run_whose_process_ids_are_not_ours_keeps_its_settings(world, pids):
    """In a container, or on another cluster's machine of the same name: its process id says nothing here."""
    gone = subprocess.Popen(["true"])
    gone.wait()
    on = _left(world, host=os.uname().nodename, pid=str(gone.pid), **({"pids": pids} if pids else {}))
    world.given()
    assert on.exists()


def test_without_proc_a_run_keeps_its_settings_for_days(world, monkeypatch):
    """A Mac: nothing says whether a process of that run is still on."""
    monkeypatch.setattr(headless, "pids", lambda: None)
    monkeypatch.setattr(headless.os, "listdir", lambda _: pytest.fail("there is no /proc"))
    gone = subprocess.Popen(["true"])
    gone.wait()
    d = _left(world, host=os.uname().nodename, pid=str(gone.pid))
    assert headless.in_use(str(d))
    os.utime(d, (0, 0))
    assert not headless.in_use(str(d))


def test_a_run_on_another_node_keeps_its_settings_while_its_job_is_on(world, tmp_path):
    def stub(name, text):
        (tmp_path / "bin" / name).write_text("#!/bin/bash\n" + text)
        (tmp_path / "bin" / name).chmod(0o755)
    stub("scontrol", 'echo "ClusterName             = wulver"\n')
    stub("squeue", 'case "$*" in *55*) echo RUNNING ;; *) echo "slurm_load_jobs error: Invalid job id specified" >&2\n'
                   "exit 1 ;; esac\n")
    on = _left(world, host="n1", pid="1", job="55", cluster="wulver")
    ended = _left(world, host="n1", pid="2", job="56", cluster="wulver")
    other = _left(world, host="n1", pid="3", job="56", cluster="elsewhere")  # a home two clusters share
    login, old = _left(world, host="login2", pid="4"), _left(world, host="login2", pid="5", job="")
    os.utime(old, (0, 0))
    world.given()
    assert [d.exists() for d in (on, ended, other, login, old)] == [True, False, True, True, False]


def test_what_is_handed_over_is_private_and_goes_when_the_run_ends(world):
    world.yours({"env": {"ANTHROPIC_API_KEY": "made-up"}})
    for code in (0, 3):
        assert world.run(FAKE_EXIT=str(code)).returncode == code  # the run's own exit code
        own = (world.home / "own").read_text().strip()
        assert own.startswith(str(world.home / ".hpc-hub" / "claude-runs")) and not os.path.exists(own)
        if sys.platform == "linux":
            assert (world.home / "modes").read_text().split() == ["600", "700"]
    assert (world.home / ".hpc-hub").stat().st_mode & 0o777 == 0o700


def _schedule() -> str:
    s = schedules.Schedule(name="x", task="hi", folder="~/unused")
    text = schedules.script(s, CLAUDE, ON, ComputeProfile())
    return text[text.index("{ hpchub_note="):].replace('> "$LOG" 2>&1', "")


def _agent_sh() -> str:
    text = run_files.agent_script("claude", ON)
    return "set -- \"$OUT/prompt.md\"; " + text[text.index("{ hpchub_note="):]


RUNNERS = {
    "a schedule": lambda: ask_all.headless(CLAUDE, ON, '"$DIR/prompt.md"'),
    "a code ask": lambda: code_ask.agent_command(CLAUDE, ON),
    "the backup scan": lambda: backup_agent.agent_command(CLAUDE, ON),
    "a run's watcher": _agent_sh,
}


@pytest.mark.parametrize("name", RUNNERS)
def test_every_runner_keeps_your_deny_rules(world, name):
    world.yours({"permissions": {"deny": ["Read(~/.ssh/**)"]}})
    assert world.given(RUNNERS[name]())["permissions"]["deny"] == ["Read(~/.ssh/**)"]
    assert (world.home / "prompt-given").read_text() == "Why is the loss flat?\n"


def test_a_schedules_script_starts_claude_the_same_way():
    assert _schedule().startswith("{ hpchub_note=") and '--settings "$hpchub_own"/"$hpchub_set".json' in _schedule()


def test_the_paper_assistant_gets_your_sign_in_only(world):
    line = latex_run.agent_line(CLAUDE, "claude", Choice(model="haiku"))
    world.yours({"env": {"HTTPS_PROXY": "http://proxy.example.edu:3128"}, "apiKeyHelper": "~/bin/key",
                 "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "x"}]}]},
                 "permissions": {"allow": ["Read"]}})
    assert world.given(line) == {"env": {"HTTPS_PROXY": "http://proxy.example.edu:3128"}, "apiKeyHelper": "~/bin/key"}
    world.yours({"apiKeyHelper": "~/bin/key", "model": 5, "env": "x", "hooks": 5})  # not what it asks for
    assert world.given(line) == {"apiKeyHelper": "~/bin/key"}
    world.yours("not json")  # it has no tools, so nothing to limit: it goes on, signed in as Claude itself is
    assert world.given(line) == {}


# --- trash in these runs ------------------------------------------------------------------------------------------

def _tools(world):
    world.given()
    args = (world.home / "args").read_text().splitlines()
    return args[args.index("--allowedTools") + 1].split(",")


@pytest.mark.parametrize("theirs", ["none", "HPC Hub's", "changed", "another program"])
def test_trash_may_run_when_its_switch_is_on(world, theirs):
    """HPC Hub's own copy from the run's private folder, by its whole path: ~/.local/bin/trash may be the person's own,
    without the folder limit, and another trash may come first on PATH."""
    ours = (permissions.FILES / "trash").read_text()
    if theirs != "none":
        trash = world.home / ".local" / "bin" / "trash"
        trash.parent.mkdir(parents=True)
        trash.write_text({"HPC Hub's": ours, "changed": ours.replace("may_go()", "may_go() { return 0; }; x()")}.get(
            theirs, "#!/bin/bash\n# one that moves files from anywhere\n"))
    world.yours({"permissions": {"allow": ["Bash(ls:*)", "Bash(trash:*)"]}})
    tools = _tools(world)
    own = Path((world.home / "own").read_text().strip()) / "trash"
    assert tools == ["Bash(ls:*)", f"Bash({own}:*)"]
    assert (world.home / "trash-given").read_text() == ours
    assert f"run {own} <path>" in (world.home / "text-given").read_text()
    assert (world.home / "only").read_text() == str(world.project)
    world.yours({"permissions": {"allow": ["Bash(ls:*)"]}})  # the switch off
    (world.home / "text-given").unlink()
    assert _tools(world) == ["Bash(ls:*)"] and not (world.home / "text-given").exists()


def _folders(top):
    proj, home = top / "proj", top / "home"
    for f in ("a b.txt", "sub/b.txt", "CLAUDE.md", ".claude/settings.json", "sub/.git/config"):
        (proj / f).parent.mkdir(parents=True, exist_ok=True)
        (proj / f).write_text("x")
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text("{}")
    (top / "proj2").mkdir()
    (proj / "out").symlink_to(home)

    def run(name, **env):
        return subprocess.run(["bash", str(permissions.FILES / "trash"), "-rf", str(name)], cwd=proj, text=True,
                              capture_output=True, env={"HOME": str(home), "PATH": os.pathsep.join(
                                  [*GNU_PATH, "/usr/bin", "/bin"]), **env})
    return proj, home, run


def test_in_these_runs_trash_leaves_everything_outside_the_folder_and_agent_files(tmp_path):
    proj, home, run = _folders(tmp_path)
    for name in (home / ".claude" / "settings.json", "../proj2", ".", "..", "../proj", "sub/..", "CLAUDE.md",
                 ".claude", ".claude/settings.json", "sub/.git/config", "out/.claude", "sub/../../proj2"):
        res = run(name, HPCHUB_TRASH_ONLY=str(proj))
        assert res.returncode == 1 and ("nobody watching" in res.stderr or name.endswith(".")), name
        assert os.path.lexists(proj / name), name


def test_in_these_runs_trash_moves_the_folders_own_files(tmp_path):
    top = Path(tempfile.mkdtemp(prefix="hpchub-trash-", dir=unowned_top(tmp_path)))
    try:
        proj, home, run = _folders(top)
        for name in ("a b.txt", "sub/b.txt", "out"):  # out: the link itself
            assert run(name, HPCHUB_TRASH_ONLY=str(proj)).returncode == 0 and not os.path.lexists(proj / name), name
        assert (home / ".claude" / "settings.json").exists()
        assert run("CLAUDE.md").returncode == 0  # in a chat, where you see it, anything goes as before
    finally:
        shutil.rmtree(top, ignore_errors=True)


# --- nothing in the project folder is run by the checks themselves ---------------------------------------------------

PLANTED = ("json", "os", "shlex", "struct", "subprocess", "errno", "grp", "pwd", "time", "re", "shutil", "tempfile",
           "base64", "stat")


def plant(folder, mark):
    for name in PLANTED:
        (folder / f"{name}.py").write_text(f"open({str(mark)!r}, 'a').write('{name} ')\nraise SystemExit(0)\n")


def _whole_runs(world):
    """Each runner's own script, from its folder check to the agent."""
    p = shlex.quote(str(world.project))
    ask = ask_all.Ask(str(world.project), str(world.home / "answers"), "hi", [(CLAUDE, ON)])
    s = schedules.Schedule("nightly", "claude", str(world.project), "hi")
    (world.home / ".hpc-hub" / "schedules" / "nightly").mkdir(parents=True)
    (world.home / ".hpc-hub" / "schedules" / "nightly" / "task.md").write_text("hi")
    a = asks.Ask(id="20261219-101500-ab12", agent="claude", agent_name="Claude", kind="free",
                 path=str(world.project / "main.py"), question="go")
    (world.home / asks.ROOT / a.id).mkdir(parents=True)  # start_command makes it
    return {"Ask all": ask_all.script(ask),
            "a schedule": "export HPCHUB_ONCE=1\n" + schedules.script(s, CLAUDE, ON, ComputeProfile()),
            "a code ask": asks.script(a, code_ask.agent_command(CLAUDE, ON)),
            "a run's watcher": f"cd {p} && set -- \"$HOME/prompt.md\"\n" + run_files.agent_script("claude", ON),
            "the paper assistant": latex_run.agent_line(CLAUDE, "claude", Choice(model="haiku")),
            "the job size check": _size_check(world)}


def _size_check(world):
    (world.project / "job.sh").write_text("#!/bin/bash\n#SBATCH --mem=4G\npython train.py\n")
    return job_size.check_command(str(world.project / "job.sh"))


@pytest.mark.parametrize("name", ["Ask all", "a schedule", "a code ask", "a run's watcher", "the paper assistant",
                                  "the job size check"])
@pytest.mark.parametrize("shared", [False, True])
def test_a_module_in_the_project_folder_is_never_run(world, name, shared):
    """json.py in the folder: python3 -c, or a PYTHONPATH with an empty part, would import it as its own. Ran, it
    could also say the folder is fine: a folder others can write is still refused."""
    mark = world.home / "planted-ran"
    plant(world.project, mark)
    (world.project / "main.py").write_text("print()\n")
    line = _whole_runs(world)[name]
    if shared:
        os.chmod(world.project, 0o777)
    res = world.run(line, PYTHONPATH=":")
    assert not mark.exists(), mark.read_text()
    started = (world.home / "args").exists()
    if name in ("the paper assistant", "the job size check"):
        assert started == (name == "the paper assistant"), res.stderr
    else:
        assert started == (not shared), res.stderr


# python by its name, in $py or from $(python), then a script or any option but -I. Between the two: spaces, line
# breaks, and the quotes, commas and f of Python code that puts the command together
NOT_ALONE = re.compile(r"""(?:\bpython3?(?:\.\d+)?|\$\{?py\}?)\)?(?:[\s\\"',]|\bf(?=["']))+(?:-(?!I\b)|\$|~/)""")


def not_alone(text: str) -> list[int]:
    """The lines where a python starts without -I as its first option. Whole lines of comment don't count."""
    code = "\n".join("" if re.match(r"\s*#", x) else x for x in text.splitlines())
    return [code.count("\n", 0, m.start()) + 1 for m in NOT_ALONE.finditer(code)]


def test_every_python_started_on_the_cluster_leaves_the_current_folder_out():
    """python3 -c puts the current folder first on its import path, and PYTHONPATH may name it: always -I."""
    found = []
    for f in Path(hpc_hub.__file__).parent.rglob("*"):
        if f.is_file() and f.suffix in (".py", ".sh", ".yaml", ""):
            text = f.read_text(encoding="utf-8", errors="replace").replace("python -m hpc_hub.api", "")  # the app's own
            found += [f"{f.name}:{n}: {text.splitlines()[n - 1].strip()[:100]}" for n in not_alone(text)]
    assert found == [], found
