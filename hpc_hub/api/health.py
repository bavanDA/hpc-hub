"""Checks connected clusters every 30 s and right after the computer wakes up (VPN and SSH rarely survive sleep).
Waking up comes from logind over D-Bus, else from the wall clock jumping ahead of the monotonic one.

While the phone app is out of sight (api/away.py) there are no checks every 30 s, for the battery: one when you come
back (and the terminals attach again), and one a moment after the phone moves to another network."""

import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterable

from ..connect.session import say
from ..connect.state import State
from ..core import applog

EVERY = 30.0  # seconds between checks
TICK = 5.0  # how often the loop looks at the clocks
AFTER_WAKE = 5.0  # the network needs a moment after waking up
JUMP = 20.0  # wall clock this far ahead of the monotonic clock: the computer slept
SETTLE = 20.0  # after the phone changed networks, the VPN's moment to get back in before the check

_current: "Health | None" = None  # the one python -m hpc_hub.api runs (start)


class Health:
    def __init__(self, sessions: Callable[[], Iterable], every: float = EVERY, tick: float = TICK,
                 after_wake: float = AFTER_WAKE, on_awake: Callable[[str], None] | None = None,
                 on_woke: Callable[[float], None] | None = None):
        self.sessions, self.every, self.tick, self.after_wake = sessions, every, tick, after_wake
        self.on_awake = on_awake  # a cluster's login answered after waking: its terminals may attach again
        self.on_woke = on_woke  # the computer woke after sleeping this many seconds (connect/vpn_sleeps.py)
        self.jumps = True  # watch the clocks (off once logind tells us instead)
        self.away = False  # the phone app is out of sight: no checks of its own (back, network_changed)
        self.settle = SETTLE
        self.stop = threading.Event()
        self._wake = threading.Event()  # something below changed: look now
        self._woke = False  # the computer woke up (resumed), or you came back to the phone app (set_away)
        self._now = False  # that check goes at once, not after_wake later
        self._net_at: float | None = None  # monotonic time of the check due after a network change
        self._busy: set[str] = set()
        self._lock = threading.Lock()

    def check_all(self, woke: bool = False) -> None:
        """Check every connected session on its own thread; one still being checked is left alone."""
        for s in list(self.sessions()):
            if s.state != State.CONNECTED:
                continue
            with self._lock:
                if s.cfg.id in self._busy:
                    continue
                self._busy.add(s.cfg.id)
            try:
                threading.Thread(target=self._check_one, args=(s, woke), daemon=True).start()
            except RuntimeError:  # no thread to spare: not left "being checked" for good, so the next pass tries
                with self._lock:
                    self._busy.discard(s.cfg.id)
                raise

    def _check_one(self, s, woke: bool = False) -> None:
        try:
            if not s.healthy():
                s.mark_lost()
            else:
                if woke and self.on_awake:
                    self.on_awake(s.cfg.id)
                s.check_node()
        except Exception as e:  # noqa: BLE001 - the next check tries again; this one says why it broke
            say(s, f"Connection check broke: {type(e).__name__}: {e}")
            applog.note(traceback.format_exc().rstrip())
        finally:
            with self._lock:
                self._busy.discard(s.cfg.id)

    def resumed(self) -> None:
        """The computer woke up (any thread)."""
        self._woke = True
        self._wake.set()

    def set_away(self, away: bool) -> None:
        """The phone app went out of sight, or came back: then every cluster is checked at once, and the ones that
        answer get their terminals back (on_awake)."""
        self.away = away
        if not away:
            self._now = self._woke = True
            self._wake.set()

    def network_changed(self) -> None:
        """The phone moved to another network: a check once the VPN had a moment to get back in, even out of
        sight, so a login that didn't survive is noticed (and picked up again, api/reconnect.py)."""
        self._net_at = time.monotonic() + self.settle
        self._wake.set()

    def run(self) -> None:
        wall, mono = time.time(), time.monotonic()
        last = mono
        while not self.stop.is_set():
            try:  # 2026-12-06: an error here ended the thread, and nothing checked the connections again
                due = self._net_at
                self._wake.wait(self.tick if due is None else max(0.0, min(self.tick, due - time.monotonic())))
                self._wake.clear()
                now_wall, now_mono = time.time(), time.monotonic()
                # a phone out of sight sleeps between its wake-ups all the time: that is no reason to check
                asleep = (now_wall - wall) - (now_mono - mono)  # the monotonic clock stops while the computer sleeps
                slept = self.jumps and not self.away and asleep > JUMP
                wall, mono = now_wall, now_mono
                if self._woke or slept:
                    woke_from_sleep = not self._now  # not you coming back to the phone app
                    self._woke, now, self._now = False, self._now, False
                    if self.on_woke and woke_from_sleep and asleep > JUMP:
                        try:
                            self.on_woke(asleep)
                        except Exception:  # noqa: BLE001 - measuring must never stop the checks
                            applog.note(f"Measuring the VPN after a sleep failed:\n{traceback.format_exc().rstrip()}")
                    # If a network switch just happened moments before returning to the app, give openconnect a few
                    # seconds to finish reconnecting instead of probing a half-switched tunnel at t=0.
                    wait_s = 0.0 if now else self.after_wake
                    if now and self._net_at is not None and self._net_at > now_mono:
                        wait_s = min(self._net_at - now_mono, 5.0)
                        self._net_at = None
                    if wait_s > 0 and self.stop.wait(wait_s):
                        return
                    wall, mono = time.time(), time.monotonic()
                    self.check_all(woke=True)
                    last = mono
                elif self._net_at is not None and now_mono >= self._net_at:
                    self._net_at = None
                    self.check_all()
                    last = now_mono
                elif not self.away and now_mono - last >= self.every:
                    self.check_all()
                    last = now_mono
            except Exception:  # noqa: BLE001 - last resort: say why, and the next pass tries again
                applog.note(f"Connection checks: a pass failed:\n{traceback.format_exc().rstrip()}")
                last = time.monotonic()  # not again at once: the next one is due a full period later
                if self.stop.wait(self.tick):
                    return


