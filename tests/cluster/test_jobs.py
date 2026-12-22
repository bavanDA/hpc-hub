"""The Jobs page against real squeue, sacct and scontrol (compute/jobs.py, compute/job_text.py): the lists of each
scope, the fields, the details, cancel, and a job's name or array as Slurm really prints them."""

import time

import pytest

from hpc_hub.compute import job_ids, job_text, jobs
from hpc_hub.compute.slurm import SlurmError

STD = ("-q", "standard", "--mem=500M", "--time=00:10:00")


def listed(s, scope=jobs.MINE, account=""):
    return {j.job_id: j for j in jobs.list_jobs(s.ssh, scope, account=account)}


def listed_ids(s):
    return set(listed(s))


def test_mine_lists_my_running_and_waiting_jobs_only(cluster, sessions):
    running = cluster.sbatch("jdoe", *STD)
    held = cluster.sbatch("jdoe", "--hold", *STD)
    theirs = cluster.sbatch("asmith", *STD)
    cluster.wait_state(running, "RUNNING")
    s, _ = sessions.connect()
    got = listed(s)
    assert set(got) == {running, held}
    r, h = got[running], got[held]
    assert (r.user, r.partition, r.state, r.qos, r.cpus, r.mem) == ("jdoe", "general", "RUNNING", "standard", "1",
                                                                    "500M")
    assert r.where in ("c1", "c2") and r.limit == "10:00"
    assert (h.state, h.where) == ("PENDING", "(JobHeldUser)")
    assert job_text.reason_text(h.where) == "On hold by you"
    assert theirs not in got


def test_all_lists_everyones_jobs(cluster, sessions):
    mine, theirs = cluster.sbatch("jdoe", *STD), cluster.sbatch("asmith", *STD)
    s, _ = sessions.connect()
    got = listed(s, jobs.ALL)
    assert {mine, theirs} <= set(got) and got[theirs].user == "asmith"


def test_my_group_lists_the_jobs_billed_to_my_groups(cluster, sessions):
    lab = cluster.sbatch("asmith", "-A", "lab", *STD)
    elsewhere = cluster.sbatch("kdoe", "-A", "2099-fall-cs-200-kdoe", "-p", "course", "-q", "course", "--mem=500M",
                               "--time=00:10:00")
    s, _ = sessions.connect()
    got = listed(s, jobs.GROUP)
    assert lab in got and elsewhere not in got
    assert lab not in listed(s, jobs.GROUP, account="biglab")


def test_running_jobs_carry_what_slurm_bills(cluster, sessions):
    job = cluster.sbatch("jdoe", "-c", "2", "--mem=1G", "-q", "standard", "--time=00:10:00")
    free = cluster.sbatch("jdoe", "--mem=500M", "-q", "low", "--time=00:10:00")
    cluster.wait_state(job, "RUNNING")
    cluster.wait_state(free, "RUNNING")
    s, _ = sessions.connect()
    got = listed(s)
    j = got[job]
    assert "billing=" in j.tres and "cpu=2" in j.tres, j.tres
    assert j.billing >= 2 and j.factor == 1.0  # CPU=1.0,Mem=0.25G: 2 cores and 1 GB
    assert got[free].factor == 0.0  # low is free on Wulver


def test_a_gpu_job_shows_its_gpu(cluster, sessions):
    job = cluster.sbatch("jdoe", "-p", "gpu", "--gres=gpu:a100:1", *STD)
    cluster.wait_state(job, "RUNNING")
    s, _ = sessions.connect()
    j = listed(s)[job]
    assert "gres/gpu:a100=1" in j.tres or "gres/gpu=1" in j.tres, j.tres
    assert j.billing >= 16  # an A100 is 16 SU an hour here, as on Wulver


def test_an_array_job_lists_each_task_with_its_billing(cluster, sessions):
    first = cluster.sbatch("jdoe", "--array=1-3", *STD)
    s, _ = sessions.connect()
    running = []
    for _ in range(60):
        got = listed(s)
        running = [j for k, j in got.items() if k.startswith(f"{first}_") and j.state == "RUNNING"]
        if len(running) >= 2:
            break
        time.sleep(1)
    assert len(running) >= 2, got.keys()
    assert all("billing=" in j.tres for j in running), [(j.job_id, j.tres) for j in running]


