"""Logins kept in the keyring: usernames come out, passwords only go in.

A password is saved only when you ask for it (2026-12-03, the owner: "some users don't feel safe saving their
password"). First-time setup asks for the username alone. Connect asks for the password when a sign-in needs one
(session._password, so a key login asks nothing), with a Remember my password box, unchecked at first: checked, the
cluster's password goes in the keyring and isn't asked again; unchecked, it stays in this process's memory until HPC
Hub quits, never on disk, in the keyring or in a log. A password saved before stays saved and is used as before;
Forget saved password (the cluster's sign-in settings) removes it and keeps the username."""

import json

from ...connect import login_check
from ...core import credentials
from ...core.credentials import Login
from ...core.text import t
from ..hub import hub
from ..server import method

KINDS = (credentials.SSH, credentials.VPN)


def _memory() -> dict:
    """Passwords typed and not saved: (cluster, kind) -> password, until the app quits."""
    return hub().__dict__.setdefault("passwords", {})


def for_connect(cfg, vpn_only: bool = False) -> tuple[Login, Login | None]:
    """The SSH and VPN logins to connect with: the VPN uses the SSH login or its own. A VPN with a login of its own
    that has none saved starts with none: a web sign-in (Yale's Microsoft page) asks for it there, and remembers
    you (2026-11-22, owner: "why do you ask for username when you don't need that"); one that wants it typed
    first says so (vpn.py). vpn_only with such a VPN needs no SSH username either: setup brings it up for Yale's
    key page before the NetID is saved. A password neither saved nor typed earlier in this run is "": the session
    asks for it only if the sign-in wants one (password_for), so this never asks and never waits."""
    saved = credentials.load(cfg.id, credentials.SSH)
    own_vpn = cfg.vpn.enabled and not cfg.vpn.same_login_as_ssh
    if not saved or not saved.username:
        if not (vpn_only and own_vpn):
            raise ValueError(t("backend.logins.addUsername", name=cfg.name))
        ssh = Login("", "")
    else:
        # a server's user name is as typed and checked (Add a server): never shortened like a campus email
        ssh = Login(saved.username.strip() if cfg.is_server else credentials.cluster_username(cfg.host, saved.username),
                    saved.password or _memory().get((cfg.id, credentials.SSH), ""))
    if not cfg.vpn.enabled:
        return ssh, None
    if not own_vpn:
        return ssh, Login(ssh.username, ssh.password)
    vpn = credentials.load(cfg.id, credentials.VPN)
    if not vpn or not vpn.username:
        return ssh, Login("", "")  # signed in on the VPN's own page
    # as before, a VPN login saved without a password uses the cluster's saved one
    password = vpn.password or _memory().get((cfg.id, credentials.VPN), "") or (saved.password if saved else "")
    return ssh, Login(vpn.username, password)


def _answer(typed: str) -> tuple[str, bool]:
    """The password question's answer: {"password", "remember"} from a window with the Remember my password box,
    or the password alone from one without it, kept in memory only."""
    if typed.startswith("{"):
        try:
            got = json.loads(typed)
        except ValueError:  # quiet: a password that starts with "{" (never logged: it is one)
            got = None
        if (isinstance(got, dict) and set(got) == {"password", "remember"} and isinstance(got["password"], str)
                and isinstance(got["remember"], bool)):
            return got["password"], got["remember"]
    return typed, False


def password_for(cfg, kind: str, username: str, ask: bool = True) -> str | None:
    """The password a sign-in asks for when none is saved: the one typed earlier in this run, else (ask) asked now
    and kept in memory, and saved in the keyring when Remember my password is checked (unchecked at first). A VPN
    with the cluster's own login (same_login_as_ssh) asks once for both, as "ssh", and saves that one login.
    None: none typed, or the question was closed. "": not asked, a cluster that signs in with a key only (Yale's),
    where the cluster asking means the key isn't on it yet. A server you added never gets one: its key signs in,
    and HPC Hub never asks for, types or keeps its password."""
    if getattr(cfg, "is_server", False):
        return ""
    key = (cfg.id, kind)
    if key in _memory():
        return _memory()[key]
    if kind == credentials.SSH and cfg.key_page and not cfg.password_too:
        return ""
    if not ask:
        return None
    if kind == credentials.VPN:
        prompt = t("backend.logins.vpnPasswordFor", username=username, name=cfg.name)
    else:
        prompt = t("backend.logins.passwordFor", username=username, name=cfg.name)
    typed = hub().question("ask", {"cluster": cfg.id, "name": cfg.name, "prompt": prompt, "remember": False})
    password, keep = _answer(typed or "")
    if not password:
        return None
    _memory()[key] = password
    if keep:
        saved = credentials.load(cfg.id, kind)
        credentials.save(cfg.id, kind, Login(saved.username if saved and saved.username else username, password))
    return password


