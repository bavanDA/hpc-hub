"""People on your server (core/people.py): what you type is checked, and the listing is read from fixture output.
Made-up names only. The scripts that change people: test_people_scripts.py."""

import pytest

from hpc_hub.core import people as p

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleOnlyAKeyForTheTests kpark@laptop"


# -- what you typed -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["kpark", "ab12", "_build", "j-doe", "a" * 32, " kpark "])
def test_a_new_user_name_that_is_fine(name):
    assert p.user_name(name, new=True) == name.strip()


@pytest.mark.parametrize("name", ["Kpark", "1abc", "-rf", "k park", "kpark;id", "a" * 33, "k.park", "kpark$",
                                  "$(id)", "k'park", "", "   ", None, 7, "kp\nark"])
def test_a_new_user_name_that_isnt(name):
    with pytest.raises(ValueError):
        p.user_name(name, new=True)


@pytest.mark.parametrize("name", ["root", "daemon", "sudo", "wheel", "admin", "www-data", "nobody", "sshd",
                                  "systemd-network", "Root"])
def test_system_names_are_never_a_person(name):
    with pytest.raises(ValueError, match="system"):
        p.user_name(name, new=name.islower())
    with pytest.raises(ValueError):
        p.user_name(name)


def test_an_account_already_there_may_have_dots_and_capitals_but_never_a_dash_first():
    assert p.user_name("John.Smith") == "John.Smith"
    for bad in ("-x", "12345", "a b", "a;b", "a/b"):
        with pytest.raises(ValueError):
            p.user_name(bad)


def test_their_name():
    assert p.person_name("  Kim Park ") == "Kim Park"
    assert p.person_name("Kim O'Park") == "Kim O'Park"
    assert p.person_name("") == "" and p.person_name(None) == ""
    for bad in ("Kim:Park", "Park, Kim", "Kim\nPark", "Kim\x07", "a\\b", "a=b", 5):
        with pytest.raises(ValueError):
            p.person_name(bad)
    with pytest.raises(ValueError, match="60"):
        p.person_name("K" * 61)


def test_one_key_line():
    assert p.key_line(KEY) == KEY
    assert p.key_line("  " + KEY + "\n") == KEY
    assert p.key_line("ssh-rsa AAAAB3Nza== a comment; rm -rf /") == "ssh-rsa AAAAB3Nza=="  # comment not plain: gone
    assert p.key_line("") == "" and p.key_line(None) == ""
    with pytest.raises(ValueError):
        p.key_line("", required=True)
    for bad in ('command="id" ' + KEY, KEY + "\n" + KEY, "ssh-dss AAAAB3", "AAAAC3Nza", "ssh-ed25519 AAA$(id)",
                "ssh-ed25519", "ssh-ed25519 AAAA'x", 12, "ssh-ed25519 " + "A" * 20000):
        with pytest.raises(ValueError):
            p.key_line(bad)


# -- the listing ----------------------------------------------------------------------------------------------------

LISTED = """Welcome to lab.example.edu
@me jdoe
@groups jdoe adm sudo docker
@u jdoe:x:1000:1000:Jane Doe,,,:/home/jdoe:/bin/bash
@u ab12:x:1001:1001:Alex Brown:/home/ab12:/bin/zsh
@u sl33:x:1002:1002::/home/sl33:/bin/bash
@u kpark:x:1003:1003:Kim Park:/home/kpark:/bin/bash
@u svc:x:1004:1004:A service:/srv/svc:/usr/sbin/nologin
@u ftpx:x:1005:1005::/srv/ftp:/bin/false
@u root:x:0:0:root:/root:/bin/bash
@u nobody:x:65534:65534:nobody:/nonexistent:/bin/sh
@u odd:x:12a:1006::/home/odd:/bin/bash
@u n0042:x:1007:27:Node user:/home/n0042:/bin/bash
@g sudo:x:27:jdoe,ab12
@s kpark\t0\t0
@s sl33\t-\t1
@s broken line
@k 1796100000 /var/lib/hpc-hub/locked/sl33
@k 1796100000 /var/lib/hpc-hub/locked/kpark
@l Username         Port     From             Latest
@l jdoe             pts/0    10.0.0.5         Mon Dec  7 10:01:22 -0500 2026
@l ab12             ssh      10.0.0.6         Sat Dec 12 09:00:01 -0500 2026
@l sl33                                       **Never logged in**
"""


