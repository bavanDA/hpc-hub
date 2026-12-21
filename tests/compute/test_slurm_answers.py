"""What the Slurm readers make of a cluster that answers badly: an error, nothing, half a line, junk, or no answer in
time. A failure must never read as "no job" (that put a second node request in the queue, 2026-11-23), and junk
lines never become jobs."""

import subprocess

import pytest

from hpc_hub.compute import jobs, slurm


class Cluster:
    """An ssh stand-in: answers each command with the next of answers (an exception is raised), and keeps them."""

    def __init__(self, *answers):
        self.answers, self.ran, self.lines = list(answers), [], []

    def log(self, line):
        self.lines.append(line)

    def run(self, command, timeout=60, fast=None):
        self.ran.append(command)
        got = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(got, BaseException):
            raise got
        return got
    on_login = read = run


@pytest.fixture(autouse=True)
def untagged(monkeypatch):
    """These stand-ins answer with canned text, not what the command asks for: no tag (test_jobs_other_users has
    the tagged listing, from a stand-in squeue that prints what -o asks)."""
    monkeypatch.setattr(jobs, "new_tag", lambda: "")


def said(rc=0, out="", err=""):
    return subprocess.CompletedProcess("", rc, out, err)


TIMED_OUT = said(1, "", "squeue: error: slurm_load_jobs error: Socket timed out on send/recv operation\n")
CUT = said(255, "", "Connection to login.example.edu closed by remote host.\n")
SLOW = subprocess.TimeoutExpired("squeue", 60)


@pytest.mark.parametrize("answer", [TIMED_OUT, CUT, said(1), said(127, "", "bash: squeue: command not found\n")])
def test_a_job_state_with_no_answer_raises_and_is_never_ended(answer):
    with pytest.raises(subprocess.CalledProcessError):
        slurm.job_state(Cluster(answer), "812345")
    with pytest.raises(subprocess.CalledProcessError):
        slurm.job_status(Cluster(answer), "812345")


def test_a_command_that_never_answers_is_not_read_as_ended():
    for read in (slurm.job_state, slurm.job_status):
        with pytest.raises(subprocess.TimeoutExpired):
            read(Cluster(SLOW), "812345")
    with pytest.raises(subprocess.TimeoutExpired):
        slurm.running_jobs(Cluster(SLOW))


@pytest.mark.parametrize("err", ["slurm_load_jobs error: Invalid job id specified\n",
                                 "squeue: error: Invalid job id specified\n"])
def test_a_job_that_left_the_queue_is_ended(err):
    assert slurm.job_state(Cluster(said(1, "", err)), "812345") == ""
    assert slurm.job_status(Cluster(said(1, "", err)), "812345") == ("", "", "")


@pytest.mark.parametrize("out, want", [
    ("PENDING\nTZ|+0000\n", ("PENDING", "", "")),
    ("PENDING|Priority\nTZ|-0500\n", ("PENDING", "Priority", "")),
    ("RUNNING|None|2026-12-16T21:15:00\nTZ|+0000\n", ("RUNNING", "", "")),
    ("PENDING|(null)|garbage\nTZ|+0000\n", ("PENDING", "", "")),
    ("TZ|+0000\n", ("", "", "")),
    ("\n\n", ("", "", "")),
    ("PENDING|Resources|2026-12-16T21:15:00\nTZ|nonsense\n", ("PENDING", "Resources", "2026-12-16T21:15:00")),
])
def test_job_status_reads_half_lines_and_junk_without_breaking(out, want):
    assert slurm.job_status(Cluster(said(0, out)), "812345") == want


def test_running_jobs_that_cant_be_read_raise_instead_of_saying_none():
    for answer in (TIMED_OUT, CUT):
        with pytest.raises(subprocess.CalledProcessError):
            slurm.running_jobs(Cluster(answer))


def test_running_jobs_keep_only_whole_lines():
    out = ("812345|hpc-hub|n0101,n0102|general\n"
           "squeue: warning: something\n"
           "812346|hpc-hub-claude||general\n"  # no node yet
           "abc|x|n1|general\n"
           "812347|cut|n0103\n"
           "812348|caf\ufffd|n0104|gpu\n"
           "|||\n")
    got = slurm.running_jobs(Cluster(said(0, out)))
    assert [(j.job_id, j.name, j.node, j.partition) for j in got] == [
        ("812345", "hpc-hub", "n0101", "general"), ("812348", "caf\ufffd", "n0104", "gpu")]


def test_find_job_takes_the_newest_whole_line():
    out = "9|hpc-hub-desktop|n1|general\n10|hpc-hub-desktop|(None)|general\nx|y|z|w\n812|half\n"
    assert slurm.find_job(Cluster(said(0, out)), ["hpc-hub-desktop"]).job_id == "10"
    assert slurm.find_job(Cluster(said(0, "")), ["hpc-hub-desktop"]) is None


