"""Windows: hear from the power manager just before the laptop sleeps or hibernates, and when it wakes, so the
terminals stop showing their sessions first, as on Linux (sleep_watch.py says why: with nothing to send, the cluster
keeps the login longer, and waking needs no Duo).

Through PowerRegisterSuspendResumeNotification with a callback: it needs no window and no message loop, and the
backend has neither. Windows waits for the callback only about two seconds before it sleeps anyway, so the hold is
shorter here (sleep_watch.HOLD).

Before this, Windows had no pause at all (2026-12-09 report: Duo after every sleep, while the cluster's web portal
in Chrome kept its sign-in). What follows each event is sleep_events.py."""

import traceback
from collections.abc import Callable

from ..core import applog
from .sleep_events import Events

SUSPEND = 4  # PBT_APMSUSPEND: about to sleep or hibernate
RESUME_SUSPEND = 7  # PBT_APMRESUMESUSPEND: awake, and somebody is there
RESUME_AUTOMATIC = 18  # PBT_APMRESUMEAUTOMATIC: awake (it comes first, and always)
DEVICE_NOTIFY_CALLBACK = 2

_kept: list = []  # the callback and what points at it: Windows calls it for as long as the backend runs


def route(events: Events) -> Callable[[int], None]:
    """Windows' power events to what they mean; the others (the charger, the battery) mean nothing here."""
    def on_event(kind: int) -> None:
        if kind == SUSPEND:
            events.sleeping()
        elif kind in (RESUME_AUTOMATIC, RESUME_SUSPEND):
            events.woke()
    return on_event


def _register(on_event: Callable[[int], None]) -> None:
    """Ask Windows to call on_event with each power event. Raises OSError when it won't.

    Not run on Windows yet: this was written on Linux, where only what follows each event could be tested
    (tests/api/test_sleep_watch_win.py). Its author checks this call in a build on a Windows laptop next (a sleep
    and a hibernate, the pause before each and the terminals coming back after); until then, a mistake here would
    show as no pause, or as a "Sleep watch:" line in the log."""
    import ctypes
    from ctypes import wintypes

    callback = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p)

    class Subscribe(ctypes.Structure):  # DEVICE_NOTIFY_SUBSCRIBE_PARAMETERS
        _fields_ = [("Callback", callback), ("Context", ctypes.c_void_p)]

    def called(_context, kind, _setting) -> int:
        try:
            on_event(int(kind))
        except Exception:  # noqa: BLE001 - nothing may escape into Windows' own thread
            applog.note(f"Sleep watch: a power event broke:\n{traceback.format_exc().rstrip()}")
        return 0

    held = callback(called)
    params = Subscribe(held, None)
    handle = ctypes.c_void_p()
    register = ctypes.WinDLL("powrprof.dll").PowerRegisterSuspendResumeNotification
    register.argtypes = [wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    register.restype = wintypes.DWORD
    _kept[:] = [held, params, handle]  # before the call: an event may come at once
    error = register(DEVICE_NOTIFY_CALLBACK, ctypes.byref(params), ctypes.byref(handle))
    if error:
        _kept.clear()
        raise OSError(f"PowerRegisterSuspendResumeNotification failed with error {error}")


def start(before: Callable[[], None], after: Callable[[], None]) -> bool:
    """before: the laptop is about to sleep (on Windows' thread; it has under two seconds). after: it woke up.
    False: Windows won't tell (then nothing pauses, as before)."""
    try:
        _register(route(Events(before, after)))
    except Exception as e:  # noqa: BLE001 - an old Windows, or one that refuses: no pause, and it says so
        applog.note(f"Sleep watch: Windows won't say when it sleeps ({type(e).__name__}: {e}); "
                    "the terminals are not paused before a sleep")
        return False
    return True
