"""The sign-in fill script (STEP_JS, the same in every window: test_sso.py) run in a real Chrome, with clicks and
keys that are your own (trusted), on a page where HPC Hub can't press Sign in by itself.

2026-12-04, a tester on Windows: "It make the password section empty!" Any click or key of yours emptied every box
holding the saved password, so clicking Sign in (or pressing Enter) after the app had typed it, or after you typed
the same password yourself, sent an empty box."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

from hpc_hub.core import browser
from hpc_hub.core.websocket import WebSocket

# the copy in the app's sign-in window (sso.rs): hpc_hub/connect/sso.py needs GTK, and test_sso.py checks they match
STEP_JS = re.search(r'const STEP_JS: &str = r#"(.*?)"#;',
                    (Path(__file__).parents[2] / "app/src-tauri/src/sso.rs").read_text(), re.S).group(1)
CHROME = browser.chrome()
pytestmark = pytest.mark.skipif(not CHROME, reason="needs Chrome")

SAVED = "s3cret-pw"
# no <form> and a plain button: the script finds nothing to press, as on a page it doesn't know
PAGE = """<!doctype html><body style="margin:0">
<input name="username" style="position:absolute;left:10px;top:10px;width:200px;height:30px">
<input type="password" id="pw" style="position:absolute;left:10px;top:60px;width:200px;height:30px">
<button type="button" id="go" style="position:absolute;left:10px;top:110px;width:200px;height:30px"
  onclick="window.sent = document.getElementById('pw').value">Sign in</button>
</body>"""
BOX, BUTTON = (60, 75), (60, 125)


class Page:
    def __init__(self, port: int):
        self.n = 0
        targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=10))
        ws = next(t for t in targets if t["type"] == "page")["webSocketDebuggerUrl"]
        self.ws = WebSocket("127.0.0.1", port, ws.split(str(port), 1)[1])

    def call(self, method: str, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            msg = self.ws.recv(1)
            if msg and json.loads(msg).get("id") == self.n:
                return json.loads(msg).get("result", {})
        raise TimeoutError(method)

    def js(self, expr: str):
        return self.call("Runtime.evaluate", expression=expr, returnByValue=True)["result"].get("value")

    def click(self, xy: tuple[int, int]) -> None:
        for kind in ("mousePressed", "mouseReleased"):
            self.call("Input.dispatchMouseEvent", type=kind, x=xy[0], y=xy[1], button="left", clickCount=1)

    def type(self, text: str) -> None:
        for ch in text:
            self.call("Input.dispatchKeyEvent", type="keyDown", key=ch, text=ch)
            self.call("Input.dispatchKeyEvent", type="keyUp", key=ch)

    def fill(self) -> str:
        """One step of the app's filling in, with the saved login. The page's timers wait for press(), so each test
        picks the order itself and a slow computer can't change it."""
        self.js("window.held = []; window.setTimeout = f => window.held.push(f); 0")
        return self.js(STEP_JS % (json.dumps("jdoe"), json.dumps(SAVED), "false", "false"))

    def press(self) -> None:
        """The script's timer, 700 ms after typing: it presses Sign in, if it finds a button to press."""
        assert self.js("window.held.splice(0).map(f => f()).length") == 1

    def show(self, on: bool = True) -> None:
        """The page's "show password" switch, by its own script: no click or key of yours."""
        self.js(f"document.getElementById('pw').type = '{'text' if on else 'password'}'")

    def box(self) -> str:
        return self.js("document.getElementById('pw').value")

    def sent(self):
        return self.js("window.sent")


