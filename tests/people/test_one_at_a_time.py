"""One change per person at a time, and never a folder that someone else could swap for a link. On a real server
(tests/people/README.md); "root's file" is one made up for the test."""

import re
import threading

import pytest

from hpc_hub.api.methods import people

from .conftest import public
from .test_cut_off import SLOW, instead, lee, removing, until
from .test_limits import expiry
from .test_people import row

RUNNING = "A change for lee is still running on the server"
GONE = "[u]=lee; wipe="  # the removal's own script


def pis_folder(server, mode: str = "755", owner: str = "pi") -> None:
    """lee's home is /data/pi/lee, and pi, who has no sudo, can change /data/pi. Root's file is /root/made-up."""
    server.root(f"useradd -m pi && mkdir -p /data/pi && useradd -m -d /data/pi/lee lee && chmod 777 /data/pi/lee && "
                f"chown {owner} /data/pi && chmod {mode} /data/pi && touch /data/pi/lee/of-root && "
                "echo secret > /root/made-up && chmod 640 /root/made-up")


# -- folders that others can swap -------------------------------------------------------------------------------

@pytest.mark.parametrize("mode,owner", [("755", "pi"), ("777", "root"), ("775", "root:pi")])
def test_a_home_that_others_can_swap_is_never_touched(server, lab, mode, owner):
    pis_folder(server, mode, owner)
    swap = "mv /data/pi/lee /data/pi/away && ln -s /root/made-up /data/pi/lee"
    instead(server, "find", f'"$real" "$@"; runuser -u pi -- sh -c "{swap}"')
    got = people.remove(lab, "lee", True)
    assert server.out("stat -c %a /root/made-up") == "640"
    assert got["done"] is False and got["keep_home"] is True and "that others can change" in got["text"]
    assert server.user("lee") and expiry(server, "lee") == "" and server.out("stat -c %a /data/pi/lee") == "777"
    assert people.remove(lab, "lee", False)["done"] and server.has("test -e /data/pi/lee/of-root")


def test_a_link_that_others_can_change_counts_too_and_roots_own_doesnt(server, lab):
    server.root("useradd -m pi && mkdir -p /data/pi /data/homes && ln -s /data/homes /data/pi/all && "
                "ln -s /data/pi/all /homes && useradd -m -d /homes/lee lee && chown pi /data/pi")
    assert people.remove(lab, "lee", True)["keep_home"]
    server.root("rm /homes && ln -s data/homes /homes")  # root's, from root's folder to root's folder
    assert people.remove(lab, "lee", True)["done"] and not server.has("test -e /data/homes/lee")


def test_a_home_in_a_folder_with_the_sticky_bit_can_go(server, lab):
    server.root("mkdir -m 1777 /data && useradd -m -d /data/lee lee")
    assert people.remove(lab, "lee", True)["done"] and not server.has("test -e /data/lee")


def test_no_account_is_made_where_others_can_swap_its_home(server, lab):
    server.root("useradd -m pi && mkdir -p /data/pi && chown pi /data/pi && useradd -D -b /data/pi && "
                "mkdir -m 755 /root/made-up")
    instead(server, "useradd", '"$real" "$@" || exit; [ "$1" = -D ] || runuser -u pi -- sh -c '
                               '"mv /data/pi/lee /data/pi/away && ln -s /root/made-up /data/pi/lee"')
    with pytest.raises(ValueError, match="that others can change"):
        people.add(lab, "lee", "", "", False)
    assert server.out("stat -c %a /root/made-up") == "755" and not server.user("lee")


# -- one change per person ------------------------------------------------------------------------------

