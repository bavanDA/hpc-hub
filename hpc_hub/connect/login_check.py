"""Check a typed username and password before the first connect, so a typo shows at once (first start, Settings).

The password is sent once; the question that comes next tells whether it was right. A second password question
means it wasn't; Duo, an authenticator code or a finished login mean it was. Duo is never answered, so no push
goes to the phone. The check uses its own SSH socket, so a real connection to the cluster is never touched."""

from dataclasses import replace

from ..core.config import ClusterConfig
from ..core.ssh import SshError, new_master
from ..core.text import message, t
from . import prompts
from .messages import (
    duo_account_off,
    duo_account_off_message,
    login_refused,
    maintenance_message,
    maintenance_notice,
    must_change_message,
    plain,
)
from .network import reachable

TIMEOUT = 45


def check(cfg: ClusterConfig, askpass, username: str, password: str) -> dict:
    """{ok: True} it works, {ok: False, text} the password was refused, {ok: None, text} can't tell (no password,
    the cluster out of reach, any other failure): the first start goes on and the real connect says more."""
    if not password:
        return {"ok": None, "text": t("backend.connect.checkNoPassword")}
    if not reachable(cfg.host, cfg.port or 22):
        if cfg.vpn.enabled:
            return {"ok": None, "text": t("backend.connect.checkLaterVpn", name=cfg.name)}
        return {"ok": None, "text": t("backend.connect.checkLater", name=cfg.name)}
    from ..core import new_host_key  # only now: it loads asyncssh
    try:
        new_host_key.settle(cfg, username, None)
    except SshError:  # quiet: a new key; Connect shows it first, and no password goes there before
        return {"ok": None, "text": t("backend.connect.checkLaterKey", name=cfg.name)}
    seen = {"passwords": 0, "past": False, "change": False}
    # what the sign-in said, as the real connect reads it (session.py ssh_log): Duo turned the account off, or the
    # banner says the cluster is down for maintenance. Either way the password asked again after it isn't wrong.
    said = {"duo_off": False, "down": ""}

    def on_log(line: str) -> None:
        if duo_account_off(line):
            said["duo_off"] = True
        if not said["down"] and (notice := maintenance_notice(line)):
            said["down"] = notice

    def on_prompt(prompt: str) -> str | None:
        kind = prompts.classify(prompt)
        if kind == prompts.PASSWORD:
            seen["passwords"] += 1
            return password if seen["passwords"] == 1 else None  # asked again: it was wrong, stop before a lockout
        if kind == prompts.CHANGE and seen["passwords"]:  # the expired password's change: it was right
            seen["change"] = True
            return None
        seen["past"] = seen["passwords"] > 0  # a question after the password (Duo, a code): it was right
        return None

    token = askpass.register(on_prompt)
    master = new_master(replace(cfg, id=f"{cfg.id}-check"), username, askpass.env(token), on_log, ask=on_prompt)
    try:
        master.start(timeout=TIMEOUT)
        return {"ok": True, "text": ""}  # no second step: logged in
    except (SshError, OSError) as e:  # quiet: the check's answer below says it
        failed = message(e)
    finally:
        askpass.unregister(token)
        master.stop()
    if seen["change"]:  # right, but it must be changed before the cluster lets you in
        return {"ok": None, "text": must_change_message(cfg)}
    if seen["past"]:
        return {"ok": True, "text": ""}
    errors = list(getattr(master, "_errors", None) or [])  # OpenSSH's own thread may say it after the question
    if said["duo_off"] or any(duo_account_off(line) for line in errors):
        return {"ok": None, "text": duo_account_off_message(cfg)}
    if said["down"]:
        return {"ok": None, "text": maintenance_message(cfg, said["down"])}
    if seen["passwords"] > 1:
        return {"ok": False, "text": login_refused(cfg, username)}
    return {"ok": None, "text": plain(failed, cfg)}
