"""What the scripts that change people must never do: give a new account the numbers or rights of one removed, delete
what isn't theirs, or go on when a check can't be made. On the stand-in server of people_server.py."""

import os
import re

import pytest

from hpc_hub.core import people_scripts as p

from .people_server import KEY, _passwd, posix


@posix
def test_a_new_account_gets_a_number_nobody_has_or_had(server):
    def number(user):
        res, calls = server(p.add_script(user, "", "", False))
        assert res.returncode == 0, res.stdout + res.stderr
        return int(re.search(r"-u (\d+)", calls[0])[1])
    server(p.remove_script("ab12", False))  # the fake userdel leaves the line: 1001 is had and marked
    (server.fake / "passwd").write_text("jdoe:x:1000:1000::/home/jdoe:/bin/bash\n")
    assert (server.state.parent / "gone" / "1001").exists()
    (server.fake / "home" / "old").mkdir()  # the home of one removed without HPC Hub
    with (server.fake / "owners").open("a") as f:
        f.write(f"1002 {server.fake}/home/old\n")
    assert number("kpark") == 1003
    _passwd(server, "top:x:59999:59999::/home/top:/bin/bash")  # none left above: the first free from the start
    assert number("lee") == 1004


@posix
def test_remove_marks_the_number_before_the_account_goes(server):
    server.state.parent.mkdir()
    (server.state.parent / "gone").write_text("in the way")
    res, calls = server(p.remove_script("ab12", True))
    assert res.returncode == 1 and calls == []


@posix
@pytest.mark.parametrize("case", ["a link on the way", "inside, by a link", "a disk inside"])
def test_remove_sees_through_another_path_and_a_mounted_disk(server, case):
    fake, home = server.fake, server.fake / "home" / "ab12"
    (fake / "people").symlink_to(fake / "home")
    (home / "app").mkdir()
    if case == "a link on the way":
        _passwd(server, f"lee:x:1004:1004::{fake}/people/ab12:/bin/bash")
    elif case == "inside, by a link":
        _passwd(server, f"app:x:1005:1005::{fake}/people/ab12/app:/bin/bash")
    else:
        with (fake / "mounts").open("a") as f:
            f.write(f"23 22 0:21 / {home}/app rw - ext4 /dev/sdb1 rw\n")
    res, calls = server(p.remove_script("ab12", True))
    assert res.returncode == p.HOME_SHARED and calls == [], res.stdout + res.stderr


@posix
def test_a_key_file_that_is_a_pipe_is_refused_at_once(server):
    keys = server.fake / "home" / "ab12" / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    os.mkfifo(keys)
    res, _ = server(p.add_key_script("ab12", KEY))
    assert res.returncode == 1 and "is not a file" in res.stderr


@posix
def test_another_account_with_the_admins_own_number_is_the_admin_too(server):
    _passwd(server, "admin2:x:1000:1000::/home/jdoe:/bin/bash")
    server.env["SUDO_UID"] = "1000"
    for script in (p.remove_script("admin2", False), p.lock_script("admin2", True), p.sudo_script("admin2", False)):
        res, calls = server(script)
        assert res.returncode == 6 and calls == [], res.stdout + res.stderr


@posix
def test_remove_never_deletes_a_home_whose_parent_folder_is_theirs(server):
    with (server.fake / "owners").open("a") as f:
        f.write(f"1001 {server.fake}/home\n")
    res, calls = server(p.remove_script("ab12", True))
    assert res.returncode == p.HOME_OPEN and calls == [], res.stdout + res.stderr


@posix
@pytest.mark.parametrize("mode,safe", [(0o777, False), (0o775, False), (0o1777, True), (0o755, True)])
def test_a_folder_that_others_can_write_in_holds_no_home_we_make_or_delete(server, mode, safe):
    (server.fake / "home").chmod(mode)
    assert server(p.remove_script("ab12", True))[0].returncode == (0 if safe else p.HOME_OPEN)
    res, calls = server(p.add_script("kpark", "", KEY, False))
    assert res.returncode == (0 if safe else p.BASE_OPEN) and bool(calls) is safe, res.stdout + res.stderr


@posix
def test_one_change_of_a_person_at_a_time(server):
    import fcntl  # not on Windows
    (server.state.parent / "locks").mkdir(parents=True)
    with (server.state.parent / "locks" / "ab12").open("w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        for script in (p.remove_script("ab12", True), p.lock_script("ab12", True), p.lock_script("ab12", False),
                       p.add_key_script("ab12", KEY), p.sudo_script("ab12", True), p.sudo_script("ab12", False),
                       p.add_script("ab12", "", KEY, False)):
            res, calls = server(script)
            assert res.returncode == p.RUNNING and calls == [], res.stdout + res.stderr
        assert server(p.add_script("kpark", "", KEY, False))[0].returncode == 0
    assert server(p.lock_script("ab12", True))[0].returncode == 0


