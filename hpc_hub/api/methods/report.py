"""Bug reports. report.preview gathers the error, its traceback and the recent log, scrubbed (core/scrub.py), and the
review window shows that; report.send posts what was shown to the report server. Nothing leaves before Send, and
the backend sends it because the webview can't post to another site."""

import getpass
import json
import platform
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import asdict
from pathlib import Path

from ...core import applog, community, config, credentials, quickfix, scrub
from ...core.paths import TEST_APP
from ...core.text import Text, t
from ...projects import store
from .. import recent
from ..server import method

URL = "https://hpchub.staylazy.app/report"
TIMEOUT = 20
KINDS = ("error", "user")
LIMITS = {"text": 4000, "error": 8000, "log": 20000, "page": 100, "app": 40, "platform": 40, "os": 80,
          "contact": 200}
SHOT_PREFIX = "data:image/png;base64,"
SHOT_BYTES = 2_500_000  # decoded
LOG_LINES = 120  # of the cluster the error is about
OTHER_LOG_LINES = 30  # of each cluster, for an error that is about none
UPDATE_LOG = "hpc-hub-update.log"  # Windows: what the installer found running (app/src-tauri/windows/hooks.nsh)
UPDATE_LOG_LINES = 10
APP_LOG_LINES = 60  # of HPC Hub's own log (core/applog.py): the runs before, and how each ended
WINDOW_LOG_LINES = 20  # of the window's (app/src-tauri/src/applog.rs)
KNOWN_SECONDS = 60  # the keyring is read once a minute at most, not on every key typed in the note

_known: tuple[float, scrub.Known] | None = None


def _accounts(c: config.ClusterConfig) -> set[str]:
    profiles = [c.profile, c.vscode.compute, *(a.compute for a in (c.claude, c.codex, c.agy, c.cursor))]
    out = {p.account for p in profiles}
    for p in profiles:  # --account=x or -A x in the extra sbatch options
        words = p.extra_args.replace("=", " ").split()
        out |= {b for a, b in zip(words, words[1:]) if a in ("--account", "-A")}
    return {a.strip() for a in out if a.strip()}


def _strings(value) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def _groups(texts: list[str], users: set[str]) -> set[str]:
    """Group folders in paths: /project/<group>/<you>, Yale's ~/project_<group> (projects/store.py group_of)."""
    out = set()
    for text in texts:
        for word in text.replace("=", " ").replace(":", " ").split():
            if "/" in word:
                out |= {store.group_of(word, u) for u in users or {""}}
    return {g for g in out if g}


def known() -> scrub.Known:
    """What to hide: saved logins, accounts and groups of every cluster, this computer's user, home and name."""
    global _known
    if _known and time.monotonic() - _known[0] < KNOWN_SECONDS:
        return _known[1]
    k = scrub.Known(homes={str(Path.home())})
    try:
        k.users.add(getpass.getuser())
    except (OSError, KeyError):  # quiet: no user name for this uid, so none to hide
        pass
    host = socket.gethostname().split(".")[0]
    if host.lower() not in ("", "localhost"):
        k.hosts.add(host)
    try:
        clusters = config.load(config.CONFIG_FILE)
    except (OSError, ValueError) as e:  # a broken clusters.toml: the default clusters say nothing personal
        applog.note(f"report: clusters.toml couldn't be read, so its logins and groups aren't hidden: {e}")
        clusters = []
    texts = []
    for c in clusters:
        for kind in (credentials.SSH, credentials.VPN):
            try:
                login = credentials.load(c.id, kind)
            except Exception as e:  # noqa: BLE001 - a locked or missing keyring: that login stays unknown
                applog.note(f"report: the saved {kind} login of {c.id} couldn't be read, so it isn't hidden: "
                            f"{type(e).__name__}: {e}")
                login = None
            if login and login.username:
                k.users |= {login.username, login.username.partition("@")[0]}  # jdoe@example.edu: jdoe too
            if login and login.password:
                k.secrets.add(login.password)
        k.accounts |= _accounts(c)
        texts += _strings(asdict(c))
        if c.is_server:  # a server you added is yours: its address, its own name and the name you gave it
            k.hosts |= {h for h in (c.host, c.machine.hostname, c.name, c.id) if h}
    try:
        from ..hub import hub
        k.secrets |= set(hub().__dict__.get("passwords", {}).values())  # typed for "don't remember" clusters
    except RuntimeError:  # quiet: no hub (tests, a script), so no typed passwords
        pass
    try:
        texts += [p.path for p in store.load()]
    except (OSError, ValueError) as e:
        applog.note(f"report: the project list couldn't be read, so its folders' groups aren't hidden: {e}")
    k.groups = _groups(texts, k.users) - k.accounts
    _known = (time.monotonic(), k)
    return k


