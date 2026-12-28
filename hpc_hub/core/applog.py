"""HPC Hub's own log file: what the backend writes to stderr (every error's traceback) and, if Python itself dies, its
last words (faulthandler), kept in <log_dir>/hpc-hub.log across runs. A bug report sends its end (report.py), so a
window that closed by itself still says why. 2026-12-06: the owner's window closed after 16 hours, and nothing
said why: after an update restart the app's output went nowhere (Linux), and on Windows and macOS it always does.

Each run starts with a line saying so, and ends with one saying how: closed (the window said bye first), or the
window went away without a word (it crashed or was killed; the backend then ends too). A start with no end before
it is a run whose backend itself died. The file stays small: past MAX it becomes hpc-hub.log.1 (the one before
goes) when HPC Hub starts. What goes in is what stderr gets: tracebacks and messages, never a password (those
never reach stderr)."""

import atexit
import faulthandler
import logging
import os
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path

from .paths import log_dir

NAME = "hpc-hub.log"
MAX = 1_000_000  # bytes, before it is moved to .1 at the next start
STARTED = "HPC Hub started"
ENDED = "HPC Hub closed"
DIED = "HPC Hub's window went away without closing (it crashed, or was killed)"

END_WAIT = 0.5  # seconds a log that hangs may hold up the end, three times (backend.rs kills after STOP_WAIT)

_file = None
_lock = threading.Lock()
_bye = False
_ended = False  # the last line is written: nothing more goes in the file


def path() -> Path:
    return log_dir() / NAME


def _stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class _Both:
    """stderr and the log file: what is written goes to both (the file never stops the stderr write)."""

    def __init__(self, first, second):
        self._first, self._second = first, second

    def write(self, s: str) -> int:
        n = self._first.write(s) if self._first else len(s)
        with _lock:
            if _ended:  # a writer kept from before the end (a logging handler, a thread) says no more in the file
                return n
            try:
                self._second.write(s)
                self._second.flush()
            except (OSError, ValueError):  # quiet: the log file can't take it (full disk); stderr had it
                pass
        return n

    def flush(self) -> None:
        if self._first:
            self._first.flush()

    def __getattr__(self, name):
        return getattr(self._first, name)


def start(version: str = "") -> Path | None:
    """From the backend's start: stderr goes to the file as well, and so do Python's last words if it dies. None if
    the file can't be written (a full disk): HPC Hub runs on without it."""
    global _file
    if _file is not None:
        return path()
    _nets()  # first: with no log file they still say it on stderr
    try:
        p = path()  # 2026-12-06: inside the try, as a cache folder that can't be made (a file in its place, a
        # read-only home) raised here and the backend never started
        if p.is_file() and p.stat().st_size > MAX:
            os.replace(p, p.with_name(NAME + ".1"))
        _file = open(p, "a", encoding="utf-8", errors="replace")  # noqa: SIM115 - open while HPC Hub runs
        if os.name != "nt":
            os.chmod(p, 0o600)
        _file.write(f"\n{_stamp()} {STARTED} {version} (pid {os.getpid()}, {sys.platform})\n")
        _file.flush()
    except OSError as e:
        _file = None
        note(f"HPC Hub's log file can't be written, so this run keeps no log: {e}")
        return None
    sys.stderr = _Both(sys.stderr, _file)
    try:
        faulthandler.enable(file=_file, all_threads=True)
    except (OSError, ValueError, RuntimeError):  # quiet: no last words then; the log itself still works
        pass
    atexit.register(_closed)
    return p


def note(line: str, at: str = "") -> None:
    """A line for HPC Hub's own log, when no cluster's log is at hand: stderr, which start() also sends to
    hpc-hub.log. 2026-12-06: a connection that failed without a word anywhere couldn't be looked into. at: when it
    was said (_stamp), if not now."""
    try:
        sys.stderr.write(f"{at or _stamp()} {line}\n")
        sys.stderr.flush()
    except (AttributeError, OSError, ValueError):  # quiet: no stderr at all (a windowed program): nowhere to say it
        pass


LATER_MAX = 1000  # lines that wait for their writer; with a log that hangs, the ones after them are only counted
LATER_LINE = 10_000  # characters of one of them
_later = threading.Condition()  # held for a moment only, never while something is written
_waiting: deque[tuple[str, str, int]] = deque()  # when, the line, how many were left out just before it
_left_out = 0  # since the last one that found room
_writer: threading.Thread | None = None
_writing = False


def later(line: str) -> None:
    """note(), for who must never wait: a stderr nobody reads (a paused terminal) or a log file on a disk that hangs
    keeps note() for as long. A thread of its own writes these lines, in their order."""
    global _writer, _left_out
    with _later:
        if len(_waiting) >= LATER_MAX:
            _left_out += 1
            return
        _waiting.append((_stamp(), line[:LATER_LINE], _left_out))
        _left_out = 0
        if _writer is None:
            _writer = threading.Thread(target=_write_later, daemon=True, name="log")
            _writer.start()
        _later.notify_all()


def _write_later() -> None:
    global _writing, _left_out
    while True:
        with _later:
            _writing = False
            _later.notify_all()
            _later.wait_for(lambda: _waiting or _left_out)
            if _waiting:
                at, line, left = _waiting.popleft()
            else:  # nothing came after the ones left out
                at, line, left, _left_out = "", "", _left_out, 0
            _writing = True
        if left:
            _say(f"{left} lines are left out here: the log couldn't be written for a while")
        if at:
            _say(line, at)


def written(seconds: float) -> bool:
    """Waits until what later() took is written, at most these seconds. Whether it is."""
    with _later:
        return _later.wait_for(lambda: not (_waiting or _left_out or _writing), max(0.0, seconds))


