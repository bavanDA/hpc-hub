"""People on your server: the accounts on a server you added, for a sign-in that can use sudo there (session json
`admin`). people.list reads them without root; every change is one fixed script (core/people_scripts.py) run with sudo.

sudo -n over HPC Hub's own login first: done when sudo needs no password (or still has it). Otherwise the answer is
{needs_password, argv, title}: the app opens a Terminal tab with that argv (told to the window as "pty-argv"), where
you type your sudo password to sudo itself. HPC Hub never sees, keeps, types or logs it.

Never your own account, never a system account (the script checks both again as root)."""

import shlex
import subprocess

from ...core import applog
from ...core import people as p
from ...core import people_scripts as scripts
from ...core.text import t
from ..hub import hub
from ..server import method

SUDO_TIMEOUT = 30
SCRIPT_TIMEOUT = 180  # userdel -r of a big home folder takes a while


def _server(cluster: str):
    """The session of a server you added, connected."""
    s = hub().session(cluster)
    if not s.is_server:
        raise ValueError(t("backend.people.notAServer", name=s.cfg.name))
    return hub().connected(cluster)


def _you(s) -> str:
    return getattr(s.ssh, "username", "") or ""


def _why(res, skip: str = "") -> str:
    """The last thing the server said on stderr (else stdout): a command's own error. skip: a line that isn't a
    reason (a script's own "That didn't work ... the lines above say why", meant for its Terminal tab)."""
    for text in (res.stderr or "", res.stdout or ""):
        lines = [line.strip() for line in text.splitlines() if line.strip() and line.strip() != skip]
        if lines:
            return lines[-1][:300]
    return ""


@method("people.list", slow=True)
def list_people(cluster: str) -> dict:
    """{you, admin, group, people: [{user, name, uid, home, sudo, locked, key, last, last_at, locked_at, you}]}
    (core/people.parse_list)."""
    s = _server(cluster)
    res = s.ssh.on_login(p.LIST, timeout=60, fast=False)
    found = p.parse_list(res.stdout or "")
    if found is None:
        applog.note(f"people: {cluster}'s accounts couldn't be read (exit code {res.returncode}): {_why(res)}")
        raise RuntimeError(t("backend.people.listFailed", name=s.cfg.name, why=_why(res) or res.returncode))
    if found["admin"] != s.admin:  # your groups changed since you signed in: the card's menu follows
        s.admin = found["admin"]
        hub().state_changed(s)
    return found


def _change(cluster: str, user: str, action: str, script) -> dict:
    """Run one change as root: {done, text, note?} through sudo -n, or {needs_password, argv, title} for a Terminal
    tab. note: done, and the text has something to know (they are still signed in). script:
    makes the script from the checked values (ValueError in words when one is wrong)."""
    s = _server(cluster)
    if not s.admin:
        raise ValueError(t("backend.people.notAdmin", name=s.cfg.name))
    text = script()  # every value checked before anything runs
    if user.strip() == _you(s):
        raise ValueError(t("backend.people.yourself", user=user.strip()))
    try:
        asked = s.ssh.on_login("sudo -n true", timeout=SUDO_TIMEOUT, fast=False)
    except subprocess.TimeoutExpired:
        raise RuntimeError(t("backend.people.unreachable", name=s.cfg.name, why=f"{SUDO_TIMEOUT} s")) from None
    if asked.returncode == 255:
        raise RuntimeError(t("backend.people.unreachable", name=s.cfg.name, why=_why(asked)))
    if asked.returncode == 127:
        raise RuntimeError(t("backend.people.noSudo", name=s.cfg.name))
    if asked.returncode != 0:  # sudo wants your password: you type it in the Terminal tab, to sudo itself
        argv = s.ssh.argv(f"sudo sh -c {shlex.quote(text)}", tty=True)  # tells the window ("pty-argv")
        applog.note(f"people: {action} {user.strip()} on {cluster} goes to a Terminal tab (sudo asks there)")
        return {"needs_password": True, "argv": argv, "title": t("backend.people.title", name=s.cfg.name)}
    try:
        res = s.ssh.on_login(f"sudo -n sh -c {shlex.quote(text)}", timeout=SCRIPT_TIMEOUT, fast=False)
    except subprocess.TimeoutExpired:  # its own words are the whole command; the script can still finish there
        applog.note(f"people: {action} {user.strip()} on {cluster}: no answer in {SCRIPT_TIMEOUT} s")
        raise RuntimeError(t("backend.people.noAnswer", name=s.cfg.name, n=SCRIPT_TIMEOUT)) from None
    applog.note(f"people: {action} {user.strip()} on {cluster}: exit code {res.returncode}")
    return _answer(res, user.strip(), action)