def test_waiting_job_with_no_answer_raises_and_junk_is_left_out():
    with pytest.raises(subprocess.CalledProcessError):
        slurm.waiting_job(Cluster(CUT))
    out = "77|Priority|N/A\n78|Resources|2026-12-16T21:15:00|extra\nnope|Priority\n76|Priority\nTZ|+0100\n"
    got = slurm.waiting_job(Cluster(said(0, out)))
    assert (got.job_id, got.reason, got.start) == ("77", "Priority", "")


@pytest.mark.parametrize("out", ["", "16|64G", "16|64G|1:00|2:00|extra", "\n", "garbage"])
def test_resources_of_a_half_answer_are_empty(out):
    assert slurm.resources(Cluster(said(0, out)), "812345") == ""


def test_a_node_that_never_shows_is_an_error_not_a_hang(monkeypatch):
    monkeypatch.setattr(slurm.time, "sleep", lambda _: None)
    cluster = Cluster(said(0, "\n"))
    with pytest.raises(slurm.SlurmError):
        slurm.node_of(cluster, "812345")
    assert len(cluster.ran) == 10
    assert slurm.node_of(Cluster(said(0, ""), said(0, "n0101,n0102\n")), "812345") == "n0101"


@pytest.mark.parametrize("job_id", ["812345; rm -rf ~", "$(touch x)", "`id`", "1 2", "", "abc", "1\n2"])
def test_a_job_id_that_is_not_a_number_never_reaches_the_cluster(job_id):
    cluster = Cluster(said(0))
    for read in (slurm.job_state, slurm.job_status, slurm.resources, slurm.node_of, slurm.cancel):
        with pytest.raises((ValueError, slurm.SlurmError)):
            read(cluster, job_id)
    assert cluster.ran == []


@pytest.mark.parametrize("job_id", ["812345; rm -rf ~", "$(touch x)", "`id`", "1 2", "", "abc", "1\n2"])
def test_a_job_id_with_shell_in_it_is_refused_before_scancel_or_scontrol(job_id):
    cluster = Cluster(said(0))
    with pytest.raises(slurm.SlurmError):
        jobs.cancel_job(cluster, job_id)
    with pytest.raises(slurm.SlurmError):
        jobs.job_details(cluster, job_id)
    assert cluster.ran == []


def test_a_job_list_with_no_answer_is_an_error_and_a_half_answer_is_kept():
    with pytest.raises(slurm.SlurmError) as e:
        jobs.list_jobs(Cluster(CUT), jobs.MINE)
    assert "closed by remote host" in str(e.value)
    with pytest.raises(slurm.SlurmError):
        jobs.list_jobs(Cluster(said(1)), jobs.MINE)
    half = "812345|run|jdoe|general|RUNNING|1:00|2:00:00|4|16G|n0101|standard|812345|N/A\n"
    got = jobs.list_jobs(Cluster(said(1, half + jobs.BILLING + "\n")), jobs.MINE)
    assert [j.job_id for j in got] == ["812345"]


def test_a_job_list_full_of_junk_has_no_jobs():
    junk = "\n".join(["squeue: error: Socket timed out", "|||||||||", "a|b", "x" * 5000, "\x00\x01",
                      jobs.BILLING, "1|2|3", jobs.QOS_LIST, "standard|notanumber", jobs.TZ_MARK, "garbage"])
    assert jobs.list_jobs(Cluster(said(0, junk)), jobs.ALL) == []


def test_a_job_whose_name_has_a_bar_is_still_listed():
    line = "812345|a|b|jdoe|general|RUNNING|1:00|2:00:00|4|16G|n0101|standard|812345|N/A"
    job, = jobs.parse_jobs(line)
    assert (job.name, job.user, job.state, job.job_id) == ("a|b", "jdoe", "RUNNING", "812345")


@pytest.mark.parametrize("name", ["a|b", "x||y", "|lead", "trail|", "a|b|c|d"])
def test_a_finished_job_whose_name_has_bars_is_in_the_history(name):
    """sacct's line: AllocTRES last, no %A or start. A partition in capitals is not taken for a state."""
    line = f"812345|{name}|jdoe|GPU|COMPLETED|1:00|2:00:00|4|16G|n0101|standard|cpu=4,billing=4"
    job, = jobs.parse_jobs(line)
    assert (job.name, job.partition, job.state, job.tres) == (name, "GPU", "COMPLETED", "cpu=4,billing=4")


def test_a_queued_job_whose_name_has_bars_keeps_its_start():
    line = "812346|p|q|jdoe|general|PENDING|0:00|2:00:00|4|16G|(Priority)|standard|812346|2026-12-20T09:00:00"
    job, = jobs.parse_jobs(line + f"\n{jobs.TZ_MARK}\n-0500\n")
    assert (job.name, job.where, job.start_time) == ("p|q", "(Priority)", "2026-12-20T09:00:00-05:00")
