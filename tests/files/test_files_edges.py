"""Edge cases for files on a cluster (feature-test-plan A12): odd names through list, write, read, rename and move in
a real bash, archives that try to leave their folder, the size line, and where a download lands."""

import io
import os
import random
import re
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path, PureWindowsPath

import pytest

from hpc_hub.api.methods import files_local
from hpc_hub.core import downloads
from hpc_hub.files import remote_fs, status
from tests.helpers import CASES, GNU_PATH, SHELL_CHARS, LocalShell, on_linux_cluster, random_text

# find -printf, readlink -f, GNU tar: macOS runs these with Homebrew's GNU tools first in PATH (tests/conftest.py)
gnu = pytest.mark.gnu
no_gnu = pytest.mark.skipif(sys.platform == "darwin" and not GNU_PATH, reason="gnu: needs Homebrew's GNU tools")
NAME_CHARS = SHELL_CHARS.replace("/", "").replace("\n", "")  # what a file name can hold, short of a newline


def odd_name(rng, most: int = 16) -> str:
    while (name := random_text(rng, most, NAME_CHARS)) in (".", ".."):
        pass
    return name


@on_linux_cluster
@gnu
@no_gnu
def test_odd_names_round_trip_through_write_list_read_and_rename(tmp_path):
    """A12 "names round-trip through list/rename/download": quotes, $, backticks, spaces, tabs, a leading dash, emoji.
    The listing shows the file under its own name, reads give back what was written, a rename lands on the new one."""
    rng, sh = random.Random(1201), LocalShell()
    for i in range(40):
        name, data = odd_name(rng), bytes(rng.randrange(256) for _ in range(rng.randint(0, 64)))
        folder = tmp_path / f"case{i}"
        folder.mkdir()
        remote_fs.write_bytes(sh, str(folder / name), data)
        assert [e.name for e in remote_fs.list_dir(sh, str(folder))] == [name], (i, name)
        assert remote_fs.read_bytes(sh, str(folder / name)) == data, (i, name)
        new = "renamed " + odd_name(rng)
        remote_fs.rename(sh, str(folder / name), str(folder / new))
        assert [(e.name, e.size) for e in remote_fs.list_dir(sh, str(folder))] == [(new, len(data))], (i, name, new)


@on_linux_cluster
@gnu
@no_gnu
@pytest.mark.xfail(strict=True, reason="list_dir prints one entry per line (find -printf '...%f\\n'), so a file named "
                   "'a\\nb' (legal on Linux) is listed as 'a', a file that isn't there; Delete or Open then acts on "
                   "the wrong name, and on a real 'a' when one exists")
def test_a_name_with_a_newline_is_never_listed_as_another_file(tmp_path):
    """A12: "File names with newline". The listing may leave such a file out, but never shows a name that isn't
    in the folder."""
    (tmp_path / "a\nb").write_text("x")
    listed = [e.name for e in remote_fs.list_dir(LocalShell(), str(tmp_path))]
    assert all((tmp_path / n).exists() for n in listed) and listed.count("a") == 0, listed


def test_parse_listing_keeps_every_good_line_among_junk():
    """A listing line that can't be read is left out and logged (parse_listing), never the ones around it."""
    rng = random.Random(1202)
    for i in range(CASES):
        good = {}
        lines = []
        for _ in range(rng.randint(0, 6)):
            name = odd_name(rng)
            if name in good:
                continue
            good[name] = (rng.choice("dfl"), rng.randrange(10 ** 12))
            lines.append(f"{good[name][0]}\t{good[name][1]}\t{rng.uniform(0, 2e9)}\t{name}")
            for _ in range(rng.randint(0, 2)):
                lines.append(random_text(rng, 30))
        got = {e.name: (e.kind, e.size) for e in remote_fs.parse_listing("\n".join(lines))}
        assert all(got.get(n) == v for n, v in good.items()), (i, lines)


@on_linux_cluster
@gnu
@no_gnu
def test_move_never_writes_over_what_is_in_the_folder(tmp_path):
    """files.move: "never over something there"; what is taken stays put and is named."""
    rng, sh = random.Random(1203), LocalShell()
    for i in range(25):
        names = list({odd_name(rng, 10).lower() for _ in range(rng.randint(1, 5))})  # lower: macOS ignores case
        src, dst = tmp_path / f"src{i}", tmp_path / f"dst{i}"
        src.mkdir()
        dst.mkdir()
        taken = {n for n in names if rng.random() < 0.4}
        for n in names:
            (src / n).write_text("new")
        for n in taken:
            (dst / n).write_text("old")
        why = remote_fs.move(sh, [str(src / n) for n in names], str(dst))
        for n in names:
            assert (dst / n).read_text() == ("old" if n in taken else "new"), (i, n)
            assert (src / n).exists() == (n in taken), (i, n)
        assert len(why) == len(taken), (i, why)


