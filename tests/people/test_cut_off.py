"""A change that is cut off: the script killed, the app that stops waiting, the Terminal tab closed, a command that
fails half way. The list must show what is there, and nothing may be half done unseen. On a real server
(tests/people/README.md)."""

import os
import shlex
import threading
import time

import pytest

from hpc_hub.api.methods import people
from hpc_hub.core import people_scripts

from .conftest import public
from .server import Server
from .test_limits import expiry
from .test_people import row


def until(what, seconds: float = 30) -> None:
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "not in time"
        time.sleep(0.2)


def instead(server: Server, tool: str, script: str) -> None:
    """tool on the server is this script now; the real one is "$real"."""
    text = f'#!/bin/sh\nreal="$0.off"\n{script}\n'
    server.root(f"p=$(command -v {tool}) && mv \"$p\" \"$p.off\" && printf '%s' {shlex.quote(text)} > \"$p\" && "
                'chmod 755 "$p"')


def lee(server: Server) -> str:
    """An account with files and an end date of the admin's: that date."""
    server.root("useradd -m lee && echo x > /home/lee/data && chown lee /home/lee/data && "
                "usermod --expiredate 2099-01-31 lee")
    return expiry(server, "lee")


def removing(lab: str, home: bool = True) -> threading.Thread:
    def run():
        try:
            people.remove(lab, "lee", home)
        except (ValueError, RuntimeError):  # quiet: cut off on purpose; the server is looked at instead
            pass
    thread = threading.Thread(target=run)
    thread.start()
    return thread


def in_tab(argv: list[str]) -> tuple[int, int]:
    """argv in a terminal of its own, its sudo password typed: the process and the terminal."""
    import pty
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp(argv[0], argv)
    said = b""
    while b"assword" not in said:
        said += os.read(fd, 4096)
    os.write(fd, b"pw\n")
    return pid, fd


SLOW = 'touch /root/waits; sleep 4; exec "$real" "$@"'


# -- the script is killed, or can't open the account again ----------------------------------------------------------

def test_a_removal_that_is_killed_shows_as_locked_and_keeps_the_date(server, lab):
    date = lee(server)
    instead(server, "find", "touch /root/waits; exec sleep 60")
    thread = removing(lab)
    until(lambda: server.has("test -e /root/waits"))
    server.root("pkill -9 -f '[u]=lee; wipe='", check=False)
    thread.join(30)
    assert server.user("lee") and expiry(server, "lee") == "1"
    assert row(lab, "lee")["locked"] is True
    people.unlock(lab, "lee")
    assert expiry(server, "lee") == date and not row(lab, "lee")["locked"]


def test_an_account_that_cant_be_opened_again_shows_as_locked(server, lab):
    date = lee(server)
    instead(server, "userdel", "exit 1")
    instead(server, "usermod", '[ "$2" = 1 ] || { echo "usermod: no" >&2; exit 1; }; exec "$real" "$@"')
    with pytest.raises(ValueError, match="usermod: no"):
        people.remove(lab, "lee", False)
    assert expiry(server, "lee") == "1" and row(lab, "lee")["locked"] is True
    server.root('p=$(command -v usermod) && mv "$p.off" "$p"')
    people.unlock(lab, "lee")
    assert expiry(server, "lee") == date


def test_a_refused_removal_leaves_a_locked_person_locked(server, lab):
    date = lee(server)
    people.lock(lab, "lee")
    server.root("touch /home/lee/other")
    assert people.remove(lab, "lee", True)["keep_home"]
    assert expiry(server, "lee") == "1" and row(lab, "lee")["locked"] is True
    people.unlock(lab, "lee")
    assert expiry(server, "lee") == date


# -- the connection ends --------------------------------------------------------------------------------------------

def test_a_removal_goes_on_when_the_app_stops_waiting(server, lab, monkeypatch):
    monkeypatch.setattr(people, "SCRIPT_TIMEOUT", 2)
    lee(server)
    instead(server, "find", SLOW)
    with pytest.raises(RuntimeError, match="may still be going on"):
        people.remove(lab, "lee", True)
    assert server.user("lee") and row(lab, "lee")["locked"] is True  # what Refresh shows meanwhile
    until(lambda: not server.user("lee"))
    until(lambda: not server.has("pgrep -f '[u]=lee; wipe='"))
    assert not server.has("test -e /home/lee") and "lee" not in server.out("cat /var/lib/hpc-hub/people.tsv")


