"""The Chrome profiles links may open in, and opening a link in one."""

from dataclasses import asdict

from ...core import applog, browser, config
from ..server import method
from .preferences import profiles_on

_said: set[str] = set()  # each reason for no profiles goes to the log once, not at every link


def _why_none(line: str) -> None:
    if line not in _said:
        _said.add(line)
        applog.note(line)


@method("browser.profiles")
def profiles() -> dict:
    """Chrome profiles (none without Chrome) and the default from Preferences ("" is the system browser). With
    Settings > General > Links > "Choose a Chrome profile for links" off (the default) none: Chrome's files aren't
    even looked at."""
    app = config.load_app(config.APP_FILE)
    if not profiles_on(app):
        return {"profiles": [], "default": ""}
    # with the switch on and none found, the log says why: a report about a greyed-out "Default for links" then
    # tells whether Chrome wasn't found or its profile list wasn't (2026-12-16)
    if not browser.chrome():
        _why_none("browser: Chrome isn't installed where HPC Hub looks, so no Chrome profile is offered")
        found = []
    elif not (found := browser.profiles()):
        _why_none("browser: Chrome is installed, but its profile list (Local State) wasn't found")
    return {"profiles": [asdict(p) for p in found], "default": app.browser_profile}


@method("browser.open")
def open_link(url: str, profile: str = "") -> bool:
    """Open a web link in that Chrome profile. False: it can't (no Chrome, no such profile, not http), so the UI
    uses the system browser. Off (Settings > General > Links): never, and Chrome's files aren't looked at."""
    return bool(profile) and profiles_on(config.load_app(config.APP_FILE)) and browser.open_url(url, profile)
