"""Open links in a chosen Chrome profile (e.g. your "Uni" one), or the system browser."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import applog, config, paths, ssh_bridge

CHROME_BINS = ["google-chrome", "google-chrome-stable", "chromium-browser", "chromium"]  # Linux, on PATH
MAC_APPS = ["Google Chrome.app/Contents/MacOS/Google Chrome", "Chromium.app/Contents/MacOS/Chromium"]
WINDOWS_EXE = r"Google\Chrome\Application\chrome.exe"


@dataclass
class Profile:
    folder: str  # "Profile 2"
    name: str  # "Uni"


def chrome_dirs(platform: str = sys.platform, env=os.environ, home: Path | None = None) -> list[Path]:
    """Where Chrome keeps its profiles (for their names, to open links in one)."""
    home = home or Path.home()
    if platform == "darwin":
        base = home / "Library" / "Application Support"
        return [base / "Google" / "Chrome", base / "Chromium"]
    if platform == "win32":
        local = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
        return [local / "Google" / "Chrome" / "User Data", local / "Chromium" / "User Data"]
    return [home / ".config" / "google-chrome", home / ".config" / "chromium"]


CHROME_DIRS = chrome_dirs()


def chrome_candidates(platform: str = sys.platform, env=os.environ, home: Path | None = None) -> list[str]:
    """Full paths where Chrome is installed on macOS and Windows; on Linux, names looked up on PATH."""
    home = home or Path.home()
    if platform == "darwin":
        return [str(d / app) for d in (Path("/Applications"), home / "Applications") for app in MAC_APPS]
    if platform == "win32":
        roots = [env.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        return [str(Path(r) / WINDOWS_EXE) for r in roots if r]
    return CHROME_BINS


def chrome() -> str:
    """Chrome's program (a full path, or a name on PATH), or "" if it isn't installed."""
    for c in chrome_candidates():
        if os.path.isabs(c) and os.path.isfile(c) or not os.path.isabs(c) and shutil.which(c):
            return c
    return ""


def profiles(config_dir: Path | None = None) -> list[Profile]:
    for d in [config_dir] if config_dir else CHROME_DIRS:
        try:
            # bytes: Chrome writes UTF-8, and Windows' Python reads text in the code page (cp1252), which garbles a
            # name or refuses the whole file (a Persian or emoji name), so no profile showed (2026-12-16)
            data = json.loads((d / "Local State").read_bytes())
        except FileNotFoundError:  # quiet: no Chrome settings there
            continue
        except (OSError, ValueError) as e:  # there, but unreadable: its profiles can't be offered, so say why
            applog.note(f"browser: Chrome's profile list in {d} can't be read: {type(e).__name__}: {e}")
            continue
        cache = data.get("profile", {}).get("info_cache", {})
        # only each profile's folder and name: never the account signed in to it (its email), nor anything else
        # of yours in Chrome's files (2026-11-22, owner: "it shouldn't read cookie of browser")
        return sorted((Profile(k, v.get("name", k)) for k, v in cache.items()),
                      key=lambda p: p.name.lower())
    return []


def find(name: str, found: list[Profile] | None = None) -> Profile | None:
    """Profile by its name in Chrome (case does not matter)."""
    want = name.strip().lower()
    return next((p for p in (profiles() if found is None else found) if p.name.lower() == want), None) if want else None


HTML_EXTS = (".html", ".htm")


def _launch(target: str, profile_name: str) -> bool:
    binary, p = chrome(), find(profile_name)
    if not (binary and p):
        return False
    try:
        subprocess.Popen([binary, f"--profile-directory={p.folder}", "--", target], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                         env=ssh_bridge.clean_env())
    except OSError as e:  # Chrome went away since it was found, or can't be run: the system browser opens it
        applog.note(f"browser: couldn't start Chrome ({binary}): {type(e).__name__}: {e}; using the system browser")
        return False
    return True


def open_url(url: str, profile_name: str) -> bool:
    """True if Chrome took it; False means: use the system browser. Web links only, after "--", so a link
    from a server can never pass as a Chrome option."""
    if not url.lower().startswith(("https://", "http://")):
        return False
    return _launch(url, profile_name)


def open_file(path: Path, profile_name: str) -> bool:
    """True if Chrome took a saved HTML page in that profile; False means: use the system opener."""
    if not profile_name or path.suffix.lower() not in HTML_EXTS or not path.is_file():
        return False
    return _launch(path.resolve().as_uri(), profile_name)


def external_browser(profile_name: str, folder: Path | None = None, platform: str = sys.platform) -> str:
    """Value for openconnect --external-browser so VPN SSO opens in that Chrome profile, or "" if unavailable.
    Windows: a command line launched directly by our patched openconnect (hpke.c). POSIX: a small launcher script."""
    binary, p = chrome(), find(profile_name)
    if not (binary and p):
        return ""
    argv = [binary, f"--profile-directory={p.folder}", "--"]
    if platform == "win32":
        return subprocess.list2cmdline(argv)
    target = (folder or paths.runtime_dir()) / "vpn-browser.sh"
    body = f"#!/bin/sh\nexec {shlex.join(argv)} \"$1\"\n"
    try:
        target.write_text(body, encoding="utf-8")
        os.chmod(target, 0o700)
    except OSError as e:  # cannot create launcher: openconnect falls back to the system browser
        applog.note(f"browser: couldn't write VPN browser launcher ({target}): {type(e).__name__}: {e}")
        return ""
    return str(target)


def vpn_external_browser(app_file: Path | None = None, folder: Path | None = None, platform: str = sys.platform) -> str:
    """Configured Chrome profile launcher for openconnect --external-browser, or "" when using the system browser."""
    app = config.load_app(app_file or config.APP_FILE)
    if not app.browser_profile:
        return ""
    return external_browser(app.browser_profile, folder=folder, platform=platform)
