"""The status line of a copy: sizes and where a Globus task is at."""

from ..core.text import Text, t, tn
from ..globus.api import TaskInfo


def size_text(n: float) -> str:
    """1.2 MB: powers of 1000."""
    if n < 1000:
        return tn("backend.files.bytes", int(n))
    for unit in ("kB", "MB", "GB", "TB"):
        n /= 1000
        if float(f"{n:.1f}") < 1000 or unit == "TB":  # the unit by the number as shown: never "1000.0 kB"
            break
    return f"{n:.1f} {unit}"


def task_line(i: TaskInfo) -> Text:
    if i.status == "SUCCEEDED":
        return tn("backend.files.globusDone", i.files, size=size_text(i.bytes))
    if i.cancelled:
        return t("backend.files.cancelled")
    problem = i.problem.replace("_", " ").lower()
    if i.status == "FAILED":
        return t("backend.files.failed", error=problem) if problem else t("backend.files.failedPlain")
    what = problem or (t("backend.files.copying") if i.files else t("backend.files.countingFiles"))
    size = size_text(i.bytes)
    if i.files:
        if i.rate:
            return tn("backend.files.globusFilesRate", i.files, what=what, size=size, done=i.files_done,
                      rate=size_text(i.rate))
        return tn("backend.files.globusFiles", i.files, what=what, size=size, done=i.files_done)
    if i.rate:
        return t("backend.files.globusRate", what=what, size=size, rate=size_text(i.rate))
    return t("backend.files.globusLine", what=what, size=size)