def _platform() -> str:
    return {"win32": "windows", "darwin": "macos", "android": "android"}.get(sys.platform, "linux")


def _os() -> str:
    if sys.platform == "android":
        ver = getattr(platform, "android_ver", lambda: None)()
        return f"Android {ver.release}" if ver else "Android"
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    if sys.platform == "win32":
        return f"Windows {platform.release()} ({platform.version()})"
    try:
        info = platform.freedesktop_os_release()
        name = info.get("PRETTY_NAME") or f"{info.get('NAME', 'Linux')} {info.get('VERSION_ID', '')}".strip()
    except OSError:  # quiet: no os-release, so just "Linux"
        name = "Linux"
    return f"{name}, kernel {platform.release()}"


def _cut(text: str, limit: int, keep: str = "start") -> str:
    """At most limit characters: a log keeps its end, an error its start and end (the message and where it broke)."""
    if len(text) <= limit:
        return text
    if keep == "end":
        return "…\n" + text[-(limit - 2):]
    if keep == "both":
        head = limit // 4
        return text[:head] + "\n…\n" + text[-(limit - head - 3):]
    return text[:limit - 1] + "…"


def _clock(at: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(at))


def _error(error: str, ref) -> str:
    out = error.strip()
    failed = recent.find(ref) if isinstance(ref, int) else None
    if failed:
        out += f"\n\n{failed['method']} failed at {_clock(failed['at'])}:\n{failed['trace'].strip()}"
    return out


def _cluster_logs(cluster: str) -> list[str]:
    """The connection log of the cluster the error is about, else a little of each."""
    from ..hub import hub
    from . import clusters as cl
    try:
        chosen = [c for c in hub().clusters if not cluster or c.id == cluster]
    except RuntimeError:  # quiet: no hub, so no connection logs to add
        return []
    out = []
    for c in chosen:
        try:
            lines = cl.log(c.id, LOG_LINES if cluster else OTHER_LOG_LINES)
        except (OSError, ValueError, RuntimeError):  # quiet: that cluster's log is left out; the others still go
            continue
        if lines:
            out.append(f"{c.name} connection log\n" + "\n".join(lines))
    return out


def _install() -> str:
    """Which version the backend program itself is, beside the window's, and on Windows what the last update's
    installer found running. 2026-12-03: four updates in a row left a tester's old backend under the new window,
    and her reports showed only the window's version."""
    out = [("Test build of a branch. " if TEST_APP else "")
           + f"Window {quickfix.app_version()}, backend program {quickfix.built_as() or 'from source'}"]
    try:
        tail = (Path(tempfile.gettempdir()) / UPDATE_LOG).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError):  # quiet: no update has run (or its log went), so nothing to add
        tail = []
    out += tail[-UPDATE_LOG_LINES:]
    return "Install\n" + "\n".join(out)


def _log(cluster: str, lines: list[str]) -> str:
    parts = [_install()]
    failed = recent.failed()[-15:]
    if failed:
        parts.append("Recent errors\n" + "\n".join(
            f"{_clock(f['at'])}  {f['method']}: {f['message'].strip().splitlines()[-1] if f['message'].strip() else ''}"
            for f in failed))
    if lines:
        parts.append("In the app\n" + "\n".join(str(x) for x in lines[-40:]))
    return "\n\n".join(parts + _app_logs() + _cluster_logs(cluster) + _lost(cluster))


def _lost(cluster: str) -> list[str]:
    """Why a cluster's connection is lost now, as its card says it: last, since a long log keeps its end. Two reports
    said "Connection lost" and nothing else."""
    from ..hub import hub, session_lost_why
    try:
        found = dict(getattr(hub(), "sessions", None) or {})
    except RuntimeError:  # quiet: no hub, so no connections
        return []
    lines = [f"{s.cfg.name}: {why}" for cid, s in found.items()
             if (not cluster or cid == cluster) and (why := session_lost_why(s))]
    return ["Lost connections\n" + "\n".join(lines)] if lines else []


