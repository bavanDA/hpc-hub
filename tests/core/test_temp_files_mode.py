"""Temp files on a cluster are only yours before anything is in them, also in a folder that hands down its own access:
there mktemp gives 644 (a folder: 755). A stand-in mktemp does the same here."""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from hpc_hub.agents import ask_all
from hpc_hub.agents.guard_files import remote_lock
from hpc_hub.api.methods.latex import github
from hpc_hub.code import edit
from hpc_hub.compute import limits
from hpc_hub.core import fastshell, ssh_keys
from hpc_hub.files import remote_fs
from hpc_hub.latex import box
from hpc_hub.multirun import mailbox

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the stand-in cluster needs GNU stat; clusters run "
                                                                "Linux")
SECRET = b"password = made-up\n"
NEW = SECRET * 3


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tool(bin_, name: str, body: str) -> None:
    """A stand-in for a program; $REAL is the real one."""
    (bin_ / name).write_text(f"#!/bin/bash\nREAL={shutil.which(name, path='/usr/bin:/bin') or 'none'}\n{body}\n")
    (bin_ / name).chmod(0o755)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """home, tmp and work, with a mktemp whose files and folders are open to others; made lists them."""
    # work is where the tests run, also a folder that hands down an access list; home and tmp are never in such a one
    elsewhere = tempfile.TemporaryDirectory()
    for name in ("work", "bin"):
        (tmp_path / name).mkdir()
    for name in ("home", "tmp"):
        (Path(elsewhere.name) / name).mkdir()
        (tmp_path / name).symlink_to(Path(elsewhere.name) / name)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    tool(tmp_path / "bin", "mktemp", f"""made=$("$REAL" "$@") || exit 1
if [ -d "$made" ]; then chmod 755 "$made"; else chmod 644 "$made"; fi
echo "$made" >> {tmp_path}/made
printf '%s\\n' "$made\"""")
    old = os.umask(0o022)
    yield tmp_path
    os.umask(old)
    elsewhere.cleanup()


def private(world, name="private.txt", data=b"one\n", mode=0o600):
    f = world / "work" / name
    f.write_bytes(data)
    f.chmod(mode)
    return f


def mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def holds(world, inside=("home", "tmp", "work")) -> dict[str, int]:
    """Each file there with some of the new text in it, and its mode."""
    return {str(p.relative_to(world)): mode(p) for d in inside for p in (world / d).rglob("*")
            if p.is_file() and SECRET in p.read_bytes()}


