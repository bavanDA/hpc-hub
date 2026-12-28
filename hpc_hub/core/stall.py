"""Stops a copy whose data stopped moving. On a dead connection scp, SFTP and ssh wait for ever: nothing in them has
a time limit. A slow copy goes on as long as it takes; only one where nothing moved for STALL_LIMIT seconds is
stopped, with a message that says so (an upload's, or a copy between clusters')."""

import contextlib
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable

from . import applog, ssh_bridge
from .paths import no_window
from .text import Text, tn

STALL_LIMIT = 180.0  # seconds without any data moving before a copy is stopped (tests shrink it)
POLL = 0.2  # seconds between looks
# lines of the bridge's stderr (ssh_async._bridge_copy) that run keeps for itself
WAITS = "HPCHUB_COPY_WAITS"  # the server gives the copy no session yet
GOES = "HPCHUB_COPY_GOES"  # now it has one


class Stalled(Exception):
    pass


ASK_WAIT = 10.0  # seconds a copy that was asked to stop has before `run` goes on without it


class StillEnding(Exception):
    """A copy that was asked to stop (run's ask) is still at it; proc ends when it really has."""

    def __init__(self, proc: subprocess.Popen):
        super().__init__("the copy is still ending")
        self.proc = proc


def message(limit: float, kind: str = "upload") -> Text:
    """'The upload stopped: no data moved for 3 minutes. ...' (kind upload or copy)."""
    return tn(f"backend.files.{kind}Stalled", max(1, round(limit / 60)))


class Watch:
    """When the data last moved. saw(mark) with anything that changes as data moves (bytes sent, or a size and time
    on the cluster); stalled() once it stayed the same for limit seconds (STALL_LIMIT when not given)."""

    def __init__(self, limit: float | None = None):
        self.limit = STALL_LIMIT if limit is None else limit
        self._mark: object = None
        self._since = time.monotonic()
        self._lock = threading.Lock()

    def saw(self, mark) -> None:
        with self._lock:
            if mark != self._mark:
                self._mark, self._since = mark, time.monotonic()

    def stalled(self) -> bool:
        with self._lock:
            return time.monotonic() - self._since >= self.limit


class Guard:
    """Runs stop() (which kills the copy's programs) once watch says nothing moved for its limit, and logs it with
    the bytes sent so far; fired tells the copy its programs ended because of this, not by a failure of their own."""

    def __init__(self, watch: Watch, stop: Callable[[], None], name: str, sent: Callable[[], int],
                 log: Callable[[str], None] | None = None, why: Callable[[], str] = lambda: ""):
        self.watch, self.stop, self.name, self.sent, self.why = watch, stop, name, sent, why
        self.log = log or applog.note
        self.fired = threading.Event()
        self._ended = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="stall-guard").start()

    def _run(self) -> None:
        while not self._ended.wait(POLL):
            if self.watch.stalled():
                self.fired.set()
                why = self.why()
                self.log(f"files: {self.name} stopped: no data moved for {self.watch.limit:.0f} s; "
                         f"{self.sent()} bytes sent so far" + (f" (last check: {why})" if why else ""))
                try:
                    self.stop()
                except OSError as e:
                    self.log(f"files: stopping {self.name} failed: {type(e).__name__}: {e}")
                return

    def end(self) -> None:
        self._ended.set()


class Sampler:
    """Calls measure() every `every` seconds in its own thread: a check on a dead connection hangs too, and must not
    hold up the copy or its guard. measure() answers bytes, or (bytes, mark) when the bytes alone may stay the same
    while data moves. A failed check moves nothing; its error is kept for the log."""

    def __init__(self, measure: Callable[[], object], every: float, watch: Watch | None = None):
        self.measure, self.every, self.watch = measure, every, watch
        self.done: int | None = None
        self.error = ""
        self._ended = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="copy-sampler").start()

    def _run(self) -> None:
        while not self._ended.is_set():
            try:
                got = self.measure()
            except Exception as e:  # noqa: BLE001 - counts as nothing moved; the guard's log line says it
                self.error = f"{type(e).__name__}: {e}"
            else:
                done, mark = got if isinstance(got, tuple) else (got, got)
                self.done, self.error = int(done), ""
                if self.watch:
                    self.watch.saw(mark)
            self._ended.wait(self.every)

    def end(self) -> None:
        self._ended.set()


