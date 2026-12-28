"""Cancelling and opening an array's waiting tasks, which Slurm lists as one job, "123_[1,3-7%2]". The stand-in Slurm
commands run in a real shell and write down what reached them; scancel's own forms are in scancel(1) and
https://slurm.schedmd.com/job_array.html: 20_4, 20_[1-3], a comma between them. Not %2, and not 1-9:2."""

import os
import random
import re
import subprocess

import pytest

from hpc_hub.api.methods import jobs as api
from hpc_hub.compute import job_ids, job_text, jobs, slurm
from tests.helpers import CASES, on_linux_cluster, random_text

LONG = ",".join(str(i) for i in range(1001, 1041, 2))  # over the 64 characters squeue keeps
FORMS = [("812345", "812345", 0), ("812345_7", "812345_7", 1), ("812345+1", "812345+1", 0),
         ("812345+0", "812345", 0), ("4294967293_4294967293", "4294967293_4294967293", 1),
         ("812345_[4]", "812345_[4]", 1), ("812345_[1,3,7]", "812345_[1,3,7]", 3),
         ("812345_[3-6%2]", "812345_[3-6]", 4),
         ("812345_[1-9:4]", "812345_[1,5,9]", 3), ("812345_[1-10:4%1]", "812345_[1,5,9]", 3),
         ("812345_[0,2-3,8-9%12]", "812345_[0,2-3,8-9]", 5), (f"812345_[{LONG}]", f"812345_[{LONG}]", 20)]
CUT = ["812345_[1001,1003,1007,1012,10", "812345_[1001,1003,...]", "812345_[1001,1003,...", "812345_["]
BAD = ["", "0", "_1", "812345_", "812345_[]", "812345_[1,]", "812345_[,1]", "812345_[1-]", "812345_[3-1]",
       "812345_[1:2]",
       "812345_[1-9:0]", "812345_[1]2", "812345_[1].0", "812345_[%2]", "812345_*", "812345_[*]", "812345,6", "812345 6",
       "812345_7 812346", "-u jdoe", "--me", "812345\n", "812345_[1]\n", "\n812345", "\u0663", "812345_[\u0661]",
       "812345_[1;id]", "812345_[$(id)]", "812345_[1]'; id; '", "s1AbC", "812345.0", "812345+", "812345+1_2",
       "812345_[1..3]", "812345_[1 ,2]", "99999999999",
       # over 32 bits, or one of the two numbers Slurm keeps for "none" and "all" (NO_VAL, INFINITE)
       "4294967294", "4294967297", "4294967295_1", "812345_4294967294", "812345_4294967295", "812345+4294967294",
       "812345_[4294967295]", "812345_[1-4294967294]", "812345_[1,4294967297]"]


class Shell:
    """The cluster: bash with only the stand-ins and the system's own tools; the arguments of each call are kept."""

    def __init__(self, folder):
        self.bin, self.log = folder / "bin", folder / "calls"
        self.bin.mkdir()
        self.log.write_bytes(b"")
        self.commands = []

    def put(self, name, body="exit 0"):
        (self.bin / name).write_text(f"#!/bin/sh\nprintf '%s\\0' {name} \"$@\" >> {self.log}\n"
                                     f"printf '\\n' >> {self.log}\n{body}\n")
        (self.bin / name).chmod(0o755)

    def run(self, command, timeout=60, fast=None):
        self.commands.append(command)
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "USER": "jdoe"}
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=timeout, cwd=self.bin,
                              env=env)
    on_login = run
    read = run


@pytest.fixture
def shell(tmp_path):
    return Shell(tmp_path)


def calls(shell):
    """The arguments of each call."""
    return [[a.decode() for a in one.split(b"\0")] for one in shell.log.read_bytes().split(b"\0\n")[:-1]]


def args(shell):
    """The one call's arguments."""
    one, = calls(shell)
    return one


@on_linux_cluster
@pytest.mark.parametrize("listed, asked, count", FORMS)
def test_cancel_names_exactly_the_tasks_listed(shell, listed, asked, count):
    shell.put("scancel")
    (shell.bin / "812345_1").write_text("")  # a file the brackets would match, were they not quoted
    shell.put("scontrol", "echo 'SchedulerParameters     = bf_interval=5'")
    jobs.cancel_job(shell, listed)
    assert calls(shell)[-1] == ["scancel", asked] and sum(c[0] == "scancel" for c in calls(shell)) == 1
    assert job_ids.parse(listed).count == count