@pytest.fixture
def page(tmp_path):
    html = tmp_path / "signin.html"
    html.write_text(PAGE)
    profile = Path(tempfile.mkdtemp(prefix="hh-chrome-"))
    log = (tmp_path / "chrome.log").open("w")  # Chrome's own words, said when it doesn't start
    env = {**os.environ, "TMPDIR": tempfile.gettempdir()}  # its lock socket goes in TMPDIR: one that exists
    proc = subprocess.Popen([CHROME, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={profile}",
                             "--no-first-run", "--no-default-browser-check", "--window-size=400,300",
                             html.as_uri()], stdout=log, stderr=log,
                            env=env)
    try:
        port_file = profile / "DevToolsActivePort"

        def port() -> str:
            try:
                return port_file.read_text().strip()
            except OSError:  # not there yet, or (Windows) Chrome still writing it: locked
                return ""

        deadline = time.monotonic() + 30
        while not port():
            if time.monotonic() > deadline or proc.poll() is not None:
                log.flush()
                pytest.skip(f"Chrome didn't start headless here: {(tmp_path / 'chrome.log').read_text()[-1500:]}")
            time.sleep(0.1)
        p = Page(int(port().split()[0]))
        deadline = time.monotonic() + 15
        while not p.js("!!document.getElementById('go')") and time.monotonic() < deadline:  # the page, not about:blank
            time.sleep(0.1)
        yield p
        p.ws.close()
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        shutil.rmtree(profile, ignore_errors=True)


def test_clicking_sign_in_after_the_app_typed_the_password_sends_it(page):
    assert page.fill() == "pass"
    page.press()
    page.click(BUTTON)
    assert page.sent() == SAVED


def test_typing_the_password_yourself_then_sign_in_sends_what_you_typed(page):
    assert page.fill() == "pass"
    page.press()
    page.click(BOX)  # you click the box the app filled: it empties, and you type the password there
    assert page.box() == ""
    page.type(SAVED)
    page.click(BUTTON)
    assert page.sent() == SAVED
    page.js("window.sent = null")
    page.click(BOX)  # what you typed is yours: clicking again doesn't take it away
    page.type("!")
    page.click(BUTTON)
    assert page.sent() == SAVED + "!"


def test_enter_after_typing_the_password_yourself_keeps_it(page):
    assert page.fill() == "pass"
    page.press()
    page.click(BOX)
    page.type(SAVED)
    page.call("Input.dispatchKeyEvent", type="keyDown", key="Enter", code="Enter", windowsVirtualKeyCode=13)
    page.call("Input.dispatchKeyEvent", type="keyUp", key="Enter", code="Enter", windowsVirtualKeyCode=13)
    assert page.box() == SAVED


def test_the_saved_password_still_never_shows(page):
    """Owner, 2026-12-02: a "show password" eye never shows what the app typed in."""
    assert page.fill() == "pass"
    page.press()
    page.show()
    assert page.box() == ""  # at once: not even for a moment (2026-12-07: a 100 ms check, flaky on Windows CI)


def test_a_password_shown_before_sign_in_is_pressed_is_not_typed_back(page):
    """A box emptied because the page shows what is in it stays empty, and Sign in isn't pressed (2026-12-22)."""
    page.js("document.getElementById('go').type = 'submit'")  # a button the script does press
    assert page.fill() == "pass"
    page.show()
    assert page.box() == ""
    page.press()
    assert page.box() == ""
    assert page.sent() is None  # nor is an empty box sent


def test_a_password_typed_again_is_still_emptied_when_shown(page):
    """Shown and hidden again before Sign in is pressed: the app types it again, and it still never shows."""
    assert page.fill() == "pass"
    page.show()
    page.show(False)
    page.press()
    assert page.box() == SAVED
    page.show()
    assert page.box() == ""


def test_a_box_the_page_emptied_is_filled_again_before_sign_in(page):
    page.js("document.getElementById('go').type = 'submit'")
    assert page.fill() == "pass"
    page.js("document.getElementById('pw').value = ''")
    page.press()
    assert page.sent() == SAVED


def test_a_page_script_showing_the_password_finds_it_empty_at_once(page):
    """A page's own eye button: its script switches the box and reads it in the same go."""
    assert page.fill() == "pass"
    page.press()
    seen = page.call("Runtime.evaluate", awaitPromise=True, returnByValue=True, expression=(
        "(async () => { const b = document.getElementById('pw'); b.setAttribute('type', 'text');"
        " await Promise.resolve(); return b.value })()"))["result"].get("value")
    assert seen == ""