def watch_sleep(on_resume: Callable[[], None]) -> bool:
    """Call on_resume when logind says the computer woke up. False: no logind here (not Linux, no D-Bus)."""
    try:
        from gi.repository import Gio, GLib
    except (ImportError, ValueError):  # quiet: no PyGObject (the app has none): the clocks tell waking instead
        return False
    ready, ok = threading.Event(), []

    def on_signal(_bus, _sender, _path, _iface, _signal, params) -> None:
        if not params.unpack()[0]:  # False = resumed
            on_resume()

    def loop() -> None:
        ctx = GLib.MainContext.new()
        ctx.push_thread_default()  # the signal comes on this thread's own loop
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            bus.signal_subscribe("org.freedesktop.login1", "org.freedesktop.login1.Manager", "PrepareForSleep",
                                 "/org/freedesktop/login1", None, Gio.DBusSignalFlags.NONE, on_signal)
        except GLib.Error as e:
            applog.note(f"Sleep watch: logind can't be heard through PyGObject ({e}); the clocks tell waking instead")
            ready.set()
            return
        ok.append(True)
        ready.set()
        GLib.MainLoop.new(ctx, False).run()

    threading.Thread(target=loop, name="sleep-watch", daemon=True).start()
    ready.wait(5)
    return bool(ok)


def start() -> Health:
    """Start watching the hub's sessions (python -m hpc_hub.api calls this once)."""
    global _current
    from ..connect import vpn_sleeps
    from . import sleep_watch
    from .hub import hub
    h = _current = Health(lambda: hub().sessions.values(),
                          on_awake=lambda cluster: hub().emit("awake", {"cluster": cluster}),
                          on_woke=lambda slept: vpn_sleeps.after_wake(hub().sessions.values(), slept))
    # logind through jeepney (the app), else through PyGObject (run from the repository), else the clocks; the
    # clocks again if logind's bus goes away later (2026-12-06: until then nothing noticed waking up any more)
    heard = (sleep_watch.start(hub().before_sleep, h.resumed, lost=lambda: setattr(h, "jumps", True))
             or watch_sleep(h.resumed))
    # Windows and macOS keep the clocks too: their notices (sleep_watch_win/_mac) have not been through a real sleep
    # in a built app yet, and a wake told twice is one check (run() takes both in one turn)
    h.jumps = not heard or sys.platform in ("win32", "darwin")
    threading.Thread(target=h.run, name="health", daemon=True).start()
    return h
