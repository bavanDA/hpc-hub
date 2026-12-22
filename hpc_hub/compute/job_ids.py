"""Slurm's job ids as the Jobs page sends them back: a job, a task of an array, a part of a heterogeneous job, or the
tasks of an array that still wait, which squeue and sacct write as one job, "123_[1,3-7%2]". One strict grammar: digits
and those few signs in that order, or it is refused before any command is made of it."""

import re
from dataclasses import dataclass

from ..core.text import t
from .slurm import SlurmError

NUM = "[0-9]{1,10}"  # not \d, which takes the digits of every script
ITEM = f"{NUM}(?:-{NUM}(?::{NUM})?)?"  # 4, 1-9, 1-9:2
SHAPE = re.compile(rf"({NUM})(?:_({NUM})|\+({NUM})|_\[({ITEM}(?:,{ITEM})*)(?:%{NUM})?\])?")
TOP = 4_294_967_294  # numbers have 32 bits, and Slurm keeps the last two for "none" and "all" (NO_VAL, INFINITE)
CUT = re.compile(rf"{NUM}_\[[0-9,:%-]*(?:\.\.\.\]?)?")  # the list of tasks shortened ("..."), or its end missing
MAX_TASKS = 65_000  # scancel takes 65,535 ids and leaves out the rest without a word (src/scancel/opt.c)


@dataclass(frozen=True)
class JobId:
    base: int
    part: int | None = None  # of a heterogeneous job: 123+1
    tasks: tuple[tuple[int, int], ...] = ()  # (first, last), both in it; () for a job that is no array
    listed: bool = False  # written with a list: 123_[4]

    @property
    def count(self) -> int:
        return sum(b - a + 1 for a, b in self.tasks)

    @property
    def last(self) -> str:
        """One id for commands that take no list (scontrol show job, sacct -j): the last task, which starts last."""
        if self.tasks:
            return f"{self.base}_{self.tasks[-1][1]}"
        return str(self.base) if self.part is None else f"{self.base}+{self.part}"

    def __str__(self) -> str:
        """As scancel takes it: a list of numbers and ranges. Not %2 (how many run at once) and not 1-9:2. The first
        part of a heterogeneous job as the whole job: scancel stops all parts with it."""
        if self.part == 0:
            return str(self.base)
        if not self.listed:
            return self.last
        return f"{self.base}_[{','.join(str(a) if a == b else f'{a}-{b}' for a, b in self.tasks)}]"


def parse(job_id: str) -> JobId:
    """SlurmError for anything else, and for a list of tasks cut short: which tasks it meant isn't known."""
    m = SHAPE.fullmatch(job_id)
    if not m:
        raise SlurmError(t("backend.jobs.cutId" if CUT.fullmatch(job_id) else "backend.jobs.badId"))
    base, task, part, items = m.groups()
    if int(base) == 0 or any(int(n) >= TOP for n in (base, task, part) if n):
        raise SlurmError(t("backend.jobs.badId"))
    if part is not None:
        return JobId(int(base), part=int(part))
    if task is not None:
        return JobId(int(base), tasks=((int(task), int(task)),))
    if items is None:
        return JobId(int(base))
    spans, count = [], 0
    for item in items.split(","):
        first, last, step = (int(x) if x else None for x in re.fullmatch(r"(\d+)(?:-(\d+))?(?::(\d+))?", item).groups())
        last, step = first if last is None else last, 1 if step is None else step
        if last < first or last >= TOP or step == 0:
            raise SlurmError(t("backend.jobs.badId"))
        spans.append((first, last, step))
        count += (last - first) // step + 1
    if count > MAX_TASKS:  # before a step is written out
        raise SlurmError(t("backend.jobs.tooManyTasks", n=count, job=int(base)))
    tasks = [pair for first, last, step in spans
             for pair in ([(first, last)] if step == 1 else [(i, i) for i in range(first, last + 1, step)])]
    return JobId(int(base), tasks=tuple(tasks), listed=True)
