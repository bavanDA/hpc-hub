"""People on a real server: every change is made through the app's own calls (api/methods/people.py) and then looked
at on the server itself, as root and as the person."""

import subprocess
import time

import pytest

from hpc_hub.api.methods import people

from .conftest import public
from .server import ADMIN_GROUP, in_terminal


def row(lab: str, user: str) -> dict:
    return next(p for p in people.list_people(lab)["people"] if p["user"] == user)


def test_the_list_is_the_people_on_it(server, lab):
    got = people.list_people(lab)
    assert got["you"] == "jdoe" and got["admin"] and got["group"] == ADMIN_GROUP[server.system]
    assert [(p["user"], p["name"], p["sudo"], p["you"]) for p in got["people"]] == [
        ("jdoe", "Jane Doe", True, True), ("asmith", "Ann Smith", True, False), ("ndoe", "Nora Doe", False, False)]


def test_a_person_with_a_key_signs_in_with_it(server, lab, keys):
    kim = keys("kpark")
    assert people.add(lab, "kpark", "Kim Park", public(kim), False) == {"done": True, "text": "kpark added."}
    assert server.signs_in("kpark", kim) and not server.signs_in("kpark", keys("ndoe"))
    home = server.home("kpark")
    assert server.out(f"stat -c '%U %a' {home} {home}/.ssh {home}/.ssh/authorized_keys").splitlines() == [
        "kpark 700", "kpark 700", "kpark 600"]
    assert server.as_person("ndoe", keys("ndoe"), f"ls {home}").returncode != 0  # closed to everyone else
    assert server.out("getent shadow kpark | cut -d: -f2").startswith("!")  # no password was made
    kpark = row(lab, "kpark")
    assert kpark["name"] == "Kim Park" and kpark["key"] is True and not kpark["sudo"] and not kpark["locked"]


def test_a_person_without_a_key_waits_for_it(server, lab, keys):
    kim = keys("kpark")
    people.add(lab, "kpark", "Kim Park", "", False)
    assert row(lab, "kpark")["key"] is False and not server.signs_in("kpark", kim)
    assert people.add_key(lab, "kpark", public(kim))["text"] == "Key added for kpark."
    assert row(lab, "kpark")["key"] is True and server.signs_in("kpark", kim)
    assert people.add_key(lab, "kpark", public(kim))["text"] == "kpark has this key already."
    assert server.out(f"wc -l < {server.home('kpark')}/.ssh/authorized_keys") == "1"


def test_sudo_is_given_and_taken_away(server, lab, keys):
    people.add(lab, "kpark", "Kim Park", public(keys("kpark")), False)
    people.set_sudo(lab, "kpark", True)  # no password for it yet: test_sudo_that_asks... below
    assert ADMIN_GROUP[server.system] in server.groups("kpark") and row(lab, "kpark")["sudo"]
    people.set_sudo(lab, "kpark", False)
    assert ADMIN_GROUP[server.system] not in server.groups("kpark") and not row(lab, "kpark")["sudo"]
    assert server.as_person("kpark", keys("kpark"), "sudo -n true").returncode != 0


def test_a_locked_person_cant_sign_in_and_keeps_their_files(server, lab, keys):
    kim = keys("kpark")
    people.add(lab, "kpark", "Kim Park", public(kim), False)
    assert server.as_person("kpark", kim, "echo mine > ~/notes").returncode == 0
    people.lock(lab, "kpark")
    assert row(lab, "kpark")["locked"] and not server.signs_in("kpark", kim)
    assert server.out(f"cat {server.home('kpark')}/notes") == "mine"
    people.unlock(lab, "kpark")
    assert not row(lab, "kpark")["locked"] and server.signs_in("kpark", kim)
    assert row(lab, "kpark")["key"] is True


@pytest.mark.parametrize("with_home", [False, True])
def test_a_removed_person_is_gone_and_their_home_as_asked(server, lab, keys, with_home):
    people.add(lab, "kpark", "Kim Park", public(keys("kpark")), False)
    home = server.home("kpark")
    people.remove(lab, "kpark", with_home)
    assert not server.user("kpark") and not server.signs_in("kpark", keys("kpark"))
    assert server.has(f"test -d {home}") is not with_home
    assert "kpark" not in [p["user"] for p in people.list_people(lab)["people"]]
    assert "kpark" not in server.out("cat /var/lib/hpc-hub/people.tsv")


def test_a_name_that_is_there_is_refused(server, lab, keys):
    before = server.out("cat /etc/passwd")
    with pytest.raises(ValueError, match="already on this server"):
        people.add(lab, "ndoe", "Someone Else", public(keys("kpark")), True)
    assert server.out("cat /etc/passwd") == before and not server.signs_in("ndoe", keys("kpark"))