@pytest.mark.parametrize("name", ["my run 1", "résumé ✓", "a" * 120])
def test_a_job_name_as_typed_is_listed_whole(cluster, sessions, name):
    job = cluster.sbatch("jdoe", f"--job-name={name}", *STD)
    s, _ = sessions.connect()
    assert listed(s)[job].name == name


def test_a_job_name_with_a_bar_is_still_listed(cluster, sessions):
    job = cluster.sbatch("jdoe", "--job-name=fit|plot", *STD)
    s, _ = sessions.connect()
    mine = listed(s)
    assert job in mine and mine[job].name == "fit|plot", mine.get(job)
    assert mine[job].partition == "general" and mine[job].qos == "standard", mine[job]


def test_history_comes_from_sacct_with_the_end_state(cluster, sessions):
    ok = cluster.sbatch("jdoe", *STD, wrap="true")
    bad = cluster.sbatch("jdoe", *STD, wrap="exit 3")
    for j in (ok, bad):
        cluster.wait_state(j, "", "COMPLETED", "FAILED", seconds=60)
    s, _ = sessions.connect()
    got = {}
    for _ in range(20):  # sacct has a job's end a moment after squeue (test_handoff.py measures it)
        got = listed(s, jobs.HISTORY)
        if got.get(ok) and got[ok].state == "COMPLETED" and got.get(bad) and got[bad].state == "FAILED":
            break
        time.sleep(1)
    assert got[ok].state == "COMPLETED" and got[bad].state == "FAILED"
    assert got[ok].qos == "standard" and "billing=" in got[ok].tres


def test_details_of_a_running_job_in_words(cluster, sessions):
    job = cluster.sbatch("jdoe", "-c", "2", "--mem=1G", "-q", "standard", "--time=01:00:00", "--chdir=/tmp")
    cluster.wait_state(job, "RUNNING")
    s, _ = sessions.connect()
    fields = jobs.parse_details(jobs.job_details(s.ssh, job))
    rows = {r["id"]: r["value"] for g in job_text.detail_groups(fields) for r in g["rows"]}
    assert rows["state"] == "Running" and rows["queue"] == "general" and rows["chargedTo"] == "lab"
    assert rows["cores"] == "2" and rows["memory"] == "1 GB" and rows["priority"] == "Standard"
    assert rows["node"] in ("c1", "c2") and rows["workFolder"] == "/tmp"


def test_cancel_my_job(cluster, sessions):
    job = cluster.sbatch("jdoe", *STD)
    cluster.wait_state(job, "RUNNING")
    s, _ = sessions.connect()
    jobs.cancel_job(s.ssh, job)
    assert jobs.wait_gone(s.ssh, job)


def _waiting(cluster, base):
    """The tasks of the array still in the queue, as Slurm tells them one by one."""
    out = cluster.sh("squeue -h -r -u jdoe -o '%F %K'").stdout.split("\n")
    return {int(x.split()[1]) for x in out if x.startswith(f"{base} ")}


@pytest.mark.parametrize("array, tasks, part, left", [
    ("1-6", {1, 2, 3, 4, 5, 6}, "2,4-5", {1, 3, 6}),
    ("1-10%2", set(range(1, 11)), "3-9%2", {1, 2, 10}),
    ("1-9:2", {1, 3, 5, 7, 9}, "1-5:2", {7, 9}),
])
def test_cancel_only_the_listed_tasks_of_a_waiting_array(cluster, sessions, array, tasks, part, left):
    base = cluster.sbatch("jdoe", f"--array={array}", "--begin=now+1hour", *STD)
    s, _ = sessions.connect()
    row, = [i for i in listed_ids(s) if i.startswith(f"{base}_[")]  # Slurm writes [1-9:2] or [1,3,5,7,9]
    assert {i for a, b in job_ids.parse(row).tasks for i in range(a, b + 1)} == tasks == _waiting(cluster, base), row
    jobs.cancel_job(s.ssh, f"{base}_[{part}]")
    assert jobs.wait_gone(s.ssh, f"{base}_[{part}]")
    assert _waiting(cluster, base) == left
    rest, = [i for i in listed_ids(s) if i.startswith(f"{base}_[")]
    assert jobs.parse_details(jobs.job_details(s.ssh, rest))["JobState"] == "PENDING"
    jobs.cancel_job(s.ssh, rest)
    assert jobs.wait_gone(s.ssh, rest) and _waiting(cluster, base) == set()


