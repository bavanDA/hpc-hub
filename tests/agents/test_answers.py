"""guard_files/answers.py: how what an agent wrote in its own folder comes to HPC Hub, and how HPC Hub writes in a
folder of yours after the agent ran. Run with python3 -I as on the cluster, in folders of the test."""

import importlib.util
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


# -- a code ask in a git repository: the other files -----------------------------------------------------------------
@pytest.fixture
def repo(places):
    """a.py is the asked one; run(commands) is the agent: what HPC Hub notes afterwards."""
    if not shutil.which("git"):
        pytest.skip("needs git")
    out, hub, _ = places
    root = out.with_name("proj")
    (root / "src").mkdir(parents=True)
    (root / "ign").mkdir()
    for name, text in (("a.py", "x = 1\n"), ("src/b.py", "y = 1\n"), ("run.sh", "true\n"), ("n.nb", "cell OUTPUT\n"),
                       (".gitignore", "ign/\n*.o\n"), (".gitattributes", "*.nb filter=strip\n"), ("ign/x", "mine\n")):
        (root / name).write_text(text)
    os.chmod(root / "run.sh", 0o750)
    (root / "to").symlink_to("src")

    def git(*args):
        subprocess.run(["git", "-C", str(root), "-c", "user.name=jdoe", "-c", "user.email=jdoe@example.com", *args],
                       check=True, capture_output=True)

    git("init", "-q")
    git("config", "filter.strip.clean", f"touch '{root.parent}/ran'; sed s/OUTPUT/-/")
    git("add", ".")
    git("commit", "-qm", "start")
    (root / "yours.txt").write_text("not in git\n")

    def run(commands, before=""):
        subprocess.run(["bash", "-ec", before or ":"], cwd=root, check=True, timeout=60)
        assert helper("before", hub, root, root / "a.py", "a.py").returncode == 0
        (root.parent / "ran").unlink(missing_ok=True)
        subprocess.run(["bash", "-ec", commands], cwd=root, check=True, timeout=60)
        res = helper("after", hub, out)
        assert res.returncode == 0, res.stderr
        assert not (root.parent / "ran").exists()  # no program of git's settings was started
        return (hub / "notes").read_text() if (hub / "notes").exists() else ""

    return root, run, git


def put_back(hub):
    return sorted((hub / "put_back").read_text().splitlines()) if (hub / "put_back").exists() else []


def test_other_files_are_put_back_as_they_were(places, repo):
    _, hub, _ = places
    root, run, _ = repo
    assert run("echo 'y = 2' > src/b.py; chmod 644 run.sh; echo new > src/new.py; ln -sfn ign to; "
               "echo more >> n.nb; echo changed > yours.txt") == ""
    assert put_back(hub) == ["n.nb", "run.sh", "src/b.py", "src/new.py", "to"]
    assert (root / "src" / "b.py").read_text() == "y = 1\n" and not (root / "src" / "new.py").exists()
    assert (root / "run.sh").stat().st_mode & 0o777 == 0o750 and os.readlink(root / "to") == "src"
    assert (root / "n.nb").read_text() == "cell OUTPUT\n"  # yours, not the text git keeps of it
    assert (root / "yours.txt").read_text() == "changed\n"
    for name, was, now in (("src/b.py", "y = 1\n", "y = 2\n"), ("n.nb", "cell OUTPUT\n", "cell OUTPUT\nmore\n")):
        assert (hub / "snapshot" / name).read_text() == was and (hub / "proposed" / name).read_text() == now
    assert (hub / "proposed" / "src" / "new.py").read_text() == "new\n"


def test_a_file_only_written_again_is_left_alone(places, repo):
    _, hub, _ = places
    root, run, _ = repo
    was = (root / "src" / "b.py").stat().st_ino
    assert run("touch src/b.py n.nb run.sh; echo 'y = 1' > src/b.py") == "" and put_back(hub) == []
    assert (root / "src" / "b.py").stat().st_ino == was and not (hub / "proposed").exists()


def test_a_removed_folder_comes_back(places, repo):
    _, hub, _ = places
    root, run, _ = repo
    run("mv src src2; ln -s src2 src")
    assert (root / "src" / "b.py").read_text() == "y = 1\n" and not (root / "src").is_symlink()
    assert not (root / "src2" / "b.py").exists()


def test_what_you_had_changed_yourself_stays(places, repo):
    _, hub, _ = places
    root, run, _ = repo
    assert run("echo 'y = 3' > src/b.py", before="echo 'y = 2' > src/b.py") == ""
    assert (root / "src" / "b.py").read_text() == "y = 3\n" and put_back(hub) == []


