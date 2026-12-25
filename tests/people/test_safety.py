"""What must never happen to someone else's files, on a real server (tests/people/README.md)."""

import pytest

from hpc_hub.api.methods import people

from . import server as srv
from .conftest import public


def test_a_new_person_never_owns_the_files_of_one_removed(server, lab, keys):
    people.add(lab, "kpark", "Kim Park", public(keys("kpark")), False)
    server.root("mkdir -m 777 /srv/shared")
    assert server.as_person("kpark", keys("kpark"), "echo mine > ~/notes; umask 077; echo mine > /srv/shared/notes"
                            ).returncode == 0
    old = server.user("kpark").split(":")[2]
    people.remove(lab, "kpark", False)  # their home folder stays
    people.add(lab, "zoe", "Zoe Lee", public(keys("zoe")), False)
    for path in ("/home/kpark/notes", "/srv/shared/notes"):
        assert server.as_person("zoe", keys("zoe"), f"cat {path}").returncode != 0, path
    assert server.user("zoe").split(":")[2] != old
    # one that was removed with their home folder: files of theirs can be elsewhere too
    people.add(lab, "lee", "Lee Kim", public(keys("lee")), False)
    lee = server.user("lee").split(":")[2]
    people.remove(lab, "lee", True)
    people.add(lab, "max", "Max Roe", "", False)
    assert server.user("max").split(":")[2] not in (old, lee)


def test_a_home_shared_under_another_path_is_never_deleted(server, lab):
    server.root("ln -s /home /people && useradd -m lee && useradd -M -d /people/lee lee2 && echo x > /home/lee/data")
    with pytest.raises(ValueError, match="isn't only theirs"):
        people.remove(lab, "lee", True)
    assert server.user("lee") and server.out("cat /home/lee/data") == "x"
    # one inside it, written another way
    server.root("useradd -m max && mkdir /home/max/app && echo x > /home/max/app/x")
    server.root("useradd -M -d /people/max/app app1")
    with pytest.raises(ValueError, match="isn't only theirs"):
        people.remove(lab, "max", True)
    assert server.out("cat /home/max/app/x") == "x"


@pytest.mark.server_args("-v", "/home/lee/data")
def test_a_disk_mounted_inside_a_home_is_never_emptied(server, lab):
    server.root("useradd -M lee && cp -r /etc/skel/. /home/lee && chown -R lee /home/lee && echo x > /home/lee/data/x")
    with pytest.raises(ValueError, match="isn't only theirs"):
        people.remove(lab, "lee", True)
    assert server.user("lee") and server.out("cat /home/lee/data/x") == "x"


def test_a_key_file_that_never_answers_holds_nothing_up(server, lab, keys):
    server.root("rm /home/ndoe/.ssh/authorized_keys")
    srv.docker("exec", "-u", "ndoe", server.container, "mkfifo", "/home/ndoe/.ssh/authorized_keys")
    with pytest.raises(ValueError, match="That didn't work"):
        people.add_key(lab, "ndoe", public(keys("kpark")))
    assert not server.has("pgrep -f [H]PCHUB_BODY")


def test_a_link_in_their_home_never_leads_root_elsewhere(server, lab, keys):
    server.root("rm -r /home/ndoe/.ssh")
    srv.docker("exec", "-u", "ndoe", server.container, "ln", "-s", "/root/.ssh", "/home/ndoe/.ssh")
    server.root("mkdir -p -m 700 /root/.ssh")
    with pytest.raises(ValueError):
        people.add_key(lab, "ndoe", public(keys("kpark")))
    assert not server.has("test -e /root/.ssh/authorized_keys")
    # a link inside the home folder: Remove deletes the link, not what it points to
    server.root("mkdir /srv/kept && echo x > /srv/kept/x")
    srv.docker("exec", "-u", "ndoe", server.container, "ln", "-s", "/srv/kept", "/home/ndoe/kept")
    people.remove(lab, "ndoe", True)
    assert server.out("cat /srv/kept/x") == "x" and not server.has("test -e /home/ndoe")
