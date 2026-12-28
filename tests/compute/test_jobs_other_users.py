"""The Jobs page in the group (and all) scope lists other people's jobs, with names they chose: Slurm keeps a job name
as given (sbatch -J), newline and all. Each such name stays in its own row, and none reads as the app's own marker
that squeue failed. A stand-in squeue prints what its -o format asks for, as Slurm does."""

import os
import subprocess
import sys

import pytest

from hpc_hub.compute import jobs
from tests.helpers import on_linux_cluster

# job id, name, user: the second is another member's, its name made to look like more lines
ROWS = [("812", "train", "jdoe"),
        ("811", f"x\n{jobs.FAILED}\n999|other|root|general|RUNNING|1:00|4:00:00|128|1T|n9|standard|999|N/A",
         "asmith"),
        ("810", "eval", "jdoe")]

SQUEUE = r'''import sys
rows = %r
args = sys.argv[1:]
if "-O" in args:
    for i, _, _ in rows:
        print(i + "|cpu=1,billing=1|")
    sys.exit(0)
fmt = args[args.index("-o") + 1]
codes = {"i": 0, "j": 1, "u": 2}
for row in rows:
    out, k = "", 0
    while k < len(fmt):
        if fmt[k] == "%%" and k + 1 < len(fmt):
            c = fmt[k + 1]
            out += row[codes[c]] if c in codes else {"P": "general", "T": "RUNNING", "M": "1:00", "l": "4:00:00",
                                                    "C": "1", "m": "1G", "R": "n1", "q": "standard", "A": row[0],
                                                    "S": "N/A"}.get(c, "")
            k += 2
        else:
            out += fmt[k]
            k += 1
    print(out)
'''


class Shell:
    """ssh.read, run by bash here, with the stand-in Slurm first on the PATH."""

    def __init__(self, bin_dir):
        self.bin = bin_dir

    def read(self, command, timeout=60, fast=None):
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=timeout,
                              env={**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "USER": "jdoe"})


@pytest.fixture
def shell(tmp_path):
    (tmp_path / "squeue").write_text(f"#!{sys.executable}\n" + SQUEUE % (ROWS,))
    (tmp_path / "squeue").chmod(0o755)
    for name in ("sacctmgr", "date"):
        (tmp_path / name).write_text("#!/bin/sh\necho lab\n" if name == "sacctmgr" else "#!/bin/sh\necho +0000\n")
        (tmp_path / name).chmod(0o755)
    return Shell(tmp_path)


@on_linux_cluster
@pytest.mark.parametrize("scope", [jobs.GROUP, jobs.ALL])
def test_another_members_job_name_never_reads_as_squeue_failing(shell, scope):
    """A job name with a line HPCHUB_FAILED in it is a name, not squeue failing."""
    listed = jobs.list_jobs(shell, scope, account="lab" if scope == jobs.GROUP else "")
    assert {j.job_id for j in listed} >= {"812", "810"}


@on_linux_cluster
@pytest.mark.parametrize("scope", [jobs.GROUP, jobs.ALL])
def test_another_members_job_name_never_makes_a_row_of_its_own(shell, scope, monkeypatch):
    """A job name with a newline in it stays part of its own row."""
    monkeypatch.setattr(jobs, "FAILED", "HPCHUB_FAILED_NOT_IN_THE_NAME")  # only the row in the name here
    listed = jobs.list_jobs(shell, scope, account="lab" if scope == jobs.GROUP else "")
    assert sorted(j.job_id for j in listed) == ["810", "811", "812"]
    assert next(j for j in listed if j.job_id == "811").user == "asmith"


@on_linux_cluster
def test_your_history_still_lists_and_still_says_when_sacct_failed(shell, tmp_path):
    """The history's rows (sacct, yours only) have the tag between their fields; its marker has it too."""
    (tmp_path / "sacct").write_text(
        "#!/bin/sh\nfor a in \"$@\"; do case $a in --delimiter=*) d=${a#*=};; esac; done\n"
        "echo '5|old|jdoe|general|COMPLETED|01:00|02:00:00|2|8G|n1|standard|billing=2,cpu=2|' | sed \"s/|/$d/g\"\n")
    (tmp_path / "sacct").chmod(0o755)
    assert [j.job_id for j in jobs.list_jobs(shell, jobs.HISTORY)] == ["5"]
    (tmp_path / "sacct").write_text("#!/bin/sh\necho 'sacct: error: Socket timed out' >&2\nexit 1\n")
    with pytest.raises(jobs.SlurmError):
        jobs.list_jobs(shell, jobs.HISTORY)