def test_a_waiting_array_with_a_long_list_of_tasks_is_listed_and_cancelled_whole(cluster, sessions):
    tasks = list(range(101, 161, 3))
    base = cluster.sbatch("jdoe", f"--array={','.join(map(str, tasks))},200", "--begin=now+1hour", *STD)
    s, _ = sessions.connect()
    row = f"{base}_[{','.join(map(str, tasks))},200]"
    assert row in listed_ids(s)
    jobs.cancel_job(s.ssh, row)
    assert jobs.wait_gone(s.ssh, row) and _waiting(cluster, base) == set()


def _in_parts(cluster, parts, begin="now"):
    """A job of several parts (heterogeneous), 1 core each."""
    part = f"#SBATCH {' '.join(STD)} --begin={begin}"
    script = "\n".join(["#!/bin/bash", "\n#SBATCH hetjob\n".join([part] * parts), "sleep 300", ""])
    return cluster.as_user("jdoe", "cd ~ && cat > parts.sh <<'EOF'\n" + script + "EOF\nsbatch --parsable parts.sh"
                           ).stdout.strip().split(";")[0]


def _parts(cluster, base):
    """The state of each part still in the queue, as Slurm tells them."""
    out = cluster.sh("squeue -h -u jdoe -t PENDING,CONFIGURING,RUNNING -o '%i %T'").stdout.split("\n")
    return {x.split()[0]: x.split()[1] for x in out if x.startswith(f"{base}+")}


def test_a_waiting_job_of_parts_is_cancelled_whole_and_one_part_alone_is_refused_in_words(cluster, sessions):
    base = _in_parts(cluster, 3, "now+1hour")
    s, _ = sessions.connect()
    assert {f"{base}+0", f"{base}+1", f"{base}+2"} <= listed_ids(s)
    with pytest.raises(SlurmError, match="only be cancelled together"):
        jobs.cancel_job(s.ssh, f"{base}+1")
    assert len(_parts(cluster, base)) == 3
    jobs.cancel_job(s.ssh, base)
    assert jobs.wait_gone(s.ssh, base) and _parts(cluster, base) == {}


def test_a_later_part_that_runs_is_cancelled_alone_and_the_first_one_with_all(cluster, sessions):
    base = _in_parts(cluster, 2)  # Slurm wants a node for each part to start them, and general has two: c1, c2
    s, _ = sessions.connect()
    for _ in range(90):  # only the backfill scheduler starts these
        if list(_parts(cluster, base).values()) == ["RUNNING"] * 2:
            break
        time.sleep(1)
    why = cluster.sh("squeue -h -o '%i %T %r %N'; sinfo -h -N -o '%N %T %C'; true").stdout
    assert _parts(cluster, base) == {f"{base}+0": "RUNNING", f"{base}+1": "RUNNING"}, why
    jobs.cancel_job(s.ssh, f"{base}+1")
    assert jobs.wait_gone(s.ssh, f"{base}+1", seconds=30)
    assert _parts(cluster, base) == {f"{base}+0": "RUNNING"}
    jobs.cancel_job(s.ssh, f"{base}+0")
    assert jobs.wait_gone(s.ssh, base, seconds=30) and _parts(cluster, base) == {}


def test_cancel_someone_elses_job_says_slurms_refusal(cluster, sessions):
    theirs = cluster.sbatch("asmith", *STD)
    s, _ = sessions.connect()
    with pytest.raises(SlurmError) as e:
        jobs.cancel_job(s.ssh, theirs)
    assert "denied" in str(e.value).lower() or "permission" in str(e.value).lower(), str(e.value)
    assert cluster.state(theirs) in ("RUNNING", "PENDING")


def test_cancel_a_job_that_just_ended_counts_as_done(cluster, sessions):
    job = cluster.sbatch("jdoe", *STD, wrap="true")
    cluster.wait_state(job, "", "COMPLETED", seconds=60)
    s, _ = sessions.connect()
    jobs.cancel_job(s.ssh, job)  # the row was still on screen: no error for a job already gone


def test_a_bad_job_id_never_reaches_the_shell(cluster, sessions):
    s, _ = sessions.connect()
    with pytest.raises(SlurmError):
        jobs.cancel_job(s.ssh, "1; touch /tmp/owned")
    assert cluster.sh("test -e /tmp/owned && echo yes || echo no").stdout.strip() == "no"
