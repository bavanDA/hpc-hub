"""The fake squeue and sbatch of tests/trace/slurm.py, run by the stand-in cluster's bash as
`python slurm_cmd.py squeue ARGS`. squeue reads the job table the poll was given ($FAKE_SLURM_TABLE); with
$FAKE_SLURM_BUSY it fails as a busy Slurm does. sbatch writes what it took to $FAKE_SLURM_DIR/submitted."""

import json
import os
import re
import sys
from pathlib import Path

DEFAULT_STATES = {"PENDING", "RUNNING", "SUSPENDED", "COMPLETING", "CONFIGURING"}
FIELDS = {"i": "id", "A": "id", "j": "name", "u": "user", "P": "partition", "T": "state", "M": "elapsed",
          "l": "limit", "C": "cpus", "m": "mem", "q": "qos", "N": "node", "r": "reason", "S": "start", "L": "left"}


def _options(args: list[str]) -> dict[str, str]:
    opts, i = {}, 0
    while i < len(args):
        a = args[i]
        if a in ("-h", "-a", "--parsable", "--"):
            opts[a] = ""
        elif re.fullmatch(r"-[utnjoOA]", a) and i + 1 < len(args):
            opts[a], i = args[i + 1], i + 1
        elif a.startswith("--job-name="):
            opts["--job-name"] = a.split("=", 1)[1]
        else:
            opts.setdefault("args", a)
        i += 1
    return opts


def _field(job: dict, code: str) -> str:
    if code == "R":  # where it runs, or why it waits
        return job["node"] if job["state"] == "RUNNING" else f"({job.get('reason') or 'Priority'})"
    if code == "N":
        return job["node"] if job["state"] == "RUNNING" else ""
    return str(job.get(FIELDS[code], ""))


def squeue(args: list[str]) -> int:
    if os.environ.get("FAKE_SLURM_BUSY"):
        print("squeue: error: slurm_load_jobs error: Socket timed out on send/recv operation", file=sys.stderr)
        return 1
    opts = _options(args)
    table = json.loads(Path(os.environ["FAKE_SLURM_TABLE"]).read_text())
    if "-j" in opts and opts["-j"] not in table:
        print("slurm_load_jobs error: Invalid job id specified", file=sys.stderr)
        return 1
    states = set(opts["-t"].split(",")) if "-t" in opts else DEFAULT_STATES
    names = set(opts["-n"].split(",")) if "-n" in opts else None
    for job_id, job in table.items():
        if opts.get("-j", job_id) != job_id or job["state"] not in states or (names and job["name"] not in names):
            continue
        if "-O" in opts:  # JobID:|,tres-alloc:|
            print(f"{job_id}|{job.get('tres', '')}|")
        else:
            print(re.sub(r"%(\w)", lambda m: _field(job, m.group(1)), opts.get("-o", "%i")))
    return 0


def sbatch(args: list[str]) -> int:
    opts = _options(args)
    folder = Path(os.environ["FAKE_SLURM_DIR"])
    script = Path(opts["args"]).read_text() if "args" in opts else sys.stdin.read()
    m = re.search(r"^#SBATCH --job-name=(\S+)", script, re.M)
    name = opts.get("--job-name") or (m.group(1) if m else Path(opts.get("args", "sbatch")).name)
    counter = folder / "next-id"
    job = int(counter.read_text()) if counter.exists() else 812001
    counter.write_text(str(job + 1))
    with (folder / "submitted").open("a") as f:
        f.write(f"{job}|{name}\n")
    print(job if "--parsable" in opts else f"Submitted batch job {job}")
    return 0


if __name__ == "__main__":
    sys.exit({"squeue": squeue, "sbatch": sbatch}[sys.argv[1]](sys.argv[2:]))
