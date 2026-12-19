"""TraceRecorder: what the fakes saw, as the checker's events (tests/trace/checker.py). The fakes write at the source:
the fake scheduler its accepted jobs and each poll's answer, the fake Duo each push. The app's decision to let a
job go is seen by a test hook (watch_allocation, watch_list), never by product logging.

Each poll is answered on the thread that asked, so a removal is put down to the last poll that thread got."""

import json
import threading
from contextlib import contextmanager
from pathlib import Path

from .checker import check

NO_POLL = "unpolled"  # a removal with no poll before it on its thread: the checker calls the trace inconclusive


class TraceRecorder:
    def __init__(self, path: Path):
        self.path = path
        self.lines: list[str] = []
        self.origin = "auto"  # a push is the person's only inside user_action()
        self.verified = False
        self._lock = threading.Lock()
        self._polls = 0
        self._here = threading.local()

    # -- events --------------------------------------------------------------------------------------------------
    def _add(self, **row: str) -> None:
        with self._lock:
            self.lines.append(json.dumps(row))
            with self.path.open("a", encoding="utf-8") as f:
                f.write(self.lines[-1] + "\n")

    def accepted(self, intent: str, job: str) -> None:
        self._add(event="accepted", intent=intent, job=job)

    def push(self) -> None:
        self._add(event="push", origin=self.origin)

    def new_poll(self) -> str:
        with self._lock:
            self._polls += 1
            return f"p{self._polls}"

    def refresh(self, poll: str, results: dict[str, str]) -> None:
        """What poll told the app about each job; this thread's later removals are put down to it."""
        for job, result in results.items():
            self._add(event="refresh", poll=poll, job=job, result=result)
        self._here.poll = poll

    def remove(self, job: str) -> None:
        if self.origin == "user":  # Release node, Cancel: the person let it go
            return
        self._add(event="remove", poll=getattr(self._here, "poll", NO_POLL), job=job)

    @contextmanager
    def user_action(self):
        """What happens inside is the person's doing: a sign-in they started, a push they asked for."""
        before, self.origin = self.origin, "user"
        try:
            yield
        finally:
            self.origin = before

    # -- the app's decisions -------------------------------------------------------------------------------------
    def watch_allocation(self, session) -> None:
        """Every change of session.allocation away from a job is a removal of that job."""
        base = type(session)
        trace = self

        def put(s, new):
            old = s.allocation
            if old is not None and (new is None or new.job_id != old.job_id):
                trace.remove(old.job_id)
            base.allocation.fset(s, new)

        session.__class__ = type(f"Traced{base.__name__}", (base,), {"allocation": property(base.allocation.fget, put)})

    def watch_list(self) -> "ListWatch":
        return ListWatch(self)

    # -- the verdict ---------------------------------------------------------------------------------------------
    def findings(self) -> list[str]:
        """The checker's contradictions; ValueError when the trace can't be judged (no events, an unmatched one)."""
        return check([*self.lines, json.dumps({"event": "end"})])

    def verify(self) -> None:
        """Fails the test on any contradiction or an inconclusive trace. The fixture calls it at teardown; a test
        marked xfail calls it itself, as xfail covers only the test's body."""
        if self.verified:
            return
        self.verified = True
        self._add(event="end")
        try:
            found = check(self.lines)
        except ValueError as e:
            raise AssertionError(f"inconclusive trace ({e}): {self.path}") from e
        assert not found, "the trace contradicts itself:\n" + "\n".join(found) + f"\n{self.path}"


class ListWatch:
    """The jobs a list showed (jobs.list's answers, in turn): a job missing from the next answer was let go on the
    poll that made it. A failed answer shows an error, not an empty list, so it lets nothing go."""

    def __init__(self, trace: TraceRecorder):
        self.trace = trace
        self.shown: set[str] = set()

    def answer(self, jobs: list[dict]) -> None:
        now = {j["job_id"] for j in jobs}
        for job in sorted(self.shown - now):
            self.trace.remove(job)
        self.shown = now
