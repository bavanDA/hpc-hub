"""Compute's failures leave a trace and take nothing down (2026-12-06): a scancel that fails, a cluster that gives no
answer, a full disk, a desktop whose VNC port is gone, sacct missing on the cluster."""

import socket
import subprocess
import threading
import time

import pytest

from hpc_hub.compute import job_size, limits, salloc, slurm, vnc_bridge
from hpc_hub.compute.sizing import size_measure
from hpc_hub.compute.usage import accounts
from hpc_hub.core.config import ComputeProfile
from tests.compute.test_guide import EXPANSE


class Said:
    """An ssh stand-in that answers every command with res, keeps its log lines and what it ran."""

    def __init__(self, res: subprocess.CompletedProcess | None = None, fails: Exception | None = None):
        self.res, self.fails, self.lines, self.ran = res, fails, [], []

    def log(self, line: str) -> None:
        self.lines.append(line)

    def run(self, command, timeout=60, fast=None):
        self.ran.append(command)
        if self.fails:
            raise self.fails
        return self.res
    on_login = read = run


def test_a_scancel_that_fails_is_said_and_reaches_the_caller():
    """2026-12-07: a scancel that failed was only logged, so the screen said stopped while the job ran on."""
    ssh = Said(subprocess.CompletedProcess("", 1, "", "scancel: error: Kill job error on job id 77: Access denied\n"))
    with pytest.raises(slurm.StopFailed) as got:
        slurm.cancel(ssh, "77")
    assert str(got.value) == "Couldn't stop job 77. It may still be running."
    assert got.value.kind == "stop-failed" and got.value.details == {"job": "77"}
    assert ssh.lines == ["slurm: scancel 77 failed (exit code 1): scancel: error: Kill job error on job id 77: "
                         "Access denied"]


@pytest.mark.parametrize("fails", [subprocess.TimeoutExpired("scancel 12345", 60), OSError("connection reset")])
def test_a_scancel_that_cant_reach_the_cluster_reaches_the_caller(fails):
    ssh = Said(fails=fails)
    with pytest.raises(slurm.StopFailed, match="^Couldn't stop job 12345. It may still be running.$"):
        slurm.cancel(ssh, "12345")
    assert ssh.lines and ssh.lines[0].startswith("slurm: scancel 12345 failed: ")


def test_a_scancel_slurm_was_too_busy_for_reaches_the_caller():
    ssh = Said(subprocess.CompletedProcess("", 1, "", "scancel: error: Kill job error on job id 12345: Socket timed "
                                                       "out on send/recv operation\n"))
    with pytest.raises(slurm.StopFailed, match="12345"):
        slurm.cancel(ssh, "12345")


def test_a_job_already_gone_counts_as_stopped():
    ssh = Said(subprocess.CompletedProcess("", 1, "", "scancel: error: Kill job error on job id 12345: Invalid job "
                                                       "id specified\n"))
    slurm.cancel(ssh, "12345")  # nothing to stop: no error
    assert ssh.ran == ["scancel 12345"]


class Waiting:
    """salloc waiting in the queue: its output goes on until it is stopped."""

    def __init__(self):
        self.ended = threading.Event()
        self.terminated = False

    @property
    def stdout(self):
        yield "salloc: Pending job allocation 79\n"
        self.ended.wait(10)

    def poll(self):
        return 0 if self.ended.is_set() else None

    def wait(self):
        return 1

    def terminate(self):
        self.terminated = True
        self.ended.set()


def test_stopping_salloc_when_scancel_fails_still_ends_it():
    """2026-12-06: a scancel that raised (the connection was going) killed the watching thread before it stopped
    salloc, and Connect waited on a node it had been told to stop asking for."""
    proc, lines, pending = Waiting(), [], []

    class Ssh(Said):
        def popen(self, command, **kw):
            return proc

    ssh = Ssh(fails=subprocess.TimeoutExpired("scancel 79", 60))
    got = []

    def go():
        try:
            salloc.allocate(ssh, ComputeProfile(), lines.append, on_pending=pending.append,
                            cancelled=lambda: bool(pending))
        except Exception as e:  # noqa: BLE001 - what the test looks at
            got.append(e)
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive(), "allocate still waits on salloc"
    assert proc.terminated
    # Stop waiting whose scancel failed: said, never a quiet "Cancelled" (the job may still wait, or run)
    assert isinstance(got[0], slurm.StopFailed) and str(got[0]) == "Couldn't stop job 79. It may still be running."
    assert any(line.startswith("slurm: couldn't cancel job 79: TimeoutExpired") for line in lines)