def test_ignored_files_of_yours_stay_when_gitignore_changes(places, repo):
    _, hub, _ = places
    root, run, _ = repo
    run("echo > .gitignore; echo 2 > ign/x", before="echo 1 > c.o")
    assert (root / "ign" / "x").exists() and (root / "c.o").exists()
    assert (root / ".gitignore").read_text() == "ign/\n*.o\n" and put_back(hub) == [".gitignore"]


def test_a_commit_made_during_the_run_stays(places, repo):
    _, hub, _ = places
    root, run, _ = repo
    git = "git -c filter.strip.clean=cat -c user.name=jdoe -c user.email=jdoe@example.com"
    notes = run(f"echo 'y = 2' > src/b.py; echo z > z.py; {git} add src/b.py z.py; {git} commit -qm two")
    assert notes == "" and put_back(hub) == []
    assert (root / "src" / "b.py").read_text() == "y = 2\n" and (root / "z.py").exists()


BIG = "head -c 21000000 /dev/zero > "


@pytest.mark.parametrize("name", ["a.py", "src/b.py", "new.bin"])
def test_a_text_that_cant_be_kept_stays_where_it_is(places, repo, name):
    _, hub, _ = places
    root, run, _ = repo
    notes = run(f"{BIG}{name}; echo 2 > run.sh")
    said = f"made {name}, and it is still there" if name == "new.bin" else \
        f"could not put {name} back, so it is as the agent left it"
    assert said in notes
    assert (root / name).stat().st_size == 21000000
    assert put_back(hub) == ["run.sh"] and (root / "run.sh").read_text() == "true\n"


def test_after_too_many_proposals_a_changed_file_stays(places, repo):
    out, hub, _ = places
    root, run, _ = repo
    (out / "proposed").mkdir()
    for i in range(2060):
        (out / "proposed" / str(i)).write_text("1\n")
    notes = run("echo 'x = 2' > a.py; echo 'y = 2' > src/b.py")
    assert (root / "a.py").read_text() == "x = 2\n" and (root / "src" / "b.py").read_text() == "y = 2\n"
    assert "could not put a.py back" in notes and "could not put src/b.py back" in notes
    assert notes.splitlines()[-1].endswith("more like these.")


def test_a_second_text_of_the_same_file_is_kept_too(places, repo):
    out, hub, _ = places
    root, run, _ = repo
    notes = run(f"mkdir '{out}/proposed'; echo 'x = 2' > '{out}/proposed/a.py'; echo 'x = 3' > a.py")
    assert (hub / "proposed" / "a.py").read_text() == "x = 2\n" and (hub / "changed" / "a.py").read_text() == "x = 3\n"
    assert "changed/a.py" in notes and (root / "a.py").read_text() == "x = 1\n"


def test_the_texts_from_before_have_a_limit_too(places, repo):
    _, hub, _ = places
    root, run, git = repo
    for i in range(4):
        (root / f"big{i}").write_bytes(bytes([i]) * 6000000)
    git("add", ".")
    git("commit", "-qm", "big")
    notes = run("for i in 0 1 2 3; do echo small > big$i; done")
    assert put_back(hub) == ["big0", "big1", "big2"] and "could not put big3 back" in notes
    assert (root / "big3").read_text() == "small\n"
    assert sum(f.stat().st_size for f in (hub / "snapshot").rglob("*") if f.is_file()) <= 20 * 1024 * 1024


def test_a_folder_that_cant_be_read_leaves_the_others(places, repo):
    out, hub, _ = places
    _, run, _ = repo
    if os.getuid() == 0:
        pytest.skip("root reads every folder")
    notes = run(f"mkdir -p '{out}/proposed/b'; cd '{out}/proposed'; echo 1 > a; echo 1 > c; chmod 0 b")
    os.chmod(out / "proposed" / "b", 0o700)
    assert sorted(f.name for f in (hub / "proposed").iterdir()) == ["a", "c"] and "proposed in b/ is left out" in notes


@pytest.mark.parametrize("instead", ["a link", "nothing"])
def test_without_the_agents_folder_the_files_are_still_put_back(places, repo, instead):
    out, hub, elsewhere = places
    root, run, _ = repo
    link = f"; ln -s '{elsewhere}' '{out}'" if instead == "a link" else ""
    notes = run(f"echo 'x = 2' > a.py; echo 'y = 2' > src/b.py; mv '{out}' '{out}.moved'{link}")
    assert put_back(hub) == ["a.py", "src/b.py"] and "isn't a folder any more" in notes and as_it_was(elsewhere)
    assert (root / "a.py").read_text() == "x = 1\n"


