"""A shell kept open on a cluster, so quick commands skip your .bashrc (about 0.7 s each on Wulver), several at once."""

import os
import selectors
import shlex
import subprocess
import threading
import time
import traceback
import uuid

from . import applog
from .paths import no_window
from .remote_shell import TOOLS

SLOTS = 4  # commands one shell runs at once on the login node, which allows little CPU; more wait their turn
NODE_SLOTS = 16  # the same on a compute node: most of these wait on the disk or Slurm, not the CPU
START = (TOOLS + '; T=$(mktemp -d /dev/shm/hpchub.XXXXXX 2>/dev/null || mktemp -d); trap \'rm -rf "$T"\' EXIT; '
         # held still, it and all it started, before any of them ends: with the one it waited for gone, it went on to
         # its next step. Looks again until nothing is new, 20 times at most: root's programs (sudo) can't be held,
         # and start others. One that ignores TERM goes on, as ever
         'stop() { hh_t=$1 hh_i=0; kill -STOP "$1" 2>/dev/null; '
         'while hh_n=; [ $((hh_i+=1)) -le 20 ] && hh_n=$(ps -A -o pid= -o ppid= 2>/dev/null | '
         'awk -v p="$1" -v t="$hh_t" \'{ kid[$2] = kid[$2] " " $1 } '
         'END { n = split(t, a, " "); for (i = 1; i <= n; i++) old[a[i]]; m = 1; go[1] = p; seen[p]; '
         'for (i = 1; i <= m; i++) { k = split(kid[go[i]], b, " "); for (j = 1; j <= k; j++) { '
         'if (b[j] in seen) continue; seen[b[j]]; go[++m] = b[j]; if (!(b[j] in old)) printf " %s", b[j] } } }\' '
         '2>/dev/null); [ -n "$hh_n" ]; do '
         'kill -STOP $hh_n 2>/dev/null; hh_t="$hh_t$hh_n"; done; '
         'kill $hh_t 2>/dev/null; kill -CONT $hh_t 2>/dev/null; }; '
         # when a program started, in $hh_b ("" without /proc, and in Git for Windows' bash, which has a /proc of its
         # own and ends at this read), with the shell's own words: no program runs for it
         'hh_began() { hh_b=; case ${OSTYPE-} in msys*|cygwin*) return 0;; esac; '
         '[ -r "/proc/$1/stat" ] || return 0; { read -r hh_b <"/proc/$1/stat"; } 2>/dev/null; '
         'hh_b=${hh_b##*) }; set -- $hh_b; hh_b=${20-}; }; '
         'echo "$1"\n')


class FastShellError(Exception):
    def __init__(self, message: str, sent: bool = False):
        super().__init__(message)
        self.sent = sent  # True: the command may have run, so it must not be run again


def wrap(command: str, token: str) -> str:
    """Shell text for one command: run it in the background with its own files, then print 'token rc out_bytes
    err_bytes' and both outputs. Only the command itself can be stopped, never the printing, and the lock (mkdir is
    atomic) keeps results whole. Once the shell itself is gone ($$, with its folder) no one reads the result, so the
    folder goes (a killed shell runs no trap) and the wait ends: it went on for ever, one busy loop for each command
    that a dropped connection cut off (2026-12-21: 53 of them filled the job's two CPUs). The command goes in quoted,
    for eval: one with an open quote or here-document fails by itself, where as shell text it took in every command
    after it. Sizes by wc -c, which every system has: macOS's stat has no -c, and every output came back empty.
    Its number and start are kept (.p) for stop_line only until it was waited for: then the number can be another's."""
    o, e, p = f'"$T/{token}.o"', f'"$T/{token}.e"', f'"$T/{token}.p"'
    return (f"{{ ( eval {shlex.quote(command)} ) >{o} 2>{e} </dev/null & c=$!; hh_began $c; echo $c $hh_b >{p}; "
            f"wait $c; rc=$?; : >{p}; "
            f'while :; do [ -d "$T" ] && kill -0 $$ 2>/dev/null || {{ rm -rf "$T"; exit; }}; '
            'mkdir "$T/l" 2>/dev/null && break; sleep 0.01; done; '
            f"printf '%s %d %d %d\\n' {token} \"$rc\" $(($(wc -c <{o}))) $(($(wc -c <{e}))); "
            f'cat {o} {e}; rm -f {o} {e} {p}; rmdir "$T/l"; }} &\n')


def stop_line(token: str) -> str:
    """Stop that command, while it is still the one .p names. Not cut off half way: programs would stay held still."""
    return (f'[ -s "$T/{token}.p" ] && ( trap "" HUP INT TERM; read -r c b <"$T/{token}.p"; hh_began "$c"; '
            '[ -n "$c" ] && [ "$hh_b" = "$b" ] && stop "$c" )\n')


class _Waiter:
    def __init__(self):
        self.done = threading.Event()
        self.result: subprocess.CompletedProcess | None = None
        self.error = ""


