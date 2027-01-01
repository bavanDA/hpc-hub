"""The backend's live state: one ClusterSession per cluster, its changes sent as events, and the questions a
login asks, answered from the UI."""

import json
import secrets
import socket
import threading
import time
import traceback
from collections.abc import Callable
from concurrent.futures import Future, InvalidStateError
from concurrent.futures import TimeoutError as Timeout

from ..connect import chrome_window
from ..connect.askpass_server import AskpassServer
from ..connect.session import LOST, SSO_PASS, SSO_USER, ClusterSession, say
from ..connect.state import State
from ..core import applog, config, credentials, paths, settings_file, single, ssh
from ..core.text import message, t

QUESTION_SECONDS = 600
LOCK_WAIT = 15.0  # seconds to wait for the HPC Hub you just closed to let go (it gets 4 s, backend.rs STOP_WAIT)


def session_lost_why(s: ClusterSession) -> str:
    """Why the connection was lost, while it is ("" when not, or when nobody knows)."""
    return s.lost_why if s.state == State.ERROR and s.detail == LOST else ""


def session_json(s: ClusterSession) -> dict:
    a = s.allocation
    return {"id": s.cfg.id, "state": s.state.value, "detail": s.detail,
            "lost_why": session_lost_why(s),
            "detail_link": s.detail_link, "connected": s.connected,
            "node": a.node if a else "", "job": a.job_id if a else "", "owned": a.owned if a else False,
            "waiting_job": s.waiting_job if s.state == State.ALLOCATING else "",
            "waiting_start": s.waiting_start if s.state == State.ALLOCATING else "",
            "waiting_reason": s.waiting_reason if s.state == State.ALLOCATING else "",
            "pick_node": s.pick_node, "reconnecting": s.waiting, "duo_for": s.duo_for,
            "duo_resend": s.resend.told() if s.state == State.DUO else None,
            "wrong_password": s.wrong_password and s.state == State.ERROR,
            "needs_password": s.needs_password and s.state == State.ERROR,
            "slurm": s.runs_slurm, "admin": bool(s.is_server and getattr(s, "admin", False))}


CONNECTED: list[Callable[[str], None]] = []  # run (on a thread of their own) when a cluster connects
DISCONNECTED: list[Callable[[str], None]] = []  # run when you disconnect one (a dropped connection is no Disconnect)


