"""The app's Hub with a terminal where the window was: each sign-in's changes and questions go to the command that
started it, and to no other."""

import json
import os
import queue
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from urllib.parse import urlsplit

from ..api.hub import Hub
from ..connect import vpn_android, vpn_local
from ..connect.askpass_server import AskpassServer
from ..connect.session import ClusterSession, GivenUp
from ..connect.state import State
from ..connect.vpn import NO_IPV6, PORT, Vpn, VpnError
from ..core.credentials import Login
from ..core.paths import ASKPASS_BIN
from ..core.text import t

NO_BROWSER = "/nonexistent/hpc-hub-has-no-browser-here"
PYTHON = "/usr/bin/python3"  # what ASKPASS_BIN runs with
BACK = PORT  # openconnect's port on localhost, where the sign-in's last page sends the browser
TOKEN_MAX = 4000  # a terminal cuts a line at 4095


class NoSystemVpn(Vpn):
    """In place of the server's own VPN: that one would need its administrator, and could cut off the SSH login you
    came in with."""

    def is_active(self) -> bool:
        return False

    def ensure_profile(self) -> None:
        raise VpnError(t("backend.engine.noVpn", name=self.cfg.name, why=vpn_local.missing()))


class PageLink:
    """The askpass server as the session uses it. Here only openconnect's "browser" asks over it (ASKPASS_BIN), with the
    address of the sign-in page: that goes to the terminal, and never to what answers passwords."""

    def __init__(self, session: "EngineSession", askpass: AskpassServer):
        self.session, self.server = session, askpass
        self.unregister = askpass.unregister

    def env(self, token: str) -> dict:
        """openconnect's messages are read (vpn.NO_PORT), so it says them in English on any server."""
        return {**self.server.env(token), "LC_ALL": "C.UTF-8", "LANGUAGE": ""}

    def register(self, _answers) -> str:
        return self.server.register(self._opened)

    def _opened(self, url: str) -> str | None:
        if self.session.listener.open_page(self.session, url):
            return ""
        self.session._log("The VPN's sign-in page could not be shown")
        return None


class EngineSession(ClusterSession):
    paste = False  # the token is copied by hand: openconnect waits for no page on a port of this server
    paste_why = ""  # said to the person when they didn't ask for it

    def __init__(self, cfg, askpass, listener):
        super().__init__(cfg, askpass, listener)
        self.askpass = PageLink(self, askpass)

    @property
    def vpn(self) -> Vpn:
        vpn = super().vpn
        if vpn_local.is_local(vpn):
            # given a browser that isn't there, openconnect fails at once and the session goes on with web_login.
            # Given none, it would look for the server's own and wait minutes for it
            by_hand = self.paste or not os.access(PYTHON, os.X_OK)
            vpn.external_browser = NO_BROWSER if by_hand else str(ASKPASS_BIN)
            vpn.without_port = self._without_port
        return vpn

    def _without_port(self, why: str) -> None:
        """openconnect couldn't wait on BACK, which it finds out before it shows a link: on to web_login."""
        if not self.paste:
            key = "portTaken" if "in use" in why else "portNoIpv6" if NO_IPV6.search(why) else "portFailed"
            self.paste_why = t(f"backend.engine.{key}", port=BACK, why=why)

    def _system_vpn(self) -> Vpn:
        return NoSystemVpn(self.cfg, self._log)

    # -- compute nodes: the engine asks for none, whatever the settings say, and takes up none of another computer's --
    def _after_login(self) -> None:
        ssh = self.ssh  # read once: the login may end meanwhile
        if ssh:
            ssh.find_slurm()  # Slurm only on a login shell's PATH: commands get that one
        self.allocation, self.pick_node = None, False
        self._set(State.CONNECTED)

    def _reuse_running_job(self, quiet: bool = False) -> bool:
        return False

    def _wait_for_earlier_request(self) -> bool:
        return False

    def _allocate_safely(self, profile=None, fresh: bool = False) -> None:
        self._log("The engine asks for no compute node")

    # -- the password ------------------------------------------------------------------------------------------------
    def _connect(self, ssh_login: Login, vpn_login: Login | None) -> None:
        """The sign-in, and then its password is let go: the open login keeps what answered its questions."""
        try:
            super()._connect(ssh_login, vpn_login)
        finally:
            for login in (ssh_login, vpn_login):
                if login:
                    login.password = ""
            with suppress(GivenUp):  # then the open login is a newer sign-in's
                self._go_on()
                if ssh := self.ssh:  # read once, as above
                    ssh.ask = None

    def _disconnect(self) -> None:
        """Its VPN too when the sign-in didn't end in time and hadn't said yet that it is up. Only an openconnect that
        this engine started: one that runs for the cluster can be the app's, which leaves it up when it closes."""
        began = vpn_android._started.get(self.cfg.id)
        self.vpn_used = self.vpn_used or began is not None and began.poll() is None
        super()._disconnect()


