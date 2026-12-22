import os
import subprocess

import pytest

from hpc_hub.compute import jobs
from tests.helpers import on_linux_cluster


def test_parse_jobs():
    text = ("101|hpc-hub|jdoe|devel|RUNNING|1:02|4:00:00|2|16G|r101u05\n"
            "99|train|jdoe|gpu|PENDING|0:00|1-00:00:00|8|64G|(Priority)\n"
            "98|old|jdoe|devel|CANCELLED by 1|0:10|4:00:00|2|16G|r1\n"
            "garbage line\n")
    got = jobs.parse_jobs(text)
    assert [j.job_id for j in got] == ["101", "99", "98"]
    assert got[0].from_app and not got[1].from_app
    assert got[1].where == "(Priority)" and got[2].state == "CANCELLED"


def test_job_su():
    text = ("7|vs|me|general|RUNNING|1:30:00|4:00:00|4|16G|n1|standard\n"
            "8|free|me|general|RUNNING|1:00:00|4:00:00|4|16G|n2|low\n"
            "9|wait|me|general|PENDING|0:00|1-00:00:00|8|32G|(Priority)|standard\n"
            f"{jobs.BILLING}\n7|cpu=4,mem=16G,node=1,billing=6|\n8|cpu=4,billing=4|\n"
            f"{jobs.QOS_LIST}\nlow|0.000000\nstandard|1.000000\n")
    a, b, c = jobs.parse_jobs(text)
    assert (a.qos, a.billing, a.su_spent, a.su_max) == ("standard", 6, 9.0, 24.0)
    assert b.factor == 0 and b.su_max == 0
    assert c.billing == 0 and c.su_max == 192.0  # no billing yet: count cores
    old = jobs.parse_jobs("5|x|me|p|COMPLETED|01:00:00|02:00:00|2|8G|n1|standard|billing=2,cpu=2\n")[0]
    assert (old.billing, old.su_spent) == (2, 2.0)


def test_seconds():
    assert [jobs.seconds(t) for t in ("1-02:03:04", "02:03:04", "03:04", "5", "1-02", "UNLIMITED")] == [
        93784, 7384, 184, 300, 93600, 0]


def test_jobs_command():
    assert '-u "$USER"' in jobs.jobs_command(jobs.MINE)
    assert "-u" not in jobs.jobs_command(jobs.ALL).split(";")[0]
    assert "-A mygroup" in jobs.jobs_command(jobs.GROUP, account="mygroup")
    assert "sacctmgr" in jobs.jobs_command(jobs.GROUP)  # no group picked: all of yours
    assert jobs.jobs_command(jobs.HISTORY, 3).startswith('{ SLURM_BITSTR_LEN=0 sacct -n -P -X -u "$USER" -S now-3days')


def test_wait_gone(monkeypatch):
    states = iter(["RUNNING", "COMPLETING", ""])

    class Ssh:
        def run(self, cmd, timeout=60):
            return subprocess.CompletedProcess(cmd, 0, next(states) + "\n", "")
        on_login = run
    monkeypatch.setattr(jobs.time, "sleep", lambda _s: None)
    assert jobs.wait_gone(Ssh(), "42")

    class Stuck:
        def run(self, cmd, timeout=60):
            return subprocess.CompletedProcess(cmd, 0, "RUNNING\n", "")
        on_login = run
    clock = iter(range(0, 100, 5))
    monkeypatch.setattr(jobs.time, "monotonic", lambda: next(clock))
    assert not jobs.wait_gone(Stuck(), "42", seconds=12)


def test_wait_gone_a_busy_slurm_is_not_gone(monkeypatch):
    said = iter([(1, "squeue: error: Socket timed out on send/recv operation"),
                 (1, "slurm_load_jobs error: Invalid job id specified")])

    class Ssh:
        def __init__(self):
            self.asked = 0

        def run(self, cmd, timeout=60):
            self.asked += 1
            code, err = next(said)
            return subprocess.CompletedProcess(cmd, code, "", err)
    monkeypatch.setattr(jobs.time, "sleep", lambda _s: None)
    ssh = Ssh()
    assert jobs.wait_gone(ssh, "42") and ssh.asked == 2


def test_parse_details():
    text = ("JobId=1430555 JobName=hpc-hub-vscode\n   UserId=jdoe(12345) GroupId=jdoe(12345) MCS_label=N/A\n"
            "   JobState=RUNNING Reason=None Dependency=(null)\n   RunTime=00:07:39 TimeLimit=02:00:00 TimeMin=N/A\n"
            "   AllocNode:Sid=login02:3010257\n   AllocTRES=cpu=16,mem=64G,node=1,billing=16\n"
            "   StdOut=/home/x/out-1.out\n   StdErr=\n")
    d = jobs.parse_details(text)
    assert d["JobState"] == "RUNNING" and d["AllocTRES"] == "cpu=16,mem=64G,node=1,billing=16"
    assert d["UserId"] == "jdoe(12345)" and d["StdOut"] == "/home/x/out-1.out" and d["StdErr"] == ""
    assert d["AllocNode:Sid"] == "login02:3010257"
    assert jobs.parse_details("JobID=5\nState=COMPLETED\n") == {"JobID": "5", "State": "COMPLETED"}


