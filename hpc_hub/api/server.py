"""JSON-RPC 2.0 over stdin/stdout, one JSON message per line: how the Tauri UI talks to the Python logic.

Requests run on worker threads, so a slow cluster never blocks the others. Calls that can wait a long time (for
you to answer a sign-in question, for a node, for a big job on the cluster) run on workers of their own, so quick
calls always find one free. Events (session state, logs, progress) go out as notifications:
{"jsonrpc": "2.0", "method": "event", "params": {"name": ..., "data": ...}}.
stdout carries only protocol messages; anything printed goes to stderr.
"""

import errno
import functools
import io
import itertools
import json
import math
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from ..core import applog, text
from . import recent

METHODS: dict[str, Callable] = {}
SLOW: set[str] = set()  # methods that may wait minutes: they get the slow pool


NOW: set[str] = set()  # methods that run as their line is read, on no pool


def method(name: str, slow: bool = False, slurm: bool = False, now: bool = False):
    """Register a function the UI may call by name, with keyword params. slow: it may wait a long time (a question
    to you, a node from the queue, a long command), so it runs on the slow pool and never holds a quick call up.
    now: it runs before the next line is read, so it must never wait: what the window says just before it closes
    (its bye, a line for the log), which behind 16 waiting calls or on a busy computer wasn't done in CLOSE_WAIT.
    slurm: only a cluster with Slurm has it (jobs, usage, backup...): on a server without Slurm it raises
    backend.servers.noSlurm before it runs (hub.needs_slurm); its first parameter is the cluster."""
    def add(fn):
        run = fn
        if slurm:
            @functools.wraps(fn)
            def run(*args, **kwargs):
                from .hub import needs_slurm
                needs_slurm(kwargs["cluster"] if "cluster" in kwargs else args[0] if args else "")
                return fn(*args, **kwargs)
        METHODS[name] = run
        if slow:
            SLOW.add(name)
        else:
            SLOW.discard(name)
        (NOW.add if now else NOW.discard)(name)
        return run
    return add


CLOSE_WAIT = 2.0  # seconds what still runs gets after the window closed
PART = 64 * 1024  # characters: a longer message goes out in parts (app/src/rpcParts.ts puts it back together)


def server_input():
    """The window's requests on a handle of the backend's own, and stdin (fd 0) on the null device, so no program
    started here can share the window's pipe. 2026-12-08: an ssh that inherited it made it non-blocking while it
    ran; reading it then found it empty, which Python takes as its end, and the backend quit with the window
    still open ("HPC Hub stopped working in the background")."""
    enc, errors = sys.stdin.encoding or "utf-8", sys.stdin.errors or "strict"
    own = os.dup(0)  # not inherited by programs started later (Python's default)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    return open(own, "r", encoding=enc, errors=errors, newline=None)


def server_output():
    """The window's answers on a stream of their own, apart from sys.stdout, which python -m hpc_hub.api then points
    at the log: what is printed or logged can't reach the window, and an answer (it may hold what you typed or a
    file's text) can't reach the log. detach: the old sys.stdout lets go of the pipe, else it would close it for the
    answers too, once nothing holds it any more."""
    enc, errors = sys.stdout.encoding, sys.stdout.errors
    sys.stdout.flush()
    return io.TextIOWrapper(sys.stdout.detach(), encoding=enc, errors=errors, newline="\n")


def _key(k):
    """A dict key as JSON.stringify writes it: NaN and Infinity as the words (json.dumps refuses them as keys too)."""
    if isinstance(k, float) and not math.isfinite(k):
        return "NaN" if k != k else ("Infinity" if k > 0 else "-Infinity")
    return k


