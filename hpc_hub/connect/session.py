"""Connect flow for one cluster: VPN, then SSH (and Duo), then a compute node."""

import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Protocol
from urllib.parse import urlsplit

from ..compute import limits
from ..compute.slurm import Allocation, StopFailed
from ..core import applog, people, ssh_keys, tunnels
from ..core.config import ClusterConfig
from ..core.credentials import Login
from ..core.paths import log_dir
from ..core.ssh import CHECK, EXCUSED, SshError, SshMaster, new_master
from ..core.text import message, t
from . import chrome_window, duo_pushes, key_added, prompts, vpn_helper, vpn_local, vpn_sso
from .askpass_server import AskpassServer
from .duo_resend import DuoResend
from .messages import (
    CANCELLED,
    banner_link,
    duo_account_off,
    duo_account_off_message,
    duo_denied_message,
    duo_said_no,
    duo_sends,
    duo_unclear_message,
    login_refused,
    maintenance_message,
    maintenance_notice,
    must_change_message,
    plain,
    says_expired,
)
from .network import (
    answered,
    cancel_with,
    hears_nothing,
    last_failure,
    link_works,
    network_name,
    reachable,
    route_device,
    ssh_greets,
)
from .nodes import NodesMixin
from .state import GivenUp, State
from .vpn import NeedsWebLogin, Vpn, VpnError
from .vpn_android import AndroidVpn, ssh_answers

VPN_ROUTE_WAIT = 30  # seconds for the login node to answer once the VPN is up (_wait_for_tunnel)
END_WAIT = 30  # seconds Disconnect gives the sign-in to end; what comes back later changes the card no more
VPN_CHECKS = 2  # tries for the login node to answer through a VPN that is already up (_through_vpn)


class Listener(Protocol):
    """Called from worker threads; the UI must hop to its main loop."""

    def state_changed(self, session: "ClusterSession") -> None: ...
    def log(self, session: "ClusterSession", line: str) -> None: ...
    def ask(self, session: "ClusterSession", prompt: str) -> str | None: ...
    def code(self, session: "ClusterSession", prompt: str, note: str = "", auto: bool = True) -> str | None: ...
    def web_login(self, session: "ClusterSession", start: vpn_sso.SsoStart, login: Login,
                  profile: str = "", title: str = "", note: str = "") -> tuple[str, str]: ...  # profile: "" or CHOICE
    def pick_browser(self, session: "ClusterSession") -> str: ...  # "" = app window, see vpn.browser
    def confirm(self, session: "ClusterSession", title: str, text: str) -> bool: ...  # yes or no
    # optional: the password of a login that came without one (Remember password off): typed earlier in this run,
    # else asked now (ask). None: none. password_refused: the one typed was refused (api/methods/logins.py)
    # def password(self, session, kind: str, username: str, ask: bool) -> str | None: ...
    # def password_refused(self, session, kind: str) -> None: ...


LOST = t("backend.connect.lost")
RIDE_OUT = 240.0  # longest wait for the login from before a drop to answer again (ssh gives up on it sooner)
RIDE_POLL = 5.0
VPN_SILENT = 30.0  # the VPN may carry nothing this long, its server answering, before (and after) the one nudge
HEAR = 8.0  # seconds for the login node to answer through the VPN, before that try counts as silence
SSO_USER = "hpc-hub:sso-username"
SSO_PASS = "hpc-hub:sso-password"
SSO_PUSH = "hpc-hub:sso-push"  # the sign-in window (sso.py) got to Duo: its push is on the way


def say(s, line: str) -> None:
    """A line in the session's log (the cluster's log file and the app's log panel), else in HPC Hub's own
    (applog.note): for code that has a session, or something standing in for one (tests)."""
    log = getattr(s, "_log", None)
    if log:
        log(line)
    else:
        applog.note(f"{getattr(getattr(s, 'cfg', None), 'id', '?')}: {line}")


class OnCard:
    """A value that the card shows, or that says how it goes on. A sign-in that was given up can't set it (_card)."""

    def __init__(self, first):
        self.first = first

    def __set_name__(self, owner, name: str) -> None:
        self.name = name

    def __get__(self, session, owner=None):
        return self if session is None else session.__dict__.get(self.name, self.first)

    def __set__(self, session, value) -> None:
        with session._card():
            session.__dict__[self.name] = value