def half_way(world, script: str, args: list[str], look, data: bytes = NEW):
    """Run script with half of data on its stdin, call look() once that is on the cluster, then send the rest."""
    p = subprocess.Popen(["bash", "-c", script, "_", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    p.stdin.write(data[:len(SECRET) + 5])
    p.stdin.flush()
    end = time.time() + 20
    while not holds(world) and p.poll() is None and time.time() < end:
        time.sleep(0.05)
    seen = look()
    out, err = p.communicate(data[len(SECRET) + 5:], timeout=30)
    return seen, p.returncode, out, err


SAVE = lambda f, was=b"one\n": (edit.SAVE_SH, [str(f), sha(was), "0", str(len(NEW)), sha(NEW)])  # noqa: E731
WRITE = lambda f: (remote_fs.SAVE_STEPS_SH + 'save_file "$1" "$2" "$3"', [str(f), str(len(NEW)), sha(NEW)])  # noqa: E731
CREATE = lambda f: (edit.NEW_SH, [str(f), str(len(NEW)), sha(NEW)])  # noqa: E731


@pytest.mark.parametrize("save", [SAVE, WRITE], ids=["editor", "write_bytes"])
@pytest.mark.parametrize("keep", [0o600, 0o640, 0o444], ids=oct)
def test_the_text_on_its_way_is_only_yours_and_the_file_keeps_its_mode(world, save, keep):
    f = private(world, mode=keep)
    seen, code, _, err = half_way(world, *save(f), lambda: holds(world))
    assert code == 0, err
    # 600, or as open as the file itself where a list lets the same people in to both
    assert seen and all(m in (0o600, keep | stat.S_IWUSR) for m in seen.values()), seen
    assert f.read_bytes() == NEW and mode(f) == keep
    assert [p.name for p in (world / "work").iterdir()] == ["private.txt"] and not list((world / "tmp").iterdir())


@pytest.mark.parametrize("save", [CREATE, WRITE], ids=["new file", "write_bytes"])
def test_a_new_file_is_closed_until_it_is_whole(world, save):
    f = world / "work" / "new.txt"
    seen, code, _, err = half_way(world, *save(f), lambda: holds(world))
    assert code == 0, err
    assert seen and set(seen.values()) == {0o600}, seen
    assert f.read_bytes() == NEW and mode(f) == 0o644 and f.stat().st_nlink == 1
    assert [p.name for p in (world / "work").iterdir()] == ["new.txt"]


def test_the_old_text_of_a_file_written_itself_is_only_yours(world):
    """A file with a second name is written itself: a copy of the old text waits meanwhile."""
    f = private(world, data=SECRET)
    os.link(f, world / "work" / "other.txt")
    tool(world / "bin", "rm", "exit 0")  # what was made stays, to be looked at
    script, args = SAVE(f, SECRET)
    data = b"new\n"
    args[3:] = [str(len(data)), sha(data)]
    r = subprocess.run(["bash", "-c", script, "_", *args], input=data, capture_output=True, timeout=60)
    assert r.returncode == 0 and f.read_bytes() == data, r.stderr
    copies = holds(world)
    assert copies and all(m == 0o600 for m in copies.values()), copies


def test_a_chmod_that_fails_saves_nothing_and_says_so(world):
    f = private(world)
    tool(world / "bin", "chmod", "case $* in *600*) exit 1;; esac; exec \"$REAL\" \"$@\"")
    for script, args in (SAVE(f), WRITE(f), CREATE(world / "work" / "new.txt")):
        r = subprocess.run(["bash", "-c", script, "_", *args], input=NEW, capture_output=True, timeout=60)
        assert r.returncode != 0 and b"only you can read" in r.stderr, r.stderr
        assert not r.stdout and holds(world) == {}
    assert f.read_bytes() == b"one\n" and [p.name for p in (world / "work").iterdir()] == ["private.txt"]
    assert not list((world / "tmp").iterdir())


def listed(world, where: str, same: bool = False) -> None:
    """New files in where get an access list that chmod leaves; same: the files of the person have it too."""
    tool(world / "bin", "ls", f"""out=$("$REAL" "$@") || exit
case $* in *-ld*{where}*) out=$(printf '%s\\n' "$out" | sed 's/^\\(..........\\)[.]*/\\1+/');; esac
printf '%s\\n' "$out\"""")
    tool(world / "bin", "getfattr", f"""case $* in *posix_acl_access*) exit 1;; esac
for f; do :; done
case $f in *hpchub-*|*/new-*) ;; *) [ -n "{'same' if same else ''}" ] || exit 1;; esac
printf 'name\\nlist\\n'""")


def test_a_file_with_the_same_list_is_saved_beside_it(world):
    """Nobody new can read it there, so a home and a TMPDIR with lists don't stop a save."""
    f = private(world, mode=0o640)
    listed(world, "", same=True)
    seen, code, _, err = half_way(world, *SAVE(f), lambda: holds(world))
    assert code == 0, err
    assert list(seen.values()) == [0o640] and next(iter(seen)).startswith("work/"), seen
    assert f.read_bytes() == NEW and mode(f) == 0o640


def test_text_goes_elsewhere_when_an_access_list_stays_on_the_file(world):
    """chmod leaves the people an NFSv4 list names; ls shows a + for one."""
    f = private(world)
    listed(world, "/work/")
    seen, code, _, err = half_way(world, *SAVE(f), lambda: holds(world))
    assert code == 0, err
    assert len(seen) == 1 and all(n.startswith("tmp/") and m == 0o600 for n, m in seen.items()), seen
    assert f.read_bytes() == NEW and mode(f) == 0o600
    new = world / "work" / "new.txt"  # it gets that list too, so there it is made in place
    seen, code, _, err = half_way(world, *CREATE(new), lambda: holds(world, ("work", "tmp")))
    assert code == 0 and new.read_bytes() == NEW, err


def test_a_list_everywhere_saves_nothing(world):
    f = private(world)
    listed(world, "")
    script, args = SAVE(f)
    r = subprocess.run(["bash", "-c", script, "_", *args], input=NEW, capture_output=True, timeout=60)
    assert r.returncode != 0 and b"only you can read" in r.stderr and f.read_bytes() == b"one\n"
    assert holds(world) == {}


def test_a_copy_of_an_unreadable_list_is_never_more_open(world):
    f = private(world, "list.json", SECRET)
    tool(world / "bin", "cp", f"""for to; do :; done
stat -c %a "$to" > {world}/before; exec "$REAL" "$@\"""")
    r = subprocess.run(["bash", "-c", remote_fs.KEEP_BAD_SH, "keep", str(f)], capture_output=True, text=True)
    assert r.stdout == f"{f}.bad" and (world / "before").read_text() == "600\n", r.stderr
    assert mode(f"{f}.bad") == 0o600 and (world / "work/list.json.bad").read_bytes() == SECRET


def folder_modes(world, name: str, command: str) -> None:
    """Note the mode of each temp folder at the time a program of the script runs."""
    tool(world / "bin", name, f"while read -r d; do [ ! -d \"$d\" ] || stat -c %a \"$d\"; done < {world}/made "
                              f">> {world}/modes\n{command}")


def test_the_folders_of_other_scripts_are_only_yours(world):
    folder_modes(world, "sinfo", "exit 1")
    subprocess.run(["bash", "-c", limits.FETCH], capture_output=True, timeout=60)
    folder_modes(world, "curl", "exit 1")
    subprocess.run(["bash", "-c", github.install_gh()], capture_output=True, timeout=60)
    r = subprocess.run(["bash", "-c", ask_all.write_command()], input=NEW, capture_output=True, timeout=60)
    assert r.returncode == 0 and mode(r.stdout.decode().strip()) == 0o700
    modes = (world / "modes").read_text().split()
    assert len(modes) >= 2 and set(modes) == {"700"}, modes
    r = subprocess.run(["bash", "-s", "word"], input=fastshell.START + 'stat -c %a "$T"\n', capture_output=True,
                       text=True, timeout=60)
    assert r.stdout == "word\n700\n"
    own = box.GUARD[box.GUARD.index("own() {"):box.GUARD.index("\nin=\n")]
    r = subprocess.run(["bash", "-c", f"p=/nowhere; {own}\nown && stat -c %a \"$tmp\""], capture_output=True, text=True)
    assert r.stdout == "700\n", r.stderr


def test_copies_of_the_key_list_are_only_yours(world):
    keys = world / "home/.ssh/authorized_keys"
    keys.parent.mkdir()
    keys.write_bytes(b"ssh-ed25519 AAAA jdoe@" + SECRET)
    keys.chmod(0o600)
    os.link(keys, keys.with_name("second"))  # written in place, with copies beside it
    tool(world / "bin", "rm", "exit 0")
    tool(world / "bin", "cp", f"""for to; do :; done
stat -c %a "$to" >> {world}/before; exec "$REAL" "$@\"""")
    r = subprocess.run(["sh", "-c", ssh_keys.authorize_command("ssh-ed25519 BBBB hpc-hub-phone")], capture_output=True)
    assert r.returncode == 0 and b"BBBB" in keys.read_bytes(), r.stderr
    copies = holds(world)
    assert len(copies) > 2 and set(copies.values()) == {0o600}, copies
    assert set((world / "before").read_text().split()) == {"600"}


def test_an_answer_is_closed_before_it_is_written(world):
    tool(world / "bin", "base64", f"stat -c %a \"$HOME\"/{mailbox.FOLDER}/.res-*.tmp >> {world}/before; "
                                  "exec \"$REAL\" \"$@\"")
    rid = "0" * 32 if mailbox.ID.fullmatch("0" * 32) else "20261222-120000-abcdef"
    r = subprocess.run(["bash", "-c", mailbox.answer_command(rid, {"ok": True})], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (world / "before").read_text() == "600\n"
    [answer] = (world / "home").joinpath(mailbox.FOLDER).glob("res-*.json")
    assert mode(answer) == 0o600 and json.loads(answer.read_text())["ok"]


def test_agent_settings_are_closed_before_they_are_written(world, monkeypatch):
    """The new settings, the .bak beside them, and the copy of a file that can't be read."""
    path = world / "home/.claude/settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"env": {"KEY": "made-up"}}))
    path.chmod(0o600)
    seen = {}

    def noting(real, to):
        def run(*args, **kwargs):
            seen[str(to(args))] = mode(to(args)) if os.path.exists(to(args)) else None
            return real(*args, **kwargs)
        return run

    monkeypatch.setattr(remote_lock.json, "dump", noting(json.dump, lambda a: a[1].name))
    monkeypatch.setattr(remote_lock.shutil, "copyfile", noting(shutil.copyfile, lambda a: a[1]))
    remote_lock._edit_settings(str(path), lambda s: {**s, "a": 1})
    assert json.loads(path.read_text())["a"] == 1 and mode(path) == 0o600 and mode(f"{path}.bak") == 0o600
    kept = remote_lock.keep_bad_copy(str(path))
    assert mode(kept) == 0o600
    assert seen == {f"{path}.new": 0o600, f"{path}.bak": 0o600, kept: 0o600}