@pytest.mark.parametrize("listed", CUT + BAD)
def test_any_other_id_is_refused_before_a_command_is_made(listed):
    class Nothing:
        def run(self, command, timeout=60):
            raise AssertionError(command)
        on_login = read = run
    for ask in (jobs.cancel_job, jobs.job_details, jobs.wait_gone):
        with pytest.raises(slurm.SlurmError, match="cut this job's list" if listed in CUT else "Bad job id"):
            ask(Nothing(), listed)


def test_more_tasks_than_scancel_takes_are_refused_not_left_out():
    """scancel stops at 65,535 ids without a word (its src/scancel/opt.c)."""
    assert job_ids.parse("7_[1-65000]").count == 65000
    for many in ("7_[1-65001]", "7_[0-4000000:2]", "7_[1-4000000000]"):
        with pytest.raises(slurm.SlurmError, match="more than Slurm cancels at once"):
            job_ids.parse(many)


def _numbers(text):
    """The task numbers of a list, worked out apart from job_ids."""
    out = set()
    for item in text.split(","):
        span, _, step = item.partition(":")
        first, _, last = span.partition("-")
        out |= set(range(int(first), int(last or first) + 1, int(step or 1)))
    return out


def test_every_list_slurm_can_write_keeps_its_tasks():
    rng = random.Random(61)
    for _ in range(CASES):
        items = []
        for _ in range(rng.randint(1, 8)):
            a = rng.randint(0, 5000)
            b = a + rng.randint(1, 60)
            items.append(rng.choice([f"{a}", f"{a}-{b}", f"{a}-{b}:{rng.randint(1, 9)}"]))
        text = ",".join(items)
        job = job_ids.parse(f"812345_[{text}{rng.choice(['', '%1', '%25'])}]")
        m = re.fullmatch(r"812345_\[([0-9,-]+)\]", str(job))
        assert m and _numbers(m.group(1)) == _numbers(text), text
        assert int(job.last.split("_")[1]) in _numbers(text)


def test_whatever_the_page_sends_only_digits_and_the_list_signs_get_through():
    rng = random.Random(62)
    seeds = [f[0] for f in FORMS]
    passed = 0
    for _ in range(CASES * 20):
        text = rng.choice(seeds)
        for _ in range(rng.randint(1, 3)):
            at = rng.randint(0, len(text))
            put = rng.choice([random_text(rng, 3), rng.choice("0123456789_[],-:%+"), ""])
            text = text[:at] + put + text[at + rng.randint(0, 2):]
        try:
            job = job_ids.parse(text)
        except slurm.SlurmError:
            continue
        passed += 1
        assert re.fullmatch(r"[0-9]+(\+[0-9]+|_[0-9]+|_\[[0-9]+([,-][0-9]+)*\])?", str(job)), text
        assert re.fullmatch(r"[0-9]+([+_][0-9]+)?", job.last), text
    assert passed > 100  # the check is on ids that did get through, too


@on_linux_cluster
def test_tasks_that_ended_meanwhile_are_no_failure_and_a_refusal_is(shell):
    ended = "scancel: error: Kill job error on job id 812345_3: Invalid job id specified"
    shell.put("scancel", f"echo '{ended}' >&2; exit 1")
    jobs.cancel_job(shell, "812345_[3-4]")
    for said in ("scancel: error: Invalid job id 812345_[3-4]",  # it couldn't read the id: nothing was cancelled
                 f"{ended}\nscancel: error: Kill job error on job id 812345_4: Access/permission denied", ""):
        shell.put("scancel", f"echo '{said}' >&2; exit 1")
        with pytest.raises(slurm.SlurmError):
            jobs.cancel_job(shell, "812345_[3-4]")