@on_linux_cluster
@gnu
@no_gnu
@pytest.mark.parametrize("kind", ["tar.gz", "zip"])
def test_extract_never_writes_outside_the_archives_folder(tmp_path, kind):
    """A12: "zip with ../ entries (must not escape)". An archive from someone else holds ../, an absolute path and a
    link out followed by a file through it: nothing lands outside the folder it is unpacked in."""
    if kind == "zip" and not shutil.which("unzip"):
        pytest.skip("unzip is on the clusters, not on this machine")
    inside, outside = tmp_path / "inbox", tmp_path / "outside"
    inside.mkdir()
    outside.mkdir()
    archive = inside / f"from-someone.{kind}"
    data = b"pwned"
    if kind == "zip":
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("../up.txt", data)
            z.writestr("../outside/in.txt", data)
            z.writestr("ok.txt", b"fine")
    else:
        with tarfile.open(archive, "w:gz") as t:
            link = tarfile.TarInfo("out")
            link.type, link.linkname = tarfile.SYMTYPE, str(outside)
            t.addfile(link)
            for member in ("out/evil.txt", "../up.txt", str(outside / "abs.txt"), "ok.txt"):
                info = tarfile.TarInfo(member)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
    try:
        remote_fs.extract(LocalShell(), str(archive))
    except remote_fs.FsError:  # tar refusing a member is fine: the point is where the others went
        pass
    assert list(outside.iterdir()) == [] and not (tmp_path / "up.txt").exists()
    assert (inside / "ok.txt").exists()


@on_linux_cluster
@gnu
@no_gnu
def test_zip_and_extract_give_back_odd_names(tmp_path):
    """Zip then Extract on the cluster gives back the same files under the same names (zip, or tar without it). No
    tabs: Info-ZIP's unzip drops control characters from names unless given -^ (unzip(1))."""
    rng, sh = random.Random(1204), LocalShell()
    chars = NAME_CHARS.replace("\t", "")
    for i in range(8):
        top = tmp_path / f"c{i}" / ("p" + random_text(rng, 8, chars))
        (top / "sub").mkdir(parents=True)
        want = {}
        for _ in range(4):
            n = random_text(rng, 10, chars).lower()  # macOS ignores case
            if n in (".", ".."):
                continue
            want[f"sub/{n}"] = n.encode()
            (top / "sub" / n).write_bytes(n.encode())
        remote_fs.make_zip(sh, str(top))
        archive = next(p for p in top.parent.iterdir() if p != top)
        shutil.move(str(top), str(tmp_path / f"was{i}"))
        remote_fs.extract(sh, str(archive))
        got = {str(p.relative_to(top)): p.read_bytes() for p in top.rglob("*") if p.is_file()}
        assert got == want, (i, top.name)


def test_remove_refuses_any_path_that_is_root_or_home():
    """files.delete says "Refusing to delete that" for a top folder however it is written, before it asks the
    cluster anything (the stand-in raises if asked)."""
    rng = random.Random(1205)
    for i in range(CASES):
        bits = [rng.choice(["", ".", "~", "", "."]) for _ in range(rng.randint(0, 4))]
        if rng.random() < 0.5:
            bits.insert(rng.randint(0, len(bits)), rng.choice(["home", "scratch", "jdoe", "project"]))
        path = rng.choice(["/", "", "~/"]) + "/".join(bits) + rng.choice(["", "/", "//"])
        with pytest.raises(remote_fs.FsError, match="Refusing to delete that"):
            remote_fs.remove(None, path)  # None: no cluster is asked


