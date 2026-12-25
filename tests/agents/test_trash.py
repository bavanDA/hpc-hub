"""The trash command agents get instead of rm: what it is given goes to the trash, whole, or stays where it is. A link
is moved itself, never what it leads to. Each test has its own home, and a stat that says its folder is a disk of its
own, so no .trash is made in the folders above. "Another disk" is played by a python3 that says so (the move is asked
of python3), and once by /dev/shm."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from hpc_hub.agents.permissions import FILES
from tests.helpers import GNU_PATH, mac_alone, on_linux_cluster

pytestmark = on_linux_cluster
SHM = Path("/dev/shm")


class World:
    def __init__(self, top):
        self.home, self.work, self.bin = top / "home", top / "work", top / "bin"
        self.path = os.pathsep.join([*GNU_PATH, "/usr/bin", "/bin"])
        for d in (self.home, self.work, self.bin):
            d.mkdir()
        self.real = self.work / "data"
        (self.real / "deep").mkdir(parents=True)
        (self.real / "a.txt").write_text("a")
        (self.real / "deep" / "b.txt").write_text("b")
        (self.real / "deep" / "l").symlink_to("b.txt")
        (self.work / "link").symlink_to(self.real)
        self.stub("stat", '[ "$1 $2" = "-c %d" ] || exec /usr/bin/stat "$@"\n'
                          f'case "${{@: -1}}" in "{top}"|"{top}"/*) echo 1 ;; *) echo 2 ;; esac\n')

    def stub(self, name, text):
        (self.bin / name).write_text("#!/bin/bash\n" + text)
        (self.bin / name).chmod(0o755)

    def a_mac(self, folder):
        """Only a Mac's own tools, and its stat's words for the same answer."""
        self.path = mac_alone(folder)
        self.stub("stat", (self.bin / "stat").read_text().partition("\n")[2].replace('"-c %d"', '"-f %d"').replace(
            "exec /usr/bin/stat \"$@\"", '{ echo "stat: illegal option" >&2; exit 1; }'))

    def another_disk(self):
        self.stub("python3", 'case "$3" in *os.rename*) exit 18 ;; esac; exec /usr/bin/python3 "$@"\n')

    def run(self, *args, cwd=None, **env):
        path = os.pathsep.join([str(self.bin), self.path])
        return subprocess.run(["bash", str(FILES / "trash"), *map(str, args)], cwd=cwd or self.work, text=True,
                              capture_output=True, env={"HOME": str(self.home), "PATH": path, **env}, timeout=60)

    def whole(self):
        return ((self.real / "a.txt").read_text(), (self.real / "deep" / "b.txt").read_text(),
                os.readlink(self.real / "deep" / "l")) == ("a", "b", "b.txt")

    def listed(self):
        """What --list says: where each was -> where it is now."""
        rows = [x.split("  ", 1)[1].split("  ->  ") for x in self.run("--list").stdout.splitlines()]
        return {was: Path(now) for was, now in rows}


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


@pytest.fixture(params=["one disk", "another disk", "one disk, a Mac", "another disk, a Mac"])
def either(tmp_path, request):
    w = World(tmp_path)
    if "a Mac" in request.param:
        w.a_mac(tmp_path / "mac")
    if "another disk" in request.param:
        w.another_disk()
    return w


@pytest.mark.parametrize("name", ["link", "link/", "link//", "./link/", "../work/link/"])
def test_a_link_goes_itself_and_what_it_leads_to_stays(either, name):
    res = either.run(name)
    assert res.returncode == 0, res.stderr
    assert not os.path.lexists(either.work / "link") and either.whole()
    now = either.listed()[str(either.work / "link")]
    assert os.readlink(now) == str(either.real)


@pytest.mark.parametrize("name", ["link/", "link//", "./link/"])
def test_a_link_to_another_file_system(world, name):
    if not os.access(SHM, os.W_OK) or os.stat(SHM).st_uid == os.getuid() \
            or os.stat(SHM).st_dev == os.stat(world.work).st_dev:
        pytest.skip("no second file system here")
    there = Path(tempfile.mkdtemp(prefix="hpchub-trash-", dir=SHM))
    try:
        (there / "keep.txt").write_text("keep")
        (world.work / "link").unlink()
        (world.work / "link").symlink_to(there)
        assert world.run(name).returncode == 0
        assert (there / "keep.txt").read_text() == "keep" and not os.path.lexists(world.work / "link")
        assert os.readlink(world.listed()[str(world.work / "link")]) == str(there)
        # the folder itself, from there to the trash of this home: a real copy
        assert world.run(f"{there}/").returncode == 0 and not there.exists()
        assert (world.listed()[str(there)] / "keep.txt").read_text() == "keep"
    finally:
        shutil.rmtree(there, ignore_errors=True)


@pytest.mark.parametrize("name", ["link/.", "link/..", "data/..", ".", "..", "/", "//", "data/."])
def test_a_name_that_is_a_way_to_a_folder_is_refused(either, name):
    res = either.run("-rf", name)
    assert res.returncode == 1 and "name the folder itself" in res.stderr
    assert either.whole() and (either.work / "link").is_symlink()


def test_a_file_behind_a_link_is_listed_where_it_really_was(either):
    assert either.run("link/a.txt").returncode == 0
    assert either.listed()[str(either.real / "a.txt")].read_text() == "a"
    assert (either.real / "deep" / "b.txt").exists()


@pytest.mark.parametrize("name", ["two\nlines", "end\n", "-rf", "a b", "$(x)", "x" * 255, "\\040"])
def test_odd_names(either, name):
    (either.work / name).write_text("odd")
    (either.work / "other").write_text("other")
    res = either.run("--", name)
    assert res.returncode == 0, res.stderr
    assert not (either.work / name).exists() and (either.work / "other").exists()
    assert len(either.run("--list").stdout.splitlines()) == 1


def test_a_file_with_a_slash_at_its_end_is_refused(either):
    res = either.run("data/a.txt/")
    assert res.returncode == 1 and either.whole()


def test_a_folder_goes_whole(either):
    assert either.run("data/").returncode == 0 and not either.real.exists()
    now = either.listed()[str(either.real)]
    assert (now / "deep" / "b.txt").read_text() == "b" and os.readlink(now / "deep" / "l") == "b.txt"


@pytest.mark.parametrize("tool, text", [
    ("cp", 'mkdir -p "${@: -1}"; echo a > "${@: -1}/a.txt"; echo "No space left on device" >&2; exit 1\n'),
    ("diff", "exit 1\n")])
def test_a_copy_that_fails_or_differs_leaves_everything_in_its_place(world, tool, text):
    world.another_disk()
    world.stub(tool, text)
    res = world.run("-rf", "data")
    assert res.returncode == 1 and "stays where it is" in res.stderr
    assert world.whole() and world.listed() == {}


def test_a_file_written_after_the_copy_is_not_removed(world):
    world.another_disk()
    world.stub("diff", f"echo late > '{world.real}/late.txt'; exit 0\n")
    res = world.run("data")
    assert res.returncode == 1 and "not everything could be removed" in res.stderr
    assert (world.real / "late.txt").read_text() == "late\n"
    assert (world.listed()[str(world.real)] / "a.txt").read_text() == "a"


@pytest.mark.parametrize("name", ["a.txt", "deep"])
def test_a_folder_put_in_place_of_the_one_copied_is_not_emptied(world, name):
    """The folder above is swapped for a link right after the compare: the files it leads to stay."""
    other = world.work / "other"
    shutil.copytree(world.real, other, symlinks=True)
    world.another_disk()
    world.stub("diff", f"/bin/mv '{world.real}' '{world.work}/away'; ln -s other '{world.real}'; exit 0\n")
    world.run(f"data/{name}")
    assert (other / "a.txt").read_text() == "a" and (other / "deep" / "b.txt").read_text() == "b"
    assert os.readlink(other / "deep" / "l") == "b.txt"


def test_a_folder_deeper_inside_swapped_for_a_link_is_not_emptied(world):
    other = world.work / "other"
    other.mkdir()
    (other / "b.txt").write_text("b")
    shutil.copystat(world.real / "deep" / "b.txt", other / "b.txt")
    world.another_disk()
    world.stub("diff", f"/bin/mv '{world.real}/deep' '{world.work}/away'; ln -s ../other '{world.real}/deep'; exit 0\n")
    assert world.run("data").returncode == 1
    assert (other / "b.txt").read_text() == "b" and (world.work / "away" / "b.txt").exists()


def test_a_file_changed_after_the_compare_is_not_removed(world):
    world.another_disk()
    world.stub("diff", f"echo longer > '{world.real}/deep/b.txt'; exit 0\n")
    res = world.run("data")
    assert res.returncode == 1 and "not everything could be removed" in res.stderr
    assert (world.real / "deep" / "b.txt").read_text() == "longer\n" and not (world.real / "a.txt").exists()


def test_what_is_in_the_trash_stays_where_the_list_finds_it(either):
    either.run("data/a.txt")
    listed = either.listed()
    day = next(iter(listed.values())).parent
    for name in (day, f"{day}/", either.home / ".trash" / ".bins", *listed.values()):
        res = either.run("-rf", name)
        assert res.returncode == 1 and "in the trash already" in res.stderr
    assert either.listed() == listed and (either.home / ".trash" / ".bins").exists()


def test_a_projects_own_folder_named_trash_is_no_trash_of_ours(either):
    (either.real / "deep" / ".trash").mkdir()
    (either.real / "deep" / ".trash" / "x").write_text("x")
    assert either.run("data/deep/.trash/x").returncode == 0 and either.run("data/deep/.trash").returncode == 0
    assert not (either.real / "deep" / ".trash").exists() and len(either.listed()) == 2


@pytest.mark.parametrize("inside", ["data/deep/p", "p"])
def test_a_pipe_cant_go_to_another_disk_and_the_message_says_so(world, inside):
    os.mkfifo(world.work / inside)
    world.another_disk()
    res = world.run(inside.split("/")[0])
    assert res.returncode == 1 and "a socket or a pipe" in res.stderr
    assert world.whole() and (world.work / inside).exists() and not world.listed()


def test_a_folder_another_file_system_is_mounted_in_stays(world):
    if not os.path.ismount("/dev/mqueue"):
        pytest.skip("no /dev/mqueue here")
    res = world.run("/dev/mqueue")
    assert res.returncode == 1 and "mounted there" in res.stderr


def test_the_folder_the_trash_is_in_stays(world):
    assert world.run(world.home / ".trash" / "x").returncode == 1  # makes nothing
    world.run("data/a.txt")
    res = world.run(world.home)
    assert world.home.exists() and res.returncode == 1


@pytest.mark.parametrize("mac", [False, True])
def test_the_cleanup_removes_only_its_own_old_day_folders(world, tmp_path, mac):
    if mac:
        world.a_mac(tmp_path / "mac")
    world.run("data/a.txt")
    bins = [Path(b) for b in (world.home / ".trash" / ".bins").read_text().splitlines()]
    old, mine = bins[0] / "2020-01-01", bins[0] / "my-notes"
    for d in (old, mine):
        d.mkdir()
        os.utime(d, (0, 0))
    elsewhere = world.work / "2020-01-01"
    elsewhere.mkdir()
    os.utime(elsewhere, (0, 0))
    with open(world.home / ".trash" / ".bins", "a") as f:
        f.write(f"{world.work}\n")  # no trash folder
    assert world.run("--empty").returncode == 0
    assert not old.exists() and mine.exists() and elsewhere.exists()


# --- runs with nobody watching (HPCHUB_TRASH_ONLY) ------------------------------------------------------------------

@pytest.mark.parametrize("inside", ["CLAUDE.md", ".git/config", "x/.claude/settings.json", "x/y/.mcp.json"])
def test_with_nobody_watching_a_folder_with_agent_or_git_files_stays(either, inside):
    f = either.work / "sub" / inside
    f.parent.mkdir(parents=True)
    f.write_text("x")
    res = either.run("-rf", "sub", HPCHUB_TRASH_ONLY=str(either.work))
    assert res.returncode == 1 and "nobody watching" in res.stderr and f.exists()
    assert either.run("sub").returncode == 0 and not f.exists()  # in a chat, where you see it


def test_with_nobody_watching_a_plain_folder_or_link_of_the_run_goes(either):
    for name in ("link/", "data"):
        res = either.run(name, HPCHUB_TRASH_ONLY=str(either.work))
        assert res.returncode == 0, res.stderr
    assert not either.real.exists()


def test_with_nobody_watching_a_link_out_of_the_folder_is_no_way_out(either):
    run = either.work / "run"
    run.mkdir()
    (run / "out").symlink_to(either.real)
    for name in ("out/a.txt", "out/deep", "../data", "out/deep/"):
        assert either.run(name, cwd=run, HPCHUB_TRASH_ONLY=str(run)).returncode == 1, name
    assert either.whole()


SLASHES = [{"home": "/"}, {"only": "/"}, {"path": "/"}, {"home": "//"}, {"only": "//"}, {"home": "/", "only": "/"},
           {"home": "/", "only": "/", "path": "/"}, {"home": "//", "only": "/", "path": "//"}]


@pytest.mark.parametrize("more", SLASHES, ids=str)
def test_more_slashes_at_the_start_name_the_same_place(either, more):
    """bash keeps two of them in the name of a folder. The run's folder is your home here, or one in it."""
    home, path = more.get("home", "") + str(either.home), more.get("path", "") + str(either.home)
    (either.home / ".ssh").mkdir()
    (either.home / "run" / "sub").mkdir(parents=True)
    for f in (".bashrc", ".ssh/id", "own.txt", "run/plain.txt", "run/more.txt"):
        (either.home / f).write_text("x")

    def trash(name, only, cwd):
        return either.run(name, cwd=cwd, HOME=home, HPCHUB_TRASH_ONLY=more.get("only", "") + str(only),
                          PWD=more.get("path", "") + str(cwd)).returncode
    run = either.home / "run"
    for name, only, cwd in ((".bashrc", either.home, either.home), (f"{path}/.bashrc", either.home, run),
                            ("../.ssh/id", either.home, run), (f"{path}/.ssh", either.home, run),
                            (path, either.home, run), (path, either.home.parent, run), ("../own.txt", run, run),
                            (f"{path}/own.txt", run, run), (f"{path}/run", run, run), ("../run", run, run)):
        assert trash(name, only, cwd) == 1, (name, only)
    for f in (".bashrc", ".ssh/id", "own.txt", "run/plain.txt"):
        assert (either.home / f).read_text() == "x"
    assert trash("plain.txt", run, run) == 0 and trash(f"{path}/run/more.txt", run, run) == 0
    assert not (run / "plain.txt").exists() and not (run / "more.txt").exists()
    assert trash(f"{path}/.trash", either.home.parent, run) == 1  # the trash itself


