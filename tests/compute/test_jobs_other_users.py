"""The Jobs page in the group (and all) scope lists other people's jobs, with names they chose: Slurm keeps a job name
as given (sbatch -J), newline and all. Nothing another member names a job may fake a row of the list or the app's
own marker that squeue failed (L07, VA-p15). A stand-in squeue prints what its -o format asks for, as Slurm does."""

import os
import subprocess
import sys

import pytest

from hpc_hub.compute import jobs
from tests.helpers import on_linux_cluster

# job id, name, user: the second is another member's, its name made to look like more lines
ROWS = [("812", "train", "jdoe"),
        ("811", f"x\n{jobs.FAILED}\n999|fake|root|general|RUNNING|1:00|4:00:00|128|1T|n9|standard|999|N/A",
         "mallory"),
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
@pytest.mark.xfail(strict=True, reason="L07: HPCHUB_FAILED is searched in the whole output, which in the group scope "
                   "holds other members' job names: a job named with a line HPCHUB_FAILED fails the list")
@pytest.mark.parametrize("scope", [jobs.GROUP, jobs.ALL])
def test_another_members_job_name_never_reads_as_squeue_failing(shell, scope):
    listed = jobs.list_jobs(shell, scope, account="lab" if scope == jobs.GROUP else "")
    assert {j.job_id for j in listed} >= {"812", "810"}


@on_linux_cluster
@pytest.mark.xfail(strict=True, reason="VA-p15: a job name with a newline starts what reads as a row of its own, "
                   "so another member can put a fake job in your list")
@pytest.mark.parametrize("scope", [jobs.GROUP, jobs.ALL])
def test_another_members_job_name_never_makes_a_row_of_its_own(shell, scope, monkeypatch):
    monkeypatch.setattr(jobs, "FAILED", "HPCHUB_FAILED_NOT_IN_THE_NAME")  # only the fake row here
    listed = jobs.list_jobs(shell, scope, account="lab" if scope == jobs.GROUP else "")
    assert sorted(j.job_id for j in listed) == ["810", "811", "812"]
    assert next(j for j in listed if j.job_id == "811").user == "mallory"