def _finite(o):
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {_key(k): _finite(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_finite(v) for v in o]
    return o


def _dumps(message: dict) -> str:
    """JSON that JSON.parse in the window takes: it refuses NaN and Infinity, so they go as null, as JSON.stringify
    writes them (Python's json writes them as they are, and the call never got its answer)."""
    try:
        return json.dumps(message, separators=(",", ":"), default=str, allow_nan=False)
    except ValueError:  # quiet: NaN or Infinity in it (or a loop, which _finite can't end either: _call says so)
        return json.dumps(_finite(message), separators=(",", ":"), default=str, allow_nan=False)


def _known(name) -> str:
    """The method's name for the log: as it is registered, never a word of the window's line."""
    return next((m for m in list(METHODS) if m == name), "an unknown method")


def _closed(e: Exception) -> bool:
    """Is the pipe to the window closed? Windows says "Invalid argument" for that, unless it closes just then."""
    return isinstance(e, BrokenPipeError) or (sys.platform == "win32" and isinstance(e, OSError)
                                              and e.errno == errno.EINVAL)


class Server:
    def __init__(self, out, workers: int = 16, slow_workers: int = 16):
        self.out = out  # to the window only (server_output), never what the log gets
        self.lock = threading.Lock()
        self.parts = itertools.count(1)
        self.on_close: list = []  # run when the window is gone (stdin ended)
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="rpc")
        self.slow_pool = ThreadPoolExecutor(max_workers=slow_workers, thread_name_prefix="rpc-slow")

    def send(self, message: dict) -> None:
        """One message as one line. A long one (a PDF, a file, a terminal's history) goes as parts, the lock let go
        between them: what other threads send meanwhile (a terminal's output, small answers) goes out in between,
        instead of waiting for all of it (one pipe carries everything to the window)."""
        line = _dumps(text.wire(message))  # a Text: key and values
        if len(line) <= PART:
            with self.lock:
                self.out.write(line + "\n")
                self.out.flush()
            return
        n, count = next(self.parts), -(-len(line) // PART)
        for i in range(count):
            part = json.dumps({"jsonrpc": "2.0", "method": "part",
                               "params": {"n": n, "i": i, "of": count, "s": line[i * PART:(i + 1) * PART]}},
                              separators=(",", ":"))
            with self.lock:
                self.out.write(part + "\n")
                self.out.flush()

    def emit(self, name: str, data=None) -> None:
        self.send({"jsonrpc": "2.0", "method": "event", "params": {"name": name, "data": data}})

    def handle(self, line: str) -> None:
        """One line from the window. Nothing here may wait, on the log neither: the window's next write would, too."""
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError) as e:  # never the line itself in the log: it may hold a password
            # RecursionError: nested deeper than Python's limit; it ended serve(), and the window got no answers
            applog.later(f"rpc: a line from the window ({len(line)} characters) isn't JSON: {e}")
            self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return
        if not isinstance(msg, dict) or "method" not in msg:
            self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}})
            return
        name = msg["method"] if isinstance(msg["method"], str) else ""
        if name in NOW:
            self._call(msg, applog.later)
            return
        (self.slow_pool if name in SLOW else self.pool).submit(self._call, msg)

    def _call(self, msg: dict, say: Callable[[str], object] | None = None) -> None:
        """say: where an error goes, instead of stderr."""
        say = say or sys.stderr.write
        rid, name, params = msg.get("id"), msg["method"], msg.get("params") or {}
        fn = METHODS.get(name)
        if fn is None:
            reply = {"error": {"code": -32601, "message": f"No method {name}"}}
        else:
            try:
                reply = {"result": fn(**params) if isinstance(params, dict) else fn(*params)}
            except Exception as e:  # noqa: BLE001 - every failure goes back to the UI
                trace = traceback.format_exc()
                say(trace)
                message = text.message(e)  # a Text keeps its key, so the app can say it in its language
                # ref: the UI keeps it with the error it shows, so a bug report can send this traceback
                ref = recent.note(name, str(message), trace)
                data = {"ref": ref}
                if isinstance(getattr(e, "kind", None), str):  # what kind of failure, for the UI to act on
                    data["kind"] = e.kind
                if isinstance(getattr(e, "details", None), dict):  # more about it, for the UI (JSON values only)
                    data["details"] = e.details
                reply = {"error": {"code": -32000, "message": message, "data": data}}
        if rid is not None:  # no id: a notification, no answer wanted
            try:
                self.send({"jsonrpc": "2.0", "id": rid, **reply})
            except Exception as e:  # noqa: BLE001 - 2026-12-06: on a pool's thread this went nowhere, the UI waited
                if _closed(e):  # nobody waits for the answer any more, which is no fault
                    say(f"rpc: the window no longer reads: no answer to {_known(name)}\n")
                    return
                say(f"rpc: the answer to {_known(name)} couldn't be sent:\n{traceback.format_exc()}")
                try:  # an answer that can't be put in JSON: the UI gets an error instead of waiting for good
                    self.send({"jsonrpc": "2.0", "id": rid,
                               "error": {"code": -32603, "message": text.t("backend.app.answerNotSent", error=str(e))}})
                except Exception:  # noqa: BLE001 # quiet: the window is gone (its pipe closed); said just above
                    pass

    def serve(self, stream=None) -> None:
        for line in stream or sys.stdin:
            if line.strip():
                self.handle(line)
        # the window closed (stdin ended): let the next HPC Hub take over now, and give what still runs a moment.
        # The window kills only the launcher of a frozen backend (backend.rs STOP_WAIT, longer than CLOSE_WAIT), so
        # waiting for every call here kept the lock, and a new window said "already open" (2026-12-01)
        for fn in self.on_close:
            fn()
        done = threading.Thread(target=lambda: (self.pool.shutdown(wait=True), self.slow_pool.shutdown(wait=True)),
                                daemon=True)
        end = time.monotonic() + CLOSE_WAIT
        done.start()
        applog.written(CLOSE_WAIT)  # the window's last lines
        done.join(max(0.0, end - time.monotonic()))
