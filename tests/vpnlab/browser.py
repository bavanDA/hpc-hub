"""A sign-in window without a screen, for the VPN lab: it stands in for HPC Hub's own (bin/hpc-hub-sso, which is
connect/sso.py in GTK WebKit) where there is no display, and for the app's sign-in page on Windows and macOS
(the session's web_login). It does what that window does: asks HPC Hub for the saved username and password
(hpc-hub:sso-username, hpc-hub:sso-password over the askpass socket), fills them into the same fields the window's
fill-in script picks (sso.py STEP_JS), says when Duo's page is up (hpc-hub:sso-push), and follows the pages until
the sign-in hands its result back. A "Stay signed in?" page is answered Yes, as the person at the window would.

As openconnect's --external-browser it runs alone: python3 -I browser.py URL (standard library only).
LAB_CA: the lab's certificate authority. LAB_BROWSER: fill (default), close (the person closes the window at once),
stall (the window stays open and nobody signs in)."""

import http.cookiejar
import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

USER_FIELDS = ("loginfmt", "username", "identifier", "j_username")  # sso.py STEP_JS, plus input[type=email]
SUBMIT_IDS = ("idSIButton9",)


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms: list[dict] = []
        self.refresh = ""
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "form":
            self.forms.append({"action": a.get("action", ""), "method": a.get("method", "get").lower(),
                               "inputs": [], "buttons": []})
        elif tag == "input" and self.forms:
            kind = a.get("type", "text").lower()
            (self.forms[-1]["buttons"] if kind in ("submit", "button") else self.forms[-1]["inputs"]).append(
                {"name": a.get("name", ""), "type": kind, "value": a.get("value", ""), "id": a.get("id", "")})
        elif tag == "button" and self.forms:
            self.forms[-1]["buttons"].append({"name": a.get("name", ""), "type": a.get("type", "submit").lower(),
                                              "value": a.get("value", ""), "id": a.get("id", "")})
        elif tag == "meta" and a.get("http-equiv", "").lower() == "refresh":
            self.refresh = a.get("content", "")

    def handle_data(self, data):
        if data.strip():
            self.text.append(data.strip())


class _Manual(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # every hop is looked at (Browser.open), as a window shows each page


class Browser:
    def __init__(self, cafile: str = "", username: str = "", password: str = "", on_duo=None, log=None):
        self.jar = http.cookiejar.CookieJar()
        ctx = ssl.create_default_context(cafile=cafile or None)
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar),
                                                  urllib.request.HTTPSHandler(context=ctx), _Manual)
        self.username, self.password = username, password
        self.on_duo = on_duo or (lambda: None)
        self.log = log or (lambda line: None)
        self.visited: list[str] = []
        self.typed_password = 0

    def cookie(self, host: str, name: str) -> str | None:
        for c in self.jar:
            if c.name == name and (c.domain.lstrip(".") == host or host.endswith(c.domain)):
                return urllib.parse.unquote(c.value)
        return None

    def open(self, url: str, done, timeout: float = 120) -> str:
        """Follow the pages from url until done(url) says the sign-in is over; returns that url, or "" when the
        pages lead nowhere (an error page, a form with nothing to fill)."""
        deadline = time.monotonic() + timeout
        data: bytes | None = None
        duo_said = False
        while time.monotonic() < deadline:
            self.visited.append(url)
            if done(url):
                return url
            req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0 (VPN lab)"})
            data = None
            try:
                r = self.opener.open(req, timeout=30)
            except urllib.error.HTTPError as e:
                r = e
            with r:
                status, body = r.status, r.read().decode(errors="replace")
                location = r.headers.get("Location")
            self.log(f"browser: {status} {url.split('?')[0]}")
            if status in (301, 302, 303, 307, 308) and location:
                url = urllib.parse.urljoin(url, location)
                continue
            if status >= 400:
                return ""
            page = Page()
            page.feed(body)
            if "/duo" in urllib.parse.urlsplit(url).path and not duo_said:
                duo_said = True
                self.on_duo()
            if page.refresh:
                wait, _, target = page.refresh.partition(";")
                time.sleep(min(float(wait or 0), 5))
                url = urllib.parse.urljoin(url, target.split("=", 1)[1] if "=" in target else url)
                continue
            step = self._fill(page)
            if not step:
                return ""
            form, values = step
            action = urllib.parse.urljoin(url, form["action"] or url)
            encoded = urllib.parse.urlencode(values)
            if form["method"] == "post":
                url, data = action, encoded.encode()
            else:
                url = f"{action}?{encoded}"
        return ""

    def _fill(self, page: Page) -> tuple[dict, dict] | None:
        for form in page.forms:
            values = {i["name"]: i["value"] for i in form["inputs"] if i["name"] and i["type"] == "hidden"}
            pw = next((i for i in form["inputs"] if i["type"] == "password"), None)
            user = next((i for i in form["inputs"] if i["type"] == "email" or i["name"] in USER_FIELDS), None)
            if pw:
                if not self.password or self.typed_password >= 1:  # once only: a refused password isn't sent again
                    return None
                self.typed_password += 1
                if user:
                    values[user["name"]] = self.username
                values[pw["name"]] = self.password
                return form, values
            if user:
                values[user["name"]] = self.username
                return form, values
            yes = next((b for b in form["buttons"] if b["id"] in SUBMIT_IDS and b["type"] == "submit"), None)
            if yes:  # "Stay signed in?": the person at the window answers it
                if yes["name"]:
                    values[yes["name"]] = yes["value"]
                return form, values
        return None


# -- as openconnect's --external-browser ------------------------------------------------------------------------

def ask_app(prompt: str) -> str | None:
    """HPC Hub's askpass socket, as sso.py's ask_app."""
    path, token = os.environ.get("HPC_HUB_ASKPASS_SOCK"), os.environ.get("HPC_HUB_ASKPASS_TOKEN")
    if not path or not token:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(30)
            s.connect(path)
            s.sendall(json.dumps({"token": token, "prompt": prompt}).encode() + b"\n")
            reply = json.loads(s.makefile("rb").readline() or b"{}")
    except (OSError, ValueError) as e:
        sys.stderr.write(f"lab browser: HPC Hub didn't answer ({type(e).__name__}: {e})\n")
        return None
    return reply.get("answer") if isinstance(reply, dict) and reply.get("ok") else None


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 1
    mode = os.environ.get("LAB_BROWSER", "fill")
    record = os.environ.get("LAB_BROWSER_LOG")

    def log(line: str) -> None:
        if record:
            with open(record, "a") as f:
                f.write(line + "\n")

    log(f"opened {argv[1].split('?')[0]} ({mode})")
    if mode == "close":
        return 0
    if mode == "stall":
        time.sleep(3600)
        return 0
    told = []

    def duo() -> None:
        if not told:
            told.append(True)
            ask_app("hpc-hub:sso-push")

    b = Browser(os.environ.get("LAB_CA", ""), ask_app("hpc-hub:sso-username") or "",
                ask_app("hpc-hub:sso-password") or "", on_duo=duo, log=log)
    end = b.open(argv[1], lambda url: urllib.parse.urlsplit(url).hostname in ("localhost", "127.0.0.1"))
    if not end:
        log("the pages led nowhere")
        return 1
    try:  # the sign-in's result goes to openconnect, which listens there
        with urllib.request.urlopen(end, timeout=30) as r:
            log(f"handed back ({r.status})")
    except (OSError, urllib.error.HTTPError) as e:
        log(f"handing back failed: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
