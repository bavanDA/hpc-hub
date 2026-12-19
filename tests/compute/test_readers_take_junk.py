"""Every reader of a cluster command's output, given junk (fixed seeds): broken lines, bytes that were not text, the
reader's own section marks in the wrong places, half rows. It gives back what it could read, never a traceback (a
login banner or an error message mixed into the answer took pages down before, 2026-12-06)."""

import random
import types

import pytest

from hpc_hub.compute import gpus, job_size, jobs, limits, maintenance
from hpc_hub.compute.sizing import size_measure
from hpc_hub.compute.usage import accounts, busy, load, people, sections, storage, weekly
from hpc_hub.connect import ood
from hpc_hub.core import people as core_people
from hpc_hub.core import remote
from hpc_hub.terminals import history, tmux, workspace

PIECES = ["|", "||", "=", ",", ":", "(", ")", "*", "+", "-", "N/A", "(null)", "None", "Unknown", "UNLIMITED", "0", "1",
          "-1", "99999999999999999999", "1.5", "nan", "inf", "1-02:03:04", "2026-12-16T21:15:00", "16G", "500M", "n01",
          "gpu:a100:4(S:0-1)", "billing=4", "cpu=4,mem=16G", "\ufffd", "\x00", "\t", " ", "caf\u00e9", "jdoe"]


def _marks(*modules: types.ModuleType) -> list[str]:
    """The short text constants of the reader's module: its section marks and keys, for junk that reaches deep."""
    out = []
    for m in modules:
        for value in vars(m).values():
            if isinstance(value, str) and 0 < len(value) < 40 and "\n" not in value:
                out.append(value)
    return out


def _junk(rng: random.Random, marks: list[str]) -> str:
    lines = []
    for _ in range(rng.randint(0, 40)):
        kind = rng.random()
        if kind < 0.2 and marks:
            lines.append(rng.choice(marks))
        elif kind < 0.6:
            lines.append("".join(rng.choice(PIECES + marks[:20]) for _ in range(rng.randint(1, 15))))
        elif kind < 0.8:
            lines.append(bytes(rng.randrange(256) for _ in range(rng.randint(0, 60))).decode("utf-8", "replace"))
        elif kind < 0.9:
            lines.append(rng.choice(marks or PIECES) + "|" * rng.randint(0, 14))
        else:
            lines.append(rng.choice("x=| ") * rng.randint(500, 3000))
    return "\n".join(lines)


READERS = {
    "jobs.parse_jobs": (lambda s: jobs.parse_jobs(s, per_su=1000), [jobs]),
    "jobs.parse_details": (jobs.parse_details, [jobs]),
    "limits.parse": (limits.parse, [limits]),
    "gpus.parse": (lambda s: gpus.options(gpus.parse(s)), [gpus]),
    "maintenance.parse": (maintenance.parse, [maintenance]),
    "job_size.usage_rows": (job_size.usage_rows, [job_size]),
    "size_measure.parse_sacct": (size_measure.parse_sacct, [size_measure]),
    "accounts.parse_getusage": (accounts.parse_getusage, [accounts]),
    "accounts.parse_usage": (accounts.parse_usage, [accounts]),
    "busy.parse": (busy.parse, [busy]),
    "load.parse_load": (load.parse_load, [load]),
    "people.parse_group": (people.parse_group, [people]),
    "weekly.parse_weekly": (weekly.parse_weekly, [weekly]),
    "storage.parse_storage": (storage.parse_storage, [storage]),
    "storage.parse_getquota": (lambda s: storage.parse_getquota(s.splitlines()), [storage]),
    "sections.sections": (sections.sections, [sections]),
    "remote.parse_look": (remote.parse_look, [remote]),
    "core.people.parse_list": (core_people.parse_list, [core_people]),
    "tmux.parse": (tmux.parse, [tmux]),
    "history.parse_window": (lambda s: history.parse_window(s, None, 50), [history]),
    "history.parse_outline": (history.parse_outline, [history]),
    "workspace.parse_sacct": (workspace.parse_sacct, [workspace]),
    "ood.parse_user": (ood.parse_user, [ood]),
    "ood.parse_home": (ood.parse_home, [ood]),
    "ood.parse_csrf": (ood.parse_csrf, [ood]),
}


BROKEN = {name: pytest.mark.xfail(strict=True, reason="the first line is read as tmux's numbers with int(): any other "
                                                     "first line (a ~/.bashrc that echoes, a warning) raises "
                                                     "ValueError and History shows Python's 'invalid literal'")
          for name in ("history.parse_window", "history.parse_outline")}


@pytest.mark.parametrize("name", [pytest.param(n, marks=BROKEN.get(n, ())) for n in sorted(READERS)])
def test_a_reader_given_junk_gives_what_it_could_and_no_traceback(name):
    read, modules = READERS[name]
    marks = _marks(*modules)
    rng = random.Random(name)
    for case in range(150):
        text = _junk(rng, marks)
        try:
            read(text)
        except Exception as e:  # noqa: BLE001 - which junk broke it is the finding
            pytest.fail(f"{name} raised {type(e).__name__}: {e} on case {case}: {text[:300]!r}")


def test_a_workspace_that_cant_be_read_is_a_value_error_so_its_copy_is_kept():
    """workspace.parse promises ValueError for a file it can't read (the caller keeps a copy before writing)."""
    rng = random.Random(40)
    for _ in range(150):
        text = _junk(rng, _marks(workspace))
        try:
            got = workspace.parse(text)
        except ValueError:
            continue
        assert set(got) >= {"tabs"}, text[:300]
