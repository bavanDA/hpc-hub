"""Properties of the Slurm output readers over many random cases (fixed seeds): times read the same by every reader,
start times keep the cluster's offset, and whole rows read back as they were printed among junk lines."""

import math
import random
import string
from datetime import datetime, timedelta

from hpc_hub.compute import gpus, jobs, limits, slurm
from tests.helpers import CASES, random_text


def _duration(rng) -> tuple[str, int]:
    """A Slurm time in one of the forms sbatch takes (man sbatch, --time), and its length in seconds."""
    d, h, m, s = rng.randint(0, 30), rng.randint(0, 23), rng.randint(0, 59), rng.randint(0, 59)
    form = rng.choice(["M", "M:S", "H:M:S", "D-H", "D-H:M", "D-H:M:S"])
    text = {"M": f"{m}", "M:S": f"{m}:{s:02d}", "H:M:S": f"{h}:{m:02d}:{s:02d}", "D-H": f"{d}-{h}",
            "D-H:M": f"{d}-{h}:{m:02d}", "D-H:M:S": f"{d}-{h:02d}:{m:02d}:{s:02d}"}[form]
    total = {"M": m * 60, "M:S": m * 60 + s, "H:M:S": h * 3600 + m * 60 + s, "D-H": d * 86400 + h * 3600,
             "D-H:M": d * 86400 + h * 3600 + m * 60, "D-H:M:S": d * 86400 + h * 3600 + m * 60 + s}[form]
    return text, total


def test_every_form_of_a_slurm_time_reads_as_its_length():
    rng = random.Random(10)
    for _ in range(CASES):
        text, total = _duration(rng)
        assert jobs.seconds(text) == total, text
        assert limits.minutes(text) == math.ceil(total / 60), text


def test_a_limit_written_as_a_slurm_time_reads_back_as_the_same_minutes():
    rng = random.Random(11)
    for n in [1, 59, 60, 61, 1439, 1440, 1441] + [rng.randint(1, 400 * 1440) for _ in range(CASES)]:
        text = limits.slurm_time(n)
        assert limits.minutes(text) == n and jobs.seconds(text) == n * 60, (n, text)


def test_anything_that_is_not_a_slurm_time_is_no_length():
    rng = random.Random(12)
    for word in ["UNLIMITED", "INVALID", "N/A", "Partition_Limit", "", " ", "1:2:3:4", "1-", "-1", ":30", "1:"]:
        assert jobs.seconds(word) == 0, word
        assert limits.minutes(word) is None, word
    for _ in range(CASES):
        word = random_text(rng, 12) + rng.choice(string.ascii_letters)
        assert jobs.seconds(word) == 0 and limits.minutes(word) is None, word


def test_a_start_time_gets_the_clusters_offset_once():
    rng = random.Random(13)
    for _ in range(CASES):
        when = datetime(2026, 1, 1) + timedelta(seconds=rng.randint(0, 400 * 86400))
        minutes = rng.choice([-720, -300, -210, 0, 60, 330, 345, 840])
        tz = f"{'-' if minutes < 0 else '+'}{abs(minutes) // 60:02d}{abs(minutes) % 60:02d}"
        start = when.strftime("%Y-%m-%dT%H:%M:%S")
        got = slurm.normalize_start(start, tz)
        parsed = datetime.fromisoformat(got)
        assert parsed.replace(tzinfo=None) == when and parsed.utcoffset() == timedelta(minutes=minutes), (start, tz)
        assert slurm.normalize_start(got, tz) == got
        assert slurm.normalize_start(start, rng.choice(["", "UTC", "+5", "0500", "+05:00x"])) == start


def _field(rng, chars=string.ascii_letters + string.digits + "-_.:()/ ") -> str:
    return random_text(rng, 10, chars).strip() or "x"


