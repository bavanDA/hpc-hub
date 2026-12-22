"""guard_files/answers.py: how what an agent wrote in its own folder comes to HPC Hub, and how HPC Hub writes in a
folder of yours after the agent ran. Run with python3 -I as on the cluster, in folders of the test."""

import json
import os
import shutil
import subprocess
import sys

import pytest

from hpc_hub.agents import ask_all, schedules
from hpc_hub.agents.catalog import AGENTS, CLAUDE
from hpc_hub.api.methods import code_ask
from hpc_hub.backup import agent as backup_agent
from hpc_hub.backup import scan
from hpc_hub.backup.model import Purge
from hpc_hub.code import asks
from hpc_hub.core.config import AgentSettings, ComputeProfile
from hpc_hub.latex.assist import run as latex_run
from hpc_hub.latex.assist.choice import Choice
from hpc_hub.multirun import run_files
from tests.helpers import GNU_PATH, on_linux_cluster

pytestmark = on_linux_cluster
KINDS = ("a link to a file", "a link to a folder", "a link to nothing", "a second name", "a pipe", "a folder")


def helper(*args):
    return subprocess.run([sys.executable, "-I", str(ask_all.ANSWERS_FILE), *map(str, args)], capture_output=True,
                          text=True, timeout=30)


def make(kind, path, elsewhere):
    """That kind of thing at path; elsewhere: a folder with the file "theirs"."""
    if kind == "a link to a file":
        path.symlink_to(elsewhere / "theirs")
    elif kind == "a link to a folder":
        path.symlink_to(elsewhere)
    elif kind == "a link to nothing":
        path.symlink_to(elsewhere / "new")
    elif kind == "a second name":
        os.link(elsewhere / "theirs", path)
    elif kind == "a pipe":
        os.mkfifo(path)
    else:
        path.mkdir()


@pytest.fixture
def places(tmp_path):
    for d in ("agent", "hub", "elsewhere"):
        (tmp_path / d).mkdir()
    (tmp_path / "elsewhere" / "theirs").write_text("theirs\n")
    return tmp_path / "agent", tmp_path / "hub", tmp_path / "elsewhere"


def as_it_was(elsewhere):
    return [f.name for f in elsewhere.iterdir()] == ["theirs"] and (elsewhere / "theirs").read_text() == "theirs\n"


def test_a_plain_file_is_taken(places):
    out, hub, _ = places
    (out / "opts").mkdir()
    (out / "opts" / "g00").write_text("--mem=600G\n")
    res = helper("take", out, "opts/g00", hub / "g00", 100)
    assert res.returncode == 0 and (hub / "g00").read_text() == "--mem=600G\n", res.stderr
    assert os.stat(hub / "g00").st_mode & 0o777 == 0o600


def test_no_answer_is_no_error_to_read(places):
    out, hub, _ = places
    for name in ("answer.md", "opts/g00"):
        res = helper("take", out, name, hub / "a")
        assert (res.returncode, res.stderr, list(hub.iterdir())) == (1, "", [])


@pytest.mark.parametrize("kind", KINDS)
def test_only_a_plain_file_is_taken(places, kind):
    out, hub, elsewhere = places
    make(kind, out / "answer.md", elsewhere)
    res = helper("take", out, "answer.md", hub / "answer.md")
    assert res.returncode == 1 and res.stderr.startswith("HPC Hub: ") and list(hub.iterdir()) == []


def test_a_file_over_the_limit_is_left_out(places):
    out, hub, _ = places
    (out / "a").write_text("x" * 101)
    assert "over 100 bytes" in helper("take", out, "a", hub / "a", 100).stderr and list(hub.iterdir()) == []
    assert helper("take", out, "a", hub / "a", 101).returncode == 0


@pytest.mark.parametrize("name", ["../elsewhere/theirs", "/etc/passwd", "a/../../elsewhere/theirs", "."])
def test_only_what_is_in_the_folder_is_taken(places, name):
    out, hub, _ = places
    assert helper("take", out, name, hub / "a").returncode == 1 and list(hub.iterdir()) == []


