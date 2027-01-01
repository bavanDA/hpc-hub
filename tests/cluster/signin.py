"""Signing in to the fake cluster with HPC Hub's own session (connect/session.py): its askpass answers the password
and Duo, as the app does. OpenSSH by default (Linux and macOS), asyncssh as on Windows."""

import threading
import time

from hpc_hub.connect.askpass_server import AskpassServer
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.core.config import ClusterConfig, ComputeProfile
from hpc_hub.core.credentials import Login

from .fake import PASSWORD, Cluster

SMALL = ComputeProfile(cpus=1, mem_gb=1, time="00:10:00")  # what a test node asks for unless it says otherwise


class Recorder:
    """The app's side of a session: what it was told, asked and shown."""

    def __init__(self):
        self.states: list[State] = []
        self.lines: list[str] = []
        self.asked: list[str] = []
        self.refused: list[str] = []
        self.changed = threading.Event()

    def state_changed(self, s):
        self.states.append(s.state)
        self.changed.set()

    def log(self, s, line):
        self.lines.append(line)

    def ask(self, s, prompt):
        self.asked.append(prompt)
        return None

    def code(self, s, prompt, note="", auto=True):
        self.asked.append(prompt)
        return None

    def confirm(self, s, title, text):
        return True

    def trust_server(self, cfg, key):
        return True

    def password_refused(self, s, kind):
        self.refused.append(kind)

    def text(self) -> str:
        return "\n".join(self.lines)


def config(cluster: Cluster, cid: str = "fake", **kwargs) -> ClusterConfig:
    kwargs.setdefault("request_node_on_connect", False)
    kwargs.setdefault("profile", SMALL)
    return ClusterConfig(id=cid, name="Fake", host=cluster.host, port=cluster.port, **kwargs)


def wait(s: ClusterSession, rec: Recorder, done, seconds: float = 120) -> None:
    """Until done(s) holds; the session's log in the failure."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if done(s):
            return
        rec.changed.wait(0.5)
        rec.changed.clear()
    raise AssertionError(f"state {s.state} {s.detail!r} after {seconds} s:\n{rec.text()}")


SETTLED = (State.CONNECTED, State.ERROR, State.DISCONNECTED)


class Sessions:
    """The sessions a test made, each disconnected (and its OpenSSH login ended) after it."""

    def __init__(self, cluster: Cluster):
        self.cluster = cluster
        self.askpass = AskpassServer()
        self.askpass.start()
        self.made: list[ClusterSession] = []

    def new(self, user: str = "jdoe", password: str | None = PASSWORD, cid: str = "fake", **cfg) -> tuple:
        rec = Recorder()
        s = ClusterSession(config(self.cluster, cid, **cfg), self.askpass, rec)
        self.made.append(s)
        return s, rec

    def connect(self, user: str = "jdoe", password: str | None = PASSWORD, wait_for=SETTLED, **cfg) -> tuple:
        s, rec = self.new(user, password, **cfg)
        s.connect(Login(user, password or ""), None)
        wait(s, rec, lambda x: x.state in wait_for)
        return s, rec

    def close(self) -> None:
        for s in self.made:
            if s.ssh is not None:
                done = threading.Event()
                s.disconnect(done.set)
                done.wait(60)
        self.askpass.stop()


def limits_read(s: ClusterSession, rec: Recorder, seconds: float = 60) -> None:
    """The cluster's limits are read on a thread of their own after sign-in: wait for them."""
    wait(s, rec, lambda x: x.limits is not None and bool(x.limits.partitions), seconds)


def node(s: ClusterSession, rec: Recorder, profile: ComputeProfile | None = None, fresh: bool = False,
         seconds: float = 120):
    """Ask for a node as the card's Get one does, and wait until Slurm granted it or the card says why not."""
    s.request_node(profile, fresh=fresh)
    wait(s, rec, lambda x: x.state != State.ALLOCATING and not (x._thread and x._thread.is_alive()), seconds)
    return s.allocation