def test_the_listing_reads_people_only():
    got = p.parse_list(LISTED)
    assert got["you"] == "jdoe" and got["admin"] is True and got["group"] == "sudo"
    users = [x["user"] for x in got["people"]]
    assert users == ["jdoe", "ab12", "sl33", "kpark", "n0042"]  # by uid; no nologin, false, root, nobody, odd
    jdoe, ab12, sl33, kpark, n0042 = got["people"]
    assert jdoe == {"user": "jdoe", "name": "Jane Doe", "uid": 1000, "home": "/home/jdoe", "sudo": True,
                    "locked": False, "key": None, "last": "Mon Dec 7 10:01:22 -0500 2026",
                    "last_at": 1796655682, "locked_at": None, "you": True}
    assert ab12["sudo"] and ab12["name"] == "Alex Brown" and not ab12["you"] and ab12["key"] is None
    assert sl33 == {"user": "sl33", "name": "", "uid": 1002, "home": "/home/sl33", "sudo": False, "locked": True,
                    "key": None, "last": "Never logged in", "last_at": 0, "locked_at": 1796100000, "you": False}
    assert kpark["key"] is False and not kpark["locked"] and kpark["locked_at"] is None  # waiting for their key
    assert kpark["last_at"] == 0  # lastlog2 leaves out who never signed in
    assert n0042["sudo"]  # sudo as its first group


def test_no_sudo_group_member_and_no_admin():
    got = p.parse_list("@me ab12\n@groups ab12 users\n@u ab12:x:1001:1001:Alex Brown:/home/ab12:/bin/bash\n"
                       "@g wheel:x:10:jdoe\n@g admin:x:120:\n@s ab12\t1\t0\n")
    assert got["admin"] is False and got["group"] == "wheel"
    assert got["people"][0]["key"] is True and got["people"][0]["sudo"] is False


def test_no_answer_is_none():
    assert p.parse_list("") is None
    assert p.parse_list("Permission denied\n") is None


@pytest.mark.parametrize("line,seen", [
    ("@l jdoe   ssh   10.0.0.5   Mon Dec  7 10:01:22 -0500 2026", "Mon Dec 7 10:01:22 -0500 2026"),  # lastlog2
    ("@l jdoe   pts/0            Tue Nov 24 08:15:00 +0100 2026", "Tue Nov 24 08:15:00 +0100 2026"),  # lastlog
    ("@l jdoe                    **Never logged in**", "Never logged in"),
    ("@w jdoe jdoe     pts/1        10.0.0.5         Sat Dec 12 09:00:01 2026   still logged in",
     "Sat Dec 12 09:00:01 2026"),
    ("@w jdoe jdoe     pts/0        10.0.0.5         Mon Dec  7 10:01:22 2026 - Mon Dec  7 11:00:00 2026  (00:58)",
     "Mon Dec 7 10:01:22 2026"),
    ("@w jdoe ", ""),  # last knows nothing
    ("@w jdoe wtmp begins Tue Dec  1 00:00:01 2026", ""),  # not a line about jdoe
])
def test_last_sign_in_from_each_tool(line, seen):
    got = p.parse_list(f"@me jdoe\n@groups jdoe\n@u jdoe:x:1000:1000::/home/jdoe:/bin/bash\n{line}\n")
    assert got["people"][0]["last"] == seen


def test_admin_from_id():
    assert p.is_admin("jdoe adm wheel") and p.is_admin("admin") and p.is_admin("jdoe sudo\n")
    assert not p.is_admin("jdoe sudoers users") and not p.is_admin("")


@pytest.mark.parametrize("seen,at", [
    ("Mon Dec 7 10:01:22 -0500 2026", 1796655682), ("Mon Dec 7 10:01:22 2026", 1796655682), ("Never logged in", 0),
    ("", None), ("Mon Dec 7 10:01", None), ("Mon Dec 77 10:01:22 2026", None)])
def test_when_that_was(seen, at):
    assert p._when(seen, "-0500") == at  # a date without a time zone is in the server's
    assert p._when("Mon Dec 7 10:01:22 2026", "") is None


def test_nobody_is_said_to_have_never_signed_in_when_the_server_doesnt_say():
    got = p.parse_list("@me jdoe\n@u ab12:x:1001:1001::/home/ab12:/bin/bash\n@l lastlog2: Cannot open database\n")
    assert got["people"][0]["last_at"] is None and got["people"][0]["last"] == ""