def test_squeue_rows_read_back_whole_among_junk_lines():
    rng = random.Random(14)
    for case in range(60):
        rows, text, billing = [], [], {}
        for i in range(rng.randint(0, 8)):
            job_id = str(800000 + case * 100 + i)
            state = rng.choice(["RUNNING", "PENDING", "COMPLETING", "CANCELLED by 123"])
            row = [job_id, _field(rng), "jdoe", _field(rng), state, "1:00", "2:00:00", str(rng.randint(1, 128)),
                   "16G", _field(rng), rng.choice(["standard", "low"]), job_id, "N/A"]
            rows.append(row)
            text.append("|".join(row))
            if rng.random() < 0.3:
                text.insert(rng.randrange(len(text) + 1), rng.choice(["", "squeue: warning: x", "a|b", "|" * 12]))
            billing[job_id] = rng.randint(0, 999)
        text += [jobs.BILLING] + [f"{j}|cpu=4,billing={b}" for j, b in billing.items()]
        got = jobs.parse_jobs("\n".join(text), per_su=2)
        assert [(j.job_id, j.name, j.partition, j.state, j.where) for j in got] == [
            (r[0], r[1], r[3], r[4].split()[0], r[9]) for r in rows], text
        assert [j.billing for j in got] == [billing[r[0]] / 2 for r in rows]


def test_scontrol_key_value_lines_read_back_as_they_were():
    rng = random.Random(15)
    for _ in range(CASES):
        keys = rng.sample(["JobId", "JobName", "UserId", "Command", "WorkDir", "StdOut", "TRES", "Reason", "Nodes",
                           "Partition", "a/b", "gres:gpu", "Features"], rng.randint(1, 8))
        pairs = {k: _field(rng, string.ascii_letters + string.digits + " ,/:._-()") for k in keys}
        pairs = dict(sorted(pairs.items(), key=lambda p: p[0] in jobs.FREE_TEXT))  # each of those has its own line
        lines, line = [], []
        for k, v in pairs.items():
            if k in jobs.FREE_TEXT and line:
                lines.append("   " + " ".join(line))
                line = []
            line.append(f"{k}={v}")
            if k in jobs.FREE_TEXT or rng.random() < 0.4:
                lines.append("   " + " ".join(line))
                line = []
        lines.append("   " + " ".join(line))
        assert jobs.parse_details("\n".join(lines)) == pairs, lines


def test_sacct_parsable_rows_read_back_as_they_were():
    rng = random.Random(16)
    for _ in range(CASES):
        keys = rng.sample(["JobID", "JobName", "State", "AllocTRES", "NodeList", "Elapsed", "ExitCode"], 4)
        values = [" ".join(_field(rng, string.ascii_letters + string.digits + "=,:/ |\n").split()) or "x" for _ in keys]
        rows = "".join("".join(cell + "@1f@" for cell in row) + "\n" for row in (keys, values, ["step"] * 4))
        assert jobs.parse_details(jobs._accounted(rows, "@1f@")) == dict(zip(keys, values))


def test_gpu_kinds_per_queue_are_found_whatever_else_the_nodes_have():
    rng = random.Random(17)
    for _ in range(CASES):
        want: dict[str, tuple[set, int]] = {}
        lines = []
        for p in rng.sample(["gpu", "general", "debug", "bigmem", "a100_q"], rng.randint(1, 4)):
            gres = rng.sample(["craynetwork:4", "mps:100", "shard:8"], rng.randint(0, 2))
            for _ in range(rng.randint(0, 3)):
                kind, n = rng.choice(["a100", "l40", "v100"]), rng.randint(1, 8)
                gres.append(f"gpu:{kind}:{n}" + rng.choice(["", "(S:0-1)", "(S:0)"]))
                parts, most = want.get(kind, (set(), 0))
                want[kind] = (parts | {p}, max(most, n))
            rng.shuffle(gres)
            lines.append(f"{p}{rng.choice(['', '*'])}|{','.join(gres) or '(null)'}")
        got = {g.type: (set(g.partitions), g.max_per_job) for g in gpus.options(gpus.parse("\n".join(lines)))}
        assert got == want, lines


def test_tres_memory_reads_in_gigabytes_whatever_the_unit():
    rng = random.Random(18)
    for _ in range(CASES):
        n, unit = rng.randint(0, 5_000_000), rng.choice(["", "K", "M", "G", "T"])
        want = n * {"": 1, "K": 0, "M": 1, "G": 1024, "T": 1024 * 1024}[unit] // 1024
        assert limits._tres(f"cpu=4,mem={n}{unit},node=1")["mem"] == want, (n, unit)
