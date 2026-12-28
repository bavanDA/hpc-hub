"""What the engine does for each command (listen.py calls these with the command's connection and its request)."""

import os
import queue
import subprocess
import threading
import time
from collections.abc import Callable

from ..api.methods import clusters, logins
from ..connect import vpn_local
from ..connect.network import reachable, ssh_greets
from ..connect.prompts import DUO_METHODS
from ..connect.session import ClusterSession
from ..connect.state import State
from ..core import applog, credentials
from ..core.quickfix import app_version
from ..core.ssh_async import AsyncSshMaster, Kept, NeverRan, NoEnd
from ..core.text import t
from . import place
from .hub import EngineHub, SignIn
from .listen import Conn, begin

LONGEST = 24 * 3600  # seconds a command may ask for
OUTPUT = 8 * 1024 * 1024  # bytes kept of each output of a command: it is held in memory until the command ends
LET_GO = 60.0  # seconds a disconnect may take: the VPN logs out
STOPPED = 10.0  # seconds for a sign-in whose terminal closed to end


class Ended:
    """The engine is to end: a command or a signal says so. A signal's handler runs in the main thread, also in the
    middle of its wait, and an Event's set() would then need the lock that this wait holds. A SimpleQueue's put() is
    made for that."""

    def __init__(self):
        self._said: queue.SimpleQueue[None] = queue.SimpleQueue()
        self._set = False

    def set(self) -> None:
        self._set = True
        self._said.put(None)

    def is_set(self) -> bool:
        return self._set

    def wait(self) -> None:
        """It looks up each second: a signal that comes just before the thread sleeps doesn't wake it, and its handler
        runs only once it is awake."""
        while not self._set:
            try:
                self._said.get(timeout=1)
            except (queue.Empty, MemoryError):  # quiet: nobody said it yet. An error here would close no connection
                pass