# -- a check that can't be made is not passed -----------------------------------------------------------------------

def _broken(server, tool):
    """tool is there and fails, whatever it is asked."""
    for folder in (server.tools, server.fake.parent / "bin"):
        (folder / tool).unlink(missing_ok=True)
    (server.tools / tool).write_text("#!/bin/sh\nexit 1\n")
    (server.tools / tool).chmod(0o755)


@posix
@pytest.mark.parametrize("tool", ["awk", "stat", "getent"])
def test_a_missing_or_broken_tool_stops_add_and_remove_before_anything_changes(server, tool):
    before = (server.fake / "passwd").read_text()
    _broken(server, tool)
    for script in (p.add_script("kpark", "", "", False), p.remove_script("ab12", True)):
        res, calls = server(script)
        assert res.returncode not in (0, p.HALF), res.stdout
        assert not [c for c in calls if not c.startswith("usermod --expiredate")]
    (server.tools / tool).unlink()
    for script in (p.add_script("kpark", "", "", False), p.remove_script("ab12", True), p.lock_script("ab12", True)):
        res, calls = server(script)
        assert res.returncode == p.NO_TOOL and calls == [] and f"needs {tool}," in res.stdout, res.stdout + res.stderr
        assert p.found(p.NO_TOOL, "ab12", res.stdout) == {"tool": tool}
    assert (server.fake / "passwd").read_text() == before


@posix
def test_a_number_is_free_as_a_user_and_as_a_group(server):
    def number(user):
        res, calls = server(p.add_script(user, "", "", False))
        assert res.returncode == 0, res.stdout + res.stderr
        return int(re.search(r"-u (\d+)", calls[0])[1])
    with (server.fake / "group").open("a") as f:
        f.write("extra:x:1002:\n")
    (server.fake / "home" / "old").mkdir()
    with (server.fake / "owners").open("a") as f:
        f.write(f"0 {server.fake}/home/old 1003\n")  # root's now, still in the old person's group
    (server.fake / "sudoers.d" / "ops").write_text("#1004 ALL=(ALL) ALL\n")  # sudo rights by number
    _passwd(server, f"amy:x:1001:1005::{server.fake}/home/amy:/bin/bash")
    server(p.remove_script("amy", False))
    assert (server.state.parent / "gone" / "1005").exists()
    assert number("zoe") == 1006


@posix
def test_an_account_that_got_another_group_number_is_undone(server):
    server.env["FAKE_GID"] = "1005"  # another program took the number in the same moment
    res, calls = server(p.add_script("kpark", "", KEY, True))
    assert res.returncode == 1 and calls == ["useradd -m -U -u 1002 -s /bin/bash -c  kpark", "userdel -r kpark"]


@posix
@pytest.mark.parametrize("line,refused", [
    ("kpark ALL=(ALL) NOPASSWD: ALL", True), ("  jdoe, kpark ALL = ALL", True), ("%kpark ALL=ALL", True),
    ("User_Alias OPS = ab12, kpark", True), ("# kpark ALL=(ALL) ALL", False), ("kpark2 ALL=(ALL) ALL", False),
    ("ab12 ALL=(kpark) /bin/ls", False), ("ab12 ALL=(ALL) /bin/su - kpark", False),
    ("Defaults:kpark !lecture", False)])
def test_sudo_rights_from_before_stop_add_and_the_file_is_named(server, line, refused):
    file = server.fake / "sudoers.d" / "90-old"
    file.write_text(line + "\n")
    res, calls = server(p.add_script("kpark", "", "", False))
    if refused:
        assert res.returncode == p.OLD_SUDO and calls == [] and p.found(p.OLD_SUDO, "kpark", res.stdout) == {
            "file": str(file)}
    else:
        assert res.returncode == 0, res.stdout + res.stderr
    assert file.read_text() == line + "\n"


@posix
def test_files_of_others_stop_remove_and_open_the_account_again(server):
    (server.fake / "others").write_text(f"{server.fake}/home/ab12/a\x1b[2Jb\n{server.fake}/home/ab12/c\n")
    res, calls = server(p.remove_script("ab12", True))
    assert res.returncode == p.HOME_OTHERS and "\x1b" not in res.stdout  # a file's name can't drive a terminal
    assert p.found(p.HOME_OTHERS, "ab12", res.stdout) == {"n": "2", "path": f"{server.fake}/home/ab12/a?[2Jb"}
    assert calls == ["usermod --expiredate 1 ab12", "usermod --expiredate  ab12"]
    (server.fake / "others").unlink()
    (server.fake / "find-fails").touch()
    res, calls = server(p.remove_script("ab12", True))
    assert res.returncode == 1 and calls == ["usermod --expiredate 1 ab12", "usermod --expiredate  ab12"]


