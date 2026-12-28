"""Plain card messages for failed connects."""

import pytest

from hpc_hub.connect import messages
from hpc_hub.core import config

WULVER, YALE, SDSC = (next(c for c in config.default_clusters() if c.id == i) for i in ("wulver", "yale", "sdsc"))


def test_duo_timeout_says_what_to_do():
    assert messages.plain("SSH login timed out", WULVER).startswith("Duo wasn't approved in time")
    assert messages.plain("SSH login timed out", SDSC) == "The sign-in took too long. Click Try again."


def test_refused_login_names_the_cluster_and_its_label():
    msg = messages.plain("jdoe@wulver.njit.edu: Permission denied (keyboard-interactive).", WULVER)
    assert msg == "Wulver (NJIT) didn't accept your UCID or password. Check them in Settings, then try again."
    assert "code" in messages.plain("Permission denied", SDSC)
    refused = "Permission denied (publickey)"
    assert messages.plain(refused, YALE, duo_asked=False).startswith(refused + " ")


# 2026-12-16, twice from Windows: "Yale Bouchet: jdoe@bouchet.ycrc.yale.edu: Permission denied (publickey,keyboard-
# interactive,password)." right after the key went on Yale's key page, which Yale takes up to 10 minutes to pick up
def test_a_key_refused_soon_after_adding_it_says_to_wait_and_try_again():
    err = "jdoe@bouchet.ycrc.yale.edu: Permission denied (publickey,keyboard-interactive,password)."
    said = messages.plain(err, YALE, username="jdoe", key_new=True)
    assert said == ("Yale may take up to 10 minutes to pick up your new SSH key. Wait a few minutes, then click "
                    "Try again.")
    # nobody told HPC Hub about a new key: the cluster's own words stay, and the wait is only a possibility
    assert messages.plain(err, YALE, duo_asked=False, username="jdoe") == (
        err + " Is your SSH key new? Yale may take up to 10 minutes to pick it up.")
    assert messages.plain(err, WULVER, username="jdoe", key_new=True) != said  # no key page there


def test_the_key_is_only_suspected_when_it_can_be_the_cause():
    err = "jdoe@bouchet.ycrc.yale.edu: Permission denied (publickey,keyboard-interactive,password)."
    assert messages.plain(err, YALE, duo_asked=True, username="jdoe") == err  # Duo comes after the key was taken
    taken = "jdoe@bouchet.ycrc.yale.edu: Permission denied (keyboard-interactive,password)."
    assert messages.plain(taken, YALE, duo_asked=False, username="jdoe") == taken
    openconnect = "Could not start openconnect: [Errno 13] Permission denied"
    for new in (True, False):
        assert messages.plain(openconnect, YALE, duo_asked=False, username="jdoe", key_new=new) == openconnect


def test_an_email_as_the_user_name_says_to_use_the_clusters_own_id():
    err = "jdoe@example.edu@bouchet.ycrc.yale.edu: Permission denied (publickey,keyboard-interactive,password)."
    said = messages.plain(err, YALE, username="jdoe@example.edu", key_new=True)
    assert said == "Your Yale user name is an email address. Open Settings and replace it with your Yale NetID."
    assert "UCID" in messages.plain("Permission denied", WULVER, username="jdoe@example.edu")
    # ssh's own words always read like an email (user@host): only the user name counts
    assert "email" not in messages.plain("jdoe@wulver.njit.edu: Permission denied", WULVER, username="jdoe")


def test_wrong_password_names_the_username():
    assert messages.login_refused(WULVER, "ab123") == (
        "Wulver (NJIT) didn't accept the password for ab123. Type it again, or check your UCID.")


def test_unreachable_and_unknown():
    assert messages.plain("ssh: connect to host x port 22: Connection timed out", WULVER).endswith("Is the VPN on?")
    assert messages.plain("something new", WULVER) == "something new"


def test_messages_follow_the_house_rules():
    said = [messages.CANCELLED]
    for c in (WULVER, YALE, SDSC):
        for err in ("SSH login timed out", "VPN login timed out", "Permission denied", "Connection timed out"):
            said.append(messages.plain(err, c))
    for text in said:
        assert " if " not in f" {text.lower()} " and "\u2014" not in text and "\u2013" not in text, text
        assert "Log in" not in text and "Login" not in text, text