@pytest.mark.parametrize("kind", KINDS)
def test_a_copy_takes_the_name_and_leaves_what_it_led_to(places, kind):
    out, hub, elsewhere = places
    (hub / "x.md").write_text("answer\n")
    assert helper("mark", out, hub / "where.json").returncode == 0
    make(kind, out / "x.md", elsewhere)
    res = helper("give", hub / "where.json", hub / "x.md", "x.md")
    assert res.returncode == 0, res.stderr
    assert (out / "x.md").read_text() == "answer\n" and not (out / "x.md").is_symlink()
    assert (out / "x.md").stat().st_nlink == 1 and as_it_was(elsewhere)


@pytest.mark.parametrize("instead", ["link", "another", "nothing"])
def test_nothing_is_written_in_another_folder(places, instead):
    out, hub, elsewhere = places
    (hub / "x.md").write_text("answer\n")
    helper("mark", out, hub / "where.json")
    out.rename(out.with_name("moved"))
    if instead == "link":
        out.symlink_to(elsewhere)
    elif instead == "another":
        out.mkdir()
    res = helper("give", hub / "where.json", hub / "x.md", "x.md")
    assert res.returncode == 1 and "folder" in res.stderr
    assert as_it_was(elsewhere) and (instead != "another" or list(out.iterdir()) == [])


# -- a code ask, before and after ------------------------------------------------------------------------------------
@pytest.fixture
def ask(places):
    out, hub, elsewhere = places
    root = out.with_name("proj")
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n")
    os.chmod(root / "src" / "a.py", 0o640)
    os.utime(root / "src" / "a.py", (1000, 1000))
    (out / "proposed").mkdir()

    def after():
        res = helper("after", hub, out)
        assert res.returncode == 0, res.stderr
        return (hub / "notes").read_text() if (hub / "notes").exists() else ""

    assert helper("before", hub, root, root / "src" / "a.py", "src/a.py").returncode == 0
    return root, after


def test_a_file_changed_in_place_is_proposed_and_put_back(places, ask):
    _, hub, _ = places
    root, after = ask
    (root / "src" / "a.py").write_text("x = 2\n")
    assert after() == "" and (hub / "proposed" / "src" / "a.py").read_text() == "x = 2\n"
    st = (root / "src" / "a.py").stat()
    assert (root / "src" / "a.py").read_text() == "x = 1\n" and st.st_mode & 0o777 == 0o640 and st.st_mtime == 1000
    assert (hub / "put_back").read_text() == "src/a.py\n"


def test_a_file_left_alone_stays_the_same_file(places, ask):
    _, hub, _ = places
    root, after = ask
    was = (root / "src" / "a.py").stat().st_ino
    assert after() == "" and (root / "src" / "a.py").stat().st_ino == was and not (hub / "put_back").exists()


@pytest.mark.parametrize("kind", KINDS)
def test_whatever_stands_there_the_file_is_put_back(places, ask, kind):
    _, _, elsewhere = places
    root, after = ask
    (root / "src" / "a.py").unlink()
    make(kind, root / "src" / "a.py", elsewhere)
    after()
    f = root / "src" / "a.py"
    assert f.read_text() == "x = 1\n" and not f.is_symlink() and f.stat().st_nlink == 1 and as_it_was(elsewhere)


def test_its_folder_replaced_by_a_link_is_said(places, ask):
    _, hub, elsewhere = places
    root, after = ask
    (root / "src").rename(root / "src2")
    (root / "src").symlink_to(elsewhere)
    assert "could not put src/a.py back" in after() and as_it_was(elsewhere)
    assert (hub / "snapshot" / "src" / "a.py").read_text() == "x = 1\n"


@pytest.mark.parametrize("kind", KINDS)
def test_only_plain_files_are_proposals(places, ask, kind):
    out, hub, elsewhere = places
    _, after = ask
    (out / "proposed" / "new.py").write_text("y = 1\n")
    make(kind, out / "proposed" / "b.py", elsewhere)
    notes = after()
    assert [str(f.relative_to(hub / "proposed")) for f in (hub / "proposed").rglob("*")] == ["new.py"]
    assert ("b.py" in notes) == (kind != "a folder")