def test_size_text_is_powers_of_1000_within_rounding():
    """files/status.size_text: "1.2 MB: powers of 1000"; the shown number is the size to one decimal."""
    rng = random.Random(1206)
    units = {"kB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}
    for _ in range(CASES):
        n = rng.choice([rng.randrange(1000), rng.uniform(1e3, 1e16)])
        said = str(status.size_text(n))
        if n < 1000:
            assert said in (f"{int(n)} bytes", f"{int(n)} byte"), (n, said)
            continue
        m = re.fullmatch(r"(\d+\.\d) (kB|MB|GB|TB)", said)
        assert m, (n, said)
        shown = float(m.group(1)) * units[m.group(2)]
        assert abs(shown - n) <= 0.05 * units[m.group(2)] + 1e-6 * n, (n, said)
        assert m.group(2) == "TB" or float(m.group(1)) < 1000, (n, said)


# -- where a download lands --------------------------------------------------------------------------------------

def _dirs(home: Path, text: bytes):
    (home / ".config").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "user-dirs.dirs").write_bytes(text)


def test_downloads_folder_reads_user_dirs_as_its_man_page_says(tmp_path):
    """man user-dirs.dirs: lines starting with # are comments; a value is "$HOME/path" or an absolute "/path"
    in double quotes. A comment never moves Downloads, a name with spaces or a path elsewhere does."""
    home = tmp_path / "home"
    kw = {"home": home, "platform": "linux", "env": {}}
    (home / "My Downloads").mkdir(parents=True)
    elsewhere = tmp_path / "data" / "dl"
    elsewhere.mkdir(parents=True)
    _dirs(home, b'# XDG_DOWNLOAD_DIR="$HOME/My Downloads"\n')
    assert downloads.downloads(**kw) == home / "Downloads"
    _dirs(home, b'XDG_DESKTOP_DIR="$HOME/Desktop"\nXDG_DOWNLOAD_DIR="$HOME/My Downloads"\n')
    assert downloads.downloads(**kw) == home / "My Downloads"
    _dirs(home, f'XDG_DOWNLOAD_DIR="{elsewhere}"\n'.encode())
    assert downloads.downloads(**kw) == elsewhere
    _dirs(home, b'XDG_MUSIC_DIR="$HOME/M\xfcsik"\n\xff\xfe junk\nXDG_DOWNLOAD_DIR="$HOME/My Downloads"\n')
    assert downloads.downloads(**kw) == home / "My Downloads"  # bytes that aren't UTF-8 elsewhere in the file
    env = {"XDG_CONFIG_HOME": str(tmp_path / "nowhere")}  # set to a folder that isn't there: no setting
    assert downloads.downloads(home=home, platform="linux", env=env) == home / "Downloads"


def test_a_cluster_file_name_is_always_one_name_in_the_folder_on_windows():
    """own_name on Windows: a name someone chose in a shared folder never becomes a path out of Downloads
    ("..\\..\\Startup\\x.bat", "C:x.bat"), a device (con.pdf), or a name Windows would cut (trailing dot or space)."""
    rng = random.Random(1207)
    chars = NAME_CHARS + "\\:.. CONcon\x01\x1f"
    for i in range(CASES * 3):
        name = rng.choice(["", "con", "AUX", "lpt3", "..\\", "C:"]) + random_text(rng, 12, chars)
        got = files_local.own_name(name, windows=True)
        if not got:
            continue
        p = PureWindowsPath(got)
        assert p.name == got and not p.drive and not p.root, (i, name, got)
        assert not files_local.BAD_IN_NAME.search(got) and not got.endswith((".", " ")), (i, name, got)
        assert got.split(".")[0].upper() not in files_local.WINDOWS_DEVICES, (i, name, got)


@pytest.mark.skipif(sys.platform == "win32", reason="names Linux and macOS allow (a tab, a colon), Windows not")
def test_a_cluster_file_name_stays_as_it_is_elsewhere_and_never_leaves_the_folder(tmp_path):
    """own_name off Windows: a name from the cluster stays as it is (run_12:30.log), but never "." or ".."; and the
    free name found for it is new and in the folder (a download never overwrites)."""
    rng = random.Random(1208)
    for i in range(CASES):
        name = odd_name(rng)
        assert files_local.own_name(name, windows=False) == name, (i, name)
    for bad in ("", ".", "..", "a/b", "a\0b"):
        assert files_local.own_name(bad, windows=False) == ""
    folder = tmp_path / "dl"
    folder.mkdir()
    for i in range(60):
        name = rng.choice(["notes.txt", ".bashrc", "a.tar.gz", "run (1).log", odd_name(rng, 6)])
        target = files_local.free_name(folder, name)
        assert target.parent == folder and not target.exists() and not target.is_symlink(), (i, name, target)
        target.write_text("x")
    assert len(os.listdir(folder)) == 60