@posix
def test_nothing_in_proc_counts_as_busy(server):
    (server.fake / "proc" / "1").rmdir()
    assert server(p.remove_script("ab12", False))[0].returncode == p.BUSY


# -- Lock and Unlock ------------------------------------------------------------------------------------------------

def _end(server):
    return next(x for x in (server.fake / "shadow").read_text().splitlines() if x.startswith("ab12:")).split(":")[7]


@posix
def test_the_end_date_from_before_a_lock_comes_back(server):
    shadow = server.fake / "shadow"
    shadow.write_text("ab12:!:20000:::::47147:\n")
    server(p.lock_script("ab12", True))
    server(p.lock_script("ab12", True))
    assert _end(server) == "1"
    res, _ = server(p.lock_script("ab12", False))
    assert res.returncode == 0 and _end(server) == "47147"
    server(p.lock_script("ab12", True))
    shadow.write_text("ab12:!:20000:::::47200:\n")  # the admin set another one since
    server(p.lock_script("ab12", False))
    assert _end(server) == "47200"
    shadow.write_text("ab12:!:20000:::::18000:\n")  # long past
    server(p.lock_script("ab12", True))
    res, _ = server(p.lock_script("ab12", False))
    assert res.returncode == p.ENDED and _end(server) == "18000"


@posix
def test_a_lock_that_fails_leaves_no_trace_of_itself(server):
    server.state.parent.mkdir()
    server.state.mkdir()  # something in the way
    res, calls = server(p.lock_script("ab12", True))
    assert res.returncode == 1 and calls == [] and "is not a file" in res.stderr
    assert not (server.state.parent / "locked" / "ab12").exists() and not list(server.state.iterdir())
    server.state.rmdir()
    (server.fake / "usermod-fails").touch()
    res, _ = server(p.lock_script("ab12", True))
    assert res.returncode == 1 and server.state.read_text() == ""
    assert not (server.state.parent / "locked" / "ab12").exists()


# -- keys and half done ---------------------------------------------------------------------------------------------

@posix
@pytest.mark.parametrize("before,code", [
    ('command="false",restrict ', p.KEY_LIMITS), ('command="echo a b" ', p.KEY_LIMITS), ("  ", p.ALREADY),
    ("#", 0)])
def test_a_key_with_limits_is_told_apart_and_its_line_stays(server, before, code):
    keys = server.fake / "home" / "ab12" / ".ssh" / "authorized_keys"
    keys.parent.mkdir()
    keys.write_text(before + KEY + "\n")
    res, _ = server(p.add_key_script("ab12", KEY))
    assert res.returncode == code, res.stdout + res.stderr
    assert keys.read_text() == before + KEY + "\n" + (KEY + "\n" if code == 0 else "")
    if code == p.KEY_LIMITS:
        assert not server.state.exists()  # not said to have a key they can sign in with


@posix
def test_an_add_that_fails_after_the_account_is_made_says_so(server):
    (server.fake / "usermod-fails").touch()
    res, _ = server(p.add_script("kpark", "", KEY, True))
    assert res.returncode == p.HALF and "is on this server now" in res.stdout
    assert server.state.read_text() == "kpark\t1\t0\n"


@posix
def test_a_useradd_that_fails_and_leaves_the_account_is_said(server):
    (server.fake / "no-home").touch()
    res, _ = server(p.add_script("kpark", "", KEY, False))
    assert res.returncode == p.HALF and server.state.read_text() == "kpark\t0\t0\n"
    # not this run's account: one with another number, made in the same moment
    server.env["FAKE_GID"] = "1005"
    res, calls = server(p.add_script("lee", "", KEY, False))
    assert res.returncode == p.EXISTS and not [c for c in calls if c.startswith("userdel")]
    assert "lee" not in server.state.read_text()


def test_every_helper_a_script_calls_is_in_it():
    from hpc_hub.core.people_shell import HELPERS
    for script in (p.add_script("kpark", "", KEY, True), p.add_key_script("kpark", KEY), p.lock_script("kpark", True),
                   p.lock_script("kpark", False), p.sudo_script("kpark", True), p.sudo_script("kpark", False),
                   p.remove_script("kpark", True)):
        text = script.split("; umask 022;")[1]
        for name, _ in HELPERS[2:]:
            if re.search(rf"(?:^|[;|&{{!'] ?|then |do |else |if |while ){name}(?: |;|$)", text):
                assert f"{name}() {{" in text, name