def _say(text: str, at: str = "") -> None:
    """For the safety nets: like note(), and never raises, whatever is wrong (a net that fails must not take the
    process down with the error it was reporting)."""
    try:
        note(text.rstrip("\n"), *([at] if at else []))
    except Exception:  # noqa: BLE001  # quiet: nowhere left to write it, and the nets must never raise
        pass


def _trace(exc_type, exc, tb) -> str:
    try:
        return "".join(traceback.format_exception(exc_type, exc, tb))
    except Exception:  # noqa: BLE001 - an exception whose str() itself fails: say what it was at least
        return f"{getattr(exc_type, '__name__', exc_type)} (its traceback couldn't be formatted)\n"


def _thread_died(args) -> None:
    """threading.excepthook: a background thread's uncaught error. 2026-12-06: a thread that died (health checks,
    a reconnect) left at most an undated traceback, and none where stderr went nowhere."""
    if args.exc_type is SystemExit:  # a thread may end itself that way, as the default hook also says nothing
        return
    name = args.thread.name if args.thread is not None else "?"
    _say(f"A background thread ({name}) died on an error it didn't catch:\n"
         + _trace(args.exc_type, args.exc_value, args.exc_traceback))


def _main_died(exc_type, exc, tb) -> None:
    """sys.excepthook: the main thread's last error, just before the backend ends."""
    if issubclass(exc_type, KeyboardInterrupt):
        _say("HPC Hub's backend was interrupted (Ctrl+C)")
        return
    _say("HPC Hub's backend stops on an error it didn't catch:\n" + _trace(exc_type, exc, tb))


def _unraisable(u) -> None:
    """sys.unraisablehook: an error Python can't raise anywhere (in __del__, a finalizer, a closing generator)."""
    try:
        what = f" in {u.object!r}" if u.object is not None else ""
    except Exception:  # noqa: BLE001 - its repr fails as well: the error is what matters
        what = ""
    _say(f"{u.err_msg or 'An error was ignored'}{what[:200]}:\n" + _trace(u.exc_type, u.exc_value, u.exc_traceback))


def _nets() -> None:
    """The process-wide safety nets: no error leaves the backend without a line in the log."""
    threading.excepthook = _thread_died
    sys.excepthook = _main_died
    sys.unraisablehook = _unraisable


def _loop_error(loop, context: dict) -> None:
    """An asyncio loop's errors: "Task exception was never retrieved", a callback that raised. Only names, never
    the context's reprs, as a callback's arguments can hold what must not be logged (a password sent)."""
    try:
        line = f"asyncio: {context.get('message') or 'an error in the loop'}"
        task = context.get("task") or context.get("future")
        if task is not None:
            coro = getattr(task, "get_coro", lambda: None)()
            line += f" ({getattr(coro, '__qualname__', type(task).__name__)})"
        exc = context.get("exception")
        if exc is not None:
            line += ":\n" + _trace(type(exc), exc, exc.__traceback__)
        _say(line)
    except Exception:  # noqa: BLE001  # quiet: a broken context; the loop must run on
        pass


def watch_loop(loop):
    """An asyncio loop's errors go to the log (a task that failed with no one awaiting it said nothing). Call it on
    each loop HPC Hub makes, before it runs: core/ssh_async.py's. Gives the loop back."""
    loop.set_exception_handler(_loop_error)
    return loop


def bye() -> None:
    """The window said it is closing (app.bye): its end is a close, not a crash."""
    global _bye
    _bye = True


def _closed() -> None:
    """The last line of the run: what still runs as Python ends (a thread that read the keyring) says no more in the
    file, so a close stays a close (2026-12-13 CI: a keyring error came after "HPC Hub closed", twice: the second
    time through a writer kept from before, which sys.stderr alone didn't stop)."""
    global _ended
    if not _lock.acquire(timeout=END_WAIT):  # a write to the file hangs: this one would too
        return
    try:
        try:
            if _file:
                _file.write(f"{_stamp()} {ENDED if _bye else DIED}\n")
                _file.flush()
        except (OSError, ValueError):  # quiet: the log can't be written at the very end; nothing left to tell
            pass
        _ended = True
        if isinstance(sys.stderr, _Both):
            sys.stderr = sys.stderr._first
    finally:
        _lock.release()


def flush() -> bool:
    """stderr's last words before the process ends, unless nobody takes them. Whether the log took all it got."""
    def out() -> None:
        try:
            with _lock:  # a write to the file that hangs holds it
                pass
            sys.stderr.flush()
        except (AttributeError, OSError, ValueError):  # quiet: no stderr, or it is closed
            pass
    last = threading.Thread(target=out, daemon=True, name="log-end")
    last.start()
    last.join(END_WAIT)
    return not last.is_alive()


def let_go_if_stuck() -> None:
    """Before the steps Python runs as it ends: with a log that takes nothing, the first of them to write or flush
    (logging's own does) would wait for good, and the ones after it (a VPN's tunnels) never ran. They go without."""
    if written(0) and flush():
        return
    logging.disable()
    atexit.unregister(logging.shutdown)
    sys.stderr = sys.stdout = None  # print() and note() then say nothing


WINDOW = "window.log"  # the window's own (app/src-tauri/src/applog.rs): its panics, and its output after an update


def tail(lines: int, name: str = NAME) -> list[str]:
    """The last lines of a log in the log folder (this one, or WINDOW), the file before included when it has fewer."""
    p = log_dir() / name
    out: list[str] = []
    for f in (p, p.with_name(name + ".1")):
        try:
            got = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:  # quiet: no such log (yet), or unreadable: the other one may have lines
            continue
        out = got + out
        if len(out) >= lines:
            break
    return out[-lines:]
