"""FakeSlurm: stands in for SshMaster on a cluster whose Slurm is a job table kept here. Commands run in the local
bash with a fake squeue and sbatch first on PATH (tests/trace/slurm_cmd.py), so the app's own shell (pipes, &&,
exit codes) is part of what is tested. Each command with squeue in it is one poll: the trace gets what it told the
app about each job, at the source.

A poll can be held at a barrier (hold) and released later with its outcome: answered, timed out, Slurm busy, or the
connection cut. An answer released late is the table as it was when the poll was asked."""

import json
import os
import re
import subprocess
import sys
import threading
from collections import deque
from contextlib import contextmanager
from pathlib import Path

from tests.multirun.world import system_path

from .recorder import TraceRecorder

ANSWER, TIMEOUT, BUSY, CUT = "answer", "timeout", "busy", "cut"
WAIT = 20.0  # longest a barrier waits for the test; past it the harness is broken, not the app
CMD = Path(__file__).with_name("slurm_cmd.py")


class Gate:
    def __init__(self):
        self.reached = threading.Event()
        self.go = threading.Event()
        self.outcome = ANSWER

    def wait_reached(self) -> None:
        assert self.reached.wait(WAIT), "the poll never reached its barrier"

    def release(self, outcome: str = ANSWER) -> None:
        self.outcome = outcome
        self.go.set()


class FakeSlurm:
    username = "jdoe"
    work_node = ""

    def __init__(self, folder: Path, trace: TraceRecorder | None = None):
        self.folder, self.trace = folder, trace
        self.bin = folder / "bin"
        self.bin.mkdir(parents=True)
        (folder / "home").mkdir()
        for name in ("squeue", "sbatch"):
            self._script(name, f'exec "{sys.executable}" "{CMD}" {name} "$@"')
        for name in ("sacctmgr", "scancel", "sacct"):
            self._script(name, "exit 0")
        self.jobs: dict[str, dict] = {}
        self.ended: set[str] = set()
        self.outcomes: deque[str] = deque()
        self.gates: dict[int, Gate] = {}
        self.polls = 0
        self.ran: list[str] = []
        self.intent = ""
        self._lock = threading.Lock()

    def _script(self, name: str, body: str) -> None:
        (self.bin / name).write_text(f"#!/bin/sh\n{body}\n")
        (self.bin / name).chmod(0o755)

    # -- the scheduler -------------------------------------------------------------------------------------------
    def start(self, job: str, name: str = "hpc-hub", node: str = "n0042", state: str = "RUNNING",
              intent: str = "") -> None:
        """A job the scheduler runs (or holds), accepted for intent (its own one when none is given)."""
        with self._lock:
            self.jobs[job] = {"id": job, "name": name, "node": node, "state": state, "user": "jdoe",
                              "partition": "general", "elapsed": "1:00:00", "limit": "4:00:00", "cpus": "4",
                              "mem": "16G", "qos": "standard", "reason": "None", "tres": "cpu=4,billing=4",
                              "start": "2026-12-01T09:00:00", "left": "3:00:00"}
        if self.trace:
            self.trace.accepted(intent or f"seeded-{job}", job)

    def end(self, job: str) -> None:
        with self._lock:
            del self.jobs[job]
            self.ended.add(job)

    @contextmanager
    def intent_of(self, intent: str):
        """Jobs sbatch takes inside are for this one intent: a second one is a duplicate."""
        self.intent = intent
        try:
            yield
        finally:
            self.intent = ""

    # -- what the polls do ---------------------------------------------------------------------------------------
    def next_polls(self, *outcomes: str) -> None:
        self.outcomes.extend(outcomes)

    def hold(self, poll: int) -> Gate:
        """That poll (1 for the first squeue from now on) waits at a barrier until released."""
        gate = self.gates[self.polls + poll] = Gate()
        return gate

    def _asked(self, command: str) -> set[str]:
        known = {*self.jobs, *self.ended}
        one = re.search(r"squeue\b[^|;&]*?-j\s+'?(\d+)", command)
        return {one.group(1)} & known if one else known

    def _report(self, poll: str, asked: set[str], table: dict, outcome: str) -> None:
        if not self.trace:
            return
        if outcome == ANSWER:
            results = {j: "active" if j in table else "ended" for j in sorted(asked)}
        else:  # no answer, or one that says nothing about the jobs
            results = dict.fromkeys(sorted(asked), "unknown")
        self.trace.refresh(poll, results)

    def run(self, command: str, timeout: float = 60, fast: bool | None = None) -> subprocess.CompletedProcess:
        self.ran.append(command)
        if not re.search(r"\bsqueue\b", command):
            return self._bash(command, timeout)
        with self._lock:
            self.polls += 1
            gate = self.gates.pop(self.polls, None)
            outcome = ANSWER if gate else (self.outcomes.popleft() if self.outcomes else ANSWER)
            table, asked = json.loads(json.dumps(self.jobs)), self._asked(command)
            poll = self.trace.new_poll() if self.trace else ""
        if gate:
            gate.reached.set()
            assert gate.go.wait(WAIT), "the test never released a held poll"
            outcome = gate.outcome
        self._report(poll, asked, table, outcome)
        if outcome == TIMEOUT:
            raise subprocess.TimeoutExpired(command, timeout)
        if outcome == CUT:
            return subprocess.CompletedProcess(command, 255, "", "connection to the cluster broke: Connection lost")
        return self._bash(command, timeout, table, busy=outcome == BUSY)

    on_login = run
    read = run

    def _bash(self, command: str, timeout: float, table: dict | None = None, busy: bool = False):
        snapshot = self.folder / f"table-{threading.get_ident()}.json"
        snapshot.write_text(json.dumps(self.jobs if table is None else table))
        env = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{system_path()}", "HOME": str(self.folder / "home"),
               "USER": "jdoe", "FAKE_SLURM_DIR": str(self.folder), "FAKE_SLURM_TABLE": str(snapshot),
               "FAKE_SLURM_BUSY": "1" if busy else ""}
        res = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=timeout, env=env,
                             stdin=subprocess.DEVNULL)
        self._take_submitted()
        return res

    def _take_submitted(self) -> None:
        sent = self.folder / "submitted"
        if not sent.exists():
            return
        lines = sent.read_text().split()
        sent.unlink()
        for line in lines:
            job, name = line.split("|", 1)
            self.start(job, name, state="PENDING", intent=self.intent)

    def alive(self) -> bool:
        return True

    def find_slurm(self) -> None:
        pass