def _refused(code: int, text: str) -> dict:
    """Not done, with why: {done: False, text, keep_home: True} when the window can offer to remove the person and keep
    their home folder, else a ValueError."""
    if code in scripts.KEEP_HOME:
        return {"done": False, "text": text, "keep_home": True}
    raise ValueError(text)


def _answer(res, user: str, action: str) -> dict:
    """The script's exit code in words: done, or why not (_refused)."""
    if res.returncode == 0:
        return {"done": True, "text": t(f"backend.people.done.{scripts.DONE[action]}", user=user)}
    if res.returncode == scripts.ALREADY and action == "addKey":
        return {"done": True, "text": t("backend.people.done.keyThere", user=user)}
    note = scripts.NOTES.get((res.returncode, action))
    if note:  # done, and you should know something about it
        why = _why(res, skip=t("backend.people.terminalHalf", user=user)) if res.returncode == scripts.HALF else ""
        return {"done": True, "text": t(f"backend.people.done.{note}", user=user, why=why), "note": True}
    if res.returncode in scripts.FOUND:
        said = scripts.found(res.returncode, user, res.stdout or "")
        if said is not None:
            text = t(f"backend.people.{scripts.FOUND[res.returncode][0]}", user=user, **said)
            return _refused(res.returncode, text)
    if res.returncode in scripts.REFUSALS:
        key = scripts.REFUSALS[res.returncode]
        return _refused(res.returncode, t(f"backend.people.{key}", user=user) if key != "noSudoGroup"
                        else t(f"backend.people.{key}"))
    why = _why(res, skip=t("backend.people.terminalFailed", user=user))
    if why:
        raise ValueError(t("backend.people.failed", why=why))
    raise ValueError(t("backend.people.failedNoReason", code=res.returncode))


@method("people.add", slow=True)
def add(cluster: str, user: str, name: str = "", key: str = "", sudo: bool = False) -> dict:
    """A new account with its own home folder (700), signed in to with their key only: no password is made."""
    return _change(cluster, str(user), "add", lambda: scripts.add_script(user, name, key, sudo is True))


@method("people.add_key", slow=True)
def add_key(cluster: str, user: str, key: str) -> dict:
    return _change(cluster, str(user), "addKey", lambda: scripts.add_key_script(user, key))


@method("people.set_sudo", slow=True)
def set_sudo(cluster: str, user: str, on: bool) -> dict:
    return _change(cluster, str(user), "sudoOn" if on is True else "sudoOff",
                   lambda: scripts.sudo_script(user, on is True))


@method("people.lock", slow=True)
def lock(cluster: str, user: str) -> dict:
    return _change(cluster, str(user), "lock", lambda: scripts.lock_script(user, True))


@method("people.unlock", slow=True)
def unlock(cluster: str, user: str) -> dict:
    return _change(cluster, str(user), "unlock", lambda: scripts.lock_script(user, False))


@method("people.remove", slow=True)
def remove(cluster: str, user: str, home: bool = False) -> dict:
    """userdel, or userdel -r with home. Refused while they are signed in or a program of theirs
    runs."""
    return _change(cluster, str(user), "removeHome" if home is True else "remove",
                   lambda: scripts.remove_script(user, home is True))
