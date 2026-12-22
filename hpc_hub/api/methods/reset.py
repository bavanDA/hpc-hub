"""Settings > Reset HPC Hub and Uninstall HPC Hub (core/reset.py). The window disconnects first, asks before either,
and quits right after: the folders go once it has closed. Also Clear chat previews and drafts, which only asks."""

from ...agents import chat_cache
from ...connect import vpn_helper
from ...core import applog, config, reset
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
    if vpn_helper.needs_helper() and vpn_helper.setups_left():
        note = t("backend.reset.setupsWindows" if vpn_helper.WINDOWS else "backend.reset.setupsMac")
    return {"folders": [reset.shown(p) for p in reset.places() if p.exists()],
            "clusters": [c.name for c in hub().clusters],
            "kept": [t("backend.reset.keptKeys", path="~/.ssh"), t("backend.reset.keptFiles")],
            "note": note}


@method("app.reset")
def reset_app(asked: bool = False) -> dict:
    """Forget the saved logins now; remove the folders once the app has quit. The window quits next. Files a stopped
    VPN setup left go first, as that asks for permission: only when `asked`, the question showed the `note` of
    app.reset_info. Else they stay, for the next setup or the uninstaller to remove."""
    if asked:
        reset.remove_vpn_setups(lambda line: applog.note(f"reset: {line}"))
    forgot = reset.forget_logins(_cluster_ids())
    reset.after_quit([p for p in reset.places() if p.exists()], [])
    return {"logins": forgot}


@method("app.clear_chats")
def clear_chats() -> dict:
    """The chat lists kept on this computer (chat_cache). The window clears the unsent drafts in its own storage."""
    return {"lists": chat_cache.forget_all()}


@method("app.uninstall")
def uninstall(erase: bool = True) -> dict:
    """Remove HPC Hub: its VPN helper (asks for permission), its data when erase, then the app itself after it quits
    (Windows runs its uninstaller, macOS moves the app to the Trash, Linux removes the AppImage and menu entry).
    Nothing is removed when the app itself can't be (raises first)."""
    files, then = reset.uninstall_step()
    notes: list[str] = []
    reset.remove_vpn_helper(notes.append)
    forgot = reset.forget_logins(_cluster_ids()) if erase else 0
    folders = [p for p in reset.places() if p.exists()] if erase else []
    reset.after_quit(folders + files, then)
    return {"logins": forgot, "notes": notes}