def test_a_trash_folder_written_with_more_slashes_is_known(either):
    assert either.run("data/a.txt", HOME=f"//{either.home}").returncode == 0
    [now] = either.listed().values()
    assert either.run(now, HOME=f"//{either.home}").returncode == 1 and now.exists()
    assert either.run(f"//{now}").returncode == 1 and now.exists()


@pytest.mark.parametrize("name", [".GIT", ".Claude", "claude.MD", "sub/.Git/config", "x/AGENTS.MD"])
def test_with_nobody_watching_the_kept_names_count_in_any_case(either, name):
    f = either.work / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("x")
    for what in {name, name.split("/")[0]}:
        assert either.run(what, HPCHUB_TRASH_ONLY=str(either.work)).returncode == 1 and f.exists(), what


@pytest.mark.skipif(sys.platform == "darwin", reason="a Mac's disk takes both names for one folder")
def test_with_nobody_watching_another_case_is_another_folder(either):
    """The run's own folder is told by its exact name, whatever the disk."""
    other = either.work / "RUN"
    other.mkdir()
    (other / "a.txt").write_text("x")
    assert either.run(other / "a.txt", HPCHUB_TRASH_ONLY=str(either.work / "run")).returncode == 1
    assert (other / "a.txt").exists()


def test_with_nobody_watching_a_run_in_a_folder_with_a_dot_may_move_its_files(either):
    dots = either.home / ".Work"
    dots.mkdir()
    (dots / "a.txt").write_text("x")
    assert either.run(dots / "a.txt", HPCHUB_TRASH_ONLY=str(dots)).returncode == 0


def test_with_nobody_watching_your_trash_folder_keeps_its_mode_and_the_day_is_private(world):
    bin_ = world.home / ".trash"
    bin_.mkdir()
    bin_.chmod(0o750)
    assert world.run("data/a.txt", HPCHUB_TRASH_ONLY=str(world.work)).returncode == 0
    [day] = {now.parent for now in world.listed().values()}
    assert bin_.stat().st_mode & 0o777 == 0o750 and day.stat().st_mode & 0o777 == 0o700
    day.chmod(0o755)  # made by an older trash
    assert world.run("data/deep/b.txt", HPCHUB_TRASH_ONLY=str(world.work)).returncode == 0
    assert day.stat().st_mode & 0o777 == 0o700