def test_a_shared_home_is_never_deleted(server, lab):
    server.root("useradd -m lee && useradd -M -d /home/lee lee2 && echo x > /home/lee/data")
    for user in ("lee", "lee2"):
        with pytest.raises(ValueError, match="isn't only theirs"):
            people.remove(lab, user, True)
    assert server.user("lee") and server.user("lee2") and server.out("cat /home/lee/data") == "x"


def test_never_yourself_or_the_system(server, lab):
    with pytest.raises(ValueError, match="your own account"):
        people.lock(lab, "jdoe")
    server.root("useradd -r -s /bin/sh build")
    with pytest.raises(ValueError, match="system account"):
        people.remove(lab, "build", False)
    assert server.user("build")


def test_the_last_sign_in_and_the_day_they_were_locked(server, lab, keys):
    people.add(lab, "kpark", "Kim Park", public(keys("kpark")), False)
    assert row(lab, "kpark")["last_at"] == 0  # never
    server.stay("kpark", keys("kpark")).kill()  # with a terminal: Ubuntu writes down no other sign-in
    assert abs(row(lab, "kpark")["last_at"] - time.time()) < 60
    wait_until_gone(server, "kpark")
    people.lock(lab, "kpark")
    assert abs(row(lab, "kpark")["locked_at"] - time.time()) < 60
    people.unlock(lab, "kpark")
    assert row(lab, "kpark")["locked_at"] is None


def wait_until_gone(server, user: str) -> None:
    end = time.monotonic() + 20
    while server.has(f"pgrep -u {user}"):
        assert time.monotonic() < end, server.out(f"ps -fu {user}")
        time.sleep(0.2)


def test_someone_signed_in_now(server, lab, keys):
    people.add(lab, "kpark", "Kim Park", public(keys("kpark")), False)
    open_now = server.stay("kpark", keys("kpark"))
    got = people.lock(lab, "kpark")
    assert got["note"] and "goes on until it ends" in got["text"]
    assert open_now.poll() is None and not server.signs_in("kpark", keys("kpark"))
    with pytest.raises(ValueError, match="nothing was removed"):
        people.remove(lab, "kpark", True)
    assert server.user("kpark")
    open_now.kill()
    wait_until_gone(server, "kpark")
    assert "note" not in people.remove(lab, "kpark", True) and not server.user("kpark")


def test_an_open_sign_in_keeps_sudo_and_that_is_said(server, lab, keys):
    group = ADMIN_GROUP[server.system]
    server.root(f"echo '%{group} ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/zz && chmod 440 /etc/sudoers.d/zz")
    people.add(lab, "kpark", "Kim Park", public(keys("kpark")), True)
    argv = [*server._ssh("kpark", keys("kpark")), "sudo -n id -un; read go; sudo -n id -un"]
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as before:
        assert before.stdout.readline().strip() == "root"
        got = people.set_sudo(lab, "kpark", False)
        assert got["note"] and "keeps it until it ends" in got["text"]
        assert before.communicate("go\n", timeout=30)[0].strip() == "root"  # what the note is about
    assert server.as_person("kpark", keys("kpark"), "sudo -n id -un").returncode != 0


def test_sudo_from_the_sudoers_files_is_said(server, lab):
    people.set_sudo(lab, "ndoe", True)
    server.root("echo 'ndoe ALL=(ALL) ALL' > /etc/sudoers.d/ndoe && chmod 440 /etc/sudoers.d/ndoe")
    with pytest.raises(ValueError, match="still let them use sudo"):
        people.set_sudo(lab, "ndoe", False)


def test_sudo_that_asks_for_a_password_they_dont_have_is_said(server, lab, keys):
    got = people.add(lab, "kpark", "Kim Park", public(keys("kpark")), True)
    assert got["note"] and "sudo passwd kpark" in got["text"] and server.signs_in("kpark", keys("kpark"))
    server.root("echo kpark:pw | chpasswd")  # as sudo passwd kpark does
    people.set_sudo(lab, "kpark", False)
    assert "note" not in people.set_sudo(lab, "kpark", True)
    assert server.as_person("kpark", keys("kpark"), "echo pw | sudo -S -p '' id -un").stdout.strip() == "root"


def test_an_admin_whose_sudo_asks_types_it_in_the_terminal(server, connect, keys):
    s = connect("asmith")
    assert s.admin
    got = people.add(s.cfg.id, "kpark", "Kim O'Park", public(keys("kpark")), False)
    assert got["needs_password"] and not server.user("kpark")  # nothing happened yet
    code, said = in_terminal(got["argv"], {r"(?i)password.*: ?$": "pw"})
    assert code == 0 and "kpark added." in said, said
    assert server.signs_in("kpark", keys("kpark")) and row(s.cfg.id, "kpark")["name"] == "Kim O'Park"


def test_without_sudo_nothing_can_be_changed(server, connect):
    s = connect("ndoe")
    assert not s.admin and not people.list_people(s.cfg.id)["admin"]
    with pytest.raises(ValueError, match="can't use sudo"):
        people.lock(s.cfg.id, "asmith")