class ClusterSession(NodesMixin):
    _allocation: Allocation | None = None
    _ssh: SshMaster | None = None
    _changing = threading.RLock()  # held for a moment by each change of a card, never while something waits
    _mine = threading.local()  # each session has its own (__init__)

    state = OnCard(State.DISCONNECTED)
    detail = OnCard("")
    detail_link = OnCard("")  # a page about the error: the cluster's maintenance page
    duo_for = OnCard("")  # while Duo waits: "vpn" or "ssh", so the window can say which sign-in it is for
    vpn_used = OnCard(False)
    vpn_only = OnCard(False)
    # True while SSH-key setup (KeyPanel) brings up HPC Hub's own VPN for the key page without leaving the card in
    # VPN only
    vpn_setup = OnCard(False)
    pick_node = OnCard(False)  # connected and waiting for you to pick a node (cfg.ask_node)
    lost_why = OnCard("")  # why the connection was lost, for the card and a report: a Text with nothing private in it
    held = OnCard(False)  # a quiet try needed a new sign-in: it goes on when you open the phone app again
    wrong_password = OnCard(False)  # the last sign-in failed because the password was refused
    needs_password = OnCard(False)  # the last sign-in (reconnecting by itself) had no password and asked nobody
    waiting_job = OnCard("")  # job id waiting in Slurm while State.ALLOCATING
    waiting_start = OnCard("")  # Slurm's estimated start time (ISO-8601 with cluster offset), or ""
    waiting_reason = OnCard("")  # plain-English reason the node request waits, or ""
    admin = OnCard(False)  # a server: your account there is in a sudo group (People), read at each sign-in
    _push_agreed = OnCard(False)  # you were asked already about the push that comes next (resend_duo)
    _vpn_silent = OnCard(False)  # this try found that the VPN runs but carries nothing (_login_still_open)

    def __init__(self, cfg: ClusterConfig, askpass: AskpassServer, listener: Listener):
        self.cfg = cfg
        self.askpass = askpass
        self.listener = listener
        self.resend = DuoResend()  # sending the Duo push again, when you ask for it
        self._mine = threading.local()  # .cancel: in a sign-in's threads, the event of that sign-in (_part_of)
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._starting = threading.Lock()  # connect: the busy check and turning busy are one step
        self.limits = limits.cached(cfg.id)  # longest time per partition and QoS
        self.default_account: str | None = None  # looked up once per login
        self.auto = False  # this sign-in was started by HPC Hub itself after the connection dropped (api/reconnect)
        self.waiting = False  # dropped, and will connect again by itself once the network is back
        self.quiet = False  # that try asks nothing: the phone app is out of sight (api/reconnect, api/away)
        self._check_why = ""  # what the last connection check found, for mark_lost
        self.unstopped: set[str] = set()  # the app's node requests whose Stop waiting scancel failed (nodes.py)
        self.stop_failed: StopFailed | None = None  # the last Stop waiting's, when its scancel failed

    @contextmanager
    def _card(self) -> Iterator[None]:
        """Around each change of the card, its login and its node: a sign-in changes them only while the card is its
        own, and ends here (GivenUp) when it isn't. A thread that belongs to no sign-in always may."""
        with self._changing:
            mine = getattr(self._mine, "cancel", None)
            if mine is not None and mine is not self._cancel_now:
                raise GivenUp
            yield

    def _go_on(self) -> None:
        """A sign-in that is no longer the card's ends here."""
        with self._card():
            pass

    @contextmanager
    def _part_of(self, cancel: threading.Event | None) -> Iterator[None]:
        """What this thread does now belongs to the sign-in with this event (None: to none)."""
        before, self._mine.cancel = getattr(self._mine, "cancel", None), cancel
        try:
            yield
        finally:
            self._mine.cancel = before

    @property
    def allocation(self) -> Allocation | None:
        return self._allocation

    @allocation.setter
    def allocation(self, a: Allocation | None) -> None:
        with self._card():
            self._allocation = a
            self._point_reads()

    @property
    def ssh(self) -> SshMaster | None:
        return self._ssh

    @ssh.setter
    def ssh(self, master: SshMaster | None) -> None:
        with self._card():
            self._ssh = master
            self._point_reads()

    def _point_reads(self) -> None:
        if self._ssh:
            node = self._allocation.node if self._allocation else ""
            cfg = getattr(self, "cfg", None)
            if node and getattr(cfg, "is_server", False) and node == cfg.machine.hostname:  # the server itself
                node = ""
            self._ssh.work_node = node

    @property
    def is_server(self) -> bool:
        """A server you added (Add a server), not a built-in cluster."""
        return getattr(self.cfg, "is_server", False)

    @property
    def runs_slurm(self) -> bool:
        """A cluster always; a server you added when it has Slurm: what the sign-in found, else what Check found.
        Without it there is no node to ask for, and everything runs on the server itself."""
        if not self.is_server:
            return True
        found = getattr(self._ssh, "has_slurm", None) if self._ssh else None
        return self.cfg.slurm if found is None else bool(found)

    # -- state -------------------------------------------------------------
    def _set(self, state: State, detail: str = "", duo_for: str = "", link: str = "") -> None:
        self._put(state, detail, duo_for, link)
        self._tell(state)

    def _put(self, state: State, detail: str = "", duo_for: str = "", link: str = "") -> None:
        with self._card():
            self.state, self.detail, self.detail_link = state, detail, link
            self.duo_for = duo_for if state == State.DUO else ""
            if state == State.CONNECTED:
                self.lost_why = ""
            if state != State.ALLOCATING:
                self.waiting_job = self.waiting_start = self.waiting_reason = ""

    def _tell(self, state: State) -> None:
        if state != State.DUO:
            self._duo_over()
        self.listener.state_changed(self)

    def _log(self, line: str) -> None:
        self.listener.log(self, line)
        try:
            path = log_dir() / f"{self.cfg.id}.log"
            if path.exists() and path.stat().st_size > 2_000_000:
                path.replace(path.with_suffix(".log.old"))
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
        except OSError as e:  # a full disk: the line still goes to HPC Hub's own log
            applog.note(f"{self.cfg.id}: {line} (its log file can't be written: {e})")

    @property
    def connected(self) -> bool:
        """Logged in over SSH, so files, jobs and login terminals work even while waiting for a compute node.
        VPN only is not connected in this sense."""
        return self.state in (State.CONNECTED, State.ALLOCATING) and self.ssh is not None and not self.vpn_only

    @property
    def vpn(self) -> Vpn:
        if sys.platform == "android":
            return AndroidVpn(self.cfg, self._log)
        # HPC Hub's own VPN (vpn_local), no administrator, wherever its programs are: for Connect and SSH-key setup.
        # VPN only is strictly for the whole computer (the system's VPN: helper on Windows/macOS, NetworkManager on
        # Linux) so the browser and other apps can use it.
        if self._own_vpn():
            return vpn_local.LocalVpn(self.cfg, self._log)
        return self._system_vpn()

    def _own_vpn(self) -> bool:
        """Does self.vpn give HPC Hub's own VPN (the phone's, or vpn_local's), which only HPC Hub's connections use?"""
        return sys.platform == "android" or (not self.vpn_only and vpn_local.used(self.cfg))

    def _system_vpn(self) -> Vpn:
        """The computer's VPN, which the browser and every other program use too."""
        if vpn_helper.needs_helper():  # Windows and macOS: the tunnel runs in the helper service
            # its VPN only words say Connect works without the helper: only true where HPC Hub's own VPN can run
            return vpn_helper.HelperVpn(self.cfg, self._log, lambda title, text: self._confirm(title, text),
                                        vpn_only=self.vpn_only and vpn_local.used(self.cfg))
        return Vpn(self.cfg, self._log)

    def _system_vpn_up(self) -> bool:
        """The system's VPN for this cluster is up (a VPN only from before, or from an older HPC Hub). Never on the
        phone, and never where HPC Hub's own VPN can't run (then self.vpn is the system's already)."""
        if sys.platform == "android" or not vpn_local.used(self.cfg):
            return False
        try:
            return self._system_vpn().is_active()
        except (OSError, VpnError, subprocess.SubprocessError) as e:  # taken as down; the log says why
            self._log(f"Couldn't tell whether the system's VPN is up: {e}")
            return False

    def _confirm(self, title: str, text: str) -> bool:
        confirm = getattr(self.listener, "confirm", None)
        return bool(confirm and confirm(self, title, text))

    def connect(self, ssh_login: Login, vpn_login: Login | None, vpn_only: bool = False, auto: bool = False,
                quiet: bool = False, setup: bool = False) -> None:
        # one step under a lock: the reconnect wait (api/reconnect.py) connecting just as you pressed Reconnect
        # both found the card not busy, and two sign-ins started, each with a VPN of its own (2026-12-06)
        with self._starting, self._part_of(None):
            if self.state.busy:
                return
            self.auto = auto
            self.quiet = auto and quiet
            self.held = self._vpn_silent = False
            if auto:
                self._log("Connecting again by itself after the connection dropped")
            self._cancel = cancel = threading.Event()  # its own: one that was given up and still ends stays given up
            self.resend, self._push_agreed = DuoResend(), False
            self.vpn_setup = bool(setup)
            self.vpn_only = bool(vpn_only) and not self.vpn_setup
            self._set(State.VPN if self.cfg.vpn.enabled else State.SIGNING_IN)  # busy now: a double-click is ignored
        self._thread = threading.Thread(
            target=self._as_part, args=(cancel, self._guarded, self._connect, ssh_login, vpn_login), daemon=True)
        self._thread.start()

    @property
    def _cancel(self) -> threading.Event:
        """Set: stopped. In a sign-in's threads that sign-in's, elsewhere the one of what the card does now."""
        return getattr(self._mine, "cancel", None) or self._cancel_now

    @_cancel.setter
    def _cancel(self, event: threading.Event) -> None:
        with self._changing:
            self._cancel_now = event

    def _as_part(self, cancel: threading.Event, fn, *args) -> None:
        """fn as a part of the sign-in with this event: it ends there once that was given up."""
        with self._part_of(cancel):
            try:
                fn(*args)
            except GivenUp:
                self._log("The sign-in that was given up has ended")

    def _part_thread(self, fn, *args) -> threading.Thread:
        """A thread for fn, not started yet: a part of the sign-in that the card, or this thread, has now."""
        return threading.Thread(target=self._as_part, args=(self._cancel, fn, *args), daemon=True)

    def _guarded(self, fn, *args) -> None:
        """Worker wrapper: an unexpected error shows on the card instead of hanging it."""
        try:
            fn(*args)
        except GivenUp:
            raise
        except Exception as e:  # noqa: BLE001
            for line in traceback.format_exc().splitlines():
                self._log(line)
            self._fail(t("backend.connect.unexpected", error=message(e)))

    def adopt(self, username: str) -> None:
        """App restarted: pick up a VPN / SSH session that is still running. Blocking."""
        vpn_up = self.cfg.vpn.enabled and self.vpn.is_active()
        ssh = new_master(self.cfg, username, {}, self._log) if username and self.cfg.host else None
        alive = bool(ssh and ssh.alive())
        whole = self.cfg.vpn.enabled and not self._own_vpn()  # self.vpn is the system's: HPC Hub's own can't run
        if self.cfg.vpn.enabled and not alive and not whole and sys.platform != "android":  # the phone's: as it is
            # Only a system (whole-computer) VPN is picked up as VPN only. HPC Hub's own VPN without an SSH login is
            # kept ready for the next Connect (or key setup), never shown as a confusing "VPN only" card.
            if self._system_vpn_up():
                vpn_up = whole = True
            elif vpn_up:
                self._log("HPC Hub's own VPN is still up from before; Connect uses it")
                vpn_up = False
        with self._starting:
            if not (vpn_up or alive) or self.state != State.DISCONNECTED:
                return
            self.vpn_used, self.vpn_only = vpn_up, not alive
            self.ssh = ssh if alive else None
        if alive and self.runs_slurm:
            self._reuse_running_job(quiet=True)
            self._read_limits()  # a newer app may read more of them
        with self._starting:
            # You pressed Connect while that read the cluster (up to a minute over a login that no longer answers): the
            # card is the sign-in's. 2026-12-08 report: this set it to Connected under the sign-in, which had just
            # ended that login, and the card then said "Connection lost"
            if self.state != State.DISCONNECTED or (alive and self.ssh is not ssh):
                self._log("Connect was pressed before the login from before was picked up, so the sign-in goes on")
                return
            self._log("Picked up running " + ("SSH session" if alive else "VPN"))
            self._set(State.CONNECTED, "" if alive else t("backend.connect.vpnOnly"))
        if alive and not self.allocation and self.runs_slurm:  # a node request still in the queue shows again
            self._thread = self._part_thread(self._guarded, self._wait_for_earlier_request)
            self._thread.start()

    def cancel(self) -> None:
        self.stop_failed = None  # this stop's own answer (nodes.stopped_waiting)
        self._cancel.set()

    def resend_duo(self) -> dict:
        """Send a new push, pressed in the Duo window. {"sent": whether it goes out, "in": seconds still to wait}.
        Blocking while it asks first: too many unanswered pushes can lock the account (duo_pushes.py)."""
        push, left = self.resend.claim()
        if push is None:
            return {"sent": False, "in": left}
        if duo_pushes.ask_first(self.cfg.id):  # asked before the push on your phone is given up, not after
            if not self._another_push():
                self.resend.release(push)
                self.listener.state_changed(self)  # the wait went on while it asked
                return {"sent": False, "in": 0}
        if self._cancel.is_set() or not self.resend.go(push):
            return {"sent": False, "in": 0}  # approved or stopped meanwhile
        self._log("You asked for a new Duo request")
        self.listener.state_changed(self)
        return {"sent": True, "in": 0}

    def _another_push(self) -> bool:
        """You say whether another push may go after several without an answer."""
        count = duo_pushes.unanswered(self.cfg.id)
        confirm = getattr(self.listener, "confirm", None)
        if confirm and not confirm(self, t("backend.duo.manyTitle"), t("backend.duo.many", count=count),
                                   yes=t("backend.duo.sendAnother")):
            self._log(f"{count} Duo requests went unanswered in the last hour; you chose not to send another")
            return False
        return True

    def _duo_over(self) -> None:
        """Duo waits no more: nothing to send again, and a question about sending another goes too."""
        with self._card():
            asking = self.resend.withdraw()
        if asking:
            self._drop_questions()

    def _drop_questions(self) -> None:
        drop = getattr(self.listener, "drop_questions", None)
        if drop:
            drop(self.cfg.id)

    def _over(self) -> Callable[[], bool]:
        """Whether this sign-in, the VPN's or SSH's, should end: you stopped it, or a new push means starting it again.
        It can be asked from any thread, also when another sign-in has begun."""
        cancel, resend = self._cancel, self.resend
        return lambda: cancel.is_set() or resend.over()

    def _start_again(self, step: str) -> bool:
        """That sign-in ended because you asked for a new push: True, and it starts again."""
        if self._cancel.is_set() or not self.resend.take():
            return False
        self._push_agreed = True
        self._log(f"Signing in again ({step}) for a new Duo request")
        self._set(State.DUO, t("backend.duo.sendingNew"), step)
        return True

    def disconnect(self, on_done=None) -> None:
        ended = self._cancel
        ended.set()
        self.pick_node = False
        self._drop_questions()  # a sign-in that waits in one ends now

        def run():
            if self._thread and self._thread is not threading.current_thread():
                self._thread.join(timeout=END_WAIT)
            with self._starting:
                began = self._cancel_now is not ended and not self._cancel_now.is_set()
                if not began:
                    self._cancel = own = threading.Event()  # what still runs of that sign-in changes the card no more
                    own.set()
                    self.state = State.DISCONNECTING  # busy: no other one begins until this is done
            if began:  # you pressed Connect as soon as that sign-in had ended: the card is the next one's
                self._log("Connect was pressed since, so that sign-in goes on")
            else:
                self._guarded(self._disconnect)  # an error nobody expected: logged, and the card leaves Disconnecting
            if on_done:
                on_done()

        threading.Thread(target=run, daemon=True).start()

    def healthy(self) -> bool | str:
        """Blocking check; run off the UI thread. Each way it fails says so in the log (2026-12-06: a connection
        marked lost never said why), and keeps it for the card in words of its own: the log's may hold an address, a
        user name or a path. EXCUSED: it passed, but no command was answered."""
        self._check_why = ""
        if self.vpn_used and not self.vpn.is_active():
            self._log("Connection check: the VPN is down")
            self._check_why = t("backend.connect.lostWhy.vpnDown")
            return False
        if self.vpn_only:
            return self.vpn_used
        ssh = self.ssh
        if not ssh:
            self._log("Connection check: there is no SSH login")
            self._check_why = t("backend.connect.lostWhy.loginEnded")
            return False
        if not ssh.alive():
            self._log("Connection check: the SSH login has ended")
            self._check_why = t("backend.connect.lostWhy.loginEnded")
            return False
        for attempt in range(2):  # after sleep the master can look alive while its link is dead
            try:
                res = ssh.on_login(CHECK, timeout=15)
                if answered(res):
                    return EXCUSED if res.stderr == EXCUSED else True
                why = f"a test command failed (exit code {res.returncode}): {(res.stderr or '').strip()[:200]}"
                said = t("backend.connect.lostWhy.checkFailed")
            except subprocess.TimeoutExpired:
                why = "the cluster didn't answer in 15 s"
                said = t("backend.connect.lostWhy.noAnswer")
            except OSError as e:
                why = f"a test command failed: {e}"
                said = t("backend.connect.lostWhy.checkFailed")
            self._log(f"Connection check {attempt + 1} of 2: {why}")
            if attempt == 0:
                # the phone only: a tunnel it started gets SIGUSR2 (vpn_android). On a computer the extra VPN check
                # here sent a reconnect after another Wi-Fi or a wake down the wrong way: the VPN was killed and Duo
                # asked again (2026-12-16, scenarios 2, 5 and 6)
                if (sys.platform == "android" and self.vpn_used
                        and tunnels.local_port(self.cfg.host, self.cfg.port or 22) and self.vpn.is_active()):
                    from . import vpn_android
                    if vpn_android.reconnect(self.cfg.id):
                        self._log("Connection check: nudged the VPN tunnel to reconnect")
                time.sleep(5)
            now = self.ssh  # looked at after each attempt: the second one takes up to 15 s as well
            if now is None:  # disconnected meanwhile
                return False
            if now is not ssh:  # connected again meanwhile: a new login, not a lost one
                self._log("Connection check: a new SSH login was made meanwhile, so the connection holds")
                return True
        self._check_why = said
        return False

    def mark_lost(self, *checked) -> None:
        """checked: the login (self.ssh) from before the check that failed. One made since then isn't lost; the next
        check looks at that one."""
        with self._card():
            if self.state != State.CONNECTED or (checked and self.ssh is not checked[0]):
                return
            self.lost_why = self._check_why
            self._put(State.ERROR, LOST)  # in here: a Disconnect that begins now comes after it
        self._tell(State.ERROR)
        lost = getattr(self.listener, "lost", None)  # the app connects again by itself (api/reconnect.py)
        if lost:
            lost(self)

    def set_waiting(self, on: bool) -> None:
        if self.waiting != on:
            self.waiting = on
            self.listener.state_changed(self)

    # -- workers -------------------------------------------------------------
    def _password(self, login: Login, kind: str) -> str:
        """The login's password, asked for only now that a sign-in wants it: with Remember password off none is
        saved, and a key login never asks (2026-12-03). Typed once, it stays in memory until HPC Hub quits.
        Reconnecting by itself asks nobody: without one from earlier it stops, and the card says Reconnect needs
        your password. Closing the question stops signing in. A cluster that takes keys only gets none ("")."""
        if login.password or not login.username:
            return login.password
        get = getattr(self.listener, "password", None)
        if not get:
            return ""
        typed = get(self, kind, login.username, not self.auto)
        self._go_on()  # given up while it asked: the answer isn't used
        if typed is None:
            if self.auto:
                self.needs_password = True
            else:
                self._cancel.set()
            return ""
        login.password = typed
        return typed

    def _refused(self, kind: str) -> None:
        refused = getattr(self.listener, "password_refused", None)
        if refused:
            refused(self, kind)

    def _connect(self, ssh_login: Login, vpn_login: Login | None) -> None:
        handler_state = {prompts.PASSWORD: 0, prompts.DUO: 0}
        asked = []
        self.wrong_password = False
        self.needs_password = False
        # the VPN's own login, or the cluster's (same_login_as_ssh): which password a VPN prompt is
        vpn_kind = "vpn" if self.cfg.vpn.enabled and not self.cfg.vpn.same_login_as_ssh else "ssh"

        stopped = []  # you closed a question (Stop signing in): ssh asks again, and gets no answer, not a new window
        # Duo said it turned the account off (2026-12-08): the password asked again after it was right, not wrong
        duo_off: list[str] = []
        down: list[str] = []  # the banner said the cluster is down for maintenance: it refuses every password
        links: list[str] = []  # web addresses in the sign-in's lines: the maintenance page
        # the questions after the password (Duo, a code). A sign-in refused after one isn't called a wrong password:
        # it is Duo's no (a denied push) or a wrong code, or it can't be told (see below)
        past: list[str] = []
        after_past: list[str] = []  # the password asked again after such a question
        expired: list[str] = []  # the password was right but has expired: PAM asks for a new one
        duo_no: list[str] = []  # Duo said no in words ("Login request denied."), e.g. after an automatic push

        def ssh_log(line: str) -> None:
            if url := banner_link(line):
                links.append(url)
            if not duo_off and duo_account_off(line):
                duo_off.append(line)
            if not expired and says_expired(line):
                expired.append(line)
            if why := duo_said_no(line):  # Duo's no, said (OpenSSH shows it now that its debug1 is read: ssh.py)
                duo_no.append(why)
            if duo_sends(line) and handler_state[prompts.PASSWORD]:
                past.append(prompts.DUO)
            if not down and (said := maintenance_notice(line)):
                down.append(said)
            self._log(line)

        cancel, over = self._cancel, self._over()

        def asking(answer: str | None) -> str | None:
            if answer is None:
                stopped.append(True)
                cancel.set()
            return answer

        def on_prompt(prompt: str) -> str | None:
            """Called on a thread of ssh's or of the sign-in window's. An answer that comes after the sign-in was
            stopped goes nowhere."""
            with self._part_of(cancel):
                try:
                    answer = answered(prompt)
                except GivenUp:  # quiet: given up or replaced by a newer one; the attempt itself writes it down
                    return None
                return None if over() else answer

        def answered(prompt: str) -> str | None:
            if prompt != SSO_PUSH:  # told, not asked
                asked.append(prompt)
            if stopped or over():
                return None
            if prompt == SSO_PUSH:
                # sent again only when HPC Hub can fill the page in by itself: else you would type it all over
                self._push_agreed = False  # that was this push
                by_phone = prompts.duo_method(self.cfg.duo_answer) in ("push", "phone")
                if self.duo_for == "vpn" and by_phone and vpn_login and vpn_login.password:
                    duo_pushes.sent(self.cfg.id)
                    self.resend.offer()
                    self.listener.state_changed(self)
                return ""
            if prompt == SSO_USER:
                return vpn_login.username if vpn_login else None
            if prompt == SSO_PASS:
                self._set(State.DUO, t("backend.connect.signInVpnThenDuo"), "vpn")
                return vpn_login.password if vpn_login else None
            kind = prompts.classify(prompt)
            # an sshd can put Duo's no in front of its next question
            duo_no.extend(why for line in prompt.splitlines() if (why := duo_said_no(line)))
            if kind == prompts.CHANGE and handler_state[prompts.PASSWORD]:
                expired.append(prompt)
                self._log("The cluster took the password but wants it changed (it has expired); HPC Hub stops here")
                return None
            code_login = self.cfg.second_factor == "code"  # then any other question is the code
            if kind == prompts.CODE or (code_login and kind in (prompts.DUO, prompts.UNKNOWN)):
                if handler_state[prompts.PASSWORD]:
                    past.append(prompts.CODE)
                self._set(State.SIGNING_IN, t("backend.connect.typeAuthenticatorCode"))
                return asking(self.listener.code(self, prompt))
            if kind == prompts.DUO:
                if handler_state[prompts.PASSWORD]:
                    past.append(prompts.DUO)
                handler_state[kind] += 1
                return self._duo(prompt, handler_state[kind], asking, step="ssh")
            if kind in handler_state:
                handler_state[kind] += 1
                if handler_state[kind] > 1:
                    self._log(f"{kind} asked again; stopping to avoid lockout")
                    if kind == prompts.PASSWORD and past:
                        after_past.append(past[-1])
                        self._log(f"The password was asked again after {past[-1]}")
                    elif (kind == prompts.PASSWORD and ssh_login.password and not duo_off and not down
                          and not expired):
                        self.wrong_password = True
                    return None
                password = self._password(ssh_login, "ssh")
                if not password and not (self.needs_password or self._cancel.is_set()):
                    self._log("The cluster asked for a password: your SSH key is not on it yet")
                return password or None
            return asking(self.listener.ask(self, prompt))

        # each step says what it does under the card's status: 2026-12-08 the card said Connecting VPN for 21 s while
        # it checked the VPN from before, then went straight to SSH on the campus network ("very slow")
        no_ssh = self.vpn_only or self.vpn_setup
        if not no_ssh and self.cfg.host and ssh_login.username:
            self._set(self.state, t("backend.connect.stepLogin"))
            live = self.ssh or new_master(self.cfg, ssh_login.username, {}, self._log)
            if self._login_still_open(live):  # still logged in (after an app restart or a sleep): no VPN, no Duo
                self.ssh = live
                self.vpn_used = self.cfg.vpn.enabled and self.vpn.is_active()
                self._log("Still signed in to the cluster, so no Duo this time")
                self._after_login()
                return
            if self._vpn_silent:
                self._stop_for_the_vpn()
                return
        if self.quiet and not self.is_server:  # nothing that could ask for Duo by itself (api/reconnect.py);
            self._hold()  # a server's key asks nothing, so it signs in again by itself
            return
        self._stop_ssh()
        token = self.askpass.register(on_prompt)
        try:
            with cancel_with(self._over()):
                self.vpn_used = False
                if self.cfg.vpn.enabled:
                    if self._cancel.is_set():
                        raise VpnError(CANCELLED)
                    up = self.vpn.is_active()
                    if up and not no_ssh and self.cfg.host:
                        self._set(State.VPN, t("backend.connect.stepVpnStill", host=self.cfg.host))
                        if not self._through_vpn():
                            up = self._resume_vpn()
                    if self._cancel.is_set():
                        raise VpnError(CANCELLED)
                    if up:
                        self._log("VPN already up")
                        self.vpn_used = True
                    else:
                        direct = False
                        if not no_ssh and self.cfg.host:
                            self._set(State.VPN, t("backend.connect.stepDirect", host=self.cfg.host))
                            direct = self._answers_directly()
                        if self._cancel.is_set():
                            raise VpnError(CANCELLED)
                        if direct:
                            dev = route_device(self.cfg.host)
                            if dev.startswith(("vpn", "tun", "cscotun", "wg", "ppp")):
                                self._log(f"Already on a VPN that reaches {self.cfg.host} ({dev}), skipping VPN")
                            elif not dev:  # Windows and macOS: no `ip route`, so which network it is can't be told
                                self._log(f"{self.cfg.host} is reachable directly (the campus network, or a VPN of "
                                          "the computer's own), skipping VPN")
                            else:
                                net = network_name(dev)
                                self._log(f"On {net or 'the campus network'}, {self.cfg.host} is reachable directly, "
                                          "skipping VPN")
                        else:
                            why = last_failure()
                            if why and not no_ssh and self.cfg.host:  # what the campus check found
                                self._log(f"{self.cfg.host} can't be reached directly ({why}), so the VPN connects")
                            self._bring_up_vpn(vpn_login or ssh_login, token, vpn_kind if vpn_login else "ssh")
                            self.vpn_used = True
                if self._cancel.is_set():
                    raise VpnError(CANCELLED)
                if self.vpn_setup:
                    # Key setup brought up HPC Hub's own VPN for the key page; leave the card clean (ready for Connect)
                    self.vpn_setup = False
                    self._set(State.DISCONNECTED)
                    return
                if self.vpn_only:
                    self._set(State.CONNECTED, t("backend.connect.vpnOnly"))
                    return
                self._set(State.SIGNING_IN, t("backend.connect.stepSsh", host=self.cfg.host, user=ssh_login.username))
                if not self.cfg.host:
                    raise SshError(t("backend.connect.loginAddressEmpty"))
                # a key this computer doesn't know: shown before any password or key of yours goes there
                from ..core import new_host_key  # only now: it loads asyncssh
                trusted = getattr(self.listener, "trust_server", None)
                new_host_key.settle(self.cfg, ssh_login.username, None if self.auto or not trusted
                                    else lambda key: trusted(self.cfg, key) and not self._cancel.is_set())
                while True:
                    self.ssh = master = new_master(self.cfg, ssh_login.username, self.askpass.env(token), ssh_log,
                                                   ask=on_prompt)
                    try:
                        master.start(cancelled=self._over())
                        break
                    except SshError:
                        if duo_off or not self._start_again("ssh"):
                            raise
                        self.wrong_password = False  # ended by you, whatever it asked last
                        handler_state.update({prompts.PASSWORD: 0, prompts.DUO: 0})
                        past.clear()
                        after_past.clear()
                        duo_no.clear()  # it was about the push before
                self._duo_over()  # approved: the card still says Duo while the limits are read
                self._log("SSH session ready")
                duo_pushes.answered(self.cfg.id)
        except (VpnError, SshError, OSError) as e:
            self._go_on()  # given up: how it ended is nothing the card says
            # OpenSSH's messages come on their own thread, so Duo's words may land after the password was asked again
            errors = list(getattr(self.ssh, "_errors", None) or [])
            if duo_off or any(duo_account_off(line) for line in errors):
                self.wrong_password = False
                if not self._cancel.is_set():
                    self._log("Duo says the account is disabled; the password was taken, so it is kept")
                    self._fail(duo_account_off_message(self.cfg))
                    return
            if down and not self.needs_password:
                self.wrong_password = False
                if not self._cancel.is_set():
                    self._log("The cluster says it is down for maintenance; the password was kept")
                    page = next((u for u in links if "maint" in u.lower()), links[0] if links else "")
                    self._fail(maintenance_message(self.cfg, down[0]), link=page)
                    return
            if expired and not self.needs_password:
                self.wrong_password = False
                if not self._cancel.is_set():
                    self._fail(must_change_message(self.cfg))
                    return
            said_no = duo_no or [why for line in errors if (why := duo_said_no(line))]
            again = handler_state[prompts.PASSWORD] > 1
            duo_last = bool(past) and past[-1] == prompts.DUO
            refused = again or "permission denied" in message(e).lower()  # not a drop, nor a sign-in out of time
            after = after_past or (said_no and (again or duo_last)) or (duo_last and refused)
            if after and not self.needs_password and not self._cancel.is_set():
                self.wrong_password = False
                if after_past and after_past[-1] == prompts.CODE:
                    self._log("The password was right (the code came after it), so it is kept")
                    self._fail(t("backend.connect.codeRefused", name=self.cfg.name))
                elif said_no and said_no[-1] == "timeout":
                    self._log("Duo's request timed out after the right password")
                    self._fail(t("backend.connect.duoTooSlow"))
                elif said_no:
                    self._log("Duo said no after the right password (a denied or unanswered push)")
                    self._fail(duo_denied_message(self.cfg))
                else:
                    # a push refused without Duo's words getting here, or a password refused by a cluster that asks Duo
                    # even after a wrong one: said as either, the password is kept, and nothing is tried again
                    self._log("Refused after Duo, with no word on why (the Duo request or the password)")
                    self._fail(duo_unclear_message(self.cfg))
                return
            if self.wrong_password:
                self._refused("ssh")
            if self.needs_password and not self._cancel.is_set():
                self._log("Signing in again needs your password, which HPC Hub doesn't keep, so it waits for you")
                self._fail(t("backend.connect.needsPassword"))
            elif self.wrong_password and not self._cancel.is_set():
                self._fail(login_refused(self.cfg, ssh_login.username))
            else:
                duo = any(prompts.classify(p) == prompts.DUO for p in asked)
                self._fail(plain(self._no_code_hint(message(e), asked), self.cfg, duo_asked=duo,
                                 username=ssh_login.username, key_new=key_added.lately(self.cfg.id)))
            return
        finally:
            self.askpass.unregister(token)

        self._after_login()

    def _answers_directly(self) -> bool:
        """The login node's SSH server answers without the VPN (on campus). An open port isn't one: off campus,
        right after the VPN failed to start again, a firewall can take the connection on port 22 with no SSH server
        behind it, and the VPN was skipped for a login that could only time out (2026-12-06, from a Windows
        tester's log of 2026-12-05)."""
        return reachable(self.cfg.host, self.cfg.port) and ssh_greets(self.cfg.host, self.cfg.port or 22)

    def _login_still_open(self, live) -> bool:
        """The login answers. After a drop (auto) it is given time: through a short sleep the cluster keeps it open,
        and it answers again once the network (and the VPN) are back. So it is waited for while its ssh still waits
        for the cluster (ServerAlive*, a few minutes), and Duo is asked only when it is really gone.

        A VPN can run and carry nothing (2026-12-15: after a Wi-Fi blip its link to the VPN server was up, but no
        data came through), and then the login can't answer however long it is waited for. So once the VPN has been
        silent for VPN_SILENT while its server answers, openconnect is told once to reconnect with the sign-in it
        has; after as long again without data the wait ends (_stop_for_the_vpn). Before that it is left alone: right
        after a wake or on another Wi-Fi it gets back in by itself, and touching it then cost the VPN and a Duo push
        (2026-12-16). One that can't be told (Windows, the computer's own VPN) is named, and waited for all the time:
        getting back in by itself is all it can do, and then the login needs no Duo. Nobody is asked for Duo in here,
        so a slow approval is never taken for a silent VPN."""
        if link_works(live):
            return True
        why = last_failure()
        if why and why != "the SSH login is gone":  # gone: none from before, the usual first Connect
            self._log(f"The login from before doesn't answer: {why}")
        if not self.auto or not live.alive() or self._vpn_gone():
            return False
        self._set(State.SIGNING_IN, t("backend.connect.pickingUpLogin"))
        self._log("Waiting for the login from before the drop to answer again (no Duo if it does)")
        deadline = time.monotonic() + RIDE_OUT
        since = None  # since when the VPN carries nothing (None: it does, or that can't be told)
        told: bool | None = None  # whether the VPN could be told to reconnect (None: not tried yet)
        named, before = False, self.lost_why  # the card names the VPN while it is waited for
        while time.monotonic() < deadline and not self._cancel.is_set():
            began = time.monotonic()
            if not self._vpn_carries_nothing():
                since = None
                if named and not self._cancel.is_set():
                    named, self.lost_why = False, before
                    self._set(State.SIGNING_IN, t("backend.connect.pickingUpLogin"))
            elif since is None:
                since = began
                self._log(f"The VPN is on and its server answers, but nothing comes through it from {self.cfg.host}")
            elif time.monotonic() - since >= VPN_SILENT:
                if told:
                    self._vpn_silent = True
                    return False
                if told is None:
                    told, since = self._nudge_vpn(), time.monotonic()
                if not told and not named:
                    named, self.lost_why = True, t("backend.connect.lostWhy.vpnSilent")
                    self._set(State.SIGNING_IN, t("backend.connect.vpnSilentWaiting"))
            time.sleep(RIDE_POLL)
            if not live.alive():
                self._log("The cluster ended that login; signing in again")
                return False
            if link_works(live):
                return True
        self._vpn_silent = named and not self._cancel.is_set()
        return False

    def _vpn_carries_nothing(self) -> bool:
        """The login went through a VPN that runs, whose own server answers from here, but only silence comes back
        from the login node through it. With no network (asleep, between two Wi-Fis, a Wi-Fi's sign-in page) the VPN
        server doesn't answer either: that is not the VPN's fault, so False. False too when it can't be told (the
        login node refused or hung up), or you stopped it: then the login is waited for as ever."""
        if not (self.cfg.vpn.enabled and self.vpn_used and self.cfg.host):
            return False
        port = self.cfg.port or 22
        try:
            with cancel_with(self._cancel.is_set):
                if not self.vpn.is_active():
                    return False
                local = tunnels.local_port(self.cfg.host, port)
                host, port = ("127.0.0.1", local) if local else (self.cfg.host, port)
                if not hears_nothing(host, port, timeout=HEAR, forwarded=bool(local)):
                    return False
                gateway = self.cfg.vpn.gateway
                gw = urlsplit(gateway if "//" in gateway else "//" + gateway)
                return (bool(gw.hostname) and vpn_sso.gateway_answers(gw.hostname, gw.port or 443)
                        and not self._cancel.is_set())
        except (OSError, ValueError, VpnError, subprocess.SubprocessError) as e:
            self._log(f"Couldn't tell whether the VPN carries data ({e}); waiting for the login from before")
            return False

    def _nudge_vpn(self) -> bool:
        """Tell HPC Hub's own openconnect, once, to drop its link and get back in with the sign-in it has: no Duo, and
        the login through it goes on. False: not told. The computer's VPN is never touched, and Windows has no way
        to tell it."""
        if self._own_vpn() and self.vpn.nudge():
            self._log("Told the VPN to reconnect with the sign-in it has (no Duo)")
            return True
        self._log("This VPN can't be told to reconnect, so HPC Hub waits for it to do that by itself")
        return False

    def _stop_for_the_vpn(self) -> None:
        """A try by itself found the VPN silent, before and after the nudge (or, where it can't be told, to the end of
        the wait): say so and leave the rest to you. Starting the VPN again ends the login inside it, so SSH's Duo
        would follow: only Reconnect does that. The VPN and the login stay as they are, so a VPN that wakes up later
        still gives the login back with no Duo."""
        self._log("The VPN is still on but nothing comes through it, so HPC Hub stops waiting. Reconnect starts the "
                  "VPN again; if that doesn't help, the cluster itself may be down")
        self.lost_why = t("backend.connect.lostWhy.vpnSilent")
        self.held = self.quiet  # the phone, out of sight: it goes on when you open HPC Hub (a try in sight ends here)
        self._set(State.ERROR, LOST)
        held = getattr(self.listener, "held", None)
        if self.held and held:
            held(self)

    def _hold(self) -> None:
        """A quiet try (by itself after a drop: always on the computer, out of sight on the phone) found the login
        gone: signing in again is left for you (Reconnect, or opening the phone app), so a Duo push never comes that
        you didn't ask for. The card says dropped meanwhile."""
        step = "asks for your code" if self.cfg.second_factor == "code" else "sends a Duo push"
        self._log(f"The login from before is gone and signing in again {step}, so HPC Hub doesn't do it by itself: "
                  "press Reconnect (on the phone: it waits until you open HPC Hub)")
        self._stop_ssh()
        self.held = True
        self._set(State.ERROR, LOST)
        held = getattr(self.listener, "held", None)  # you may have come back meanwhile (api/hub.py)
        if held:
            held(self)

    def _vpn_gone(self) -> bool:
        """The login went through a VPN that is down now (on Linux, NetworkManager ends it when the laptop sleeps),
        and the cluster can't be reached without it: that login can't answer again."""
        try:
            return (self.cfg.vpn.enabled and self.vpn_used and not self.vpn.is_active()
                    and not reachable(self.cfg.host, self.cfg.port, timeout=5))
        except OSError as e:
            self._log(f"Couldn't tell whether the VPN is still up ({e}); waiting for the login from before")
            return False

    def _no_code_hint(self, err: str, asked: list[str]) -> str:
        """A code cluster that refuses before asking anything: the account has no authenticator set up there."""
        if self.cfg.second_factor != "code" or asked or "Permission denied" not in err:
            return err
        if self.cfg.code_setup:
            return t("backend.connect.noAuthenticatorAt", name=self.cfg.name, page=self.cfg.code_setup)
        return t("backend.connect.noAuthenticator", name=self.cfg.name)

    def _after_login(self) -> None:
        """Logged in: use a node that is already running before asking Slurm for a new one."""
        ssh = self.ssh  # read once: the login may end meanwhile
        if ssh:
            ssh.find_slurm()  # Slurm only on a login shell's PATH: use that one
            if getattr(self.cfg, "key_login", False):
                self._limit_phone_key()
        if self.is_server:
            self._server_slurm()
            self._read_admin()
            if not self.runs_slurm:  # no node to ask for: everything runs on the server itself
                self.allocation = None
                self.pick_node = False
                self._set(State.CONNECTED)
                return
        self._read_limits()
        running = self._job_running(self.allocation.job_id) if self.allocation else False
        if running:
            self._log(f"Reusing job {self.allocation.job_id} on {self.allocation.node}")
            self._set(State.CONNECTED)
        elif running is None:  # signed in again but Slurm didn't answer (just after a sleep): keep the node
            self._log(f"Slurm didn't answer, so keeping job {self.allocation.job_id} on {self.allocation.node}; "
                      "it is checked again before use")
            self._set(State.CONNECTED)
        elif self._reuse_running_job():
            self._set(State.CONNECTED)
        elif self._wait_for_earlier_request():  # never a second request while one waits
            pass
        elif self.cfg.request_node_on_connect and self.cfg.ask_node:
            self.allocation = None
            self.pick_node = True  # the UI shows the node's settings; request_node goes on from there
            self._set(State.CONNECTED)
        elif self.cfg.request_node_on_connect:
            self.allocation = None
            self._allocate_safely()
        else:
            self.allocation = None
            self._set(State.CONNECTED)

    def _limit_phone_key(self) -> None:
        """A phone key an older HPC Hub added with no limits gets them (ssh_keys.OPTIONS) at the next sign-in."""
        ssh = self.ssh
        if ssh is None:  # the login ended meanwhile
            return
        try:
            res = ssh.run(ssh_keys.restrict_command(), timeout=20)
        except (subprocess.SubprocessError, OSError) as e:
            self._log(f"Couldn't check the phone's key on the cluster: {type(e).__name__}: {e}")
            return
        if res.returncode:  # its last line: a login's own greetings come before it
            why = ((res.stderr or "").strip().splitlines() or [""])[-1]
            self._log(f"Couldn't check the phone's key on the cluster (exit code {res.returncode}): {why[:1000]}")

    def _server_slurm(self) -> None:
        """A server: what this sign-in found about Slurm is kept, when it changed since Check (or the last one)."""
        found = getattr(self.ssh, "has_slurm", None)
        if found is None or bool(found) == self.cfg.slurm:
            return
        self.cfg.slurm = bool(found)
        self._log("Slurm is on this server now" if found else "Slurm isn't on this server any more")
        save = getattr(self.listener, "save_clusters", None)
        if save:
            try:
                save()
            except OSError as e:  # the card still says it; the next sign-in looks again
                self._log(f"Couldn't save that the server {'has' if found else 'has no'} Slurm: {e}")

    def _read_admin(self) -> None:
        """A server: whether your account there can use sudo (id -nG has sudo, wheel or admin). Only that shows
        People on its card; not known counts as no."""
        self.admin = False
        ssh = self.ssh
        if not ssh:
            return
        try:
            res = ssh.on_login(people.ADMIN_CHECK, timeout=20)
        except (subprocess.SubprocessError, OSError) as e:
            self._log(f"Couldn't read whether your account can use sudo here: {type(e).__name__}: {e}")
            return
        if res.returncode != 0:
            self._log(f"Couldn't read whether your account can use sudo here (exit code {res.returncode}): "
                      f"{(res.stderr or '').strip()[:200]}")
            return
        self.admin = people.is_admin(res.stdout or "")

    def _duo(self, prompt: str, times: int, asking, duo: str = "", step: str = "ssh") -> str | None:
        """Duo asked (the n-th time): answer it the way Settings says (push, phone call, text message, passcode).
        step: whose Duo it is, "vpn" or "ssh" (the waiting window says which, 2026-12-08)."""
        action, text = prompts.duo_action(prompt, duo or self.cfg.duo_answer, times)
        if action == prompts.STOP:
            self._log(f"{text}; stopping to avoid locking the account")
            return None
        if action == prompts.ASK:
            self._set(State.SIGNING_IN, t("backend.duo.typePasscode"))
            return asking(self.listener.code(self, prompt, note=text, auto=False))
        method = prompts.duo_method(duo or self.cfg.duo_answer)
        agreed, self._push_agreed = self._push_agreed, False
        # 2026-12-08: unanswered pushes can lock Duo
        if method != "sms" and not agreed and duo_pushes.ask_first(self.cfg.id) and not self._another_push():
            self._cancel.set()
            return asking(None)
        if self._cancel.is_set():  # stopped while it asked: no push goes out, so none is counted
            return None
        if method != "sms":
            duo_pushes.sent(self.cfg.id)
            self._log(f"Duo {'call' if method == 'phone' else 'push'} sent ({step})")
        if method == "sms":
            self._set(State.SIGNING_IN, t("backend.duo.texting"))
        else:
            wait = t("backend.duo.answerCall") if method == "phone" else t("backend.duo.approvePush")
            self.resend.offer()
            self._set(State.DUO, wait, step)
        return text

    def _bring_up_vpn(self, login: Login, token: str, kind: str = "ssh") -> None:
        if self._cancel.is_set():
            raise VpnError(CANCELLED)
        vpn = self.vpn
        if vpn.is_active():
            self._log("VPN already up")
            return
        self._set(State.VPN, t("backend.connect.stepVpn", gateway=self.cfg.vpn.gateway))
        gw = urlsplit(self.cfg.vpn.gateway if "//" in self.cfg.vpn.gateway else "//" + self.cfg.vpn.gateway)
        if gw.hostname and not reachable(gw.hostname, gw.port or 443, timeout=8):
            if self._cancel.is_set():
                raise VpnError(CANCELLED)
            self._log(f"The VPN server can't be reached: {last_failure() or 'no reason given'}")
            raise VpnError(t("backend.vpn.cantReachServer", server=gw.hostname, host=self.cfg.host))
        if self._cancel.is_set():
            raise VpnError(CANCELLED)
        if not (self.vpn_only or self.vpn_setup or sys.platform == "android" or vpn_local.is_local(vpn)):
            self._log(f"HPC Hub's own VPN can't run here ({vpn_local.missing()}), so the system's VPN connects")
        vpn.ensure_profile()
        resumed = vpn.resume(cancelled=self._over())
        if resumed:  # the sign-in from before the drop still works (HPC Hub's own VPN): no Duo
            self._log("VPN connected again with the sign-in it had, so no Duo")
            return
        env = self.askpass.env(token)

        def sign_in(duo: str = "") -> dict[str, str]:
            return vpn.authenticate(
                login.username, lambda: self._password(login, kind),
                ask=lambda prompt: self.listener.ask(self, prompt),
                on_duo=lambda: None,
                cancelled=self._over(),
                env=env,
                duo=lambda prompt, times: self._duo(prompt, times, lambda a: a, duo, step="vpn"),
            )

        try:
            while True:
                try:
                    auth = sign_in()
                    break
                except VpnError:
                    if self._start_again("vpn"):
                        continue
                    if getattr(vpn, "password_refused", False):
                        self._refused(kind)
                    if not vpn.sms_sent or self._cancel.is_set():
                        raise
                    # a VPN without a menu fails on "sms" and texts the codes: sign in again with one of them
                    self._log("vpn: Duo texted passcodes; signing in again with one")
                    auth = sign_in(prompts.TEXTED)
                    break
        except NeedsWebLogin:
            if self._cancel.is_set():
                raise VpnError(CANCELLED)
            self._duo_over()  # a page of its own: no push of ours waits there
            auth = self._web_vpn_login(login)
        if self._cancel.is_set():
            raise VpnError(CANCELLED)
        self._push_agreed = False  # it was for the VPN's push only
        self._set(State.VPN, t("backend.vpn.startingTunnel"))
        vpn.up(auth, cancelled=self._over())
        self._log("VPN connected")
        duo_pushes.answered(self.cfg.id)
        if not self.vpn_only:
            self._wait_for_tunnel()

    def _through_vpn(self) -> bool:
        """The login node answers through the VPN that is up: through HPC Hub's own tunnel its SSH server greets,
        else the port opens."""
        port = self.cfg.port or 22
        for attempt in range(VPN_CHECKS):
            if self._cancel.is_set():
                return True  # stopping: nothing to start again
            local = tunnels.local_port(self.cfg.host, port)
            if ssh_answers(local, timeout=8) if local else reachable(self.cfg.host, port, timeout=5):
                return True
            if self._cancel.is_set():
                return True  # stopping: nothing to start again
            if attempt + 1 < VPN_CHECKS:
                self._cancel.wait(2)
        return False

    def _resume_vpn(self) -> bool:
        """The VPN is up but the login node doesn't answer through it, and never will (openconnect stayed up on a
        dead tunnel after the network dropped, 2026-11-27): start it again, with the sign-in it had if it can.
        False: it is down now, and the sign-in (once) comes next."""
        self._log(f"The VPN is up, but {self.cfg.host} doesn't answer through it. Starting the VPN again.")
        self._set(State.VPN, t("backend.vpn.startingAgain"))
        vpn = self.vpn
        if vpn.resume(cancelled=self._over()):
            self._log("VPN connected again, with the same sign-in")
            return True
        self._go_on()  # the VPN may be the next sign-in's by now
        try:
            vpn.down()
        except OSError as e:  # the helper's VpnError goes on to the card, as before
            self._log(f"VPN down failed: {e}")
        return False

    def _wait_for_tunnel(self) -> None:
        """Windows and macOS put the tunnel's routes in place a moment after the VPN reports up. An SSH started at
        once leaves through the normal network, where the cluster turns it away, and hangs about 20 s before it
        fails, so the first Connect failed and the second worked. So: short tries until the login node answers
        (through the tunnel by then), at most VPN_ROUTE_WAIT; after that SSH goes ahead and says what is wrong."""
        if not self.cfg.host or tunnels.local_port(self.cfg.host, self.cfg.port or 22):
            return  # no host, or a tunnel of HPC Hub's own (phone, Windows without admin): it already answered
        deadline = time.monotonic() + VPN_ROUTE_WAIT
        while not self._cancel.is_set():
            if reachable(self.cfg.host, self.cfg.port or 22, timeout=2):
                return
            if time.monotonic() >= deadline:
                self._log(f"{self.cfg.host} doesn't answer through the VPN yet; trying anyway")
                return
            self._cancel.wait(0.5)

    def _web_vpn_login(self, login: Login) -> dict[str, str]:
        ua = self.cfg.vpn.useragent or "AnyConnect Linux_64 4.10.07061"
        try:
            start = vpn_sso.start(self.cfg.vpn.gateway, ua)
            if not start:
                raise VpnError(t("backend.vpn.noWebSignIn"))
            if self.auto:  # nobody asked for a browser window: Reconnect opens it when you are there
                self._log("The VPN wants you to sign in on a web page; press Reconnect to do that")
                raise VpnError(LOST)
            self._log("vpn: web sign-in")
            profile = self.listener.pick_browser(self)
            if profile == chrome_window.CHOICE:
                self._set(State.DUO, t("backend.vpn.signInChrome"), "vpn")
            else:
                self._set(State.DUO, t("backend.vpn.signInPage"), "vpn")
            began = time.monotonic()
            token, err = self.listener.web_login(self, start, login, profile)
            if not token:
                raise VpnError(err or t("backend.vpn.signInCancelled"))
            self._log(f"vpn: signed in ({round(time.monotonic() - began)} s)")
            cookie, host = vpn_sso.finish(start, token, ua)
            pin = vpn_sso.server_pin(host, urlsplit(start.gateway_url).port or 443)
        except vpn_sso.SsoError as e:
            raise VpnError(message(e)) from e
        return {"COOKIE": cookie, "HOST": host, "FINGERPRINT": pin}

    def _stop_ssh(self) -> None:
        """End the SSH login, if there is one. A failure to end it is logged, not raised: Disconnect, or a connect that
        failed, must still reach its end, or the card stayed at Disconnecting (or busy) for good (2026-12-06)."""
        with self._card():
            ssh, self.ssh = self.ssh, None
        if ssh:
            try:
                ssh.stop()
            except Exception as e:  # noqa: BLE001 - it is going away either way; the log says what went wrong
                self._log(f"Ending the SSH login failed: {type(e).__name__}: {e}")

    def _fail(self, message: str, link: str = "") -> None:
        self._log(message)
        self._stop_ssh()
        if self._cancel.is_set():
            self._log(CANCELLED)
            self._set(State.DISCONNECTED, CANCELLED)
        else:
            self._set(State.ERROR, message, link=link)

    def _disconnect(self) -> None:
        self._set(State.DISCONNECTING)
        if self.ssh:
            # Disconnect never ends your node: the job runs on (its terminals and agents with it) and connecting
            # again takes it back. Release node does that, on purpose. (2026-12-01: the phone's Disconnect, and the
            # desktop's, released a node HPC Hub had asked for: "I can't believe you did that".)
            if self.allocation:
                self._log(f"Leaving your job {self.allocation.job_id} running on {self.allocation.node}; "
                          "Release node ends it")
            self._stop_ssh()
        self.allocation = None
        if self.vpn_used:
            self.vpn_used = False
            try:
                self.vpn.down()
            except (OSError, VpnError, subprocess.SubprocessError) as e:
                # 2026-12-06: the helper's VpnError, or nmcli's timeout, went past this and ended the disconnect
                # thread, so the card stayed at Disconnecting
                self._log(f"VPN down failed: {e}")
        self.vpn_only = False
        self.vpn_setup = False
        self._set(State.DISCONNECTED)
