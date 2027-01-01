"""In-app browser for VPN single sign-on (SAML), started by openconnect --external-browser.

Fills the saved username/password once; you approve Duo on your phone.
Standalone: only gi + stdlib, run with python3 -I.
"""

import importlib.util
import json
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import GLib, Gtk, WebKit  # noqa: E402


def web_dir() -> Path:
    """Cookies of the sign-in pages, like core/paths.web_dir (Linux only here): this file runs alone, as source,
    from the packaged app too, so it can't import hpc_hub."""
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    path = Path(base) / ("hpc-hub-test" if os.environ.get("HPC_HUB_TEST_APP") == "1" else "hpc-hub") / "web"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


# One step per call: email page -> Next, password page -> Sign in. Returns what it did.
STEP_JS = """
(function (u, p, doneUser, donePass) {
  // you used the page yourself while it was being filled in: HPC Hub stops and leaves the rest to you
  if (window.hpchubYours) return 'off';
  const shown = el => el && el.offsetParent !== null && !el.disabled;
  const pick = sel => [...document.querySelectorAll(sel)].find(shown);
  const set = (el, v) => {
    el.focus();
    // native setter + the events typing makes, so React/Backbone pages (Okta, Microsoft) take the value
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, v);
    el.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: v}));
    el.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true, key: 'End'}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
    el.dispatchEvent(new Event('blur'));
  };
  // press Next / Sign in a moment later, once the page has taken the value ("cannot be left blank" otherwise)
  const submit = (el, v) => setTimeout(() => {
    if (window.hpchubYours) return;  // you clicked or typed meanwhile: it's yours to send
    // the page shows what is in the password box: it was emptied then, and nothing is typed back in or sent
    if (v === p && el.type !== 'password') return;
    if (el.value !== v) {
      if (v === p) filled.add(el);  // typed in again: still the app's, so still emptied when shown
      set(el, v);
    }
    const btn = pick('#idSIButton9, button[type=submit], input[type=submit]');
    if (btn) btn.click();
    else if (el.form) el.form.requestSubmit ? el.form.requestSubmit() : el.form.submit();
    setTimeout(wipe, 3000);  // sent: the saved password doesn't stay in the box, even if the page stays
  }, 700);
  // The saved password is never shown (owner, 2026-12-02: someone at the computer could see it). A box the app
  // typed it into is emptied when it stops being a password box ("show password"), 3 s after Sign in, and when you
  // click or type in that box yourself (you type the password then). Any click or key of yours stops the filling
  // in. What you typed is yours and stays, and so does a box you send with Sign in or Enter (2026-12-04: every
  // click emptied the box, so Sign in sent it empty: "It make the password section empty!").
  const filled = window.hpchubFilled || (window.hpchubFilled = new WeakSet());
  const clear = el => {
    filled.delete(el);
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, '');
    el.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const ours = el => filled.has(el) && el.value === p;
  const wipe = () => document.querySelectorAll('input').forEach(el => { if (ours(el)) clear(el); });
  const guard = () => {
    if (window.hpchubGuard) return;
    window.hpchubGuard = true;
    const yours = e => {
      if (!e.isTrusted) return;
      window.hpchubYours = true;
      const sends = e.type === 'keydown' && (e.key === 'Enter' || e.key === 'Tab');
      if (ours(e.target) && !sends) clear(e.target);
    };
    addEventListener('pointerdown', yours, true);
    addEventListener('keydown', yours, true);
    // emptied the moment the box stops being a password box, before the page draws it again (2026-12-07: a check
    // every 100 ms left it readable for a moment, longer on a slow or throttled page); the check stays as a backup
    new MutationObserver(changes => changes.forEach(c => {
      if (ours(c.target) && c.target.type !== 'password') clear(c.target);
    })).observe(document, {subtree: true, attributes: true, attributeFilter: ['type']});
    setInterval(() => document.querySelectorAll('input').forEach(el => {
      if (ours(el) && el.type !== 'password') clear(el);
    }), 100);
  };
  const user = pick('input[name=loginfmt], input[type=email], input[name=username], ' +
                    'input#username, input[name=j_username], input[name=identifier]');
  const pw = pick('input[type=password]');
  if (pw && p && !donePass) {
    if (user && u && !user.value) set(user, u);
    guard(); set(pw, p); filled.add(pw); submit(pw, p); return 'pass';
  }
  if (!pw && user && u && !doneUser) { set(user, u); submit(user, u); return 'user'; }
  // no password known (Remember password off): the username only, not sent, and you type the password
  if (pw && !p && user && u && !doneUser) { if (!user.value) set(user, u); return 'user'; }
  return '';
})(%s, %s, %s, %s);
"""


