"""What a command used, as Slurm's seff says it of a job: python .github/ci/usage.py [--name NAME] -- COMMAND ARGS...
It counts the whole computer, so programs that leave the command's process tree (tmux, ssh) are in it: right on a
runner, which does nothing else. Once a second it reads two small files, and the command itself runs as always; its
exit code is passed on. Linux only; elsewhere the command just runs. The report also goes to the job's summary."""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

EVERY = 1.0  # seconds between two looks


def cpu_seconds() -> float:
    """CPU time the computer has used since it started (user, nice, system, irq, softirq; not idle, not iowait)."""
    n = [int(x) for x in Path("/proc/stat").read_text(encoding="ascii").split("\n", 1)[0].split()[1:8]]
    return (n[0] + n[1] + n[2] + n[5] + n[6]) / os.sysconf("SC_CLK_TCK")


def memory_used() -> tuple[int, int]:
    """Bytes in use and in all. Files kept in memory only for speed count as free."""
    kb = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines())
    total, free = (int(kb[k].split()[0]) * 1024 for k in ("MemTotal", "MemAvailable"))
    return total - free, total


def report(name: str, wall: float, cpu: float, cores: int, before: int, peak: int, total: int) -> str:
    share, gb = cpu / (wall * cores) if wall else 0, 1024**3
    return "\n".join([
        f"### {name}", "", "| | |", "| --- | --- |",
        f"| Time | {int(wall // 60)} min {int(wall % 60)} s |",
        f"| CPU time | {int(cpu // 60)} min {int(cpu % 60)} s |",
        f"| Cores in use, on average | {cpu / wall if wall else 0:.1f} of {cores} ({share:.0%}) |",
        f"| Most memory | {(peak - before) / gb:.1f} GB ({peak / gb:.1f} of {total / gb:.1f} GB with the system) |",
        ""])


def main(argv: list[str]) -> int:
    name = "Usage"
    if argv[:1] == ["--name"] and len(argv) > 1:
        name, argv = argv[1], argv[2:]
    if argv[:1] != ["--"] or len(argv) < 2:
        sys.exit("usage: usage.py [--name NAME] -- COMMAND ARGS...")
    if not sys.platform.startswith("linux"):
        return subprocess.call(argv[1:])
    before, total = memory_used()
    peak, over = before, threading.Event()

    def watch() -> None:
        nonlocal peak
        while not over.wait(EVERY):
            peak = max(peak, memory_used()[0])

    eye = threading.Thread(target=watch, daemon=True)
    cpu, start = cpu_seconds(), time.monotonic()
    eye.start()
    code = subprocess.call(argv[1:])
    wall, cpu = time.monotonic() - start, cpu_seconds() - cpu
    over.set()
    eye.join()
    text = report(name, wall, cpu, os.cpu_count() or 1, before, max(peak, memory_used()[0]), total)
    print(text, flush=True)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        try:
            with open(summary, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError as e:  # the command's own result counts, not whether its numbers could be shown
            print(f"the summary could not be written: {e}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