def password_refused(cfg, kind: str) -> None:
    """The cluster or the VPN refused the password typed in this run: the next Connect asks again, and it doesn't
    stay saved."""
    typed = _memory().pop((cfg.id, kind), None)
    saved = credentials.load(cfg.id, kind) if typed else None
    if saved and saved.password == typed:
        credentials.save(cfg.id, kind, Login(saved.username, ""))


@method("clusters.login")
def login(cluster: str) -> dict:
    """The saved usernames, and whether a password is saved."""
    cfg = hub().session(cluster).cfg
    out = {}
    for kind in KINDS:
        saved = credentials.load(cfg.id, kind)
        out[kind] = {"username": saved.username if saved else "", "password": bool(saved and saved.password)}
    return out


@method("clusters.password_store")
def password_store() -> dict:
    """Where a remembered password is kept on this computer or phone (credentials.store_name), for the note by
    Remember my password: {store: "gnome-keyring" | "kwallet" | "keychain" | "windows" | "phone"}, or "none" on a
    Linux computer with no keyring, where a password stays in memory until HPC Hub quits."""
    return {"store": "none" if credentials.keyring_missing() else credentials.store_name()}


def _username(username: str) -> str:
    username = username.strip()
    if not username:
        raise ValueError(t("backend.logins.usernameEmpty"))
    return username


def _save_username_only(cluster: str, kind: str, username: str, password: str | None) -> None:
    """The keyring keeps the username; a password typed now stays in memory."""
    username = _username(username)
    if password:
        _memory()[(cluster, kind)] = password
    saved = credentials.load(cluster, kind)
    if saved != Login(username, ""):
        credentials.save(cluster, kind, Login(username, ""))


def _save_with_password(cluster: str, kind: str, username: str, password: str | None) -> None:
    """An empty password keeps the saved one."""
    username = _username(username)
    saved = credentials.load(cluster, kind)
    password = password or (saved.password if saved else "")
    if saved != Login(username, password):
        credentials.save(cluster, kind, Login(username, password))


@method("clusters.set_login")
def set_login(cluster: str, kind: str, username: str, password: str | None = None, remember: bool = True) -> None:
    """Save a login; an empty password keeps the saved one. remember False keeps a typed password in memory until
    HPC Hub quits, and the keyring the username only (the wrong-password window, Remember my password unchecked)."""
    cfg = hub().session(cluster).cfg
    if kind not in KINDS:
        raise ValueError(t("backend.logins.noKind", kind=str(kind)))
    if kind == credentials.SSH:  # a campus email typed for the cluster's own domain is the username
        username = credentials.cluster_username(cfg.host, username)
    if cfg.is_server and username.strip():  # as strict as when it was added
        from .servers import check_user
        username = check_user(username)
    save = _save_with_password if remember else _save_username_only
    save(cfg.id, kind, username, password)


@method("clusters.check_login", slow=True)
def check_login(cluster: str, username: str, password: str = "") -> dict:
    """Whether this username and password work, before you connect (login_check.py: no Duo push). An empty
    password checks the saved one. {ok: True | False | None (can't tell from this network), text}."""
    cfg = hub().session(cluster).cfg
    username = credentials.cluster_username(cfg.host, username)
    if not username:
        raise ValueError(t("backend.logins.usernameEmpty"))
    saved = credentials.load(cfg.id, credentials.SSH)
    return login_check.check(cfg, hub().askpass, username, password or (saved.password if saved else ""))


@method("clusters.forget_logins")
def forget_logins(cluster: str, keep_username: bool = False) -> None:
    """Forget saved password: remove the saved passwords and the ones typed in this run (a connection that is up
    stays up); keep_username leaves the usernames."""
    cfg = hub().session(cluster).cfg
    for kind in KINDS:
        saved = credentials.load(cfg.id, kind) if keep_username else None
        credentials.clear(cfg.id, kind)
        _memory().pop((cfg.id, kind), None)
        if saved and saved.username:
            credentials.save(cfg.id, kind, Login(saved.username, ""))