class Calls:
    def __init__(self, hub: EngineHub, ended: Ended | threading.Event):
        self.hub, self.ended = hub, ended
        self.gate = threading.Lock()  # a sign-in begins, or the engine ends: never the one in the other
        self.since = time.time()
        self._duo = {c.id: c.duo_answer for c in hub.clusters}  # as saved: --duo is for one sign-in

    def table(self) -> dict[str, Callable]:
        return {"status": self.status, "connect": self.connect, "disconnect": self.disconnect, "run": self.run,
                "forget": self.forget, "stop": self.stop}

    def _session(self, req: dict) -> ClusterSession:
        cluster = req.get("cluster")
        found = self.hub.sessions.get(cluster) if isinstance(cluster, str) else None
        if found is None and isinstance(cluster, str) and cluster in self.hub.key_only:
            raise ValueError(t("backend.engine.keyOnly", name=self.hub.key_only[cluster]))
        if found is None:
            raise ValueError(t("backend.engine.noCluster", names=", ".join(self.hub.sessions)))
        return found

    # -- the commands ----------------------------------------------------------------------------------------
    def status(self, _conn: Conn, _req: dict) -> dict:
        for s in self.hub.sessions.values():
            _look(s)
        return {"engine": {"running": True, "version": app_version(), "pid": os.getpid(), "since": int(self.since),
                           "stays_after_logout": not place.ends_at_logout()},
                "clusters": [self._told(s) for s in self.hub.sessions.values()]}

    @staticmethod
    def _told(s: ClusterSession) -> dict:
        return {"id": s.cfg.id, "name": s.cfg.name, "host": s.cfg.host, "port": s.cfg.port,
                "connected": s.connected, "state": s.state.value, "detail": s.detail,
                "lost_why": s.lost_why if s.state == State.ERROR else "", "reconnecting": s.waiting}

    def connect(self, conn: Conn, req: dict) -> dict:
        s = self._session(req)
        name, remember = s.cfg.name, req.get("remember") is True
        self._goes_on()
        with self.hub.signing_in(s.cfg.id, remember) as mine:
            if s.connected:
                return {"already": True, "name": name}
            if s.state.busy:
                raise RuntimeError(t("backend.engine.busy", name=name))
            if other := clusters._blocker(s):
                raise RuntimeError(t("backend.engine.otherVpn", name=name, other=other.cfg.name))
            if remember and credentials.keyring_missing():
                raise RuntimeError(t("backend.engine.noKeyring"))
            self._vpn_can_run(s)
            s.cfg.duo_answer = self._duo_choice(s, req)
            s.paste, s.paste_why = self._web_way(req)
            try:
                begin(_listen, conn, mine)
            except (RuntimeError, MemoryError) as e:
                raise RuntimeError(t("backend.engine.noRoom")) from e
            self._username(s, conn, mine, req)
            with self.gate:
                self._goes_on()
                got = logins.for_connect(s.cfg)
                self._goes_on()  # the keyring may have answered only now, when the end no longer waits for the gate
                s.connect(*got)
            self._follow(s, conn, mine)
            if s._thread:
                s._thread.join(STOPPED)  # to its end, where it lets the password go
            if not s.connected:
                raise RuntimeError(s.detail or t("backend.engine.notConnected", name=name))
            return {"already": False, "name": name}

    def _goes_on(self) -> None:
        if self.ended.is_set():  # its Duo push would be for a sign-in that is cut off
            raise RuntimeError(t("backend.engine.ending"))

    def disconnect(self, _conn: Conn, req: dict) -> dict:
        s = self._session(req)
        if s.state != State.DISCONNECTED and not let_go(s, LET_GO):
            raise RuntimeError(t("backend.engine.stillDisconnecting", name=s.cfg.name))
        return {"name": s.cfg.name}

    def run(self, _conn: Conn, req: dict) -> dict:
        """ran: "yes", its exit code came. "no", it was never sent. "maybe", it may have run or still run. An error
        with not_sent is a "no" as well, any other one a "maybe"."""
        try:
            s, ssh, command, timeout = self._ready(req)
        except Exception as e:
            e.not_sent = True  # listen.py tells it
            raise
        kept = Kept(OUTPUT)
        out = {"ran": "maybe", "exit": None, "late": False, "cut": False, "stdout": "", "stderr": ""}
        try:
            res = ssh.once(command, timeout, kept)
        except subprocess.TimeoutExpired:  # its message would hold the command
            return {**out, "late": True}
        except Exception as e:  # noqa: BLE001 - whatever broke, it may have run; and the command is never in the log
            applog.note(f"engine: a command on {s.cfg.id} broke: {type(e).__name__}")
            return {**out, "stderr": type(e).__name__}
        ran = "no" if isinstance(res, NeverRan) else "maybe" if isinstance(res, NoEnd) else "yes"
        return {**out, "ran": ran, "exit": res.returncode if ran == "yes" else None, "cut": kept.more,
                "stdout": res.stdout or "", "stderr": res.stderr or ""}

    def _ready(self, req: dict) -> tuple[ClusterSession, AsyncSshMaster, str, float]:
        """What run needs. Nothing goes to the cluster for the command here."""
        s = self._session(req)
        command, timeout = req.get("command"), req.get("timeout")
        if not isinstance(command, str) or not command.strip() or "\0" in command:
            raise ValueError(t("backend.engine.noCommand"))
        command.encode()  # what can't be sent is said before anything is
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= LONGEST:
            raise ValueError(t("backend.engine.badTimeout", most=LONGEST))
        _look(s)
        ssh = s.ssh
        if not s.connected or ssh is None:
            raise RuntimeError(t("backend.engine.connectFirst", name=s.cfg.name, cluster=s.cfg.id))
        return s, ssh, command, timeout

    def forget(self, _conn: Conn, req: dict) -> dict:
        s = self._session(req)
        logins.forget_logins(s.cfg.id)
        return {"name": s.cfg.name}

    def stop(self, _conn: Conn, _req: dict) -> dict:
        self.ended.set()
        return {}

    # -- a sign-in -------------------------------------------------------------------------------------------
    def _vpn_can_run(self, s: ClusterSession) -> None:
        """Said before anything is asked: a password typed for nothing is one too many."""
        cfg = s.cfg
        if (cfg.vpn.enabled and (why := vpn_local.missing())
                and not (reachable(cfg.host, cfg.port) and ssh_greets(cfg.host, cfg.port))):
            raise RuntimeError(t("backend.engine.noVpn", name=cfg.name, why=why))

    def _duo_choice(self, s: ClusterSession, req: dict) -> str:
        duo = req.get("duo") or self._duo[s.cfg.id]
        if req.get("duo") and duo not in DUO_METHODS:
            raise ValueError(t("backend.engine.badDuo", ways=", ".join(DUO_METHODS)))
        return duo

    @staticmethod
    def _web_way(req: dict) -> tuple[bool, str]:
        """How a VPN's sign-in on a web page comes back: is the token pasted, and why if nobody asked for that."""
        if req.get("web") in ("paste", "forward"):
            return req["web"] == "paste", ""
        return (True, t("backend.engine.pasteShared")) if place.others() else (False, "")

    def _username(self, s: ClusterSession, conn: Conn, mine: SignIn, req: dict) -> None:
        """The one given, else the saved one, else asked now. A VPN with a login of its own asks on its page."""
        saved = credentials.load(s.cfg.id, credentials.SSH)
        typed = req.get("user") or ""
        if not typed and saved and saved.username:
            return
        if not typed:
            conn.send({"ask": {"id": "username", "kind": "username", "name": s.cfg.name,
                               "label": s.cfg.username_label or t("backend.connect.usernameWord")}})
            while (event := mine.events.get())[0] not in ("answer", "gone"):
                pass
            typed = event[1].get("answer") if event[0] == "answer" else ""
        if not isinstance(typed, str) or not typed.strip():
            raise RuntimeError(t("backend.connect.cancelled"))
        typed = credentials.cluster_username(s.cfg.host, typed)
        if typed.startswith("-") or not typed.isprintable() or " " in typed:
            raise ValueError(t("backend.engine.badUser"))
        if not saved or saved.username != typed:
            logins.set_login(s.cfg.id, credentials.SSH, typed, remember=False)

    def _follow(self, s: ClusterSession, conn: Conn, mine: SignIn) -> None:
        """Until the sign-in ends: its steps and questions to the terminal, the answers back. The terminal closing
        ends it: nobody would see its Duo push."""
        asked: dict[str, dict] = {}
        while s.state.busy and not s.connected:
            try:
                kind, data = mine.events.get(timeout=1)
            except queue.Empty:  # quiet: nothing new; the state is looked at again
                continue
            if kind == "state":
                conn.send({"say": data})
            elif kind == "page":
                conn.send({"say": {"page": data}})
            elif kind == "ask":
                asked[data["id"]] = data
                conn.send({"ask": data})
            elif kind == "answer":
                if question := asked.pop(str(data.get("id")), None):
                    typed = data.get("answer")
                    self.hub.reply(mine, question, typed if isinstance(typed, str) else None)
            else:
                s.cancel()
                self.hub.drop_questions(s.cfg.id)
                if s._thread:
                    s._thread.join(STOPPED)  # so no password is put aside after signing_in forgot them
                return


def _listen(conn: Conn, mine: SignIn) -> None:
    """What the terminal types, until it goes away."""
    while (got := conn.read()) is not None:
        mine.events.put(("answer", got))
    mine.events.put(("gone", {}))


def _look(s: ClusterSession) -> None:
    """A login that has ended is lost now, not at the next connection check: status and run say the same."""
    ssh = s.ssh
    if s.connected and ssh and not ssh.alive() and not s.healthy():
        s.mark_lost(ssh)  # a login made meanwhile isn't


def let_go(s: ClusterSession, wait: float) -> bool:
    """Disconnect, and whether that was done in time."""
    done = threading.Event()
    s.disconnect(on_done=done.set)
    return done.wait(wait)