def test_a_link_to_the_asked_file_stays_one(places):
    out, hub, _ = places
    root = out.with_name("proj")
    root.mkdir()
    (root / "real.py").write_text("x = 1\n")
    (root / "a.py").symlink_to("real.py")
    assert helper("before", hub, root, root / "a.py", "a.py").returncode == 0
    (root / "a.py").unlink()
    (root / "a.py").write_text("x = 2\n")
    assert helper("after", hub, out).returncode == 0
    assert os.readlink(root / "a.py") == "real.py" and (root / "real.py").read_text() == "x = 1\n"
    assert (hub / "proposed" / "a.py").read_text() == "x = 2\n"


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_when_gits_settings_changed_git_is_not_asked(places):
    out, hub, _ = places
    root = out.with_name("proj")
    root.mkdir()
    git = ["git", "-C", str(root), "-c", "user.name=jdoe", "-c", "user.email=jdoe@example.com"]
    for name in ("a.py", "b.py"):
        (root / name).write_text("x = 1\n")
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "start"]):
        subprocess.run([*git, *args], check=True)
    assert helper("before", hub, root, root / "a.py", "a.py").returncode == 0
    for name in ("a.py", "b.py"):
        (root / name).write_text("x = 2\n")
    subprocess.run([*git, "config", "core.editor", "true"], check=True)
    assert helper("after", hub, out).returncode == 0
    assert "git's settings" in (hub / "notes").read_text()
    assert (root / "a.py").read_text() == "x = 1\n" and (root / "b.py").read_text() == "x = 2\n"


# -- the scripts -----------------------------------------------------------------------------------------------------
def the_scan(agent_cmd):
    return scan.script("20261101-120000-abcd", "/scratch/jdoe", Purge(60, "atime"), 14, ComputeProfile(),
                       agent_cmd=agent_cmd)


def scripts():
    on = AgentSettings(command="claude")
    ask = ask_all.Ask("~/proj", "~/answers", "hi", [(CLAUDE, on)], True)
    one = asks.Ask(id="20261101-120000-abcd", agent="claude", agent_name="Claude", kind="explain", path="~/p/a.py")
    profile = ComputeProfile()
    return {"Ask all": ask_all.script(ask),
            "a schedule": schedules.script(schedules.Schedule("x", task="hi"), CLAUDE, on, profile),
            "a code ask": asks.script(one, code_ask.agent_command(CLAUDE, on)),
            "the backup scan": the_scan(backup_agent.agent_command(CLAUDE, on)),
            "a run's agent.sh": run_files.agent_script("claude", on),
            "a run's watch.sh": (run_files.BIN / "watch.sh").read_text(),
            "the paper assistant": latex_run.run_script("20261101", CLAUDE, "claude", Choice("claude"))}


@pytest.mark.parametrize("name", ["Ask all", "a schedule", "a code ask", "the backup scan", "a run's agent.sh",
                                  "a run's watch.sh", "the paper assistant"])
def test_every_script_is_read_whole_before_it_starts(name):
    text = scripts()[name]
    lines = [x for x in text.splitlines() if x and not x.startswith("#")]
    assert lines[0].startswith("{") and lines[-1] == "}" and lines[-2].split()[0] == "exit", (lines[0], lines[-2:])
    assert subprocess.run(["bash", "-n"], input=text, text=True).returncode == 0


def test_the_backup_scans_command_fits_in_one_argument():
    """Linux takes 128 KB in one argument of a program, and it goes to the cluster as one."""
    for agent in AGENTS:
        job = the_scan(backup_agent.agent_command(agent, AgentSettings(command=agent.id)))
        assert len(scan.start_command("20261101-120000-abcd", {}, job)) < 120 * 1024, agent.id


def test_a_code_asks_claude_answers_in_json_so_its_chat_can_go_on(tmp_path):
    """The real run, not the question before it whether it loads your settings."""
    (tmp_path / "bin").mkdir()
    fake = tmp_path / "bin" / "claude"
    fake.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$HOME/runs"\ncat > /dev/null\n')
    fake.chmod(0o755)
    (tmp_path / "prompt.md").write_text("hi")
    (tmp_path / "agent").mkdir()
    env = {"HOME": str(tmp_path), "OUT": str(tmp_path / "agent"), "HPCHUB_RUN": str(tmp_path),
           "PATH": os.pathsep.join([str(tmp_path / "bin"), *GNU_PATH, "/usr/bin", "/bin"])}
    subprocess.run(["bash", "-c", code_ask.agent_command(CLAUDE, AgentSettings(command="claude"))], timeout=60,
                   env=env, cwd=tmp_path / "agent", capture_output=True)
    runs = [json.dumps(x) for x in (tmp_path / "runs").read_text().splitlines()]
    assert "--output-format json" in runs[-1] and "acceptEdits" in runs[-1], runs
