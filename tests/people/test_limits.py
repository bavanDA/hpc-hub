"""What a change does when something is in its way: a number or a name used before, a tool that is missing, files of
someone else, a date the admin had set. On a real server (tests/people/README.md)."""

import re
import subprocess

import pytest

from hpc_hub.api.methods import people

from .conftest import public
from .server import ADMIN_GROUP
from .test_people import row, wait_until_gone


def ids(server, user: str) -> tuple[int, int]:
    parts = server.user(user).split(":")
    return int(parts[2]), int(parts[3])


def expiry(server, user: str) -> str:
    return server.out(f"getent shadow {user} | cut -d: -f8")


def without(server, tool: str) -> None:
    server.root(f'p=$(command -v {tool}) && mv "$p" "$p.off"')


# -- 1 and 2: the number of a new account ---------------------------------------------------------------------------

def test_a_new_person_never_gets_the_group_of_one_removed(server, lab, keys):
    server.root("groupadd extra && useradd -m amy")  # so amy's group has another number than amy
    uid, gid = ids(server, "amy")
    assert uid != gid
    server.root("chmod 750 /home/amy && echo mine > /home/amy/notes && chown amy:amy /home/amy/notes && "
                "chmod 640 /home/amy/notes && mkdir -m 755 /srv/shared && cp -p /home/amy/notes /srv/shared/notes")
    people.remove(lab, "amy", False)
    server.root("chgrp 0 /home/amy")  # the folder itself no longer says it: only what HPC Hub kept does
    for who in ("zoe", "max"):
        people.add(lab, who, "", public(keys(who)), False)
        new = ids(server, who)
        assert new[0] == new[1] and new[0] not in (uid, gid)
        assert server.as_person(who, keys(who), "cat /srv/shared/notes").returncode != 0


def test_a_new_person_never_gets_the_group_of_a_home_that_stayed(server, lab):
    server.root("mkdir /home/old && chown 0:1003 /home/old")  # its account was removed without HPC Hub
    assert not server.has("getent group 1003 || getent passwd 1003")
    people.add(lab, "zoe", "", "", False)
    assert 1003 not in ids(server, "zoe")


@pytest.mark.parametrize("tool", ["awk", "stat"])
def test_no_account_is_made_without_the_tools_that_pick_its_number(server, lab, tool):
    server.root("useradd -m lee")
    people.remove(lab, "lee", False)
    before = server.out("cat /etc/passwd /etc/group")
    without(server, tool)
    with pytest.raises(ValueError, match=f"needs {tool}, .*Nothing was changed"):
        people.add(lab, "max", "", "", False)
    assert server.out("cat /etc/passwd /etc/group") == before and not server.has("test -e /home/max")


def test_no_account_is_made_when_a_tool_only_fails(server, lab):
    server.root("useradd -m lee")
    people.remove(lab, "lee", False)
    without(server, "awk")
    server.root("printf '#!/bin/sh\\nexit 1\\n' > /usr/bin/awk && chmod 755 /usr/bin/awk")
    with pytest.raises(ValueError):
        people.add(lab, "max", "", "", False)
    assert not server.user("max")


# -- 3 and 5: what is in the home folder ----------------------------------------------------------------------------

@pytest.mark.server_args("-v", "/home/lee/data")
def test_a_disk_in_a_home_is_never_emptied_without_awk(server, lab):
    server.root("useradd -M lee && chown -R lee /home/lee && echo x > /home/lee/data/x")
    without(server, "awk")
    with pytest.raises(ValueError, match="Nothing was changed"):
        people.remove(lab, "lee", True)
    assert server.user("lee") and server.out("cat /home/lee/data/x") == "x"


def test_files_of_others_in_a_home_are_never_deleted(server, lab):
    server.root("useradd -m -d /srv/lab lee && useradd -m ben && mkdir -p '/srv/lab/my papers' && "
                "echo x > '/srv/lab/my papers/thesis' && chown -R ben '/srv/lab/my papers' && chown lee /srv/lab")
    got = people.remove(lab, "lee", True)
    assert got["done"] is False and got["keep_home"] is True
    assert "(2 in all, such as /srv/lab/my papers" in got["text"], got["text"]
    assert server.user("lee") and expiry(server, "lee") == ""
    assert server.out("cat '/srv/lab/my papers/thesis'") == "x"
    assert people.remove(lab, "lee", False)["done"]  # what it offers
    assert not server.user("lee") and server.out("cat '/srv/lab/my papers/thesis'") == "x"


# -- 6: sudo rights left from before --------------------------------------------------------------------------------

@pytest.mark.parametrize("line", ["kpark ALL=(ALL) NOPASSWD: ALL", "%kpark ALL=(ALL) NOPASSWD: ALL",
                                  "User_Alias OPS = ndoe, kpark"])
def test_a_name_with_old_sudo_rights_is_refused(server, lab, keys, line):
    file = "/etc/sudoers.d/90-kpark"
    server.root(f"echo '{line}' > {file} && chmod 440 {file}")
    with pytest.raises(ValueError, match=f"names kpark.*{file}"):
        people.add(lab, "kpark", "Kim Park", public(keys("kpark")), False)
    assert not server.user("kpark") and server.out(f"cat {file}") == line  # the admin's file stays as it is
    people.add(lab, "park", "", "", False)  # a name that is only a part of it is fine


def test_sudo_from_a_file_elsewhere_is_said(server, lab):
    server.root("mkdir /etc/more && echo 'kpark ALL=(ALL) NOPASSWD: ALL' > /etc/more/rules && chmod 440 /etc/more/rules"
                " && echo '@include /etc/more/rules' >> /etc/sudoers")
    got = people.add(lab, "kpark", "Kim Park", "", False)
    assert got["note"] and "still let them use sudo" in got["text"]