@on_linux_cluster
def test_cancelled_tasks_are_gone_when_none_of_them_is_queued_whatever_the_others_do(shell, monkeypatch):
    shell.put("squeue", "printf '1|RUNNING\\n2|PENDING\\n12|PENDING\\n'")
    assert jobs.wait_gone(shell, "812345_[3-6%2]") and jobs.wait_gone(shell, "812345_7")
    monkeypatch.setattr(jobs.time, "sleep", lambda _s: None)
    assert not jobs.wait_gone(shell, "812345_[2-6%2]", seconds=0.3)
    assert not jobs.wait_gone(shell, "812345_1", seconds=0.3)
    # squeue takes no list after -j: "Invalid job id" read as gone while all of them still waited
    assert all("[" not in c for c in shell.commands)


@on_linux_cluster
@pytest.mark.parametrize("asked, reached", [("812345", "812345"), ("812345+0", "812345"), ("812345+1", "812345+1")])
def test_a_part_of_a_job_is_cancelled_alone_and_the_first_one_with_all(shell, asked, reached):
    """scancel(1): "If component zero is cancelled, the whole het job is cancelled". The page asks for 812345 when its
    question says all parts stop, and for 812345+1 when it says only that part does."""
    shell.put("scancel")
    shell.put("scontrol", "echo 'SchedulerParameters     = preempt_youngest_first'")
    jobs.cancel_job(shell, asked)
    assert [c for c in calls(shell) if c[0] == "scancel"] == [["scancel", reached]]


@on_linux_cluster
def test_a_waiting_part_alone_is_refused_in_plain_words(shell):
    shell.put("scontrol", "echo 'SchedulerParameters     = (null)'")
    shell.put("scancel", "echo 'scancel: error: Kill job error on job id 812345+1: Operation not permitted on "
                         "individual component of heterogeneous job' >&2; exit 1")
    with pytest.raises(slurm.SlurmError, match="only be cancelled together") as e:
        jobs.cancel_job(shell, "812345+1")
    assert "heterogeneous" not in str(e.value)


@on_linux_cluster
@pytest.mark.parametrize("option", ["whole_hetjob", "bf_interval=5,Whole_HetJob,defer", "whole_pack"])
def test_one_part_never_takes_the_others_along_where_slurm_is_set_up_so(shell, option):
    """SchedulerParameters=whole_hetjob: a cancel of one part goes to all of them. The question named one."""
    shell.put("scontrol", f"echo 'SchedulerParameters     = {option}'")
    shell.put("scancel")
    with pytest.raises(slurm.SlurmError, match=r"812345\+0"):
        jobs.cancel_job(shell, "812345+1")
    assert [c for c in calls(shell) if c[0] == "scancel"] == []
    jobs.cancel_job(shell, "812345")
    assert calls(shell)[-1] == ["scancel", "812345"]


@on_linux_cluster
@pytest.mark.parametrize("answer", ["echo 'slurm_load_ctl_conf error: Socket timed out' >&2; exit 1", "exit 0"])
def test_one_part_is_not_cancelled_when_it_cannot_be_told_whether_the_others_would_go_too(shell, answer):
    shell.put("scontrol", answer)
    shell.put("scancel")
    with pytest.raises(slurm.SlurmError, match="nothing was cancelled"):
        jobs.cancel_job(shell, "812345+1")
    assert [c for c in calls(shell) if c[0] == "scancel"] == []
    jobs.cancel_job(shell, "812345+0")  # all parts: nothing to find out first
    assert calls(shell)[-1] == ["scancel", "812345"]


def test_both_ways_slurm_writes_an_array_with_steps_are_the_same_tasks():
    """Slurm 26.05.4 lists 812345_[1-9:2], 26.05.5 812345_[1,3,5,7,9]."""
    assert job_ids.parse("812345_[1-9:2]") == job_ids.parse("812345_[1,3,5,7,9]")


@on_linux_cluster
def test_a_cancelled_part_is_gone_while_the_other_parts_run(shell, monkeypatch):
    """squeue -j 812345+1 drops the +1 and lists every part."""
    monkeypatch.setattr(jobs.time, "sleep", lambda _s: None)
    parts = "812345+0|RUNNING\\n812345+1|{}\\n812345+11|RUNNING\\n"
    shell.put("squeue", f"""case "$*" in *%i*) printf '{parts.format("CANCELLED")}';; *) printf '|RUNNING\\n';; esac""")
    assert jobs.wait_gone(shell, "812345+1", seconds=0.3)
    assert not jobs.wait_gone(shell, "812345", seconds=0.3) and not jobs.wait_gone(shell, "812345+0", seconds=0.3)
    shell.put("squeue", f"printf '{parts.format('COMPLETING')}'")
    assert not jobs.wait_gone(shell, "812345+1", seconds=0.3)