class Hub:
    """Listener of every session (called on worker threads): changes become events, questions wait for the UI."""

    Session = ClusterSession  # what holds one cluster (engine/hub.py has its own)
    blocked = False  # another HPC Hub holds the lock: leave the clusters alone (see core/single.py)
    why = single.MESSAGE  # what a blocked one says: that, or what is wrong here

    def __init__(self, emit):
        self.emit = emit
        # the window may start this argv in a PTY (pty.rs); the newest hub is the one talking to it
        ssh.ON_TERMINAL[:] = [lambda argv: self.emit("pty-argv", {"argv": argv})]
        settings_file.ON_NOTICE[:] = [lambda: self.emit("settings-notice", {})]  # a file found damaged later on
        self.askpass = AskpassServer("askpass-app.sock")
        self.clusters = config.chosen(config.load(), config.load_app())
        self.sessions: dict[str, ClusterSession] = {}
        self._questions: dict[str, Future] = {}
        self._up: dict[str, bool] = {}
        self._ready_to_sleep = threading.Event()

    def start(self, wait: float = LOCK_WAIT) -> None:
        """Become the only HPC Hub. The one you just closed may need a moment to let go; another one still open
        leaves this one blocked (its page says so) until it closes, and then this one carries on by itself."""
        if self.askpass.too_deep():  # no sign-in could work: said on its page, instead of ending without a word
            self.blocked, self.why = True, t("backend.core.runtimeTooDeep", path=str(self.askpass.path.parent))
            applog.note(str(self.why))
            self.emit("blocked", {"message": self.why})
            return
        if not single.take(wait):
            self.blocked = True  # sessions stay empty: nothing to adopt, check or connect
            if engine_holds():
                self.why = t("backend.engine.holds")
            self.emit("blocked", {"message": self.why})
            threading.Thread(target=self._wait_for_lock, name="single", daemon=True).start()
            return
        self._begin()

    def _wait_for_lock(self, poll: float = 1.0) -> None:
        said = ""
        while True:
            try:
                if single.take():
                    break
            except OSError as e:  # 2026-12-06: this ended the thread, and the window stayed blocked for good
                if str(e) != said:  # once per kind of failure, not every second
                    said = str(e)
                    applog.note(f"The lock that makes this the only HPC Hub couldn't be taken: {type(e).__name__}: {e}")
            time.sleep(poll)
        self._begin()
        self.blocked = False
        self.emit("unblocked", {})

    def _begin(self) -> None:
        self.askpass.start()
        self.sessions = {c.id: self.Session(c, self.askpass, self) for c in self.clusters}
        threading.Thread(target=self._adopt_all, daemon=True).start()

    def _adopt_all(self) -> None:
        """Connections still up from before a restart are used as they are, except an older HPC Hub's OpenSSH ones,
        which any program of yours could use: those are closed (core/ssh.py close_old_masters)."""
        try:
            ssh.close_old_masters(applog.note)
        except Exception as e:  # noqa: BLE001 - the clusters below are still picked up
            applog.note(f"ssh: closing an older HPC Hub's SSH logins failed: {type(e).__name__}: {e}")
        for s in list(self.sessions.values()):  # Settings may change the clusters meanwhile
            try:  # a keyring hiccup on one cluster must not stop the others
                login = credentials.load(s.cfg.id, credentials.SSH)
                name = "" if not login else login.username.strip() if s.cfg.is_server else \
                    credentials.cluster_username(s.cfg.host, login.username)
                s.adopt(name)
            except Exception as e:  # noqa: BLE001 - a cluster we can't pick up stays disconnected
                say(s, f"Couldn't pick up the connection from before: {type(e).__name__}: {e}")
                applog.note(traceback.format_exc().rstrip())
        from ..core import ssh_keeper
        if ssh_keeper.enabled():
            try:
                ssh_keeper.sync_keeper()
            except Exception as e:  # noqa: BLE001 - keeper sync is best-effort on startup
                applog.note(f"ssh-keeper: startup sync failed: {type(e).__name__}: {e}")

    def use_clusters(self, ids: list[str]) -> None:
        """Change which clusters the app shows (first run, or Settings). A connected one can't be dropped."""
        everything = {c.id: c for c in config.load()}
        kept = {c.id: c for c in self.clusters}
        for cid, s in self.sessions.items():
            if cid not in ids and s.state != State.DISCONNECTED:
                raise RuntimeError(f"Disconnect {s.cfg.name} first")
        self.clusters = [kept.get(i) or everything[i] for i in ids]
        for cid in list(self.sessions):
            if cid not in ids:
                del self.sessions[cid]
        for c in self.clusters:
            if c.id not in self.sessions:
                self.sessions[c.id] = self.Session(c, self.askpass, self)
        self.save_clusters()

    def add_cluster(self, cfg: config.ClusterConfig) -> ClusterSession | None:
        """A server you added: shown from now on, with a session of its own, and saved."""
        self.clusters.append(cfg)
        made = None
        if not self.blocked:  # blocked: _begin makes its session once this HPC Hub has the lock
            made = self.sessions[cfg.id] = self.Session(cfg, self.askpass, self)
        self.save_clusters()
        if made:
            self.emit("session", session_json(made))
        return made

    def remove_cluster(self, cluster: str) -> None:
        """A server you removed: not shown, no session. Connected (or connecting) it stays: disconnect first. The
        caller removes it from the file (config.remove)."""
        s = self.sessions.get(cluster)
        if s is not None and s.state != State.DISCONNECTED and s.state != State.ERROR:
            raise RuntimeError(t("backend.servers.disconnectFirst", name=s.cfg.name))
        if s is not None:
            s.cancel()  # a sign-in that waits to start again by itself finds its login gone too (credentials)
        self.clusters = [c for c in self.clusters if c.id != cluster]
        self.sessions.pop(cluster, None)

    def save_clusters(self) -> None:
        config.save_chosen(self.clusters, config.CONFIG_FILE)  # the file as it is now: a test points it elsewhere

    def session(self, cluster: str) -> ClusterSession:
        if self.blocked:
            raise RuntimeError(self.why)
        if cluster not in self.sessions:
            raise ValueError(f"No cluster {cluster}")
        return self.sessions[cluster]

    def connected(self, cluster: str) -> ClusterSession:
        s = self.session(cluster)
        if not s.connected:
            raise RuntimeError(f"Connect to {s.cfg.name} first")
        return s

    def question(self, kind: str, data: dict, future: Future | None = None, sign_in: bool = True) -> str | None:
        """Ask the UI and wait (worker thread). None: cancelled or no answer in time. Pass a future to answer it
        from elsewhere too. sign_in: a sign-in to data's cluster asks it, so it goes with that one."""
        qid = secrets.token_hex(8)
        future = Future() if future is None else future
        self._questions[qid] = future
        future.cluster = data.get("cluster", "") if sign_in else ""  # for drop_questions
        self.emit("question", {"id": qid, "kind": kind, **data})
        try:
            return future.result(QUESTION_SECONDS)
        except Timeout:
            s = self.sessions.get(data.get("cluster", ""))
            line = f"Nobody answered the {kind} question in {QUESTION_SECONDS:g} s, so it was given up"
            if s:
                say(s, line)
            else:
                applog.note(line)
            return None
        finally:
            self._questions.pop(qid, None)
            self.emit("question-done", {"id": qid})

    def drop_questions(self, cluster: str) -> None:
        """Stop waiting for every open question of a sign-in to this cluster (Stop signing in, Disconnect): the sign-in
        window, a code, Duo. The waits answer None, as if cancelled, instead of holding the connect for up to
        QUESTION_SECONDS. An agent's question about the cluster stays open."""
        for qid, future in list(self._questions.items()):
            if cluster and getattr(future, "cluster", "") == cluster:
                self.answer(qid, None)

    def answer(self, qid: str, answer: str | None) -> None:
        future = self._questions.get(qid)
        if future and not future.done():
            future.set_result(answer)

    def state_changed(self, s: ClusterSession) -> None:
        self.emit("session", session_json(s))
        was, self._up[s.cfg.id] = self._up.get(s.cfg.id, False), s.connected
        if s.connected and not was:
            for hook in CONNECTED:
                threading.Thread(target=hook, args=(s.cfg.id,), daemon=True).start()
        if s.state == State.DISCONNECTED:
            for hook in DISCONNECTED:
                hook(s.cfg.id)

    def before_sleep(self) -> None:
        """The laptop is about to sleep (sleep_watch.py): the window closes its terminals' views first, for at most
        a few seconds, so the clusters have no output to send while nobody can answer."""
        from . import sleep_watch
        self._ready_to_sleep.clear()
        self.emit("sleeping", {})
        self._ready_to_sleep.wait(sleep_watch.HOLD)

    def ready_to_sleep(self) -> None:
        self._ready_to_sleep.set()

    def lost(self, s: ClusterSession) -> None:
        """Its connection dropped: connect again by itself once the network is back (reconnect.py)."""
        from . import reconnect
        from .methods.clusters import _blocker
        from .methods.logins import for_connect
        if reconnect.start(s, for_connect, _blocker):
            self.log(s, "Connection lost; HPC Hub connects again by itself once the network is back")

    def come_back(self) -> None:
        """You opened the phone app again: a cluster whose quiet try (out of sight) needed a new sign-in signs in
        now, once, while you are there to approve Duo (reconnect.py, session._hold)."""
        for s in list(self.sessions.values()):
            if s.held and s.state == State.ERROR and s.detail == LOST:
                s.held = False
                self.lost(s)

    def held(self, s: ClusterSession) -> None:
        """A quiet try ended waiting for you, but you came back while it waited for the old login: sign in now. On
        the phone only: on the computer a quiet try waits for Reconnect (reconnect.py), and signing in here would
        send the Duo push nobody asked for, and hold again, for ever."""
        from . import away
        if away.on_phone() and not away.is_away():
            self.come_back()

    def log(self, s: ClusterSession, line: str) -> None:
        self.emit("log", {"id": s.cfg.id, "line": line})

    def ask(self, s: ClusterSession, prompt: str) -> str | None:
        return self.question("ask", {"cluster": s.cfg.id, "name": s.cfg.name, "prompt": prompt})

    def password(self, s: ClusterSession, kind: str, username: str, ask: bool = True) -> str | None:
        """A password the sign-in wants and wasn't given (Remember password off): see logins.password_for."""
        from .methods.logins import password_for
        return password_for(s.cfg, kind, username, ask)

    def password_refused(self, s: ClusterSession, kind: str) -> None:
        from .methods.logins import password_refused
        password_refused(s.cfg, kind)

    def code(self, s: ClusterSession, prompt: str, note: str = "", auto: bool = True) -> str | None:
        """A code to type. note: what to tell you (else: the authenticator app's 6 digits); auto: 6 digits send it by
        themselves (not for Duo, whose texted codes are 7 digits)."""
        return self.question("code", {"cluster": s.cfg.id, "name": s.cfg.name, "prompt": prompt,
                                      **({"note": note} if note else {}), "auto": auto})

    def confirm(self, s: ClusterSession, title: str, text: str, yes: str = "") -> bool:
        """yes: the main button's words (else Set up)."""
        return self.yes_no(title, text, yes, s.cfg.id, s.cfg.name, sign_in=True)

    def yes_no(self, title: str, text: str, yes: str = "", cluster: str = "", name: str = "",
               sign_in: bool = False) -> bool:
        """The same question about anything (an agent's hpchub request, multirun/handlers.py), no session needed.
        cluster: the one it is about. sign_in: a sign-in there asks it (question)."""
        return self.question("confirm", {"cluster": cluster, "name": name, "title": title, "prompt": text,
                                         **({"yes": yes} if yes else {})}, sign_in=sign_in) == "yes"

    def trust_server(self, cfg, key) -> bool:
        """A server's key nobody on this computer knows yet: shown, and trusted only by your own answer
        (new_host_key.settle)."""
        address = cfg.host if cfg.port == 22 else f"{cfg.host}:{cfg.port}"
        return self.question("confirm", {
            "cluster": cfg.id, "name": cfg.name, "title": t("backend.servers.hostKey.title"),
            "prompt": t("backend.servers.hostKey.ask", name=cfg.name, address=address, kind=key.kind,
                        fingerprint=key.fingerprint),
            "yes": t("backend.servers.hostKey.trust"), "host_key": key.json()}) == "yes"

    def pick_browser(self, s: ClusterSession) -> str:
        """Where to sign in to the VPN: the choice saved in the cluster's settings (vpn.browser), never a question
        in the middle of connecting. "" = the app's window, chrome_window.CHOICE = our Chrome window (when there is
        one). Never your own Chrome profile: nothing reads its cookies."""
        if s.cfg.vpn.browser == chrome_window.CHOICE and chrome_window.available():
            return chrome_window.CHOICE
        return ""

    def web_login(self, s: ClusterSession, start, login, profile: str = "", title: str = "",
                  note: str = "") -> tuple[str, str]:
        """A web sign-in (the VPN's SAML, or a portal for keysetup): (token, error). In our Chrome window
        (chrome_window.CHOICE) the token cookie comes over the DevTools pipe; otherwise in the app's sign-in window
        (app/src-tauri/src/sso.rs), which gets the saved login from the askpass socket, so the password never
        reaches the UI. title and note: what the dialog says, for a sign-in that isn't the VPN's."""
        data = {"cluster": s.cfg.id, "name": s.cfg.name, **({"title": title} if title else {}),
                **({"note": note} if note else {})}
        if profile == chrome_window.CHOICE:
            token, err = self._chrome_window_login(data, start)
            if token or err != "in-app":
                return token, err
        paths.private_window_data()  # its cookies remember you (Duo too), so they are yours alone
        # no password known (Remember password off, none typed yet): the username only, you type the password there
        fill = {SSO_USER: login.username, SSO_PASS: login.password}
        key = self.askpass.register(fill.get)
        try:
            answer = self.question("web-login", {
                **data, "login_url": start.login_url, "final_url": start.final_url,
                "token_cookie": start.token_cookie, "error_cookie": start.error_cookie,
                "fill": {"socket": self.askpass.address, "token": key} if login.username or login.password else None})
        finally:
            self.askpass.unregister(key)
        try:
            got = json.loads(answer) if answer else {}
        except ValueError as e:
            say(s, f"The sign-in window's answer couldn't be read ({e}); taken as cancelled")
            got = {}
        token = got.get("token") if isinstance(got, dict) else ""
        if isinstance(token, str) and token:
            return token, ""
        err = got.get("error") if isinstance(got, dict) else ""
        return "", err if isinstance(err, str) and err else "Sign-in cancelled"

    def _chrome_window_login(self, data: dict, start) -> tuple[str, str]:
        """Sign in in our own Chrome window (connect/chrome_window.py), which reports the token the moment it is
        set, while the UI shows "Sign in in the app instead" ("in-app" as the error) and Cancel."""
        stop, future, got = threading.Event(), Future(), {}

        def work() -> None:
            try:
                got["result"] = chrome_window.sign_in(start, stop.is_set, QUESTION_SECONDS)
            except Exception as e:  # noqa: BLE001 - 2026-12-06: the sign-in then waited QUESTION_SECONDS for nothing
                applog.note(f"The Chrome window's sign-in failed:\n{traceback.format_exc().rstrip()}")
                got["result"] = ("", t("backend.browser.chromeSaid", error=message(e)))
            try:
                future.set_result("done")
            except InvalidStateError:  # quiet: answered from the UI meanwhile
                pass

        threading.Thread(target=work, daemon=True).start()
        try:
            answer = self.question("chrome-window", data, future)
        finally:
            stop.set()  # closes the window if it is still open
        if answer == "done":
            return got.get("result", ("", "Sign-in cancelled"))
        return "", "in-app" if answer == "in-app" else "Sign-in cancelled"


_hub: Hub | None = None


def needs_slurm(cluster: str) -> None:
    """The guard of methods only a cluster with Slurm has (server.method(slurm=True)): a server without Slurm says
    so. A cluster this hub doesn't know goes on, to say that in its own words."""
    if _hub is None:  # not started (a test, a script): the method says what it says without one
        return
    s = getattr(_hub, "sessions", {}).get(cluster)
    if s is not None and not getattr(s, "runs_slurm", True):
        raise RuntimeError(t("backend.servers.noSlurm", name=s.cfg.name))


def hub() -> Hub:
    if _hub is None:
        raise RuntimeError("The backend has not started")
    return _hub


def engine_holds() -> bool:
    """The server engine (hpc_hub/engine) is what holds the lock: it has no window to look for and close."""
    if paths.WINDOWS:
        return False
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        try:  # its file alone may be left from one that was killed
            s.connect(str(paths.runtime_dir() / "engine.sock"))
            return True
        except (TimeoutError, BlockingIOError):  # quiet: too busy to answer, so one is there
            return True
        except OSError:  # quiet: no engine there, which is the answer
            return False


def start(emit, make: type[Hub] = Hub) -> Hub:
    global _hub
    _hub = make(emit)
    _hub.start()
    return _hub
