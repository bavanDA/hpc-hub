"""The runs whose jobs this HPC Hub sent: while it is open it does the housekeeping on the clusters without the agent
(ops.tidy) every few minutes, so a job the agent fixed goes into their queues again and a copy another cluster has
leaves them. With HPC Hub closed the jobs there do it themselves as they end. Kept in turbo-runs.json, with no more than
the run's id and its clusters'."""

import json
import math
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ..core import applog
from ..core.config import CONFIG_DIR
from ..core.toml_file import write_atomic
from . import ops

FILE = CONFIG_DIR / "turbo-runs.json"
EVERY = 300.0  # seconds: the agent looks every 5 minutes too
KEPT = 60 * 24 * 3600  # seconds: a run nobody finished isn't visited for ever
_lock = threading.Lock()


def load(path: Path | None = None) -> dict[str, dict]:
    """Run id -> {"clusters": [ids still to visit], "created"}. Read run by run: one that can't be read (an older or
    newer HPC Hub, a hand edit) is left out, the others are kept; one without a time counts from now. A file not all
    of which could be read is kept as a copy first (<name>.bad), as the next save writes over it. 2026-12 (VA-rmw1):
    one run without "created" made the whole file read as {}, and the next add wrote only the new run."""
    p = path or FILE
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:  # quiet: none yet
        return {}
    except (OSError, ValueError) as e:
        _keep_aside(p, f"{type(e).__name__}: {e}")
        return {}
    if not isinstance(got, dict):
        _keep_aside(p, "not a list of runs")
        return {}
    out, bad = {}, []
    for k, v in got.items():
        clusters = v.get("clusters") if isinstance(v, dict) else None
        created = v.get("created", time.time()) if isinstance(v, dict) else None
        if not isinstance(clusters, list) or not all(isinstance(c, str) for c in clusters) \
                or isinstance(created, bool) or not isinstance(created, (int, float)) or not math.isfinite(created):
            bad.append(k)
            continue
        out[k] = {"clusters": list(clusters), "created": int(created)}
    if bad:
        _keep_aside(p, f"runs {', '.join(bad)} can't be read")
    return out


def _keep_aside(p: Path, why: str) -> None:
    from ..projects.store import keep_bad_copy
    try:
        kept = keep_bad_copy(p)
    except OSError as e:
        applog.note(f"Turbo: {p} couldn't be read ({why}), and no copy could be kept: {type(e).__name__}: {e}")
        return
    applog.note(f"Turbo: {p} couldn't be read in full ({why}): kept as {kept.name}")


def _save(runs: dict[str, dict], path: Path | None = None) -> None:
    write_atomic(path or FILE, json.dumps(runs, indent=1) + "\n")


def add(run: dict, sent: dict) -> None:
    """A run was submitted (sent: ops.submit's answer): its clusters without the agent are visited from now on. A run
    of an older HPC Hub has an agent on each."""
    clusters = [c["id"] for c in run["clusters"]
                if not c.get("agent") and c.get("jobs") is not False and c["id"] in sent]  # Jobs here off: none
    if clusters:
        with _lock:
            _save({**load(), run["id"]: {"clusters": clusters, "created": int(time.time())}})


def visit(sessions: dict) -> int:
    """One round on every connected cluster; how many are still to visit, connected or not."""
    for rid, run in load().items():
        for cid in run["clusters"]:
            s = sessions.get(cid)
            if s is None:
                continue
            try:
                state = ops.tidy(s, rid, cid)
            except Exception as e:  # noqa: BLE001 - this cluster didn't answer: the next round asks again
                applog.note(f"Turbo: run {rid} on {cid}: {type(e).__name__}: {e}")
                continue
            if state in ("done", "stopped"):
                with _lock:
                    now = load()
                    if rid in now:
                        now[rid]["clusters"] = [c for c in now[rid]["clusters"] if c != cid]
                        _save(now)
    with _lock:
        now = load()
        left = {k: v for k, v in now.items() if v["clusters"] and time.time() - v["created"] < KEPT}
        if left != now:
            _save(left)
    return sum(len(v["clusters"]) for v in left.values())


class Visits:
    """Goes round every EVERY seconds while there is a run to visit. start() again (a cluster connected, a run was
    submitted) goes round at once."""

    def __init__(self, sessions: Callable[[], dict], every: float = EVERY):
        self._sessions, self._every = sessions, every
        self._now, self._one = threading.Event(), threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._one:
            self._now.set()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True, name="turbo-visits")
                self._thread.start()

    def _run(self) -> None:
        while True:
            self._now.clear()
            left = 1
            try:
                left = visit(self._sessions())
            except Exception as e:  # noqa: BLE001 - one failed round: the next one tries again
                applog.note(f"Turbo: {type(e).__name__}: {e}")
            with self._one:
                if not left and not self._now.is_set():
                    self._thread = None
                    return
            self._now.wait(self._every)