@on_linux_cluster
def test_details_of_waiting_tasks_ask_for_one_of_them(shell):
    """scontrol show job takes no list. The last task: the first ones may run by now."""
    shell.put("scontrol", "echo 'JobId=812345 ArrayJobId=812345 ArrayTaskId=7 JobName=sweep'\n"
                          "echo '   JobState=PENDING'")
    fields = jobs.parse_details(jobs.job_details(shell, "812345_[1,3,7%2]"))
    assert args(shell) == ["scontrol", "show", "job", "812345_7"]
    assert fields["JobState"] == "PENDING" and fields["JobName"] == "sweep"


SQUEUE = r'''tasks="%s"
[ "$SLURM_BITSTR_LEN" = 0 ] || tasks=$(printf '%%s' "$tasks" | cut -c1-24)
[ "$SLURM_BITSTR_LEN" = 0 ] && end=']'
case "$*" in *tres-alloc*) echo '812345|cpu=1,billing=1|';; *)
  for a in "$@"; do case $a in *'%%i'*) tag=${a%%%%'%%i'*};; --delimiter=*) d=${a#*=};; esac; done
  if [ -n "$d" ]; then echo "812345_[$tasks$end|fit|jdoe|general|PENDING|0:00|1:00|1|1G||low||" | sed "s/|/$d/g"
  else echo "${tag}812345_[$tasks$end|fit|jdoe|general|PENDING|0:00|1:00|1|1G|(Priority)|low|812345|N/A"; fi;;
esac'''


@on_linux_cluster
@pytest.mark.parametrize("scope", [jobs.MINE, jobs.HISTORY])
def test_a_long_list_of_tasks_is_listed_whole_so_it_can_be_cancelled(shell, scope):
    """squeue and sacct cut the list at 64 characters unless SLURM_BITSTR_LEN says otherwise (squeue(1))."""
    for name in ("squeue", "sacct"):
        shell.put(name, SQUEUE % LONG)
    shell.put("sacctmgr")
    job, = jobs.list_jobs(shell, scope)
    assert job.job_id == f"812345_[{LONG}]" and job_ids.parse(job.job_id).count == 20


def test_a_job_whose_node_powers_up_can_be_cancelled_and_has_not_ended():
    j = jobs.JobInfo("812345", "fit", "jdoe", "general", "CONFIGURING", "0:20", "1:00:00", "4", "16G", "n0042")
    assert api.job_json(j, "jdoe")["cancellable"] and not api.job_json(j, "asmith")["cancellable"]
    for state, may in (("REQUEUE_HOLD", True), ("SPECIAL_EXIT", True), ("STOPPED", True), ("COMPLETING", False),
                       ("COMPLETED", False), ("CANCELLED", False), ("PREEMPTED", False)):
        j.state = state
        assert api.job_json(j, "jdoe")["cancellable"] is may, state
    text = ("JobId=812345 JobName=fit\n   JobState=CONFIGURING Reason=None Dependency=(null)\n   ExitCode=0:0\n"
            "   RunTime=00:00:20 TimeLimit=01:00:00 TimeMin=N/A\n"
            "   StartTime=2026-12-22T07:36:00 EndTime=2026-12-22T08:36:00 Deadline=N/A\n")
    rows = {r["id"]: r["value"] for g in job_text.detail_groups(jobs.parse_details(text)) for r in g["rows"]}
    assert rows["state"] == "Its node is starting up" and rows["ends"] == "Dec 22, 08:36"
    assert "ended" not in rows and "exitCode" not in rows


@pytest.mark.parametrize("reason, words", [
    ("JobArrayTaskLimit", "Waiting: its array runs only so many tasks at once"),
    ("job requeued in held state", "On hold: it went back into the queue")])
def test_the_reasons_of_array_and_requeued_jobs_are_in_words(reason, words):
    assert job_text.reason_text(f"({reason})") == words
