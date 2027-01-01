"""The app's version, its clusters and whether another HPC Hub holds the lock."""

from dataclasses import asdict

from ...clusters import site
from ...core.config import ClusterConfig
from ...core.text import t
from ..server import method


def cluster_json(c: ClusterConfig) -> dict:
    """A cluster as the app gets it: its settings, and what it does its own way (hpc_hub/clusters), so the app
    never names a cluster."""
    s = site(c.id)
    return {**asdict(c), "help_email": s.help_email, "code_sign_in": s.code_sign_in}


@method("app.version")
def version() -> dict:
    """The installed version (a quick fix's own package keeps the version it was made for, so the window's wins), and
    the quick fix this start runs with. build: the version the backend program itself was built as ("" when not
    frozen); another one than version means an update left an older program in place."""
    from ...core.quickfix import app_version, built_as, running
    return {"version": app_version(), "fix": running(), "build": built_as()}


@method("app.bye", now=True)
def bye() -> None:
    """The window is closing (app/src-tauri/src/backend.rs stop): the log says it closed, not that it died."""
    from ...core import applog
    applog.bye()


WINDOW = "window: "  # how the window's lines start in the log
WINDOW_LINE_MAX = 1000  # characters of one window line the log keeps


@method("app.log", now=True)
def log(line: str) -> None:
    """One of the window's error lines (app/src/components/report/diskLog.ts) for HPC Hub's own log, so a tester's
    problems outlive a crash or a restart (2026-12-07). Scrubbed here as well as in the window (core/scrub.py): the
    log never holds a password, a token or a cookie. One line in the log, however many it came as."""
    from ...core import applog, scrub
    from ...core.text import t
    if not isinstance(line, str):
        raise TypeError(t("backend.app.logNotText"))
    # cut first, a huge line must not keep the regexes busy; a word through the cut goes whole (a token's part)
    clean = scrub.scrub(scrub.cut_words(line, WINDOW_LINE_MAX * 4))
    flat = " | ".join(part.strip() for part in clean.splitlines() if part.strip())
    if len(flat) > WINDOW_LINE_MAX:
        flat = flat[:WINDOW_LINE_MAX] + " (cut)"
    applog.later(WINDOW + flat)  # never waits: the window's next line is read after this one (server.py NOW)


@method("clusters.list")
def clusters() -> list[dict]:
    """The clusters you use (setup.choose) and their settings (no secrets live there)."""
    from ..hub import hub
    return [cluster_json(c) for c in hub().clusters]


@method("app.status")
def status() -> dict:
    """blocked: another HPC Hub is open, so this one leaves the clusters alone. here: no other one, something on this
    computer keeps it from starting (the message says what)."""
    from ...core import single
    from ..hub import hub
    h = hub()
    here = {"here": True} if h.blocked and h.why not in (single.MESSAGE, t("backend.engine.holds")) else {}
    return {"blocked": h.blocked, "message": h.why if h.blocked else "", **here}


@method("app.ready_to_sleep")
def ready_to_sleep() -> None:
    """The window closed its terminals' views for the laptop's sleep (hub.before_sleep)."""
    from ..hub import hub
    hub().ready_to_sleep()


@method("app.away")
def away(away: bool) -> None:
    """The phone app went out of sight (another app, the screen off) or came back (api/away.py)."""
    from .. import away as phone
    phone.set_away(bool(away))


@method("app.network")
def network(network: str = "") -> None:
    """The phone's default network, from Android's network callback ("" none; api/away.py)."""
    from .. import away as phone
    phone.network(str(network or ""))


@method("app.heartbeat")
def heartbeat() -> int:
    """Periodic keepalive pulse from Android's foreground service while the screen is off."""
    from .. import away as phone
    return phone.heartbeat()


@method("app.disconnect_all")
def disconnect_all() -> int:
    """Disconnect all connected/connecting clusters (from Android's ongoing notification)."""
    from .. import away as phone
    return phone.disconnect_all()