def test_a_name_that_goes_away_while_it_is_looked_at(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("answers", ask_all.ANSWERS_FILE)
    answers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(answers)
    (tmp_path / "x").symlink_to("nothing")
    seen, look = [], answers.look
    monkeypatch.setattr(answers, "look", lambda at, name: None if seen else seen.append(1) or look(at, name))
    with pytest.raises(answers.No, match="plain file"):
        answers.plain(answers.opened(str(tmp_path)), "x")


def test_a_file_put_back_has_its_group(places, repo):
    _, hub, _ = places
    root, run, _ = repo
    others = [g for g in os.getgroups() if g != os.getgid()]
    if not others:
        pytest.skip("needs a second group")
    for name in ("a.py", "src/b.py"):
        os.chown(root / name, -1, others[0])
        os.chmod(root / name, 0o660)
    run("for f in a.py src/b.py; do unlink $f; echo 2 > $f; done")
    for name in ("a.py", "src/b.py"):
        st = (root / name).stat()
        assert (st.st_gid, st.st_mode & 0o777) == (others[0], 0o660)


def test_a_group_you_arent_in_any_more_leaves_no_rights_to_another(places, ask):
    _, hub, _ = places
    root, after = ask
    if os.getuid() == 0:
        pytest.skip("root may give a file to any group")
    # nor the folder's: on a Mac a new file has that one, yours or not, and then it is the group the file had before
    taken = {os.getgid(), *os.getgroups(), (root / "src").stat().st_gid}
    other = next(g for g in range(60000, 0, -1) if g not in taken)
    kept = json.loads((hub / "before.json").read_text())
    kept["file"].update(gid=other, mode=0o660)
    (hub / "before.json").write_text(json.dumps(kept))
    (root / "src" / "a.py").write_text("x = 2\n")
    after()
    assert (root / "src" / "a.py").read_text() == "x = 1\n" and (root / "src" / "a.py").stat().st_mode & 0o777 == 0o600


def test_an_ask_that_cant_keep_its_answer_fails(tmp_path):
    """HPC Hub's folder takes no new files at the end: said, and nothing the agent wrote is thrown away."""
    if os.getuid() == 0:
        pytest.skip("root writes in every folder")
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "a.py").write_text("x = 1\n")
    a = asks.Ask(id="20261101-120000-abcd", agent="claude", agent_name="Claude", kind="explain", path="~/p/a.py")
    env = {"HOME": str(tmp_path), "PATH": os.pathsep.join([*GNU_PATH, "/usr/bin", "/bin"])}
    agent = 'echo "x = 2" > a.py; chmod 500 "$HPCHUB_RUN"'
    subprocess.run(["bash", "-c", asks.start_command(a, asks.run_line(a))], input=asks.script(a, agent), text=True,
                   env=env, cwd=tmp_path, capture_output=True, timeout=60)
    folder = tmp_path / ".hpc-hub" / "asks" / a.id
    os.chmod(folder, 0o700)
    (st,) = asks.parse_list(subprocess.run(["bash", "-c", asks.list_command()], env=env, capture_output=True,
                                           text=True).stdout)
    got = asks.parse_result(a.id, subprocess.run(["bash", "-c", asks.fetch_command(a.id)], env=env, text=True,
                                                 capture_output=True).stdout)
    assert st.state == got.state == "failed"  # and both say why, also when the log is on the full disk
    assert "could not keep what the agent left" in st.detail and "could not keep what the agent left" in got.answer
    assert "could not keep what the agent left" in (folder / "log").read_text()
    assert (tmp_path / "p" / "a.py").read_text() == "x = 2\n"
    assert (folder / "snapshot" / "a.py").read_text() == "x = 1\n"


@pytest.mark.parametrize("path", [".:{ok}", ":{ok}", "bin:{ok}", "{ok}:", "{ok}::."])
def test_a_script_takes_no_program_from_the_folder_it_works_in(tmp_path, path):
    (tmp_path / "bin").mkdir()
    for at in (tmp_path / "date", tmp_path / "bin" / "date"):
        at.write_text("#!/bin/sh\necho mine\n")
        at.chmod(0o755)
    ok = os.pathsep.join([*GNU_PATH, "/usr/bin", "/bin"])
    res = subprocess.run(["/bin/bash", "-c", ask_all.whole('date +%Y; printf "%s" "$PATH"')], cwd=tmp_path, text=True,
                         env={"PATH": path.format(ok=ok)}, capture_output=True)
    assert "mine" not in res.stdout and res.stdout.split("\n")[-1] == ok, res.stderr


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