# -- 7 and 8: Lock and Unlock ---------------------------------------------------------------------------------------

def test_unlock_gives_back_the_end_date_the_admin_had_set(server, lab, keys):
    people.add(lab, "kpark", "", public(keys("kpark")), False)
    server.root("usermod --expiredate 2099-01-31 kpark")
    date = expiry(server, "kpark")
    people.lock(lab, "kpark")
    people.lock(lab, "kpark")  # again: the date kept isn't the lock's own
    assert expiry(server, "kpark") == "1" and not server.signs_in("kpark", keys("kpark"))
    people.unlock(lab, "kpark")
    assert expiry(server, "kpark") == date and server.signs_in("kpark", keys("kpark"))
    # one in the past: it is given back too, and said
    server.root("usermod --expiredate 2020-01-31 kpark")
    people.lock(lab, "kpark")
    got = people.unlock(lab, "kpark")
    assert got["note"] and "end date" in got["text"] and not server.signs_in("kpark", keys("kpark"))


def test_a_lock_that_cant_be_written_down_isnt_done(server, lab, keys):
    people.add(lab, "kpark", "", public(keys("kpark")), False)
    server.root("mv /var/lib/hpc-hub/people.tsv /root/ && mkdir /var/lib/hpc-hub/people.tsv")
    with pytest.raises(ValueError, match="didn't work"):
        people.lock(lab, "kpark")
    assert expiry(server, "kpark") == "" and server.signs_in("kpark", keys("kpark"))
    server.root("rmdir /var/lib/hpc-hub/people.tsv && mv /root/people.tsv /var/lib/hpc-hub/")
    assert not row(lab, "kpark")["locked"]


# -- 9 and 10: half done, and a key with limits ---------------------------------------------------------------------

def test_an_add_that_stops_half_way_says_the_account_is_there(server, lab, keys):
    without(server, "usermod")
    server.root("printf '#!/bin/sh\\necho usermod: no >&2\\nexit 1\\n' > /usr/sbin/usermod && "
                "chmod 755 /usr/sbin/usermod")
    got = people.add(lab, "kpark", "Kim Park", public(keys("kpark")), True)
    assert got["note"] and "kpark is on this server now" in got["text"] and "usermod: no" in got["text"]
    kpark = row(lab, "kpark")
    assert kpark["key"] is True and not kpark["sudo"] and server.signs_in("kpark", keys("kpark"))


@pytest.mark.parametrize("limit", ['command="false"', "restrict", 'command="echo hi there",no-pty'])
def test_a_key_with_limits_isnt_the_same_as_a_full_one(server, lab, keys, limit):
    kim, file = public(keys("kpark")), "/home/ndoe/.ssh/authorized_keys"
    server.root(f"cat > {file} <<'EOF'\n{limit} {kim}\nEOF")
    before = server.out(f"cat {file}")
    with pytest.raises(ValueError, match="with limits"):
        people.add_key(lab, "ndoe", kim)
    assert server.out(f"cat {file}") == before


# -- 11 and 12: programs that run on --------------------------------------------------------------------------------

def test_sudo_taken_away_says_what_can_still_run(server, lab, keys):
    group = ADMIN_GROUP[server.system]
    server.root(f"echo '%{group} ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/zz && chmod 440 /etc/sudoers.d/zz")
    people.add(lab, "kpark", "", public(keys("kpark")), True)
    server.as_person("kpark", keys("kpark"), "sudo -n setsid -f sleep 300 >/dev/null 2>&1")
    wait_until_gone(server, "kpark")
    assert server.has("pgrep -u root -x sleep")
    assert "started with sudo before" in people.set_sudo(lab, "kpark", False)["text"]


def test_a_removal_that_is_refused_leaves_the_account_as_it_was(server, lab, keys):
    people.add(lab, "kpark", "", public(keys("kpark")), False)
    server.root("usermod --expiredate 2099-01-31 kpark")
    date = expiry(server, "kpark")
    open_now = server.stay("kpark", keys("kpark"))
    with pytest.raises(ValueError, match=re.escape("sudo pkill -u kpark")):
        people.remove(lab, "kpark", True)
    assert expiry(server, "kpark") == date and server.signs_in("kpark", keys("kpark"))
    server.root("pkill -u kpark", check=False)  # what it says to run
    open_now.wait(20)
    wait_until_gone(server, "kpark")
    people.remove(lab, "kpark", True)
    assert not server.user("kpark")


def test_nobody_signs_in_while_they_are_being_removed(server, lab, keys):
    """userdel waits here: the account must be closed by then."""
    people.add(lab, "kpark", "", public(keys("kpark")), False)
    without(server, "userdel")
    server.root("printf '#!/bin/sh\\ngetent shadow kpark | cut -d: -f8 > /root/at-userdel\\nexit 1\\n' "
                "> /usr/sbin/userdel && chmod 755 /usr/sbin/userdel")
    with pytest.raises(ValueError):
        people.remove(lab, "kpark", False)
    assert server.out("cat /root/at-userdel") == "1" and expiry(server, "kpark") == ""


def test_a_change_with_no_answer_is_said_in_words(server, lab, monkeypatch):
    monkeypatch.setattr(people, "SCRIPT_TIMEOUT", 3)
    server.root("useradd -m lee")
    without(server, "userdel")
    server.root("printf '#!/bin/sh\\nexec sleep 20\\n' > /usr/sbin/userdel && chmod 755 /usr/sbin/userdel")
    with pytest.raises(Exception) as e:
        people.remove(lab, "lee", False)
    assert not isinstance(e.value, subprocess.TimeoutExpired)
    assert "may still be going on" in str(e.value) and "ssh" not in str(e.value)