def popen(argv: list[str], **kwargs) -> subprocess.Popen:
    """A copy program in a process group of its own, so kill() takes its helpers too (scp's ssh). The bridge
    (Windows) gets its token here, and only it (ssh_bridge.env_for)."""
    kwargs.setdefault("env", ssh_bridge.env_for(argv))
    flags = kwargs.pop("creationflags", 0)
    return subprocess.Popen(argv, start_new_session=os.name != "nt", **no_window(flags), **kwargs)


def kill(proc: subprocess.Popen) -> None:
    """Kill a program from popen() and its helpers. One already waited for is left alone: its number is free, so it
    can be another program's by now."""
    if proc.returncode is not None:
        return
    if os.name != "nt":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except OSError as e:  # gone already, or not its own group: the kill below says which
            if proc.poll() is not None:
                return
            applog.note(f"files: killing the copy's process group failed ({type(e).__name__}: {e}), so only it")
    proc.kill()


def run(argv: list[str], measure: Callable[[], object], name: str, *, every: float,
        cancelled: threading.Event | None = None, on_progress: Callable[[int], None] | None = None,
        watch: bool = True, log: Callable[[str], None] | None = None, ask: bool = False,
        on_wait: Callable[[bool], None] = lambda waits: None) -> tuple[int, str]:
    """Run a copy program (scp, or the bridge to SFTP on Windows) to its end and answer (exit code, its errors).
    measure() says what has arrived (see Sampler); on_progress(bytes) every `every` seconds. watch: stop it when
    nothing moved for STALL_LIMIT seconds and raise Stalled. When cancelled is set it is stopped and the code says
    so (not 0). ask: it is asked to stop through its stdin, and has ASK_WAIT seconds for it, else StillEnding is
    raised. on_wait: True when it waits for a session on the cluster, which is no stall, and False when it has one."""
    proc = popen(argv, stdin=subprocess.PIPE if ask else subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    w = Watch() if watch else None
    sampler = Sampler(measure, every, w)
    guard = Guard(w, lambda: kill(proc), name, lambda: sampler.done or 0, log, lambda: sampler.error) if w else None
    last = time.monotonic()
    last_done: int | None = None
    err: list[str] = []
    waits, waiting = threading.Event(), False

    def hear() -> None:
        with proc.stderr:
            for line in proc.stderr:
                if line.rstrip() == WAITS:
                    waits.set()
                elif line.rstrip() == GOES:
                    waits.clear()
                else:
                    err.append(line)
    hearing = threading.Thread(target=hear, daemon=True, name="copy-stderr")
    hearing.start()
    try:
        while True:
            try:
                proc.wait(timeout=POLL)
                break
            except subprocess.TimeoutExpired:  # quiet: still copying, which is the usual case
                pass
            if cancelled is not None and cancelled.is_set():
                if ask:
                    with contextlib.suppress(OSError):  # it has just ended
                        proc.stdin.write("stop")
                        proc.stdin.flush()
                    try:
                        proc.wait(ASK_WAIT)
                    except subprocess.TimeoutExpired:
                        raise StillEnding(proc) from None
                else:
                    kill(proc)
                    proc.wait()
                break
            if waits.is_set() != waiting:
                waiting = not waiting
                on_wait(waiting)
            if waiting and w:
                w.saw(object())
            done = sampler.done
            if on_progress and done is not None and (done != last_done or time.monotonic() - last >= every):
                last = time.monotonic()
                last_done = done
                on_progress(done)
    finally:
        sampler.end()
        if guard:
            guard.end()
        if proc.stdin:
            with contextlib.suppress(OSError):
                proc.stdin.close()
    hearing.join()
    if waiting:  # a short copy ends before the next look
        on_wait(False)
    if proc.returncode and guard and guard.fired.is_set():
        raise Stalled(message(w.limit))
    return proc.returncode, "".join(err)