def test_nothing_else_changes_someone_who_is_being_removed(server, lab, keys):
    lee(server)
    instead(server, "find", SLOW)
    thread = removing(lab)
    until(lambda: server.has("test -e /root/waits"))
    for change in (lambda: people.unlock(lab, "lee"), lambda: people.lock(lab, "lee"),
                   lambda: people.set_sudo(lab, "lee", True), lambda: people.set_sudo(lab, "lee", False),
                   lambda: people.add_key(lab, "lee", public(keys("lee"))), lambda: people.remove(lab, "lee", False),
                   lambda: people.add(lab, "lee", "", "", False)):
        with pytest.raises(ValueError, match=RUNNING):
            change()
    assert people.lock(lab, "ndoe")["done"]  # anyone else can be changed meanwhile
    thread.join(30)
    assert not server.user("lee") and not server.has("test -e /home/lee")
    assert people.add(lab, "lee", "", "", False)["done"]  # and the name is free again


def test_two_removals_that_are_refused_leave_the_account_open(server, lab, monkeypatch):
    monkeypatch.setattr(people, "SCRIPT_TIMEOUT", 2)
    date = lee(server)
    server.root("touch /home/lee/other")
    instead(server, "find", SLOW)
    with pytest.raises(RuntimeError, match="may still be going on"):
        people.remove(lab, "lee", True)
    with pytest.raises(ValueError, match=RUNNING):
        people.remove(lab, "lee", True)
    until(lambda: not server.has(f"pgrep -f '{GONE}'"))
    assert expiry(server, "lee") == date and not row(lab, "lee")["locked"]


def test_two_adds_of_one_name_dont_mix_up_the_state(server, lab, keys):
    instead(server, "useradd", '[ "$1" = -D ] || { touch /root/waits; sleep 3; }; exec "$real" "$@"')
    first = threading.Thread(target=people.add, args=(lab, "lee", "", public(keys("lee")), False))
    first.start()
    until(lambda: server.has("test -e /root/waits"))
    with pytest.raises(ValueError, match=RUNNING):
        people.add(lab, "lee", "", "", False)
    first.join(30)
    assert row(lab, "lee")["key"] is True and server.signs_in("lee", keys("lee"))


# -- the lock itself ------------------------------------------------------------------------------------------------

def test_the_lock_goes_with_a_script_that_is_killed(server, lab):
    date = lee(server)
    instead(server, "find", "touch /root/waits; exec sleep 60")
    thread = removing(lab)
    until(lambda: server.has("test -e /root/waits"))
    server.root(f"pkill -9 -f '{GONE}'", check=False)
    thread.join(30)
    assert server.has("pgrep -x sleep")  # what it had started runs on, and doesn't hold the lock
    people.unlock(lab, "lee")
    assert expiry(server, "lee") == date and not row(lab, "lee")["locked"]


def test_userdel_keeps_the_lock_when_the_script_is_killed(server, lab):
    date = lee(server)
    instead(server, "userdel", "touch /root/waits; exec sleep 60")
    thread = removing(lab)
    until(lambda: server.has("test -e /root/waits"))
    server.root(f"pkill -9 -f '{GONE}'", check=False)
    thread.join(30)
    with pytest.raises(ValueError, match=RUNNING):
        people.unlock(lab, "lee")
    server.root("pkill -9 -x sleep")  # userdel runs with TERM ignored
    until(lambda: server.has("flock -n /var/lib/hpc-hub/locks/lee true"))
    people.unlock(lab, "lee")
    assert expiry(server, "lee") == date and not row(lab, "lee")["locked"]


def test_the_command_in_the_words_ends_a_search_that_never_ends(server, lab):
    date = lee(server)
    instead(server, "find", "touch /root/waits; while :; do sleep 1; done")
    thread = removing(lab)
    until(lambda: server.has("test -e /root/waits"))
    with pytest.raises(ValueError, match=RUNNING) as e:
        people.unlock(lab, "lee")
    server.root(re.search(r"run sudo (pkill .*?-print0\")", str(e.value)).group(1))
    thread.join(30)
    assert server.out("cat /home/lee/data") == "x"
    assert expiry(server, "lee") == date and not row(lab, "lee")["locked"]


def test_names_that_differ_only_in_case_share_a_lock(server, lab):
    lee(server)
    server.root("useradd -m Lee")
    instead(server, "find", SLOW)
    thread = removing(lab)
    until(lambda: server.has("test -e /root/waits"))
    with pytest.raises(ValueError, match="A change for Lee is still running"):
        people.lock(lab, "Lee")
    thread.join(30)
    assert people.lock(lab, "Lee")["done"]


