"""The app's Hub with a terminal where the window was: each sign-in's changes and questions go to the command that
started it, and to no other."""

import json
import queue
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from ..api.hub import Hub
from ..connect import vpn_local
from ..connect.session import ClusterSession
from ..connect.vpn import Vpn, VpnError
from ..core.text import t

NO_BROWSER = "/nonexistent/hpc-hub-has-no-browser-here"
TOKEN_MAX = 4000  # a terminal cuts a line at 4095


class NoSystemVpn(Vpn):
    """In place of the server's own VPN: that one would need its administrator, and could cut off the SSH login you
    came in with."""

    def is_active(self) -> bool:
        return False

    def ensure_profile(self) -> None:
        raise VpnError(t("backend.engine.noVpn", name=self.cfg.name, why=vpn_local.missing()))


class EngineSession(ClusterSession):
    @property
    def vpn(self) -> Vpn:
        vpn = super().vpn
        if vpn_local.is_local(vpn):
            # openconnect fails at once to start a browser that isn't there, and the session goes on with web_login.
            # Given none, it would look for the server's own and wait minutes for it
            vpn.external_browser = NO_BROWSER
        return vpn

    def _system_vpn(self) -> Vpn:
        return NoSystemVpn(self.cfg, self._log)


class SignIn:
    """The command that started a sign-in: what it is told and asked waits in events for its thread."""

    def __init__(self, remember: bool):
        self.remember = remember
        self.events: queue.Queue[tuple[str, dict]] = queue.Queue()


class EngineHub(Hub):
    Session = EngineSession

    def __init__(self, _emit=None):
        super().__init__(self._told)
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

    def pick_browser(self, s: ClusterSession) -> str:
        return ""

    def web_login(self, s: ClusterSession, start, login, profile: str = "", title: str = "",
                  note: str = "") -> tuple[str, str]:
        """The VPN signs in on a web page: you open it on your own computer, and bring back the token it ends with."""
        if not start.login_url.startswith("https://"):
            return "", t("backend.engine.webNotSafe")
        typed = self.question("web-login", {"cluster": s.cfg.id, "name": s.cfg.name, "url": start.login_url,
                                            "cookie": start.token_cookie})
        token = (typed or "").strip().removeprefix(f"{start.token_cookie}=")
        if not token:
            return "", t("backend.vpn.signInCancelled")
        if len(token) > TOKEN_MAX or not token.isascii() or not token.isprintable() or set(token) & set(" ;,\""):
            return "", t("backend.engine.webNotToken", cookie=start.token_cookie)
        return token, ""