def test_a_refusal_stays_the_reason_when_its_scancel_fails_too():
    class Proc:
        stdout = iter(["salloc: Pending job allocation 78\n", "salloc: error: Job submit/allocate failed\n"])

        def poll(self):
            return 1

        def wait(self):
            return 1

    class Ssh(Said):
        def popen(self, command, **kw):
            return Proc()

    lines = []
    with pytest.raises(slurm.SlurmError, match="allocate failed"):
        salloc.allocate(Ssh(fails=OSError("connection to the login node broke")), ComputeProfile(), lines.append)
    assert "slurm: couldn't cancel job 78: OSError: connection to the login node broke" in lines


def test_limits_come_even_when_they_cant_be_kept(monkeypatch, tmp_path):
    """2026-12-06: a full disk failed the node form, though the cluster had answered."""
    monkeypatch.setattr(limits, "_file", lambda cluster_id: tmp_path / "not-a-folder" / "limits.json")
    ssh = Said(subprocess.CompletedProcess("", 0, EXPANSE, ""))
    assert limits.fetch(ssh, "expanse").partitions
    assert ssh.lines == []  # the cluster answered: nothing to say in its log


def test_limits_the_cluster_wouldnt_give_are_said(monkeypatch, tmp_path):
    monkeypatch.setattr(limits, "log_dir", lambda: tmp_path)
    ssh = Said(subprocess.CompletedProcess("", 255, "", "Connection to login.example.edu closed by remote host.\n"))
    assert not limits.fetch(ssh, "wulver").partitions
    assert ssh.lines == ["Limits: the cluster's queues couldn't be read (exit code 255): Connection to "
                         "login.example.edu closed by remote host."]
    assert not (tmp_path / "limits-wulver.json").exists()


def test_usage_with_no_answer_is_said():
    ssh = Said(subprocess.CompletedProcess("", 255, "", "ssh: connect to host login.example.edu: timed out\n"))
    assert accounts.account_usage(ssh) == []
    assert ssh.lines == ["Usage: the cluster gave no answer (exit code 255): ssh: connect to host "
                         "login.example.edu: timed out"]


def test_getusage_saying_something_else_is_logged(capsys):
    got = accounts.parse_getusage("@USER jdoe\n@ACCOUNT ab12\nError: no such account\n")
    assert got == []
    assert "getusage's answer for ab12 isn't JSON" in capsys.readouterr().err


def test_the_desktop_whose_vnc_port_is_gone_is_said(capsys):
    with socket.socket() as probe:  # a port nothing listens on
        probe.bind(("127.0.0.1", 0))
        dead = probe.getsockname()[1]
    bridge = vnc_bridge.Bridge("127.0.0.1", dead)
    try:
        from tests.compute.test_vnc_bridge import upgrade
        s, head = upgrade(bridge.port, bridge.token)
        s.close()
        assert b"502" in head
        for _ in range(50):
            if "didn't answer" in (err := capsys.readouterr().err):
                break
            time.sleep(0.05)
        assert f"Desktop: the desktop's VNC port {dead} didn't answer" in err
    finally:
        bridge.close()


def test_a_viewer_without_the_token_is_logged(capsys):
    from tests.compute.test_vnc_bridge import upgrade
    bridge = vnc_bridge.Bridge("127.0.0.1", 1)
    try:
        s, head = upgrade(bridge.port, "not-the-token")
        s.close()
        assert b"403" in head
        assert "refused a connection without a token it handed out" in capsys.readouterr().err
    finally:
        bridge.close()


def test_hpchub_size_says_when_sacct_is_missing(monkeypatch, capsys):
    def run(*a, **kw):
        raise FileNotFoundError(2, "No such file or directory", "sacct")
    monkeypatch.setattr(size_measure.subprocess, "run", run)
    assert size_measure.sh(["sacct", "-n"]) == (1, "")
    assert "hpchub-size: sacct didn't run:" in capsys.readouterr().err


def test_hpchub_size_says_what_a_failing_sacct_said(monkeypatch, capsys):
    monkeypatch.setattr(size_measure.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(
        a, 1, "", "sacct: error: Problem talking to the database: Connection refused\n"))
    assert size_measure.sh(["sacct", "-n"]) == (1, "")
    assert "hpchub-size: sacct: sacct: error: Problem talking to the database" in capsys.readouterr().err


def test_the_size_check_logs_hpchub_sizes_notes():
    ssh = Said(subprocess.CompletedProcess("", 0, '{"runs": 0}\n', "hpchub-size: sacct didn't run: [Errno 2]\n"))
    assert job_size.check(ssh, "~/run.sh") == {"runs": 0}
    assert ssh.lines == ["Job size: sacct didn't run: [Errno 2]"]