def test_group_scope_lists_my_accounts_jobs():
    cmd = jobs.jobs_command(jobs.GROUP)
    assert "sacctmgr -n -P show assoc user=\"$USER\" format=account" in cmd
    assert '-A $a' in cmd and '-u $USER' in cmd  # falls back to your own jobs without an account


def test_expanse_billing_is_su_seconds_an_hour():
    line = "5|x|me|shared|COMPLETED|01:00:00|02:00:00|4|16G|n1|shared-normal|billing=28800,cpu=4,mem=16G,node=1\n"
    job = jobs.parse_jobs(line, per_su=3600)[0]
    assert (job.billing, job.su_spent, job.su_max) == (8, 8, 16)


# -- GPUs: 2026-12-09 report, "some of these jobs are GPUs, but it shows all of them as CPUs" -------------------------

def row(job, number=None, user="jdoe"):
    return f"{job}|train|{user}|gpu|RUNNING|1:00:00|4:00:00|8|64G|n0042|standard|{number or job}\n"


def test_the_gpus_slurm_counts_for_a_job_are_kept():
    a, b = jobs.parse_jobs(row("21") + row("20") + f"{jobs.BILLING}\n21|cpu=8,billing=40,gres/gpu:a100=1|\n"
                           "20|cpu=8,billing=8|\n")
    assert "gres/gpu:a100=1" in a.tres and a.billing == 40
    assert "gpu" not in b.tres


def test_a_job_of_an_array_gets_its_own_gpus_and_billing():
    """squeue lists it as 812345_7, and its TRES under a number of its own."""
    text = (row("812345_7", "812352") + row("812345_[8-9]", "812345")
            + f"{jobs.BILLING}\n812352|cpu=8,billing=40,gres/gpu=1|\n812345|cpu=8,billing=80,gres/gpu=2|\n")
    one, rest = jobs.parse_jobs(text)
    assert (one.job_id, one.billing, "gres/gpu=1" in one.tres) == ("812345_7", 40, True)
    assert (rest.billing, "gres/gpu=2" in rest.tres) == (80, True)


def test_a_finished_jobs_gpus_come_from_sacct():
    job = jobs.parse_jobs("5|x|jdoe|gpu|COMPLETED|01:00:00|02:00:00|4|16G|n1|standard|billing=20,cpu=4,gres/gpu=1\n")[0]
    assert "gres/gpu=1" in job.tres and job.billing == 20


@pytest.mark.parametrize("scope, account, who", [
    (jobs.MINE, "", '-u "$USER"'), (jobs.ALL, "", ""), (jobs.GROUP, "mygroup", "-A mygroup"),
    (jobs.GROUP, "", '$([ -n "$a" ]'),
])
def test_the_gpus_are_asked_for_the_jobs_listed_not_only_yours(scope, account, who):
    first, second = (x.split("|")[0] for x in jobs.jobs_command(scope, account=account).split("squeue -h")[1:])
    assert first.split(" -o ")[0] == second.split(" -O ")[0]
    assert who in first


@on_linux_cluster
@pytest.mark.parametrize("scope, account", [(jobs.MINE, ""), (jobs.ALL, ""), (jobs.GROUP, "mygroup"), (jobs.GROUP, "")])
def test_the_command_runs_in_a_shell(tmp_path, scope, account):
    for name, body in {"squeue": f"""case "$*" in *tres-alloc*) echo '21|cpu=8,billing=40,gres/gpu=1|';;
*) echo '{row("21").strip()}';; esac""", "sacctmgr": "echo mygroup"}.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n")
        (tmp_path / name).chmod(0o755)
    out = subprocess.run(["bash", "-c", jobs.jobs_command(scope, account=account)], capture_output=True, text=True,
                         env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "USER": "jdoe"})
    job, = jobs.parse_jobs(out.stdout)
    assert (job.job_id, job.billing) == ("21", 40) and "gres/gpu=1" in job.tres


@on_linux_cluster
@pytest.mark.parametrize("scope", [jobs.MINE, jobs.ALL, jobs.GROUP, jobs.HISTORY])
def test_slurm_that_fails_is_an_error_not_no_jobs(tmp_path, scope):
    for name in ("squeue", "sacct", "sacctmgr"):
        (tmp_path / name).write_text("#!/bin/sh\necho 'error: Socket timed out on send/recv operation' >&2\nexit 1\n")
        (tmp_path / name).chmod(0o755)

    class Ssh:
        def read(self, cmd, timeout=60):
            return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True,
                                  env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "USER": "jdoe"})
    with pytest.raises(jobs.SlurmError, match="Socket timed out"):
        jobs.list_jobs(Ssh(), scope)


def test_pending_jobs_keep_estimated_start_with_cluster_timezone():
    text = (
        "101|train|jdoe|gpu|PENDING|0:00|4:00:00|4|16G|(Resources)|normal|101|2026-12-16T18:30:00\n"
        "102|wait|jdoe|gpu|PENDING|0:00|4:00:00|4|16G|(Priority)|normal|102|N/A\n"
        f"{jobs.TZ_MARK}\n"
        "-0800\n"
    )
    a, b = jobs.parse_jobs(text)
    assert a.start_time == "2026-12-16T18:30:00-08:00"
    assert b.start_time == ""