class FastShell:
    def __init__(self, argv: list[str], timeout: float = 20, launcher: str = "exec bash --norc --noprofile",
                 slots: int = SLOTS):
        """launcher starts the shell; e.g. "exec srun --jobid=1 --overlap bash --norc --noprofile" for a node."""
        ready = f"HPCHUB_READY_{uuid.uuid4().hex}"
        script = f"{launcher} -s {ready}"  # stdin is the script; $1 is the ready word
        try:
            self.proc = subprocess.Popen([*argv, script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, **no_window())
        except OSError as e:  # no ssh to start: callers expect FastShellError, and fall back to another way
            raise FastShellError(f"fast shell did not start ({type(e).__name__}: {e})") from e
        self.sel = selectors.DefaultSelector()
        self.sel.register(self.proc.stdout, selectors.EVENT_READ)
        self.buf = bytearray()
        self.slots = slots
        self._reading = False
        self._dead = False
        self._lock = threading.Lock()  # stdin and the table of commands waiting for a result
        self._waiting: dict[bytes, _Waiter] = {}
        self._free = threading.Semaphore(self.slots)
        try:
            self._send(START)
            self._line_with(ready.encode(), time.monotonic() + timeout)
        except (FastShellError, OSError) as e:
            self.close()
            # why it didn't, for the log: no answer in time, or the shell ended (ssh or srun refused it)
            why = f"no answer in {timeout:g} s" if isinstance(e, TimeoutError) else f"{type(e).__name__}: {e}"
            raise FastShellError(f"fast shell did not start ({why})") from e
        self._reading = True
        threading.Thread(target=self._read_results, daemon=True).start()

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None and not self._dead

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            applog.note(f"ssh: a kept shell (pid {self.proc.pid}) didn't end 5 s after it was killed")
        self._give_up("shell closed")
        if not self._reading:  # otherwise the reader sees the end and closes it
            self.sel.close()

    def _give_up(self, error: str) -> None:
        with self._lock:
            self._dead = True
            waiting, self._waiting = self._waiting, {}
        for waiter in waiting.values():
            waiter.error = error
            waiter.done.set()

    def _send(self, text: str) -> None:
        self.proc.stdin.write(text.encode())
        self.proc.stdin.flush()

    def _fill(self, deadline: float | None) -> None:
        left = None if deadline is None else deadline - time.monotonic()
        if (left is not None and left <= 0) or not self.sel.select(left):
            raise TimeoutError
        chunk = os.read(self.proc.stdout.fileno(), 65536)
        if not chunk:
            raise FastShellError("shell closed")
        self.buf.extend(chunk)

    def _line_with(self, word: bytes, deadline: float | None) -> bytes:
        pos = 0
        while True:
            nl = self.buf.find(b"\n", pos)
            while nl != -1:
                line = bytes(self.buf[pos:nl])
                pos = nl + 1
                if word in line:
                    del self.buf[:pos]
                    return line
                nl = self.buf.find(b"\n", pos)
            self._fill(deadline)

    def _take(self, n: int, deadline: float | None) -> bytes:
        while len(self.buf) < n:
            self._fill(deadline)
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def _read_results(self) -> None:
        """Hands each result to the command waiting for it; one given up on is dropped."""
        error = "shell closed"
        try:
            while True:
                head = self._line_with(b"HPCHUB_", None).split()
                rc, n_out, n_err = int(head[1]), int(head[2]), int(head[3])
                out, err = self._take(n_out, None), self._take(n_err, None)
                with self._lock:
                    waiter = self._waiting.pop(head[0], None)
                if waiter:
                    waiter.result = subprocess.CompletedProcess(
                        "", rc, out.decode(errors="replace"), err.decode(errors="replace"))
                    waiter.done.set()
        except (OSError, ValueError, IndexError, FastShellError) as e:
            error = str(e) or error
        except Exception as e:  # noqa: BLE001 - unforeseen: say it, and free the commands waiting (they would hang)
            applog.note(f"ssh: a kept shell's reader broke: {type(e).__name__}: {e}\n{traceback.format_exc()}")
            error = f"{type(e).__name__}: {e}"
        self._give_up(error)
        self.close()
        self.sel.close()

    def run(self, command: str, timeout: float = 60) -> subprocess.CompletedProcess:
        deadline = time.monotonic() + timeout
        if not self._free.acquire(timeout=timeout):
            raise subprocess.TimeoutExpired(command, timeout)
        try:
            return self._run(command, timeout, deadline)
        finally:
            self._free.release()

    def _run(self, command: str, timeout: float, deadline: float) -> subprocess.CompletedProcess:
        token = f"HPCHUB_{uuid.uuid4().hex}"
        waiter = _Waiter()
        with self._lock:
            if self._dead:
                raise FastShellError("shell closed")
            self._waiting[token.encode()] = waiter
            try:
                self._send(wrap(command, token))
            except OSError as e:
                del self._waiting[token.encode()]
                raise FastShellError(str(e))
        if not waiter.done.wait(max(0.0, deadline - time.monotonic())):
            with self._lock:
                self._waiting.pop(token.encode(), None)
                try:
                    self._send(stop_line(token))
                except OSError:  # quiet: the shell is gone, and the command with it
                    pass
            raise subprocess.TimeoutExpired(command, timeout)
        if waiter.result is None:
            raise FastShellError(waiter.error, sent=True)
        waiter.result.args = command
        return waiter.result
