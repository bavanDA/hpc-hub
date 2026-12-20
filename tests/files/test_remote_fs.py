import subprocess

import pytest

from hpc_hub.files import remote_fs
from tests.helpers import LocalShell


def test_parse_listing():
    text = "f\t120\t1700000000.5\tb.txt\nd\t4096\t1700000001.0\tZdir\nd\t4096\t1.0\tadir\nf\tx\t1\tbad\n"
    names = [e.name for e in remote_fs.parse_listing(text)]
    assert names == ["adir", "Zdir", "b.txt"]


def test_zip_commands():
    assert remote_fs.zip_command("/home/u/my proj/") == (
        "cd /home/u && if command -v zip >/dev/null; then zip -qry './my proj.zip' './my proj'; "
        "else tar czf './my proj.tar.gz' './my proj'; fi")
    assert remote_fs.unzip_command("/x/a.zip") == "cd /x && unzip -oq ./a.zip"
    assert remote_fs.unzip_command("/x/a.tar.gz") == "cd /x && tar xf ./a.tar.gz"
    cmd = remote_fs.zip_command("/x/--checkpoint-action=exec=sh")
    assert " ./--checkpoint-action=exec=sh" in cmd and " --checkpoint" not in cmd
    with pytest.raises(remote_fs.FsError):
        remote_fs.unzip_command("/x/a.txt")


def test_remove_guard():
    with pytest.raises(remote_fs.FsError):
        remote_fs.remove(None, "/")
    with pytest.raises(remote_fs.FsError):
        remote_fs.remove(None, "/home")


def test_roundtrip_on_local_shell(tmp_path):
    sh, d = LocalShell(), tmp_path / "proj dir"
    remote_fs.mkdir(sh, str(d / "sub"))
    remote_fs.write_bytes(sh, str(d / "a.tex"), b"\\documentclass{article}")
    assert remote_fs.read_bytes(sh, str(d / "a.tex")) == b"\\documentclass{article}"
    assert [e.name for e in remote_fs.list_dir(sh, str(d))] == ["sub", "a.tex"]
    remote_fs.rename(sh, str(d / "a.tex"), str(d / "b.tex"))
    with pytest.raises(remote_fs.FsError):
        remote_fs.rename(sh, str(d / "b.tex"), str(d / "sub"))
    remote_fs.make_zip(sh, str(d))
    archive = next(p for p in tmp_path.iterdir() if p.name.startswith("proj dir."))
    remote_fs.remove(sh, str(d))
    assert not d.exists()
    remote_fs.extract(sh, str(archive))
    assert (d / "b.tex").read_bytes() == b"\\documentclass{article}"
    with pytest.raises(remote_fs.FsError):
        remote_fs.read_bytes(sh, str(d / "b.tex"), limit=4)


def test_list_dir_follows_link(tmp_path):
    real = tmp_path / "real"
    (real / "inside").mkdir(parents=True)
    (tmp_path / "link").symlink_to(real)
    assert [e.name for e in remote_fs.list_dir(LocalShell(), str(tmp_path / "link"))] == ["inside"]


@pytest.mark.parametrize("path", ["-delete", "-exec"])
def test_list_dir_of_a_path_like_an_option_deletes_nothing(tmp_path, monkeypatch, path):
    """find took a path that starts with "-" as its own words: listing "-delete" deleted everything in the folder the
    command ran in (the cluster's home)."""
    monkeypatch.chdir(tmp_path)  # where the 'cluster' command runs
    (tmp_path / "keep").mkdir()
    (tmp_path / "keep" / "work.txt").write_text("x")
    with pytest.raises(remote_fs.FsError):
        remote_fs.list_dir(LocalShell(), path)
    assert (tmp_path / "keep" / "work.txt").read_text() == "x"
    (tmp_path / path).mkdir()  # a folder really named so is listed as one
    (tmp_path / path / "in.txt").write_text("y")
    assert [e.name for e in remote_fs.list_dir(LocalShell(), path)] == ["in.txt"]
    assert (tmp_path / "keep" / "work.txt").read_text() == "x"