# 2026-12-08: Duo's own words when it has turned an account off or locked it
@pytest.mark.parametrize("line", [
    "ssh: Your account is disabled and cannot access this application. Please contact your administrator.",
    "Your account has been locked out due to excessive authentication failures.",
    "ssh: Your account has been locked. Please contact your administrator.",
])
def test_duo_account_off_is_recognized(line):
    from hpc_hub.connect.messages import duo_account_off
    assert duo_account_off(line)


@pytest.mark.parametrize("line", [
    "ssh: Permission denied (gssapi-keyex,gssapi-with-mic,keyboard-interactive).",
    "ssh: | Use Policy (AUP) at                                                         |",
    "Duo two-factor login for u",
    "ssh: Success. Logging you in...",
])
def test_other_lines_are_not_a_duo_account_off(line):
    from hpc_hub.connect.messages import duo_account_off
    assert not duo_account_off(line)


def test_the_duo_account_off_message_names_the_cluster_and_no_dashes():
    from hpc_hub.connect.messages import duo_account_off_message
    from hpc_hub.core.config import ClusterConfig
    said = duo_account_off_message(ClusterConfig(id="t", name="Test", host="login.example.edu"))
    assert "Test" in said and "Duo" in said and "password" in said
    assert "—" not in said and "–" not in said


# 2026-12-08: Wulver's banner during its maintenance
@pytest.mark.parametrize("line,said", [
    ("ssh: | Wulver is out service for scheduled maintenance from 8:00 to 21:00 today.   |",
     "Wulver is out service for scheduled maintenance from 8:00 to 21:00 today."),
    ("The cluster is unavailable due to maintenance.", "The cluster is unavailable due to maintenance."),
    ("ssh: Login nodes are down for maintenance until noon", "Login nodes are down for maintenance until noon"),
])
def test_a_maintenance_notice_is_recognized(line, said):
    from hpc_hub.connect.messages import maintenance_notice
    assert maintenance_notice(line) == said


@pytest.mark.parametrize("line", [
    "ssh: | Please see https://hpc.example.edu/Policies/maintenance for details.           |",
    "ssh: | Next maintenance window: first Tuesday of the month |",
    "ssh: Permission denied (gssapi-keyex,gssapi-with-mic,keyboard-interactive).",
    "ssh: | For assistance, please wait until 21:00 today.                  |",
])
def test_other_lines_are_not_a_maintenance_notice(line):
    from hpc_hub.connect.messages import maintenance_notice
    assert maintenance_notice(line) == ""


@pytest.mark.parametrize("notice,said", [
    ("Wulver is out service for scheduled maintenance from 8:00 to 21:00 today.",
     "Example HPC is down for maintenance 8:00 to 21:00 today."),
    ("The cluster is down for maintenance until 5 pm tomorrow",
     "Example HPC is down for maintenance until 5 pm tomorrow."),
    ("Login nodes are offline for maintenance from 9am to 1pm", "Example HPC is down for maintenance 9am to 1pm."),
    ("The cluster is unavailable due to maintenance.", "Example HPC is down for maintenance."),  # no hours given
    ("", "Example HPC is down for maintenance."),
])
def test_the_maintenance_message_gives_the_hours_when_the_notice_does(notice, said):
    from types import SimpleNamespace

    from hpc_hub.connect.messages import maintenance_message
    got = maintenance_message(SimpleNamespace(name="Example HPC"), notice)
    assert got == said
    assert "\u2014" not in got and "\u2013" not in got and "password" not in got


@pytest.mark.parametrize("line,url", [
    ("ssh: | Please see https://hpc.example.edu/Policies/maintenance for details.           |",
     "https://hpc.example.edu/Policies/maintenance"),
    ("See https://status.example.edu.", "https://status.example.edu"),
    ("ssh: |https://a.example.edu/x|", "https://a.example.edu/x"),
    ("ssh: | no page here |", ""),
    ("ssh: | ftp://files.example.edu |", ""),  # web pages only
])
def test_the_link_is_the_web_address_in_the_line(line, url):
    from hpc_hub.connect.messages import banner_link
    assert banner_link(line) == url
