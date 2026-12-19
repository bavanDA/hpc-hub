import pytest

from hpc_hub.files.status import size_text, task_line
from hpc_hub.globus.api import TaskInfo


def test_size_text():
    assert size_text(999) == "999 bytes"
    assert size_text(1500) == "1.5 kB" and size_text(2_000_000) == "2.0 MB"
    assert size_text(5e15) == "5000.0 TB"


def test_task_line():
    assert task_line(TaskInfo("SUCCEEDED", 5000, 4, 4, 0, "")) == "Done · 5.0 kB · 4 files"
    assert task_line(TaskInfo("FAILED", 0, 0, 3, 0, "", cancelled=True)) == "Cancelled"
    assert task_line(TaskInfo("FAILED", 0, 0, 3, 0, "PERMISSION_DENIED")) == "Failed: permission denied"
    assert task_line(TaskInfo("FAILED", 0, 0, 3, 0, "")) == "Failed"
    assert task_line(TaskInfo("ACTIVE", 0, 0, 0, 0, "")) == "Counting files · 0 bytes"
    assert task_line(TaskInfo("INACTIVE", 2000, 1, 4, 1500.5, "PAUSED_BY_ADMIN")) == \
        "paused by admin · 2.0 kB · 1 of 4 files · 1.5 kB/s"


@pytest.mark.parametrize("n", [999_950, 999_999, 999_960_000, 999_999_999_999, 999_950_000_000])
@pytest.mark.xfail(strict=True, reason="VA-fmt2: size_text picks the unit on the raw number, then rounds to one "
                   "decimal, so 999,960 bytes reads '1000.0 kB'")
def test_each_number_stays_under_1000_of_its_unit(n):
    """VA-fmt2 (the backend's twin of H29): a copy's progress and a Globus task line move to the next unit rather
    than say 1000 of one; the number is still the size, to within rounding."""
    number, unit = size_text(n).split()
    assert float(number) < 1000, size_text(n)
    assert abs(float(number) * 1000 ** ("kB MB GB TB".split().index(unit) + 1) - n) / n < 0.06, size_text(n)
