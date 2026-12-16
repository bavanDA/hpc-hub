"""The phone app out of sight: another app is in front, or the screen is off (mobile/src/parts/away.ts tells the
backend). HPC Hub then does as little as it can, for the battery, and catches up when you come back:

- each SSH login says it is there every 3 minutes instead of every 15 s (core/ssh_async.py), and the VPN's
  forwarder stays out of their way (vpn_android.PHONE_KEEPALIVE);
- the health check stops checking every 30 s (health.py); coming back checks every cluster at once, and the
  terminals paused meanwhile attach again;
- a dropped connection is picked up again only if the login from before answers (no Duo); a new sign-in waits for
  you (reconnect.py, hub.come_back).

Moving to another network (Android's network callback, not polling) makes each VPN reconnect at once with the
sign-in it has, wakes the reconnect waits, and checks the logins a moment later. See docs/design/android.md,
"Staying connected". The desktop never calls this: nothing changes there."""

import sys
import threading

_lock = threading.Lock()
_away = False
_network: str | None = None  # the phone's network as Android named it last; None: not told yet


def is_away() -> bool:
    return _away


def on_phone() -> bool:
    """The Android app: coming back into sight signs a held cluster in (hub.come_back). The desktop never does; a
    held cluster there waits for Reconnect."""
    return sys.platform == "android"


def set_away(away: bool) -> bool:
    """The phone app went out of sight (True) or came back. False: nothing changed."""
    global _away
    with _lock:
        if _away == away:
            return False
        _away = away
    from . import health
    from .hub import hub
    _note("out of sight" if away else "back in sight")
    _pace(away)
    if health._current:
        health._current.set_away(away)
    if not away:
        hub().come_back()
    return True


def _note(text: str) -> None:
    """A line for the phone's log (adb logcat -s hpc-hub-backend), where the backend's stderr goes."""
    try:
        sys.stderr.write(f"phone: {text}\n")
        sys.stderr.flush()
    except (OSError, ValueError):  # quiet: no stderr to say it on, so nowhere to say this either
        pass


def _pace(away: bool) -> None:
    try:
        from ..core import ssh_async
    except ImportError:  # quiet: no asyncssh here (OpenSSH computers); their keepalives are ssh's own
        return
    ssh_async.set_pace(away)


def network(name: str) -> bool:
    """The phone's default network is now name ("" none). True: it moved from one network to another, and the
    connections were told."""
    global _network
    with _lock:
        before, _network = _network, name
    if before is None or not name or name == before:  # the first report, a network lost, or the same one
        return False
    from . import health, reconnect
    told = 0
    if sys.platform == "android":
        from ..connect import vpn_android
        told = vpn_android.network_changed()
    _note(f"on another network; {told} VPN tunnel(s) told to reconnect")
    reconnect.kick()
    if health._current:
        health._current.network_changed()
    return True


def heartbeat() -> int:
    """Periodic wake-up from Android's AlarmManager while the screen is off: send one SSH keepalive on each live
    connection so NAT mappings and VPN tunnels stay alive even when the CPU spent the last minutes suspended."""
    try:
        from ..core import ssh_async
    except ImportError:  # quiet: no asyncssh here
        return 0
    return ssh_async.poke_all()


def disconnect_all() -> int:
    """Disconnect every cluster that isn't already disconnected (Android notification's Disconnect action, handled
    directly in the backend even if the WebView is frozen in the background)."""
    from ..connect.state import State
    from .hub import hub
    count = 0
    for s in list(hub().sessions.values()):
        if s.state != State.DISCONNECTED:
            s.disconnect()
            count += 1
    return count
