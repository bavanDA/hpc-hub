"""The API key that stays on this computer, and the links to the nodes whose agents use it (key_proxy.py, key_relay.py).
One link for each node, kept up while a tab there has a pass: a dropped connection comes back and the agent goes on.
Passes are in memory only. Disconnect, Stop, a tab that ends and HPC Hub's own end take them back."""

import hashlib
import re
import secrets
import socket
import threading
import time
from collections.abc import Callable

from ..core import applog, credentials
from ..core.ssh import REFUSED, SshError
from ..core.text import t
from . import key_proxy, key_relay

KEY = ("anthropic", "agent-key")
SHAPE = re.compile(r"sk-ant-[A-Za-z0-9_-]{20,400}")
RUN = "link-" + secrets.token_hex(6)  # this HPC Hub's name for its socket file: another computer's has its own
FIRST_WAIT = 25.0  # seconds for a link to answer
TRY_AGAIN = (2, 5, 10, 15)  # seconds between tries while a link is down
NODE_GONE = 600  # seconds a node may not answer, with the cluster connected, before its passes end (its job is over)
LAST_ANSWER = 900  # seconds an answer may still be written after the time of its pass is over

Login = Callable[[], object | None]  # the cluster's SSH login now, None while it isn't connected


def link_name(node: str) -> str:
    """This HPC Hub's socket for one node: the nodes of a cluster share your home folder."""
    return f"{RUN}-{hashlib.sha256(node.encode()).hexdigest()[:10]}"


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
        self._coming: list[key_proxy.Pass] = []  # their tab is being started: the link has to be up before it
        self._links: dict[tuple[str, str], Link] = {}  # by cluster and node

    def add(self, p: key_proxy.Pass) -> None:
        """The pass counts from now on, in the place of the tab's old one."""
        with self._lock:
            if p in self._coming:
                self._coming.remove(p)
            if p.stopped:  # you disconnected meanwhile
                raise RuntimeError(t("backend.agentKey.over.stopped"))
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

    def wanted(self, cluster: str, node: str) -> bool:
        """A tab there has a pass, or is about to get one."""
        with self._lock:
            return self._wanted(cluster, node)

    def _wanted(self, cluster: str, node: str) -> bool:
        return any((p.cluster, p.node) == (cluster, node) and (p.over in ("", "money") or p.answering(LAST_ANSWER))
                   for p in (*self.passes.values(), *self._coming))

    def give_up(self, p: key_proxy.Pass) -> None:
        """Its tab didn't start."""
        with self._lock:
            if p in self._coming:
                self._coming.remove(p)
        self._look(p.cluster)

    def open(self, p: key_proxy.Pass, login: Login) -> None:
        """A link to the pass's node that answers, or RuntimeError that says why not. Then add or give_up."""
        with self._lock:
            self._coming.append(p)
            link = self._links.get((p.cluster, p.node))
            if link is None or link.ended:
                link = self._links[p.cluster, p.node] = Link(self, p.cluster, p.node, login)
                link.start()
        if not link.up.wait(FIRST_WAIT):
            raise RuntimeError(t("backend.agentKey.noLink", why=link.why or t("backend.agentKey.noAnswerThere")))

    def stop(self, cluster: str = "", tab: str = "", node: str | None = None) -> int:
        """Takes back the passes of a tab, of a node, of a cluster, or all. How many there were."""
        def meant(p: key_proxy.Pass) -> bool:
            return (not cluster or p.cluster == cluster) and (not tab or p.tab == tab) and node in (None, p.node)
        with self._lock:
            passes = [self.passes.pop(k) for k in [k for k, p in self.passes.items() if meant(p)]]
            for p in self._coming:
                p.stopped = p.stopped or meant(p)
        for p in passes:
            self._said_over(p)
        self._look(cluster)
        return len(passes)

    def _look(self, cluster: str) -> None:
        with self._lock:
            links = [link for link in self._links.values() if not cluster or link.cluster == cluster]
        for link in links:
            link.look()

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
        self._full = False  # the last try got no stream because other things hold them all
        self.ended = False
        self._mux: key_relay.Mux | None = None
        self._wake = threading.Event()

    def look(self) -> None:
        """Ends the stream now if no tab needs it."""
        if not self.links.wanted(self.cluster, self.node):
            self._wake.set()
            if mux := self._mux:
                mux.close()

    def run(self) -> None:
        tries, since = 0, None  # since when the node doesn't answer though the cluster is connected
        while True:
            self._wake.clear()
            with self.links._lock:
                if not self.links._wanted(self.cluster, self.node):
                    self.ended = True
                    return
            if self._once():
                tries, since = 0, None
            elif self._full or self.login() is None:
                since = None
            else:
                since = since or time.monotonic()
                if time.monotonic() - since > NODE_GONE:
                    self.links.stop(self.cluster, node=self.node)
                    continue
            self._wake.wait(TRY_AGAIN[min(tries, len(TRY_AGAIN) - 1)])
            tries += 1

    def _once(self) -> bool:
        """One stream from its start to its end. Whether it worked at all."""
        ssh = self.login()
        if ssh is None:
            return False
        try:
            stream = ssh.open_stream(key_relay.link_command(link_name(self.node), self.node))  # type: ignore[attr-defined]
        except (SshError, OSError) as e:
            self._full = REFUSED in str(e)
            self._say(str(e) or type(e).__name__)
            return False
        self._full = False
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
            if not self.links.wanted(self.cluster, self.node):
                mux.close()
                return

    def _say(self, why: str) -> None:
        if why != self.why:
            applog.note(f"agent key: no link to {self.node or 'the server'} on {self.cluster}: {why[:200]}")
        self.why = why

    def _serve(self, conn: socket.socket) -> None:
        key_proxy.serve(conn, lambda token: self.links.find(self.cluster, self.node, token), saved,
                        lambda p: self.links.stop(p.cluster, p.tab))


LINKS = Links()