def test_a_program_under_their_sub_numbers_counts(server, lab):
    lee(server)
    server.root("sed -i '/^lee:/d' /etc/subuid; echo lee:30000:100 >> /etc/subuid")
    run = "setpriv --reuid {} --clear-groups sleep 300 >/dev/null 2>&1 &"
    server.root(run.format(30100))  # the first number after theirs
    until(lambda: server.has("pgrep -u 30100"))
    assert people.lock(lab, "lee")["text"] == "lee is locked. Their files stay."
    server.root(run.format(30099))
    until(lambda: server.has("pgrep -u 30099"))
    assert "have a program running" in people.lock(lab, "lee")["text"]
    with pytest.raises(ValueError, match="has a program running"):
        people.remove(lab, "lee", True)
    assert server.out("cat /home/lee/data") == "x"


def test_nobody_else_can_take_a_lock(server, lab, keys):
    server.root("useradd -m lee")
    people.lock(lab, "lee")
    take = "for f in /var/lib/hpc-hub/*lock /var/lib/hpc-hub/locks/*; do flock -n $f true && echo $f; done; true"
    assert server.as_person("ndoe", keys("ndoe"), take).stdout == ""


def test_without_flock_nothing_is_changed(server, lab):
    lee(server)
    server.root('p=$(command -v flock) && mv "$p" "$p.off"')
    for change in (people.lock, people.unlock, people.remove):
        with pytest.raises(ValueError, match="needs flock"):
            change(lab, "lee")
    assert server.user("lee") and not server.has("test -e /var/lib/hpc-hub")


# -- a folder with the sticky bit: others can't swap a home there, but can make one, and the person can swap theirs ----

def test_a_link_put_where_the_new_home_goes_is_not_followed(server, lab):
    server.root("useradd -m pi && mkdir /data && chown root:pi /data && chmod 1775 /data && useradd -D -b /data && "
                "mkdir -m 755 /root/made-up")
    instead(server, "useradd", '[ "$1" = -D ] || runuser -u pi -- ln -s /root/made-up /data/lee; exec "$real" "$@"')
    with pytest.raises(ValueError, match="already where their home folder would go"):
        people.add(lab, "lee", "", "", False)
    assert server.out("stat -c %a /root/made-up") == "755" and server.has("test -L /data/lee")
    assert not server.user("lee") and not server.has("getent group lee")


def test_the_new_group_goes_too_where_userdel_leaves_it(server, lab):
    server.root("useradd -m pi && sed -i 's/^USERGROUPS_ENAB.*/USERGROUPS_ENAB no/' /etc/login.defs && mkdir /data && "
                "chown root:pi /data && chmod 1775 /data && useradd -D -b /data && mkdir -m 755 /root/made-up")
    instead(server, "useradd", '[ "$1" = -D ] || runuser -u pi -- ln -s /root/made-up /data/lee; exec "$real" "$@"')
    with pytest.raises(ValueError, match="already where their home folder would go"):
        people.add(lab, "lee", "", "", False)
    assert not server.user("lee") and not server.has("getent group lee")


def test_a_home_the_person_swaps_after_the_check_stays(server, lab):
    server.root("useradd -m -d /srv/lee lee && mkdir /data && chown root:lee /data && chmod 1775 /data && "
                "mv /srv/lee /data/lee && usermod -d /data/lee lee && mkdir /srv/work && touch /srv/work/of-root && "
                "chown lee /srv/work")
    instead(server, "usermod", 'if [ ! -L /data/lee ]; then runuser -u lee -- sh -c '
                               '"mv /data/lee /data/away && ln -s /srv/work /data/lee"; fi; exec "$real" "$@"')
    with pytest.raises(ValueError):
        people.remove(lab, "lee", True)
    assert server.has("test -e /srv/work/of-root") and server.user("lee") and expiry(server, "lee") == ""
