"""A job's name and command can hold any character: |, newlines, and text that looks like Slurm's own fields. The
texts are what Slurm 26.05 printed for such jobs, with made-up names. The stand-in sacct writes its fields as sacct
does: with --delimiter between them, and after the last one with -p."""

import os
import random
import subprocess

import pytest

from hpc_hub.compute import job_size, job_text, jobs
from hpc_hub.compute.sizing import size_measure
from tests.helpers import CASES, SHELL_CHARS, on_linux_cluster, random_text

ODD = "fit|lr=0.1 JobState=FAILED\nWorkDir=/x"
RUN = "a | b; echo 'JobState=1' | wc -l"
SCONTROL = f"""JobId=812345 JobName={ODD}
   UserId=jdoe(1000) GroupId=lab(1000) MCS_label=N/A
   Priority=10202 Nice=0 Account=lab QOS=low
   JobState=PENDING Reason=BeginTime Dependency=(null)
   Requeue=1 Restarts=0 BatchFlag=1 Reboot=0 ExitCode=0:0
   RunTime=00:00:00 TimeLimit=00:02:00 TimeMin=N/A
   SubmitTime=2026-12-22T07:44:16 EligibleTime=2026-12-22T07:50:16
   StartTime=2026-12-22T07:50:16 EndTime=2026-12-22T07:52:16 Deadline=N/A
   Partition=general AllocNode:Sid=login01:1543995
   NumNodes=1-1 NumCPUs=1 NumTasks=1 CPUs/Task=1 ReqB:S:C:T=0:0:*:*
   ReqTRES=cpu=1,mem=200M,node=1,billing=1
   AllocTRES=(null)
   Command=(null)
   SubmitLine=sbatch --begin=now+6minutes -J {ODD} --wrap {RUN} Partition=gpu
   WorkDir=/home/jdoe/my runs
   StdErr=
   StdIn=/dev/null
   StdOut=/home/jdoe/my runs/slurm-812345.out
   TresPerTask=cpu=1
"""
ROW = {"Account": "lab", "AllocCPUS": "4", "AllocTRES": "billing=4,cpu=4,mem=16G,node=1", "End": "2026-12-22T07:30:23",
       "ExitCode": "3:0", "JobID": "812345", "JobName": ODD, "NodeList": "n0042", "Partition": "general",
       "Start": "2026-12-22T07:30:03", "State": "FAILED", "StdOut": "slurm-%j.out",
       "SubmitLine": f"sbatch -J {ODD} --wrap {RUN}", "Timelimit": "00:05:00", "WorkDir": "/home/jdoe/run"}


class Cluster:
    def __init__(self, folder, rows, expands=True):
        """rows: what sacct has, each {field: value}. expands: it knows --expand-patterns."""
        self.dir = folder
        names = list(rows[0])
        for i, cells in enumerate([dict(zip(names, names)), *rows]):
            for k, name in enumerate(names):
                (folder / f"{i}.{k:02}").write_bytes(cells[name].encode())
        (folder / "scontrol").write_text("#!/bin/sh\necho 'Invalid job id specified' >&2\nexit 1\n")
        (folder / "sacct").write_text(f"""#!/bin/sh
expand=
for a in "$@"; do case $a in
  --delimiter=*) d=${{a#*=}};;
  --expand-patterns) expand=1; {'' if expands else 'echo "sacct: unrecognized option" >&2; exit 1'};;
esac; done
i=0
while [ -f {folder}/$i.00 ]; do
  for f in {folder}/$i.??; do
    if [ -n "$expand" ]; then sed 's#^slurm-%j.out$#/home/jdoe/run/slurm-812345.out#' "$f"; else cat "$f"; fi
    printf '%s' "$d"
  done
  echo; i=$((i + 1))
done
""")
        for name in ("scontrol", "sacct"):
            (folder / name).chmod(0o755)

    def read(self, command, timeout=60, fast=None):
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "PATH": f"{self.dir}:{os.environ['PATH']}"})


def shown(fields):
    return {r["id"]: r["value"] for g in job_text.detail_groups(fields) for r in g["rows"]}


def test_a_waiting_jobs_name_and_command_are_not_read_as_its_fields():
    fields = jobs.parse_details(SCONTROL)
    assert fields["JobState"] == "PENDING" and fields["Partition"] == "general"
    assert fields["JobName"] == "fit|lr=0.1 JobState=FAILED"
    rows = shown(fields)
    assert rows["workFolder"] == "/home/jdoe/my runs" and rows["output"] == "/home/jdoe/my runs/slurm-812345.out"
    assert rows["queue"] == "general" and rows["runTime"] == "2 min asked" and "errors" not in rows


