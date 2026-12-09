"""Windows: hear from the power manager just before the laptop sleeps or hibernates, and when it wakes, so the
terminals stop showing their sessions first, as on Linux (sleep_watch.py says why: with nothing to send, the cluster
keeps the login longer, and waking needs no Duo).

Through PowerRegisterSuspendResumeNotification with a callback: it needs no window and no message loop, and the
backend has neither. Windows waits for the callback only about two seconds before it sleeps anyway, so the hold is
shorter here (sleep_watch.HOLD).

Before this, Windows had no pause at all (2026-12-09 report: Duo after every sleep, while the cluster's web portal
in Chrome kept its sign-in), and the paused terminals come back only when waking is heard. So if Windows says
nothing about waking, a timer started before the sleep says it instead: timers stand still while the computer
sleeps, so it runs out a moment after waking."""

import threading
import traceback
from collections.abc import Callable

from ..core import applog

SUSPEND = 4  # PBT_APMSUSPEND: about to sleep or hibernate
RESUME_SUSPEND = 7  # PBT_APMRESUMESUSPEND: awake, and somebody is there
RESUME_AUTOMATIC = 18  # PBT_APMRESUMEAUTOMATIC: awake (it comes first, and always)
DEVICE_NOTIFY_CALLBACK = 2
LATE = 30.0  # seconds awake after which waking is taken as said

_kept: list = []  # the callback and what points at it: Windows calls it for as long as the backend runs


class Watch:
    """What each word from the power manager leads to. Apart from Windows itself, so it is tested anywhere."""

    def __init__(self, before: Callable[[], None], after: Callable[[], None], late: float = LATE,
                 timer: Callable = threading.Timer):
        self.before, self.after, self.late, self.timer = before, after, late, timer
        self._lock = threading.Lock()
        self._asleep = False

    def event(self, kind: int) -> None:
        if kind == SUSPEND:
            with self._lock:
                self._asleep = True
            try:
                self.before()
            except Exception:  # noqa: BLE001 - sleeping must never wait on a mistake here
                applog.note(f"Before sleeping:\n{traceback.format_exc().rstrip()}")
            waiting = self.timer(self.late, self._woke)
            waiting.daemon = True
            waiting.start()
        elif kind in (RESUME_AUTOMATIC, RESUME_SUSPEND):
            self._woke()

    def _woke(self) -> None:
        with self._lock:  # Windows says it twice when you are there, and the timer says it too: once is enough
            if not self._asleep:
                return
            self._asleep = False
        try:
            self.after()
        except Exception:  # noqa: BLE001 - the next wake tries again
            applog.note(f"After waking up:\n{traceback.format_exc().rstrip()}")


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
        _register(Watch(before, after).event)
    except Exception as e:  # noqa: BLE001 - an old Windows, or one that refuses: no pause, and it says so
        applog.note(f"Sleep watch: Windows won't say when it sleeps ({type(e).__name__}: {e}); "
                    "the terminals are not paused before a sleep")
        return False
    return True
