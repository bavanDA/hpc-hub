"""The API key that stays on this computer, and the links to the nodes whose agents use it (key_proxy.py, key_relay.py).
One link for each node, kept up while a tab there has a pass: a dropped connection comes back and the agent goes on.
Passes are in memory only. Disconnect, Stop, a tab that ends and HPC Hub's own end take them back."""

import re
import secrets
import socket
import threading
import time
from collections.abc import Callable

from ..core import applog, credentials
from ..core.ssh import SshError
from ..core.text import t
from . import key_proxy, key_relay

KEY = ("anthropic", "agent-key")
SHAPE = re.compile(r"sk-ant-[A-Za-z0-9_-]{20,400}")
RUN = "link-" + secrets.token_hex(6)  # this HPC Hub's name for its socket file: another computer's has its own
FIRST_WAIT = 25.0  # seconds for a link to answer
TRY_AGAIN = (2, 5, 10, 15)  # seconds between tries while a link is down

Login = Callable[[], object | None]  # the cluster's SSH login now, None while it isn't connected


def saved() -> str:
    """The key, or "" when none is saved."""
    login = credentials.load(*KEY)
    return login.password if login else ""


def save(key: str) -> None:
    """Into this computer's keyring, and nowhere else: with no keyring it isn't saved."""
    key = key.strip()
    if not SHAPE.fullmatch(key):
        raise ValueError(t("backend.agentKey.badKey"))
    if credentials.keyring_missing():
        raise RuntimeError(t("backend.agentKey.noKeyring"))
    credentials.save(*KEY, credentials.Login("api-key", key))


class Links:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.passes: dict[tuple[str, str], key_proxy.Pass] = {}  # by cluster and tab
        self._links: dict[tuple[str, str], Link] = {}  # by cluster and node

    def add(self, p: key_proxy.Pass) -> None:
        with self._lock:
            old, self.passes[p.cluster, p.tab] = self.passes.get((p.cluster, p.tab)), p
        if old:
            self._said_over(old)

    def live(self, cluster: str = "", node: str | None = None) -> list[key_proxy.Pass]:
        with self._lock:
            return [p for p in self.passes.values() if p.over in ("", "money") and (not cluster or p.cluster == cluster)
                    and (node is None or p.node == node)]

    def find(self, cluster: str, node: str, token: str) -> key_proxy.Pass | None:
        """The pass with this token, if it is for a tab on that node."""
        with self._lock:
            here = [p for p in self.passes.values() if (p.cluster, p.node) == (cluster, node)]
        return next((p for p in here if key_proxy.same(token, p.token)), None)

    def open(self, cluster: str, node: str, login: Login) -> None:
        """A link to the node that answers, or RuntimeError that says why not."""
        with self._lock:
            link = self._links.get((cluster, node))
            if link is None or link.ended:
                link = self._links[cluster, node] = Link(self, cluster, node, login)
                link.start()
        if not link.up.wait(FIRST_WAIT):
            raise RuntimeError(t("backend.agentKey.noLink", why=link.why or t("backend.agentKey.noAnswerThere")))

    def stop(self, cluster: str = "", tab: str = "") -> int:
        """Takes back the passes of a tab, of a cluster, or all. How many there were."""
        with self._lock:
            gone = [k for k in self.passes if (not cluster or k[0] == cluster) and (not tab or k[1] == tab)]
            passes = [self.passes.pop(k) for k in gone]
            links = [link for link in self._links.values() if not cluster or link.cluster == cluster]
        for p in passes:
            self._said_over(p)
        for link in links:
            link.look()
        return len(passes)

    @staticmethod
    def _said_over(p: key_proxy.Pass) -> None:
        p.stopped = True
        applog.note(f"agent key: {p.tab} on {p.cluster} ended: {p.requests} requests, about ${p.spent:.2f}")


class Link(threading.Thread):
    """Keeps one node's stream open while a tab there has a pass."""

    def __init__(self, links: Links, cluster: str, node: str, login: Login):
        super().__init__(daemon=True, name=f"agent-key-link-{cluster}")
        self.links, self.cluster, self.node, self.login = links, cluster, node, login
        self.up = threading.Event()
        self.why = ""
        self.ended = False
        self._mux: key_relay.Mux | None = None
        self._wake = threading.Event()
        self._until = time.monotonic() + FIRST_WAIT + 15  # its first tab's pass comes only once it answers

    def needed(self) -> bool:
        return time.monotonic() < self._until or bool(self.links.live(self.cluster, self.node))

    def look(self) -> None:
        """Ends the stream now if no tab needs it."""
        if not self.links.live(self.cluster, self.node):
            self._until = 0.0
            self._wake.set()
            if mux := self._mux:
                mux.close()

    def run(self) -> None:
        tries = 0
        while True:
            self._wake.clear()
            with self.links._lock:
                busy = time.monotonic() < self._until or any(
                    (p.cluster, p.node) == (self.cluster, self.node) and p.over in ("", "money")
                    for p in self.links.passes.values())
                if not busy:
                    self.ended = True
                    return
            if self._once():
                tries = 0
            self._wake.wait(TRY_AGAIN[min(tries, len(TRY_AGAIN) - 1)])
            tries += 1

    def _once(self) -> bool:
        """One stream from its start to its end. Whether it worked at all."""
        ssh = self.login()
        if ssh is None:
            return False
        try:
            stream = ssh.open_stream(key_relay.link_command(RUN, self.node))  # type: ignore[attr-defined]
        except (SshError, OSError) as e:
            self._say(str(e) or type(e).__name__)
            return False
        mux = key_relay.Mux(stream, self._serve)
        if not mux.ready(FIRST_WAIT - 5):
            mux.close()
            self._say(str(t("backend.agentKey.noAnswerThere")))
            return False
        self._mux, self.why = mux, ""
        timer = threading.Thread(target=self._until_over, args=(mux,), daemon=True, name="agent-key-time")
        timer.start()
        self.up.set()
        try:
            mux.run()
        finally:
            self.up.clear()
            self._mux = None
        return True

    def _until_over(self, mux: key_relay.Mux) -> None:
        """Closes the stream when the last pass's time is over."""
        while self._mux is mux:
            time.sleep(5)
            if not self.needed():
                mux.close()
                return

    def _say(self, why: str) -> None:
        if why != self.why:
            applog.note(f"agent key: no link to {self.node or 'the server'} on {self.cluster}: {why[:200]}")
        self.why = why

    def _serve(self, conn: socket.socket) -> None:
        key_proxy.serve(conn, lambda token: self.links.find(self.cluster, self.node, token), saved)


LINKS = Links()
