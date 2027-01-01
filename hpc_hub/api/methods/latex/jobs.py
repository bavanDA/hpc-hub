import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from ....core.text import message, t
from ....latex.sync.record import where
from ...hub import hub

WAIT = {"switch": lambda: t("backend.latex.jobs.waitSwitch"), "push": lambda: t("backend.latex.jobs.waitPush"),
        "pull": lambda: t("backend.latex.jobs.waitUpdate")}  # a pull is an update in the app

_lock = threading.Lock()
_busy: dict[tuple[str, str], str] = {}  # (cluster, the paper's top folder) -> the job running there
_ids: dict[tuple[str, str], str] = {}  # that job's id, when it sends events
_tops: dict[tuple[str, str], str] = {}


def _key(cluster: str, folder: str) -> tuple[str, str]:
    """One paper is one key, also when another window has a folder inside it open."""
    folder = folder.rstrip("/")
    if (cluster, folder) not in _tops:
        try:
            _tops[cluster, folder] = where(hub().connected(cluster).ssh, folder)[0]
        except Exception:  # noqa: BLE001 (quiet: the job itself says what is wrong with the folder)
            return cluster, folder
    return cluster, _tops[cluster, folder]


def _take(key: tuple[str, str], kind: str) -> None:
    with _lock:
        if key in _busy:
            busy = _busy[key]
            raise RuntimeError(WAIT[busy]() if busy in WAIT else t("backend.latex.jobs.waitFor", what=busy))
        _busy[key] = kind


def running(cluster: str, folder: str) -> str:
    """The id of the job that runs in this paper now (another window's, or from before this one opened), or ""."""
    key = _key(cluster, folder)
    with _lock:
        return _ids.get(key, "")


@contextmanager
def alone(kind: str, cluster: str, folder: str) -> Iterator[None]:
    """For a call that must not run beside a job of the same paper (another window's)."""
    key = _key(cluster, folder)
    _take(key, kind)
    try:
        yield
    finally:
        with _lock:
            _busy.pop(key, None)


def run(kind: str, cluster: str, folder: str, work: Callable[[Callable[[str], None]], dict]) -> dict:
    """work(step) on a thread, one job per paper at a time; each step and the end go out as `latex-git` events."""
    key = _key(cluster, folder)
    _take(key, kind)
    jid, h = secrets.token_hex(6), hub()
    with _lock:
        _ids[key] = jid
    steps: list[dict] = []
    clock = [time.monotonic()]

    def emit(**extra):
        h.emit("latex-git", {"id": jid, "cluster": cluster, "folder": folder, "kind": kind, "steps": steps,
                             "done": False, **extra})

    def finish_step():
        if steps:
            steps[-1].update(done=True, seconds=round(time.monotonic() - clock[0], 1))
        clock[0] = time.monotonic()

    def step(label: str):
        finish_step()
        # key: which step it is, for the app to know it in any language ("" for a label with no key)
        steps.append({"label": label, "key": getattr(label, "key", ""), "seconds": 0, "done": False})
        emit()

    def go():
        try:
            result = work(step)
            finish_step()
            emit(done=True, ok=True, result=result)
        except Exception as e:  # noqa: BLE001 (it goes to the app as the job's end)
            # error_kind and details: what kind of failure, for the app to act on (github-auth: sign in with gh)
            kind, details = getattr(e, "kind", ""), getattr(e, "details", None)
            emit(done=True, ok=False, error=message(e), error_kind=kind if isinstance(kind, str)
                 else "", details=details if isinstance(details, dict) else None)
        finally:
            with _lock:
                _ids.pop(key, None)
                _busy.pop(key, None)
    threading.Thread(target=go, daemon=True, name=f"git-{kind}-{jid}").start()
    return {"id": jid}