def _app_logs() -> list[str]:
    """The end of HPC Hub's own logs, which outlive a window that closed by itself (2026-12-06: one did, and
    nothing said why)."""
    out = []
    for title, name, n in (("HPC Hub's log", applog.NAME, APP_LOG_LINES),
                           ("Window log", applog.WINDOW, WINDOW_LOG_LINES)):
        got = applog.tail(n, name)
        if got:
            out.append(f"{title}\n" + "\n".join(got))
    return out


@method("report.preview")
def preview(kind: str = "error", error: str = "", ref: int | None = None, cluster: str = "",
            lines: list | None = None, page: str = "") -> dict:
    """Everything a report would send, scrubbed: the review window shows it as it is. lines: the app's own recent
    log (errors the page caught). The person's note and screenshot are added in the window."""
    if kind not in KINDS:
        raise ValueError(f"No report kind {kind}")
    k = known()
    out = {"kind": kind, "error": _cut(scrub.scrub(_error(error, ref), k), LIMITS["error"], "both"),
           "log": _cut(scrub.scrub(_log(cluster, lines or []), k), LIMITS["log"], "end"),
           "page": _cut(scrub.scrub(page, k), LIMITS["page"]),
           "app": quickfix.label(), "platform": _platform(), "os": _cut(_os(), LIMITS["os"])}
    if kind == "user":
        out["error"] = ""
    return out


@method("report.scrub")
def scrub_text(text: str) -> str:
    """The person's note as it would be sent (they see it change under the box)."""
    return _cut(scrub.scrub(text, known()), LIMITS["text"])


def _shot(screenshot: str) -> str:
    if not screenshot:
        return ""
    if not screenshot.startswith(SHOT_PREFIX):
        raise ValueError(t("backend.report.notPng"))
    if len(screenshot) - len(SHOT_PREFIX) > SHOT_BYTES * 4 // 3 + 4:
        raise ValueError(t("backend.report.tooBig"))
    return screenshot


def _refused(e: urllib.error.HTTPError) -> Text:
    if e.code == 429:
        return t("backend.report.tooMany")
    try:
        said = json.loads(e.read() or b"{}").get("error", "")
    except (ValueError, AttributeError, OSError):  # quiet: the code alone says it, below
        said = ""
    if 400 <= e.code < 500:
        return t("backend.report.turnedDown", reason=str(said)) if said else \
            t("backend.report.turnedDownCode", code=e.code)
    return t("backend.report.serverProblem", code=e.code)


@method("report.send")
def send(report: dict, screenshot: str = "", count: bool = False) -> dict:
    """Post the report as the review window showed it, plus the screenshot if the person ticked it. Scrubbed again
    on the way out, which changes nothing that was already scrubbed. count: the person ticked the window's box (off
    for every report, 2026-12-18), so when signed in to the community site the site token goes with it (a header
    the inbox keeps only a hash of) and it counts for them there. {"id": the server's id for it}."""
    if report.get("kind") not in KINDS:
        raise ValueError("No report kind")
    k = known()
    body = {"kind": report["kind"], "app": quickfix.label(), "platform": _platform(), "os": _cut(_os(), LIMITS["os"])}
    for field in ("text", "error", "log", "page"):
        value = report.get(field)
        if isinstance(value, str) and value.strip():
            body[field] = _cut(scrub.scrub(value, k), LIMITS[field], "end" if field == "log" else "start")
    contact = report.get("contact")
    if isinstance(contact, str) and contact.strip():  # typed by the person so they can get an answer: kept
        body["contact"] = contact.strip()[:LIMITS["contact"]]
    if shot := _shot(screenshot):
        body["screenshot"] = shot
    headers = {"Content-Type": "application/json", "User-Agent": f"HPC Hub/{quickfix.app_version()}"}
    if count and (account := community.token()):
        headers[community.HEADER] = account
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            answer = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(_refused(e)) from None
    except (TimeoutError, socket.timeout):
        raise RuntimeError(t("backend.report.noAnswer", seconds=TIMEOUT)) from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, TimeoutError):
            raise RuntimeError(t("backend.report.noAnswer", seconds=TIMEOUT)) from None
        raise RuntimeError(t("backend.report.unreachable")) from None
    except (OSError, ValueError):
        raise RuntimeError(t("backend.report.unreadable")) from None
    rid = answer.get("id") if isinstance(answer, dict) else None
    if not isinstance(rid, str) or not rid:
        raise RuntimeError(t("backend.report.unreadable"))
    return {"id": rid}
