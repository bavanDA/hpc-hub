"""Why a job waits, in Slurm's own words and in the app's (compute/job_text.py REASONS were written from Slurm's
docs and from what clusters printed; here real Slurm 26.05 prints them), and the maintenance Slurm has booked."""

import time

import pytest

from hpc_hub.compute import job_text, jobs, maintenance

STD = ("-q", "standard", "--mem=500M", "--time=00:10:00")


def reason(cluster, job: str, seconds: float = 30, before: tuple[str, ...] = ()) -> str:
    """squeue's %r once Slurm has looked at the job (None and the first pass's Priority wait a moment, and so do the
    reasons in before: Dependency, until the job it waits for has ended)."""
    end = time.monotonic() + seconds
    said = ""
    while time.monotonic() < end:
        said = cluster.sh(f"squeue -h -j {job} -o %r").stdout.strip()
        if said and said not in ("None", "Priority", *before):
            return said
        time.sleep(1)
    return said


def shown(s, job: str) -> str:
    """What the Jobs page says for it: the reason under the state."""
    j = {x.job_id: x for x in jobs.list_jobs(s.ssh, jobs.MINE)}[job]
    return job_text.reason_text(j.where)


def test_held_by_you(cluster, sessions):
    job = cluster.sbatch("jdoe", "--hold", *STD)
    s, _ = sessions.connect()
    assert reason(cluster, job) == "JobHeldUser" and shown(s, job) == "On hold by you"


def test_waiting_for_another_job(cluster, sessions):
    first = cluster.sbatch("jdoe", *STD)
    job = cluster.sbatch("jdoe", f"--dependency=afterok:{first}", *STD)
    s, _ = sessions.connect()
    assert reason(cluster, job) == "Dependency" and shown(s, job) == "Waiting for another job to finish"


def test_a_dependency_that_can_never_be_met(cluster, sessions):
    first = cluster.sbatch("jdoe", *STD, wrap="exit 1")
    job = cluster.sbatch("jdoe", f"--dependency=afterok:{first}", "--kill-on-invalid-dep=no", *STD)
    s, _ = sessions.connect()
    assert reason(cluster, job, 60, before=("Dependency",)) == "DependencyNeverSatisfied"
    assert shown(s, job) == "Won't start: the job it waits for failed"


def test_a_start_time_ahead(cluster, sessions):
    job = cluster.sbatch("jdoe", "--begin=now+1hour", *STD)
    s, _ = sessions.connect()
    assert reason(cluster, job) == "BeginTime" and shown(s, job) == "Waiting for its start time"


def test_one_debug_job_at_a_time(cluster, sessions):
    debug = ("-p", "debug", "-q", "debug", "--mem=500M", "--time=00:10:00")
    first = cluster.sbatch("jdoe", *debug)
    cluster.wait_state(first, "RUNNING")
    job = cluster.sbatch("jdoe", *debug)
    s, _ = sessions.connect()
    assert reason(cluster, job).startswith("QOSMaxJobsPerUser")
    assert shown(s, job) == "Waiting: one of your jobs must end first"


def test_longer_than_the_queue_allows(cluster, sessions):
    """Wulver doesn't refuse it at submit (EnforcePartLimits=NO): it waits for good."""
    job = cluster.sbatch("jdoe", "-p", "debug", "-q", "debug", "--mem=500M", "--time=02:00:00")
    s, _ = sessions.connect()
    said = reason(cluster, job)
    assert said.startswith(("PartitionTimeLimit", "QOSMaxWallDurationPerJobLimit")), said
    assert shown(s, job).startswith("Won't start"), (said, shown(s, job))


def test_a_drained_node_asked_for_by_name(cluster, sessions):
    job = cluster.sbatch("jdoe", "--nodelist=c3", *STD)
    s, _ = sessions.connect()
    said = reason(cluster, job)
    assert said.startswith("ReqNodeNotAvail"), said
    assert shown(s, job) == "Waiting: its nodes are down or reserved"


def test_a_node_that_is_down_asked_for_by_name(cluster, sessions):
    job = cluster.sbatch("jdoe", "--nodelist=c4", *STD)
    s, _ = sessions.connect()
    said = reason(cluster, job)
    assert said.startswith(("ReqNodeNotAvail", "Nodes required for job are DOWN")), said
    assert shown(s, job) in ("Waiting: its nodes are down or reserved", "Waiting: its nodes are down")


def test_waiting_for_cores_shows_an_estimated_start(cluster, sessions):
    big = cluster.sbatch("asmith", "--nodelist=c2", "-c", "4", "--mem=500M", "-q", "standard", "--time=00:20:00")
    cluster.wait_state(big, "RUNNING")
    job = cluster.sbatch("jdoe", "-c", "4", "--mem=500M", "-q", "standard", "--time=00:10:00")
    s, _ = sessions.connect()
    assert reason(cluster, job) in ("Resources", "Priority")
    start = ""
    for _ in range(30):  # the backfill pass (bf_interval=5) makes the estimate
        start = {x.job_id: x for x in jobs.list_jobs(s.ssh, jobs.MINE)}[job].start_time
        if start:
            break
        time.sleep(1)
    assert start and start[:4].isdigit() and ("+" in start[10:] or "-" in start[10:]), start


def test_maintenance_slurm_has_booked_is_found(cluster, sessions):
    cluster.sh("scontrol create reservation reservationname=maint starttime=now+2hours duration=120 nodes=ALL "
               "users=root flags=maint,ignore_jobs")
    s, _ = sessions.connect()
    m = maintenance.next_maintenance(s.ssh)
    assert m and not m.active and 110 <= m.minutes_left <= 121, m
    job = cluster.sbatch("jdoe", "-q", "standard", "--mem=500M", "--time=04:00:00")
    said = reason(cluster, job)
    assert said.startswith("ReqNodeNotAvail") or said == "Resources", said
    if "maintenance" in said.lower():
        assert shown(s, job) == "Waiting: maintenance has to finish first"


def test_a_reservation_for_a_few_nodes_is_no_maintenance(cluster, sessions):
    cluster.sh("scontrol create reservation reservationname=fix starttime=now+1hour duration=60 nodes=c1 "
               "users=root flags=maint")
    s, _ = sessions.connect()
    assert maintenance.next_maintenance(s.ssh) is None



DENIED = ("bug: Slurm 26's reason for a QoS the queue denies (\"Job's QOS not permitted to use this partition "
          "(general denies debug,course including debug)\") is not in job_text.REASONS, so the Jobs page says "
          "\"Waiting: ...\" for a job that can never start (Wulver prints it today)")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=DENIED)
def test_a_priority_the_queue_denies_is_said_to_never_start(cluster, sessions):
    job = cluster.sbatch("jdoe", "-p", "general", "-q", "debug", "--mem=500M", "--time=00:10:00")
    s, _ = sessions.connect()
    said = reason(cluster, job)
    assert "QOS" in said and "not permitted" in said, said
    assert shown(s, job).startswith("Won't start"), shown(s, job)
