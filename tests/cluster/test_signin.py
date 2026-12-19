"""Signing in to a real sshd: the password and Duo over keyboard-interactive (PAM), SSH keys, refusals that must not
read as a wrong password, and Slurm found only on a login shell's PATH."""

import os
import subprocess
import time

import pytest

from hpc_hub.connect.session import State
from hpc_hub.core import ssh_async
from hpc_hub.core.credentials import Login
from hpc_hub.core.ssh import SshMaster

MAINTENANCE = ("Login1 is out of service for scheduled maintenance from 8:00 to 21:00 today.\n"
               "See https://hpc.example.edu/maintenance for details.\n")


@pytest.fixture
def asyncssh_backend(monkeypatch, tmp_path):
    """The Windows way in: asyncssh in this process, with its own known_hosts, no keys or agent of yours."""
    pytest.importorskip("asyncssh")
    monkeypatch.setenv("HPC_HUB_SSH", "asyncssh")
    monkeypatch.setenv("HPC_HUB_SSH_PERSIST", "0")
    monkeypatch.setattr(ssh_async, "KNOWN_HOSTS", tmp_path / "known_hosts")
    monkeypatch.setattr(ssh_async, "OPTIONS", {"client_keys": None, "agent_path": None, "config": []})


def answered(cluster, user="jdoe") -> list[str]:
    return [line for line in cluster.pushes() if line.split()[1:2] == [user]]


def test_password_and_duo_sign_in_with_openssh(cluster, sessions):
    before = len(answered(cluster))
    s, rec = sessions.connect()
    assert s.state == State.CONNECTED, rec.text()
    assert isinstance(s.ssh, SshMaster)
    assert State.DUO in rec.states
    pushes = answered(cluster)[before:]
    assert len(pushes) == 1 and pushes[0].split()[2:] == ["1", "approved"]  # one push, answered with option 1
    assert s.ssh.on_login("id -un").stdout.strip() == "jdoe"


def test_password_and_duo_sign_in_with_asyncssh(cluster, sessions, asyncssh_backend):
    s, rec = sessions.connect()
    assert s.state == State.CONNECTED, rec.text()
    assert isinstance(s.ssh, ssh_async.AsyncSshMaster)
    assert s.ssh.on_login("hostname -s").stdout.strip() == "login1"


def test_slurm_is_found_on_the_login_shells_path_only(cluster, sessions):
    plain = cluster.as_user("jdoe", "bash -c 'command -v squeue || echo none'").stdout.strip()
    s, rec = sessions.connect()
    assert s.ssh.slurm_path and "/opt/slurm/bin" in s.ssh.slurm_path.split(":")
    assert "login shell's PATH only" in rec.text()
    assert s.ssh.run("squeue -h -o %i").returncode == 0  # HPC Hub's own commands get that PATH
    found, s.ssh.slurm_path = s.ssh.slurm_path, ""
    try:  # what a plain ssh command sees, without the PATH HPC Hub found
        raw = s.ssh._run_plain("command -v squeue || echo none", 30).stdout.strip()
    finally:
        s.ssh.slurm_path = found
    assert raw == "none", raw
    assert plain.endswith("squeue")  # a login shell (bash -lc) has it


def test_the_cluster_has_no_node_js(cluster, sessions):
    s, _ = sessions.connect()
    assert s.ssh.on_login("command -v node || echo none").stdout.strip() == "none"


def test_a_wrong_password_is_tried_once_and_said(cluster, sessions):
    before = len(cluster.pushes())
    s, rec = sessions.connect(password="not-it")
    assert s.state == State.ERROR
    assert s.wrong_password and rec.refused == ["ssh"]
    assert "didn't accept the password" in s.detail
    assert any("asked again" in line for line in rec.lines)  # stopped at the second ask: no lockout
    assert len(cluster.pushes()) == before  # Duo comes after a right password only (pam_unix is requisite)


DENIED = ("bug: a denied Duo push is followed by sshd asking the password again (a new keyboard-interactive round, as "
          "with pam_duo), and session.on_prompt counts that as the password asked twice: wrong_password is set and "
          "the card says the password was refused, though Duo only asks after a right one")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=DENIED)
def test_a_denied_push_fails_without_blaming_the_password(cluster, sessions):
    cluster.duo("deny")
    s, rec = sessions.connect()
    assert s.state == State.ERROR, rec.text()
    assert answered(cluster)[-1].split()[3] == "denied"
    assert not s.wrong_password and rec.refused == [], rec.text()


OFF_UNSEEN = ("bug: OpenSSH 9.6's client (Ubuntu 24.04) logs a keyboard-interactive instruction that has no prompt "
              "only at debug level ('debug1: input_userauth_info_req: kbd int inst: Your account is disabled ...'), "
              "so SshMaster never sees Duo's words: the password asked again reads as a wrong one, and the card says "
              "the password was refused (asyncssh, the Windows way, sees them: the test after this one)")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=OFF_UNSEEN)