@pytest.mark.parametrize("path", ["!", "(", ")", ","])
def test_list_dir_of_a_path_like_finds_own_signs_lists_that_folder(tmp_path, monkeypatch, path):
    """find reads "!", "(", ")" and "," as its own words too, not as a folder (an agent's hpchub ls can name any)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "keep").mkdir()
    (tmp_path / path).mkdir()
    (tmp_path / path / "in.txt").write_text("y")
    assert [e.name for e in remote_fs.list_dir(LocalShell(), path)] == ["in.txt"]


def test_places(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "work").mkdir(parents=True)
    proj = tmp_path / "proj"
    proj.mkdir()
    (home / "project_pi").symlink_to(proj)
    (home / "dup").symlink_to(home / "work")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SCRATCH", str(home / "work"))
    monkeypatch.delenv("PROJECT", raising=False)
    monkeypatch.delenv("WORK", raising=False)
    got = [(p.label, p.path) for p in remote_fs.places(LocalShell())]
    assert got[0] == ("Home", str(home))
    assert ("scratch", str(home / "work")) in got and ("project_pi", str(home / "project_pi")) in got
    assert not any(label == "dup" for label, _ in got)  # same folder as scratch


def test_storage_names():
    P = remote_fs.Place
    wulver = [P("Home", "/home/me"), P("scratch/mygroup", "/scratch/mygroup/me"),
              P("project/mygroup", "/project/mygroup/me")]
    assert [p.label for p in remote_fs.storage(wulver)] == ["Home", "Scratch", "Project"]
    expanse = [P("Home", "/home/me"), P("projects/abc123", "/expanse/lustre/projects/abc123/me"),
               P("projects/abc", "/expanse/lustre/projects/abc/me"), P("work", "/work/me"),
               P("scratch/me", "/expanse/lustre/scratch/me/temp_project")]
    assert [p.label for p in remote_fs.storage(expanse)] == ["Home", "Project (abc123)", "Project (abc)", "Scratch"]


def test_storage_places_have_a_kind_for_the_app():
    """The app compares the kind and shows its own words for it; the English label stays for older apps."""
    P = remote_fs.Place
    found = remote_fs.storage([P("Home", "/home/jdoe"), P("projects/abc123", "/expanse/lustre/projects/abc123/jdoe"),
                               P("projects/abc", "/expanse/lustre/projects/abc/jdoe"),
                               P("scratch/jdoe", "/expanse/lustre/scratch/jdoe/temp_project")])
    assert [(p.kind, p.group) for p in found] == [("home", ""), ("project", "abc123"), ("project", "abc"),
                                                  ("scratch", "")]
    assert (P("Project (mygroup)", "/p").kind, P("Project (mygroup)", "/p").group) == ("project", "mygroup")
    assert P("project/mygroup", "/project/mygroup/jdoe").kind == ""  # the cluster's own name: no kind


class HomeShell:
    """A login that prints home for $HOME and counts the trips."""

    def __init__(self, home="/home/jdoe"):
        self.home, self.asked = home, 0

    def run(self, command, timeout=60, fast=None):
        self.asked += 1
        return subprocess.CompletedProcess(command, 0, self.home, "")


def test_home_is_asked_once_per_login():
    """The Files page's first listing and every editor tab under ~ (checked every 10 s) need $HOME: one trip to the
    cluster for it per login, not one per path."""
    sh = HomeShell()
    assert remote_fs.expand(sh, "~/a.py") == "/home/jdoe/a.py"
    assert remote_fs.expand(sh, "~") == "/home/jdoe" and remote_fs.home(sh) == "/home/jdoe"
    assert remote_fs.expand(sh, "/abs/b.py") == "/abs/b.py"
    assert sh.asked == 1
    other = HomeShell("/home/asmith")  # another login has its own
    assert remote_fs.expand(other, "~/a.py") == "/home/asmith/a.py" and other.asked == 1


def test_home_not_kept_when_nothing_came():
    sh = HomeShell("")
    assert remote_fs.home(sh) == "/" and remote_fs.home(sh) == "/"
    assert sh.asked == 2  # asked again: an empty answer is no answer
    sh.home = "/home/jdoe"
    assert remote_fs.home(sh) == "/home/jdoe"


def test_home_of_a_login_that_cant_be_kept():
    class Plain(HomeShell):
        __hash__ = None  # unhashable: works, asked each time

    sh = Plain()
    assert remote_fs.home(sh) == "/home/jdoe" and remote_fs.home(sh) == "/home/jdoe"
    assert sh.asked == 2


def test_home_failure_still_raises():
    class Broken(HomeShell):
        def run(self, command, timeout=60, fast=None):
            return subprocess.CompletedProcess(command, 255, "", "connection closed")

    with pytest.raises(remote_fs.FsError, match="connection closed"):
        remote_fs.home(Broken())


def test_parse_places_skips_junk():
    text = "Home\t/h\t/h\nbad line\nx\t/h2\t/h\n"
    assert [(p.label, p.path) for p in remote_fs.parse_places(text)] == [("Home", "/h")]


def test_long_work_stays_on_the_login_node_so_it_outlasts_the_job():
    class Ssh:
        def __init__(self):
            self.login, self.node = [], []

        def on_login(self, command, timeout=60, fast=None):
            self.login.append(command)
            return subprocess.CompletedProcess(command, 0, "", "")

        def run(self, command, timeout=60, fast=None):
            self.node.append(command)
            return subprocess.CompletedProcess(command, 0, "", "")
    ssh = Ssh()
    remote_fs.remove(ssh, "/scratch/jdoe/old")
    remote_fs.make_zip(ssh, "/scratch/jdoe/data")
    remote_fs.extract(ssh, "/scratch/jdoe/data.zip")
    assert len(ssh.login) == 3 and not ssh.node
    remote_fs.mkdir(ssh, "/scratch/jdoe/new")
    assert len(ssh.node) == 1



def test_move(tmp_path):
    sh = LocalShell()
    (tmp_path / "into" / "b.txt").parent.mkdir()
    (tmp_path / "into" / "b.txt").write_text("old")
    for name in ("a b.txt", "b.txt"):
        (tmp_path / name).write_text("new")
    (tmp_path / "sub" / "deep").mkdir(parents=True)
    why = remote_fs.move(sh, [str(tmp_path / "a b.txt"), str(tmp_path / "b.txt"), str(tmp_path / "sub")],
                         str(tmp_path / "into"))
    assert why == ["b.txt is already there"]
    assert (tmp_path / "into" / "a b.txt").read_text() == "new" and not (tmp_path / "a b.txt").exists()
    assert (tmp_path / "into" / "b.txt").read_text() == "old" and (tmp_path / "b.txt").exists()
    assert (tmp_path / "into" / "sub" / "deep").is_dir()
    sub = tmp_path / "into" / "sub"
    assert remote_fs.move(sh, [str(sub)], str(sub / "deep")) == ["sub can't go inside itself"]
    assert remote_fs.move(sh, [str(sub)], str(sub)) == ["sub can't go inside itself"]
    assert remote_fs.move(sh, [str(sub)], str(tmp_path / "into")) == []  # already there: nothing to do
    assert sub.is_dir()


# several items at once (2026-12-01: "I can't select multiple files ... or create a zip from them")

def test_zip_many_puts_one_folders_items_in_one_archive():
    cmd = remote_fs.zip_many_command(["/home/jdoe/draft/figures", "/home/jdoe/draft/main.tex"], "draft-files")
    assert cmd.startswith("cd /home/jdoe/draft && ")
    assert "zip -qry ./draft-files.zip ./figures ./main.tex" in cmd and "tar czf ./draft-files.tar.gz" in cmd
    assert "./draft-files.zip" in remote_fs.zip_many_command(["/a/x"], "draft-files.zip")  # no .zip.zip


@pytest.mark.parametrize("paths, name", [([], "x"), (["/a/x", "/b/y"], "x"), (["/a/x"], ""), (["/a/x"], "../up"),
                                         (["/a/x"], "..")])
def test_zip_many_refuses_mixed_folders_and_bad_names(paths, name):
    with pytest.raises(remote_fs.FsError):
        remote_fs.zip_many_command(paths, name)


def test_zip_many_never_takes_a_name_as_an_option(tmp_path):
    import shutil
    import subprocess
    import sys
    if sys.platform == "win32" or not shutil.which("tar") or not shutil.which("bash"):
        pytest.skip("the archive is made on the cluster: needs a Unix bash and tar")
    (tmp_path / "--checkpoint-action=exec=touch hacked").write_text("x")
    (tmp_path / "b.txt").write_text("y")
    cmd = remote_fs.zip_many_command([str(tmp_path / "--checkpoint-action=exec=touch hacked"),
                                      str(tmp_path / "b.txt")], "both")
    subprocess.run([shutil.which("bash"), "-c", cmd], check=True, capture_output=True)
    assert not (tmp_path / "hacked").exists()
    assert (tmp_path / "both.zip").exists() or (tmp_path / "both.tar.gz").exists()


# a list file that can't be read is kept next to itself before HPC Hub writes over it (2026-12-07: a half-written
# list was read as empty and the next save lost it for good)

def test_keep_bad_copy_never_writes_over_an_older_copy(tmp_path):
    sh = LocalShell()
    f = tmp_path / "my lists" / "projects.json"
    f.parent.mkdir()
    f.write_text('{"projects": [')
    assert remote_fs.keep_bad_copy(sh, str(f)) == f"{f}.bad"
    f.write_text('{"proj')
    assert remote_fs.keep_bad_copy(sh, str(f)) == f"{f}.bad2"
    assert (tmp_path / "my lists" / "projects.json.bad").read_text() == '{"projects": ['
    assert (tmp_path / "my lists" / "projects.json.bad2").read_text() == '{"proj'
    assert f.read_text() == '{"proj'  # the file itself is left as it is


def test_keep_bad_copy_copies_a_file_that_stays_unreadable_once(tmp_path):
    sh = LocalShell()
    f = tmp_path / "choices.json"
    f.write_text("[{")
    for _ in range(3):
        assert remote_fs.keep_bad_copy(sh, str(f)) == f"{f}.bad"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["choices.json", "choices.json.bad"]


def test_keep_bad_copy_says_when_it_cant(tmp_path):
    with pytest.raises(remote_fs.FsError):
        remote_fs.keep_bad_copy(LocalShell(), str(tmp_path / "gone.json"))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["ends in a newline\n", "\n\n", "two\n\n"])
def test_writing_a_file_whose_name_ends_in_a_newline_replaces_that_file(tmp_path, name):
    """write_bytes (and so Code's save) replaces the file it was given, whatever its name ends with."""
    f = tmp_path / name
    f.write_bytes(b"one\n")
    remote_fs.write_bytes(LocalShell(), str(f), b"two\n")
    assert f.read_bytes() == b"two\n" and sorted(p.name for p in tmp_path.iterdir()) == [name]



@pytest.mark.parametrize("name", ["ends in a newline\n", "\n", "dir\n/"])
def test_moving_a_file_whose_name_ends_in_a_newline_keeps_its_name(tmp_path, name):
    """Sibling of the write_bytes test above: files.move keeps every name as it is."""
    (tmp_path / "into").mkdir()
    src = tmp_path / name
    src.mkdir() if name.endswith("/") else src.write_bytes(b"x")
    assert remote_fs.move(LocalShell(), [str(tmp_path) + "/" + name], str(tmp_path / "into")) == []
    assert sorted(p.name for p in (tmp_path / "into").iterdir()) == [name.rstrip("/")]


@pytest.mark.parametrize("rest", ["bob/x", "bob", "jdoe2/notes", "nosuchuser-hpchub/x", "$(touch ran)/x", "a b/c"])
def test_expand_turns_only_your_own_tilde_into_your_home(tmp_path, monkeypatch, rest):
    """'~' and '~/x' are your home; '~name/x' is name's home (the cluster's to say), or
    the path as it was when there is no such user, never your home with 'name' glued on; nothing in it runs."""
    monkeypatch.setenv("HOME", str(tmp_path / "jdoe"))
    monkeypatch.chdir(tmp_path)
    sh = LocalShell()
    assert remote_fs.expand(sh, "~") == str(tmp_path / "jdoe")
    assert remote_fs.expand(sh, "~/x y") == str(tmp_path / "jdoe" / "x y")
    got = remote_fs.expand(sh, "~" + rest)
    assert not got.startswith(str(tmp_path / "jdoe")) and not (tmp_path / "ran").exists(), got
    assert got == "~" + rest or got.startswith("/"), got


def test_expand_finds_another_users_home():
    """root's home is the cluster's answer for ~root."""
    import pwd
    assert remote_fs.expand(LocalShell(), "~root/x") in ("~root/x", pwd.getpwnam("root").pw_dir.rstrip("/") + "/x")


@pytest.mark.xfail(strict=True, reason="a newline in a name is shown as a space, so two names read the same")
def test_a_move_that_stayed_put_names_the_file_as_it_is(tmp_path):
    """why a file stayed put names it so it can't be read as another one: a newline or tab in it shows as \\n or
    \\t, so "a\\nb" and "a b" read differently."""
    sh = LocalShell()
    (tmp_path / "into").mkdir()
    for name in ("a\nb", "a b", "tab\there"):
        (tmp_path / name).write_text("new")
        (tmp_path / "into" / name).write_text("old")
    why = remote_fs.move(sh, [str(tmp_path / n) for n in ("a\nb", "a b", "tab\there")], str(tmp_path / "into"))
    assert why == ['"a\\nb" is already there', "a b is already there", '"tab\\there" is already there']
