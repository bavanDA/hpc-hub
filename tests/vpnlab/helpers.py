"""What the lab's tests share: the app's side of a cluster session (the window that shows the card, asks for codes
and shows the web sign-in), and waiting on events rather than sleeping."""

import os
import threading
import time
import urllib.parse

import pytest

from hpc_hub.connect.askpass_server import AskpassServer
from hpc_hub.connect.session import ClusterSession, State
from hpc_hub.core.credentials import Login

from .browser import Browser

DONE = (State.CONNECTED, State.ERROR, State.DISCONNECTED)


def wait_for(check, timeout: float = 30, every: float = 0.5, what: str = ""):
    deadline = time.monotonic() + timeout
    while True:
        got = check()
        if got or time.monotonic() > deadline:
            if not got and what:
                pytest.fail(f"{what} (waited {timeout:g} s)")
            return got
        time.sleep(every)


class App:
    """The window, as far as a session sees it: it records each state and log line, answers code questions from
    `codes`, and does the web sign-in in the lab's browser, as the app's sign-in page would."""

    def __init__(self):
        self.states: list[State] = []
        self.details: list[str] = []
        self.lines: list[str] = []
        self.asked: list[str] = []
        self.codes: list[str] = []
        self.web: list[str] = []  # each web sign-in's login URL
        self.held_count = 0
        self.refused: list[str] = []  # each password the session said was refused ("ssh" or "vpn")
        self.done = threading.Event()

    def state_changed(self, s):
        self.states.append(s.state)
        self.details.append(str(s.detail))
        if s.state in DONE:
            self.done.set()

    def log(self, s, line):
        self.lines.append(str(line))

    def ask(self, s, prompt):
        self.asked.append(prompt)
        return None

    def code(self, s, prompt, note="", auto=True):
        self.asked.append(prompt)
        return self.codes.pop(0) if self.codes else None

    def pick_browser(self, s):
        return ""

    def confirm(self, s, title, text, **_):
        self.asked.append(f"{title}: {text}")
        return True

    def trust_server(self, cfg, key):
        return True

    def held(self, s):
        self.held_count += 1

    def password_refused(self, s, kind):
        """The app forgets that saved password and asks for it again (api/methods/logins.password_refused)."""
        self.refused.append(kind)

    def lost(self, s):
        pass

    def web_login(self, s, start, login, profile):
        """The app's sign-in page (Windows, macOS, the phone): open the login URL, sign in, and read the token
        cookie when the final URL is reached; an error cookie there is the gateway's no."""
        self.web.append(start.login_url)
        final = urllib.parse.urlsplit(start.final_url)
        b = Browser(os.environ.get("LAB_CA", ""), login.username, login.password, log=self.lines.append)

        def done(url: str) -> bool:
            u = urllib.parse.urlsplit(url)
            return (u.hostname, u.path) == (final.hostname, final.path)

        end = b.open(start.login_url, done)
        if not end:
            return None, "The sign-in page didn't finish"
        error = b.cookie(final.hostname or "", start.error_cookie)
        if error:
            return None, error
        return b.cookie(final.hostname or "", start.token_cookie), ""


class Session:
    """One cluster card: its session, the app around it, and the askpass server SSH and the sign-in window use."""

    def __init__(self, hub, cfg):
        self.askpass = AskpassServer()
        self.askpass.start()
        self.app = App()
        self.s = ClusterSession(cfg, self.askpass, self.app)
        hub.sessions.append(self)

    def connect(self, password: str, vpn_password: str | None = None, wait: float = 150, **how) -> State:
        self.app.done.clear()
        # as the app does it (api/methods/logins.for_connect): the VPN gets the SSH login, or its own
        vpn_login = Login("jdoe", password if vpn_password is None else vpn_password)
        self.s.connect(Login("jdoe", password), vpn_login if self.s.cfg.vpn.enabled else None, **how)
        if not self.app.done.wait(wait):
            pytest.fail(f"the connect never ended; last lines:\n{self.said(40)}")
        return self.s.state

    def said(self, last: int = 0) -> str:
        return "\n".join(self.app.lines[-last:] if last else self.app.lines)

    def disconnect(self, wait: float = 30) -> None:
        done = threading.Event()
        self.s.disconnect(on_done=done.set)
        done.wait(wait)

    def close(self) -> None:
        if self.s.state != State.DISCONNECTED:
            self.disconnect()
        self.askpass.stop()


def key(text) -> str:
    """The text key of a card's message (core/text.Text), or the message itself when it has none."""
    return getattr(text, "key", "") or str(text)