def ask_app(prompt: str) -> str | None:
    path = os.environ.get("HPC_HUB_ASKPASS_SOCK")
    token = os.environ.get("HPC_HUB_ASKPASS_TOKEN")
    if not path or not token:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(30)
            s.connect(path)
            s.sendall(json.dumps({"token": token, "prompt": prompt}).encode() + b"\n")
            reply = json.loads(s.makefile("rb").readline() or b"{}")
    except (OSError, ValueError) as e:  # no filling in then: you type the login yourself
        sys.stderr.write(f"hpc-hub-sso: HPC Hub didn't answer ({type(e).__name__}: {e})\n")
        return None
    return reply.get("answer") if isinstance(reply, dict) and reply.get("ok") else None


# Sign-in hosts outside the university's own site that may get the password. Okta only as the university's own
# tenant (njit.okta.com for vpn.njit.edu): anyone can make a free one.
SIGN_IN_HOSTS = ("login.microsoftonline.com", "login.microsoft.com", "accounts.google.com")


def _psl():
    """psl.py next to this file, loaded by its path: run alone (python3 -I), this file can't import hpc_hub."""
    try:
        spec = importlib.util.spec_from_file_location("hpc_hub_sso_psl", Path(__file__).with_name("psl.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.registrable
    except (OSError, ImportError, AttributeError) as e:  # then each host is only its own site
        sys.stderr.write(f"hpc-hub-sso: no public suffix list ({type(e).__name__}: {e})\n")
        return lambda host: (host or "").strip().lower().rstrip(".")


_registrable = _psl()


def site(host: str) -> str:
    """The part of a host name one owner holds, by the Public Suffix List (psl.py): vpn.njit.edu -> njit.edu,
    vpn.ox.ac.uk -> ox.ac.uk, jdoe.github.io -> jdoe.github.io; "" for a public suffix itself (github.io)."""
    return _registrable(host)


def may_fill(uri: str, start: str) -> bool:
    """Type the password only over https, on the sign-in start page's own host or site or a known sign-in host,
    so a link or redirect to another site never gets it (nor a neighbour on a shared suffix). A
    host under the site counts only when its own site is that site: a public suffix under it (student pages) is
    someone else's."""
    page = urlparse(uri)
    host, start_host = (page.hostname or "").lower(), (urlparse(start).hostname or "").lower().rstrip(".")
    home = site(start_host)
    if page.scheme != "https" or not host:
        return False
    okta = f"{home.split('.')[0]}.okta.com" if home else ""
    return (host in (*SIGN_IN_HOSTS, okta) or bool(start_host) and host == start_host
            or bool(home) and site(host) == home)


DUO_SITE = "duosecurity.com"
DUO_LATE = 4000  # ms from the password to Duo's push, on a page that shows Duo inside itself


def is_duo(uri: str) -> bool:
    """Duo's own page (api-....duosecurity.com), which sends the push when it opens."""
    return ("." + (urlparse(uri).hostname or "").lower()).endswith("." + DUO_SITE)


SETTLE = 2800  # ms to wait before typing into a freshly loaded page (sign-in pages finish their scripts late)
POLL = 800


class AutoFill:
    """Fills username, then password, once each, on sign-in pages of the start page's site (see may_fill)."""

    def __init__(self, view: WebKit.WebView, start: str, username: str, password: str, on_sent=lambda: None):
        self.view, self.start, self.username, self.password, self.on_sent = view, start, username, password, on_sent
        self.done = {"user": False, "pass": False}
        self.timer = 0
        self.off = False  # you clicked a link yourself ("forgot password"...): from then on you type
        view.connect("decide-policy", self._policy)

    def _policy(self, _view, decision, kind) -> bool:
        if kind == WebKit.PolicyDecisionType.NAVIGATION_ACTION:
            action = decision.get_navigation_action()
            if action.get_navigation_type() == WebKit.NavigationType.LINK_CLICKED and action.is_user_gesture():
                self.off = True
        return False  # WebKit decides as usual

    def _fills(self) -> bool:
        """Something is left to fill in: the password, or with none known (Remember password off) the username."""
        return not self.done["pass"] and (bool(self.password) or (bool(self.username) and not self.done["user"]))

    def page_loaded(self) -> None:
        if self._fills() and not self.timer:
            self._later(SETTLE)

    def _later(self, ms: int) -> None:
        self.timer = GLib.timeout_add(ms, self._step)

    def _step(self) -> bool:
        self.timer = 0
        if not self._fills() or self.off:
            return False
        if not may_fill(self.view.get_uri() or "", self.start):
            self._later(POLL)  # not a page we trust with the password; it may redirect to one
            return False
        script = STEP_JS % (json.dumps(self.username), json.dumps(self.password),
                            json.dumps(self.done["user"]), json.dumps(self.done["pass"]))
        self.view.evaluate_javascript(script, -1, None, None, None, self._stepped, None)
        return False

    def _stepped(self, view, result, _data) -> None:
        try:
            did = view.evaluate_javascript_finish(result).to_string()
        except GLib.Error:  # quiet: the page changed meanwhile; it is looked at again soon (POLL)
            did = ""
        if did == "off":  # you used the page yourself: no more filling in
            self.off = True
        elif did in self.done:
            self.done[did] = True
            if did == "pass":
                self.on_sent()
                return
            self._later(SETTLE)  # after the username, let the password page settle before typing
        elif not self.timer:
            self._later(POLL)  # no field yet: look again soon


_session = None


def web_session() -> "WebKit.NetworkSession":
    """One saved browser profile for VPN sign-ins (cookies kept between runs)."""
    global _session
    if _session is None:
        d = web_dir()
        _session = WebKit.NetworkSession.new(str(d / "data"), str(d / "cache"))
        _session.get_cookie_manager().set_persistent_storage(str(d / "cookies.sqlite"),
                                                             WebKit.CookiePersistentStorage.SQLITE)
    return _session


class SsoWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application, url: str):
        super().__init__(application=app, title="VPN sign-in", default_width=520, default_height=720)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.status = Gtk.Label(label="Signing in… approve the Duo push on your phone when it arrives.")
        self.status.set_wrap(True)
        self.status.set_margin_top(8)
        self.status.set_margin_bottom(8)
        box.append(self.status)

        self.view = WebKit.WebView(network_session=web_session())
        self.view.set_vexpand(True)
        self.view.connect("load-changed", self.on_load)
        box.append(self.view)
        self.set_child(box)
        self.fill = AutoFill(self.view, url, ask_app("hpc-hub:sso-username") or "",
                             ask_app("hpc-hub:sso-password") or "",
                             self.password_sent)
        self.told = False  # HPC Hub knows the push is on its way
        self.view.load_uri(url)

    def password_sent(self) -> None:
        self.status.set_label("Password sent. Approve Duo on your phone.")
        GLib.timeout_add(DUO_LATE, self.push_sent)

    def push_sent(self) -> bool:
        """Tell HPC Hub, once: it offers to send the push again from now on (session.py SSO_PUSH)."""
        if not self.told:
            self.told = True
            ask_app("hpc-hub:sso-push")
        return False

    def on_load(self, view: WebKit.WebView, event: WebKit.LoadEvent) -> None:
        if event != WebKit.LoadEvent.FINISHED:
            return
        uri = view.get_uri() or ""
        if urlparse(uri).hostname in ("localhost", "127.0.0.1"):
            self.told = True  # no push is waiting any more
            self.status.set_label("Signed in. Connecting…")
            GLib.timeout_add(1500, self.close)
            return
        if is_duo(uri):
            self.push_sent()
        self.fill.page_loaded()


def main() -> int:
    if len(sys.argv) < 2:
        return 1
    url = sys.argv[1]
    app = Gtk.Application(application_id=None)
    app.connect("activate", lambda a: SsoWindow(a, url).present())
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
