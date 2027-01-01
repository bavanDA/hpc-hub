"""Settings > Reset HPC Hub and Uninstall HPC Hub (core/reset.py). The window disconnects first, asks before either,
and quits right after: the folders go once it has closed. Also Clear chat previews and drafts, which only asks."""

import itertools
import subprocess
import threading
from dataclasses import dataclass, field

from ...agents import chat_cache
from ...connect import vpn_helper
from ...core import applog, config, reset
from ...core.reset import ResetError
from ...core.text import t
from ..server import method


def _cluster_ids() -> list[str]:
    from ..hub import hub
    ids = [c.id for c in hub().clusters]
    try:
        ids += [c.id for c in config.load()]
    except (OSError, ValueError) as e:  # their saved logins may then stay in the keyring
        applog.note(f"reset: clusters.toml couldn't be read, so only the clusters shown are reset: {e}")
    return list(dict.fromkeys(ids))


@method("app.reset_info")
def info() -> dict:
    """What a reset removes and keeps, as the confirmation shows it. `note`: the permission it asks for, if any."""
    from ..hub import hub
    note = ""
    if vpn_helper.needs_helper() and not reset.TEST_APP and vpn_helper.setups_left():
        note = t("backend.reset.setupsWindows" if vpn_helper.WINDOWS else "backend.reset.setupsMac")
    return {"folders": [reset.shown(p) for p in reset.places() if p.exists()],
            "clusters": [c.name for c in hub().clusters],
            "kept": [t("backend.reset.keptKeys", path="~/.ssh"), t("backend.reset.keptFiles")],
            "note": note}


# Reset and Uninstall go in steps, each asked for by the window, so nothing happens after it stopped waiting and said
# that it failed. app.reset or app.uninstall does what asks for permission and gives `ready`; app.remove(ready) starts
# the process that removes everything once the app has quit; the logins go when the window is gone and that process
# still waits (window_gone). app.remove_stop ends it at any point before.

@dataclass
class _Removal:
    ready: int
    app: bool  # remove the app too, not only what it saved
    erase: bool  # the folders and the logins
    clusters: list[str] = field(default_factory=list)  # whose logins
    remover: subprocess.Popen | None = None


_numbers = itertools.count(1)
_removal: _Removal | None = None
_lock = threading.Lock()
FORGET_WAIT = 30  # seconds the keyring gets once the window is gone: the remover waits for this process too


def _prepared(app: bool, erase: bool) -> int:
    global _removal
    with _lock:
        _stop()
        _removal = _Removal(next(_numbers), app, erase)
        return _removal.ready


def _stop() -> None:
    global _removal
    if _removal and _removal.remover and _removal.remover.poll() is None:
        _removal.remover.terminate()
        applog.note("reset: the removal was stopped; nothing was removed")
    _removal = None


@method("app.reset")
def reset_app(asked: bool = False) -> dict:
    """The first step of a reset. Files a stopped VPN setup left go here, as that asks for permission: only when
    `asked`, the question showed the `note` of app.reset_info. Else, or after a No, they stay, for the next setup or the
    uninstaller to remove."""
    if asked:
        reset.remove_vpn_setups(lambda line: applog.note(f"reset: {line}"))
    return {"ready": _prepared(app=False, erase=True)}


@method("app.remove")
def remove(ready: int) -> None:
    """The window still waits, and quits next: start the process that removes the folders (and the app) after that."""
    with _lock:
        if _removal is None or _removal.ready != ready or _removal.remover:
            raise ResetError(t("backend.core.removeStopped"))
        files, then = reset.uninstall_step() if _removal.app else ([], [])
        folders = [p for p in reset.places() if p.exists()] if _removal.erase else []
        _removal.clusters = _cluster_ids() if _removal.erase else []
        _removal.remover = reset.after_quit(folders + files, then)


@method("app.remove_stop")
def remove_stop() -> None:
    """The window gave up waiting, or a step failed: nothing more is removed, now or when it quits."""
    with _lock:
        _stop()


def window_gone() -> None:
    """The window has closed (api/__main__.py). Forget the logins if the removal goes ahead: one that was stopped, or
    that found the app still open and gave up, keeps them."""
    global _removal
    with _lock:
        removal, _removal = _removal, None
    if not removal or not removal.erase or not removal.remover or removal.remover.poll() is not None:
        return
    forget = threading.Thread(target=reset.forget_logins, args=(removal.clusters,), daemon=True)
    forget.start()
    forget.join(FORGET_WAIT)


@method("app.clear_chats")
def clear_chats() -> dict:
    """The chat lists kept on this computer (chat_cache). The window clears the unsent drafts in its own storage."""
    return {"lists": chat_cache.forget_all()}


@method("app.uninstall")
def uninstall(erase: bool = True) -> dict:
    """The first step of removing HPC Hub: its VPN helper, which asks for permission. A No, or no answer in time, stops
    the uninstall (raises), and so does an app that can't be removed (before anything is asked). app.remove then
    removes its data when erase, and the app itself after it quits (Windows runs its uninstaller, macOS moves the app
    to the Trash, Linux removes the AppImage and menu entry)."""
    reset.uninstall_step()
    notes: list[str] = []
    try:
        reset.remove_vpn_helper(notes.append)
    finally:
        for line in notes:
            applog.note(f"uninstall: {line}")
    return {"ready": _prepared(app=True, erase=erase), "notes": notes}