class SignIn:
    """The command that started a sign-in: what it is told and asked waits in events for its thread."""

    def __init__(self, remember: bool):
        self.remember = remember
        self.events: queue.Queue[tuple[str, dict]] = queue.Queue()


class EngineHub(Hub):
    Session = EngineSession

    def __init__(self, _emit=None):
        super().__init__(self._told)
        # a cluster that takes SSH keys only, or a server you added, has no password for a terminal to ask
        self.key_only = {c.id: c.name for c in self.clusters if c.is_server or c.key_page and not c.password_too}
        self.clusters = [c for c in self.clusters if c.id not in self.key_only]
        self.passwords: dict = {}  # typed for the sign-in that runs (methods/logins.py), forgotten when it ends
        self._sign_ins: dict[str, SignIn] = {}
        self._turn = threading.Lock()

    @contextmanager
    def signing_in(self, cluster: str, remember: bool) -> Iterator[SignIn]:
        """This command's sign-in, the only one to that cluster."""
        with self._turn:
            if cluster in self._sign_ins:
                raise RuntimeError(t("backend.engine.busy", name=self.session(cluster).cfg.name))
            mine = self._sign_ins[cluster] = SignIn(remember)
        try:
            yield mine
        finally:
            with self._turn:
                del self._sign_ins[cluster]
            for key in [k for k in self.passwords if k[0] == cluster]:
                self.passwords.pop(key, None)

    def _told(self, name: str, data: dict | None = None) -> None:
        """The Hub's events (any thread)."""
        data = data or {}
        if name == "session" and (to := self._sign_ins.get(data["id"])):
            to.events.put(("state", {"state": data["state"], "detail": data["detail"], "duo_for": data["duo_for"]}))
        elif name == "question":
            if to := self._sign_ins.get(data.get("cluster", "")):
                to.events.put(("ask", data))
            else:  # nobody is there to answer
                self.answer(data["id"], None)

    def reply(self, to: SignIn, question: dict, answer: str | None) -> None:
        """What was typed for a question. A password goes on with whether to save it (logins._answer)."""
        if answer and "remember" in question:
            answer = json.dumps({"password": answer, "remember": to.remember})
        self.answer(question["id"], answer or None)

    def save_clusters(self) -> None:
        """The engine changes no settings: what connect was told (--duo) holds for that sign-in."""

    def before_sleep(self) -> None:
        """No window to wait for."""

    def open_page(self, s: ClusterSession, url: str) -> bool:
        """openconnect wants this page opened, and waits on BACK for the browser to come back."""
        to = self._sign_ins.get(s.cfg.id)
        if not to or not url.startswith("https://") or not url.isprintable() or " " in url:
            return False
        to.events.put(("page", {"name": s.cfg.name, "url": url, "site": urlsplit(url).hostname or "", "port": BACK}))
        return True

    def pick_browser(self, s: ClusterSession) -> str:
        return ""

    def web_login(self, s: ClusterSession, start, login, profile: str = "", title: str = "",
                  note: str = "") -> tuple[str, str]:
        """The VPN signs in on a web page: you open it on your own computer, and bring back the token it ends with."""
        if not start.login_url.startswith("https://"):
            return "", t("backend.engine.webNotSafe")
        typed = self.question("web-login", {"cluster": s.cfg.id, "name": s.cfg.name, "url": start.login_url,
                                            "why": getattr(s, "paste_why", ""),
                                            "site": urlsplit(start.login_url).hostname or "",
                                            "last": urlsplit(start.final_url or start.gateway_url).hostname or "",
                                            "cookie": start.token_cookie})
        token = (typed or "").strip().removeprefix(f"{start.token_cookie}=")
        if not token:
            return "", t("backend.vpn.signInCancelled")
        if len(token) > TOKEN_MAX or not token.isascii() or not token.isprintable() or set(token) & set(" ;,\""):
            return "", t("backend.engine.webNotToken", cookie=start.token_cookie)
        return token, ""