def test_duo_account_disabled_keeps_the_password(cluster, sessions, tmp_path):
    cluster.duo("disabled")
    s, rec = sessions.connect()
    assert s.state == State.ERROR
    said = f"{s.detail}\n{rec.text()}\nOpenSSH by hand:\n{by_hand(cluster, tmp_path)}"
    assert "disabled" in s.detail and "didn't accept the password" not in s.detail, said
    assert not s.wrong_password and rec.refused == []


def test_duo_account_disabled_keeps_the_password_with_asyncssh(cluster, sessions, asyncssh_backend):
    cluster.duo("disabled")
    s, rec = sessions.connect()
    assert s.state == State.ERROR
    assert "disabled" in s.detail and "didn't accept the password" not in s.detail, f"{s.detail}\n{rec.text()}"
    assert not s.wrong_password and rec.refused == []


def by_hand(cluster, tmp_path) -> str:
    """What OpenSSH itself prints for one keyboard-interactive try, with the password from an askpass script."""
    ask = tmp_path / "askpass"
    ask.write_text("#!/bin/sh\necho pw\n")
    ask.chmod(0o700)
    opts = ["StrictHostKeyChecking=no", f"UserKnownHostsFile={tmp_path / 'kh'}",
            "PreferredAuthentications=keyboard-interactive", "NumberOfPasswordPrompts=1"]
    res = subprocess.run(["ssh", "-v", "-p", str(cluster.port), *(w for o in opts for w in ("-o", o)),
                          f"jdoe@{cluster.host}", "true"],
                         capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                         env={**os.environ, "SSH_ASKPASS": str(ask), "SSH_ASKPASS_REQUIRE": "force", "DISPLAY": ":0"})
    return "\n".join(line for line in res.stderr.splitlines() if "debug1: Reading" not in line)[-3000:]


def test_maintenance_banner_is_not_a_wrong_password(cluster, sessions):
    cluster.sh(f"printf %s {MAINTENANCE!r} > /var/lib/fakeduo/banner && touch /var/lib/fakeduo/maintenance")
    s, rec = sessions.connect()
    assert s.state == State.ERROR
    assert not s.wrong_password and rec.refused == []
    assert "maintenance" in s.detail.lower(), s.detail
    assert s.detail_link == "https://hpc.example.edu/maintenance"


def test_an_ssh_key_signs_in_with_no_password_and_no_duo(cluster, sessions, tmp_path):
    asyncssh = pytest.importorskip("asyncssh")
    key = asyncssh.generate_private_key("ssh-ed25519")
    path = tmp_path / "id_ed25519"
    key.write_private_key(str(path))
    path.chmod(0o600)
    cluster.authorize("jdoe", key.export_public_key().decode().strip())
    before = len(cluster.pushes())
    s, rec = sessions.connect(password=None, ssh_key=str(path))
    assert s.state == State.CONNECTED, rec.text()
    assert State.DUO not in rec.states and len(cluster.pushes()) == before


def test_a_second_connect_rides_the_open_login_with_no_new_push(cluster, sessions):
    s, rec = sessions.connect()
    pushes = len(cluster.pushes())
    done = []
    s.state = State.DISCONNECTED  # as after an app restart: the card is new, the login from before still open
    s.connect(Login("jdoe", "pw"), None)
    end = time.monotonic() + 60
    while s.state != State.CONNECTED and time.monotonic() < end:
        time.sleep(0.2)
    done.append(s.state)
    assert done == [State.CONNECTED], rec.text()
    assert "Still signed in to the cluster, so no Duo this time" in rec.text()
    assert len(cluster.pushes()) == pushes  # the main thing: no surprise push


def test_a_quiet_reconnect_after_the_login_ended_sends_no_push(cluster, sessions):
    s, rec = sessions.connect()
    s.ssh.stop()  # the cluster ended the login (a sleep that lasted too long)
    pushes = len(cluster.pushes())
    s.state = State.ERROR
    s.connect(Login("jdoe", "pw"), None, auto=True,
              quiet=True)
    end = time.monotonic() + 60
    while not s.held and time.monotonic() < end:
        time.sleep(0.2)
    assert s.held and s.state == State.ERROR, rec.text()
    assert len(cluster.pushes()) == pushes


def test_someone_with_no_slurm_account_still_signs_in(cluster, sessions):
    s, rec = sessions.connect(user="ndoe")
    assert s.state == State.CONNECTED, rec.text()
    assert s.ssh.run("squeue -h -u ndoe -o %i").returncode == 0
