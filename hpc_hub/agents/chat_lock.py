"""One at a time into a tab: what HPC Hub types there (a message, an answer, a switch of the mode) is several keys and
looks, and two of them at once mixed their words in the agent's box. Holds for this app only: you in the terminal, or
HPC Hub on another computer, can still type in between; the looks at the screen are for that."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from ..core.text import t

WAIT = 10  # seconds for what is being typed there to end; nothing is ever held while waiting for you

_locks: dict[tuple[str, str, str], threading.RLock] = {}
_guard = threading.Lock()


@contextmanager
def typing(cluster: str, node: str, session: str) -> Iterator[None]:
    with _guard:
        lock = _locks.setdefault((cluster, node, session), threading.RLock())
    if not lock.acquire(timeout=WAIT):
        raise RuntimeError(t("backend.chat.stillTyping"))
    try:
        yield
    finally:
        lock.release()
