"""Before OpenSSH 9.0 (Ubuntu 22.04 has 8.9) scp hands a cluster path to the cluster's shell, which runs what is in
it: anyone who can name a file or folder in a shared group folder could run a command as you when you downloaded
it, or uploaded into it. The path now goes quoted there; 9.0 and later copy over SFTP and take it as it is."""

import subprocess

import pytest

from hpc_hub.core import ssh
from hpc_hub.core.config import ClusterConfig

HOSTILE = "/scratch/groupA/$(echo ran).txt;echo ran `echo ran`"


def master():
    return ssh.SshMaster(ClusterConfig(id="t", name="Test", host="login.example.edu"), "jdoe", {}, lambda _: None)


def remote_part(argv: list[str]) -> str:
    """The cluster's side of an scp argv: what follows "login.example.edu:"."""
    return next(a for a in argv if a.startswith("login.example.edu:")).split(":", 1)[1]


def as_the_cluster_shell_reads_it(word: str) -> str:
    """What `scp -f <word>` gets as its path once the cluster's shell has read it (old scp's way)."""
    return subprocess.run(["bash", "-c", f"printf %s {word}"], capture_output=True, text=True, check=True).stdout


@pytest.mark.parametrize("path", [HOSTILE, "/home/jdoe/my results/run 1.out", "/scratch/groupA/-x", "/a/'b'"])
def test_old_scp_gets_the_path_as_it_is(monkeypatch, path):
    monkeypatch.setattr(ssh, "_scp_sftp", False, raising=False)
    down = master().copy_argv(":" + path, "/home/jdoe/Downloads/x")
    assert as_the_cluster_shell_reads_it(remote_part(down)) == path
    up = master().copy_argv("/home/jdoe/x.txt", ":" + path + "/")
    assert as_the_cluster_shell_reads_it(remote_part(up)) == path + "/"


def test_old_scp_keeps_the_home_folder():
    assert as_the_cluster_shell_reads_it(ssh.scp_path("~/a b/$(x)", sftp=False)).endswith("/a b/$(x)")
    assert ssh.scp_path("~", sftp=False) == "~" and ssh.scp_path("", sftp=False) == ""


def test_sftp_scp_takes_the_path_as_it_is(monkeypatch):
    monkeypatch.setattr(ssh, "_scp_sftp", True, raising=False)
    assert remote_part(master().copy_argv(":" + HOSTILE, "/tmp/x")) == HOSTILE


@pytest.mark.parametrize(("said", "sftp"), [
    ("OpenSSH_8.9p1 Ubuntu-3ubuntu0.10, OpenSSL 3.0.2 15 Mar 2022", False), ("OpenSSH_8.0p1, OpenSSL 1.1.1k", False),
    ("OpenSSH_9.0p1, LibreSSL 3.3.6", True), ("OpenSSH_10.2p1, OpenSSL 3.5.0", True),
    ("OpenSSH_for_Windows_9.5p1, LibreSSL 3.8.2", True), ("", False), ("Dropbear v2022.83", False),
])
def test_which_scp_this_is(monkeypatch, said, sftp):
    monkeypatch.setattr(ssh, "_scp_sftp", None)
    monkeypatch.setattr(ssh.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", said))
    assert ssh.scp_sftp() is sftp
