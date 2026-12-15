"""macOS: hear from the power manager just before the Mac sleeps, and when it wakes, so the terminals stop showing
their sessions first, as on Linux and Windows (sleep_watch.py says why: with nothing to send, the cluster keeps the
login longer, and waking needs no Duo).

Through IOKit's IORegisterForSystemPower, called with ctypes (the frozen backend has no PyObjC), on a thread of its
own that runs the run loop the notices come on. macOS waits up to 30 seconds for each program to say it may sleep
(IOAllowPowerChange); it is told as soon as the terminals are paused, after sleep_watch.HOLD at the latest. What
follows each notice is sleep_events.py.

A Mac asleep wakes now and then by itself (Power Nap). It says so like any waking, so the terminals come back, and
are paused again when it goes back to sleep."""

import threading
import traceback
from collections.abc import Callable

from ..core import applog
from .sleep_events import Events

CAN_SLEEP = 0xE0000270  # kIOMessageCanSystemSleep: it asks whether it may sleep (idle); it waits for the answer
WILL_SLEEP = 0xE0000280  # kIOMessageSystemWillSleep: it is going to sleep; it waits to hear we are ready
HAS_POWERED_ON = 0xE0000300  # kIOMessageSystemHasPoweredOn: awake
READY = 5.0  # seconds to wait for the thread to say whether macOS will tell

_kept: list = []  # the callback: macOS calls it for as long as the backend runs


def route(events: Events, allow: Callable[[int], None]) -> Callable[[int, int], None]:
    """macOS' power notices to what they mean. allow(token): the Mac may go on to sleep now. It must be said for
    both sleep notices, or the Mac waits 30 seconds each time."""
    def on_notice(kind: int, token: int) -> None:
        if kind == CAN_SLEEP:
            allow(token)
        elif kind == WILL_SLEEP:
            try:
                events.sleeping()
            finally:
                allow(token)
        elif kind == HAS_POWERED_ON:
            events.woke()
    return on_notice


def _listen(events: Events, ready: Callable[[BaseException | None], None]) -> None:
    """Register with the power manager and run this thread's run loop for good. ready(None) once macOS will tell,
    ready(error) when it won't.

    Not run on a Mac yet: this was written on Linux, where only what follows each notice could be tested
    (tests/api/test_sleep_watch_mac.py). Its author checks this call in a build on a Mac next (a sleep, the pause
    before it and the terminals coming back after); until then, a mistake here would show as no pause, or as a
    "Sleep watch:" line in the log."""
    import ctypes
    import ctypes.util

    try:
        iokit = ctypes.CDLL(ctypes.util.find_library("IOKit"))
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        callback = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)

        iokit.IORegisterForSystemPower.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), callback,
                                                   ctypes.POINTER(ctypes.c_uint32)]
        iokit.IORegisterForSystemPower.restype = ctypes.c_uint32
        iokit.IOAllowPowerChange.argtypes = [ctypes.c_uint32, ctypes.c_long]
        iokit.IOAllowPowerChange.restype = ctypes.c_int
        iokit.IONotificationPortGetRunLoopSource.argtypes = [ctypes.c_void_p]
        iokit.IONotificationPortGetRunLoopSource.restype = ctypes.c_void_p
        cf.CFRunLoopGetCurrent.restype = ctypes.c_void_p
        cf.CFRunLoopAddSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        cf.CFRunLoopAddSource.restype = None
        cf.CFRunLoopRun.restype = None
        common_modes = ctypes.c_void_p.in_dll(cf, "kCFRunLoopCommonModes")

        root = [0]  # the power manager's port, known once registered: allowing a sleep names it
        on_notice = route(events, lambda token: iokit.IOAllowPowerChange(root[0], token))

        def called(_refcon, _service, kind, argument) -> None:
            try:
                on_notice(int(kind), int(argument or 0))
            except Exception:  # noqa: BLE001 - nothing may escape into the run loop
                applog.note(f"Sleep watch: a power notice broke:\n{traceback.format_exc().rstrip()}")

        held = callback(called)
        _kept[:] = [held]
        port, notifier = ctypes.c_void_p(), ctypes.c_uint32()
        root[0] = iokit.IORegisterForSystemPower(None, ctypes.byref(port), held, ctypes.byref(notifier))
        if not root[0]:
            raise OSError("IORegisterForSystemPower gave no connection")
        cf.CFRunLoopAddSource(cf.CFRunLoopGetCurrent(), iokit.IONotificationPortGetRunLoopSource(port), common_modes)
    except Exception as e:  # noqa: BLE001 - no IOKit, or it refuses: start() says so
        _kept.clear()
        ready(e)
        return
    ready(None)
    cf.CFRunLoopRun()  # for as long as the backend runs: the notices come on this thread


def start(before: Callable[[], None], after: Callable[[], None], listen: Callable = _listen) -> bool:
    """before: the Mac is about to sleep (it may take up to sleep_watch.HOLD seconds). after: it woke up. False:
    macOS won't tell (then nothing pauses, as before)."""
    said: list[BaseException | None] = []
    known = threading.Event()

    def ready(error: BaseException | None) -> None:
        said.append(error)
        known.set()

    def run() -> None:
        try:
            listen(Events(before, after), ready)
        except Exception as e:  # noqa: BLE001 - it must not end without a word
            applog.note(f"Sleep watch stopped:\n{traceback.format_exc().rstrip()}")
            ready(e)

    threading.Thread(target=run, name="sleep-watch", daemon=True).start()
    if not known.wait(READY) or said[0] is not None:
        why = f"{type(said[0]).__name__}: {said[0]}" if said else "no answer"
        applog.note(f"Sleep watch: macOS won't say when it sleeps ({why}); the terminals are not paused before a sleep")
        return False
    return True