@on_linux_cluster
@pytest.mark.parametrize("expands", [True, False])
def test_a_finished_job_keeps_its_folder_limit_and_state(tmp_path, expands):
    step = {**ROW, "JobID": "812345.batch", "State": "CANCELLED", "SubmitLine": "", "WorkDir": ""}
    text = jobs.job_details(Cluster(tmp_path, [ROW, step], expands), "812345")
    rows = shown(jobs.parse_details(text))
    assert rows["state"] == "Failed" and rows["exitCode"] == "3, the program reported an error"
    assert rows["runTime"].endswith("of 5 min") and rows["queue"] == "general" and rows["node"] == "n0042"
    assert rows["workFolder"] == "/home/jdoe/run" and "errors" not in rows
    if expands:  # the file View opens
        assert rows["output"] == "/home/jdoe/run/slurm-812345.out"
    assert "SubmitLine=sbatch -J fit|lr=0.1" in text and "@" not in text


@on_linux_cluster
def test_any_name_and_command_come_back_from_sacct(tmp_path):
    rng = random.Random(63)
    for case in range(12):
        name, line = (random_text(rng, 30, SHELL_CHARS + "|\n\x0b\x1f\u2028") for _ in range(2))
        folder = tmp_path / str(case)
        folder.mkdir()
        fields = jobs.parse_details(jobs.job_details(
            Cluster(folder, [{**ROW, "JobName": name, "SubmitLine": line}]), "812345"))
        assert fields.get("JobName", "") == " ".join(name.split()), (name, line)
        assert {k: fields[k] for k in ("State", "Timelimit", "WorkDir")} == {
            "State": "FAILED", "Timelimit": "00:05:00", "WorkDir": "/home/jdoe/run"}, (name, line)


def test_a_job_neither_scontrol_nor_sacct_knows_has_no_fields():
    assert jobs.parse_details(jobs._accounted("JobID@1f@State@1f@\n", "@1f@")) == {}


def test_rows_with_any_text_in_them_are_read_back_and_a_cut_one_is_left_out():
    rng = random.Random(64)
    for _ in range(CASES):
        rows = [[str(i), random_text(rng, 12, SHELL_CHARS + "|\n", 0), "x", random_text(rng, 9, "|\n ab", 0)] for i
                in range(1, rng.randint(2, 6))]
        text = "".join("".join(c + "@1f@" for c in row) + "\n" for row in rows)
        assert [[r[0].strip(), *r[1:]] for r in size_measure.records(text, "@1f@", 4)] == rows
        cut = text[:rng.randrange(len(text) - 1)]
        got = size_measure.records(cut, "@1f@", 4)
        assert [[r[0].strip(), *r[1:]] for r in got] == rows[:len(got)] and len(got) < len(rows) + 1


def test_your_history_lists_a_name_with_a_bar_and_a_newline():
    line = [["812345", ODD, "jdoe", "general", "CANCELLED by 1000", "01:00", "02:00:00", "2", "8G", "n0042", "low",
             "billing=2,cpu=2"],
            ["812346", "plain", "jdoe", "general", "COMPLETED", "01:00", "02:00:00", "2", "8G", "n0042", "low", ""]]
    text = "".join("".join(c + "@ab12@" for c in row) + "\n" for row in line) + f"{jobs.QOS_LIST}-ab12\nlow|0.0\n"
    odd, plain = jobs.parse_jobs(text, tag="ab12", rows_tagged=False)
    assert (odd.job_id, odd.name, odd.state, odd.limit, odd.factor) == (
        "812345", "fit|lr=0.1 JobState=FAILED WorkDir=/x", "CANCELLED", "02:00:00", 0)
    assert (plain.job_id, plain.name, plain.state) == ("812346", "plain", "COMPLETED")


def test_what_a_job_used_is_told_whatever_its_name_is():
    sep = "@1f@"
    cells = [["812345", ODD, "COMPLETED", "01:00:00", "02:00:00", "16", "256G", "", "1", "", "n0042", "general", "/x"],
             ["812345.batch", "batch", "COMPLETED", "01:00:00", "02:00:00", "16", "", "36000000K", "1", "1", "n0042",
              "", ""]]
    text = "".join("".join(c + sep for c in row) + "\n" for row in cells) + f"{job_size.CORES}\nn0042|128\n"
    assert {r["id"]: r["value"] for r in job_size.usage_rows(text, sep)}["memory"] == "34 GB of 256 GB asked for"
    assert f"-p --delimiter={sep} -j 812345_7 " in job_size.usage_command("812345_7", sep)