def test_a_removal_that_is_refused_after_the_app_stopped_waiting_opens_the_account(server, lab, monkeypatch):
    monkeypatch.setattr(people, "SCRIPT_TIMEOUT", 2)
    date = lee(server)
    server.root("touch /home/lee/other")
    instead(server, "find", SLOW)
    with pytest.raises(RuntimeError, match="may still be going on"):
        people.remove(lab, "lee", True)
    until(lambda: not server.has("pgrep -f '[u]=lee; wipe='"))
    assert expiry(server, "lee") == date and not row(lab, "lee")["locked"]
    assert server.out("cat /home/lee/data") == "x"


@pytest.mark.parametrize("tool", ["find", "userdel"])
def test_a_terminal_tab_closed_during_a_removal_leaves_nothing_half_done(server, connect, tool):
    lab = connect("asmith").cfg.id
    lee(server)
    instead(server, tool, SLOW)
    pid, fd = in_tab(people.remove(lab, "lee", True)["argv"])
    until(lambda: server.has("test -e /root/waits"))
    os.close(fd)  # the tab is closed
    os.waitpid(pid, 0)
    until(lambda: not server.has("pgrep -f '[u]=lee; wipe='"))
    assert not server.user("lee") and not server.has("test -e /home/lee")
    assert "lee" not in server.out("cat /var/lib/hpc-hub/people.tsv")
    assert not server.has("test -e /var/lib/hpc-hub/locked/lee")


def test_ctrl_c_in_the_terminal_stops_a_removal_that_only_looks(server, connect):
    lab = connect("asmith").cfg.id
    date = lee(server)
    instead(server, "find", "touch /root/waits; exec sleep 60")
    pid, fd = in_tab(people.remove(lab, "lee", True)["argv"])
    until(lambda: server.has("test -e /root/waits"))
    os.write(fd, b"\x03")
    until(lambda: not server.has("pgrep -f '[u]=lee; wipe='"))
    os.close(fd)
    os.waitpid(pid, 0)
    assert expiry(server, "lee") == date and not row(lab, "lee")["locked"]


# -- Add that fails on the way --------------------------------------------------------------------------------------

def test_an_account_made_without_its_home_folder_is_said_to_be_there(server, lab):
    server.root("useradd -D -b /proc/nowhere")
    got = people.add(lab, "kpark", "Kim Park", "", False)
    assert server.user("kpark") and got["note"] and "is on this server now" in got["text"], got
    assert row(lab, "kpark")["key"] is False


def test_the_home_folder_is_closed_even_when_the_state_cant_be_written(server, lab):
    server.root("sed -i '/^HOME_MODE/d' /etc/login.defs && echo 'HOME_MODE 0755' >> /etc/login.defs && "
                "mkdir -p /var/lib/hpc-hub/people.tsv")
    got = people.add(lab, "kpark", "Kim Park", "", False)
    assert got["note"] and server.out("stat -c %a /home/kpark") == "700"


# -- the home folder while it is looked at, and a key file that never answers ---------------------------------------

def test_a_home_is_closed_while_it_is_searched_and_opened_again(server, lab):
    lee(server)
    server.root("chmod 2775 /home/lee && touch /home/lee/other")
    instead(server, "find", 'stat -c %a /home/lee > /root/mode; exec "$real" "$@"')
    assert people.remove(lab, "lee", True)["keep_home"]
    assert server.out("cat /root/mode") in ("700", "2700")  # chmod 700 keeps a folder's setgid
    assert server.out("stat -c %a /home/lee") == "2775"


def test_a_key_step_that_hangs_ends(server, lab, keys, monkeypatch):
    real = people_scripts.helpers
    monkeypatch.setattr(people_scripts, "helpers", lambda body: [x.replace("timeout 20", "timeout 2")
                                                                 for x in real(body)])
    monkeypatch.setattr(people, "SCRIPT_TIMEOUT", 15)
    instead(server, "tail", "exec sleep 60")  # as reading a pipe would
    with pytest.raises(ValueError, match="no answer"):
        people.add_key(lab, "ndoe", public(keys("kpark")))
    assert not server.has("pgrep -x sleep")
