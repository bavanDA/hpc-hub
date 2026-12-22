"""Logins in the system keyring: libsecret when PyGObject is there, else secretstorage on Linux, Keychain or
Credential Manager elsewhere, and the encrypted vault file on Android.

A login found is kept in memory for the backend's lifetime, so the keyring (a new D-Bus connection each time on
Linux) is asked once per login. Saving or clearing one changes what is kept. Nothing found is not kept: a locked
keyring or a dismissed unlock looks the same as no login, so the next load asks again.

Linux with no keyring at all (WSL, a plain window manager): you still sign in. A cluster's username is kept in
usernames.json, and a password only in memory until HPC Hub quits, never in a file."""

import json
import os
import sys
import threading
from contextlib import closing
from dataclasses import dataclass

from . import applog, config
from .toml_file import saving, write_atomic

try:
    import gi

    gi.require_version("Secret", "1")
    from gi.repository import Secret
except (ImportError, ValueError, AttributeError):  # quiet: no libsecret here, secretstorage or keyring is used instead
    Secret = None  # (AttributeError: a stray gi folder without PyGObject)

SCHEMA_NAME = "local.hpchub.Login"
SERVICE = "HPC Hub"  # keyring's service on macOS and Windows

SCHEMA = Secret.Schema.new(
    SCHEMA_NAME,
    Secret.SchemaFlags.NONE,
    {
        "cluster": Secret.SchemaAttributeType.STRING,
        "kind": Secret.SchemaAttributeType.STRING,
    },
) if Secret else None

SSH = "ssh"
VPN = "vpn"
NAMES = "usernames.json"  # next to clusters.toml: {"wulver/ssh": "jdoe"}, only where there is no keyring


@dataclass
class Login:
    username: str
    password: str


def cluster_username(host: str, typed: str) -> str:
    """The username as the cluster knows it. A campus email for this host's domain becomes its user part, so
    "ab123@example.edu" logs in to login.example.edu as ab123. Anything else stays as typed, a name.surname email
    too: that part is no ID (Yale's email is first.last@yale.edu, its NetID ab123; cut, it signed in as first.last,
    and the card's "Permission denied" never said the name was wrong). Kept whole, the card says it (messages.py)."""
    name = typed.strip()
    user, at, domain = name.rpartition("@")
    domain, host = domain.lower(), host.strip().lower()
    if at and user and "." not in user and domain and (host == domain or host.endswith("." + domain)):
        return user.lower()
    return name


def _attrs(cluster_id: str, kind: str) -> dict:
    return {"cluster": cluster_id, "kind": kind}


_cache: dict[tuple, str] = {}  # the secrets found, by their attrs: in memory only, never written anywhere
_cache_lock = threading.Lock()
_changes = 0  # counts saves and clears: a lookup that ran while one happened may be old, so it isn't kept


def _key(attrs: dict) -> tuple:
    return tuple(sorted(attrs.items()))


def _forget(attrs: dict) -> None:
    """Drop what is kept for these attrs; fewer attrs ({"cluster": ...}) drop every login they match."""
    global _changes
    with _cache_lock:
        _changes += 1
        for key in [k for k in _cache if set(attrs.items()) <= set(k)]:
            del _cache[key]


def _cached_lookup(attrs: dict) -> str | None:
    key = _key(attrs)
    with _cache_lock:
        if key in _cache:
            return _cache[key]
        before = _changes
    secret = _lookup(attrs)
    if secret:  # only a login found: nothing found may be a locked keyring, so that is asked again next time
        with _cache_lock:
            if _changes == before:
                _cache[key] = secret
    return secret


_said_no_service = False  # "no Secret Service here" is said once, not for every cluster at every start
_NO_SERVICE = ("org.freedesktop.secrets", "secret service", "serviceunknown", "autolaunch",
               "dbus_session_bus_address", "could not connect to d-bus", "cannot spawn a message bus")


def no_service(e: BaseException) -> bool:
    """Linux with no Secret Service to ask (no keyring daemon, no D-Bus session): secretstorage's
    SecretServiceNotAvailableException, or libsecret's GLib.Error saying the same."""
    if type(e).__name__ == "SecretServiceNotAvailableException":
        return True
    return any(w in str(e).lower() for w in _NO_SERVICE)


def _no_keyring(e: BaseException) -> bool:
    """no_service, or the session bus's socket is gone (FileNotFoundError); said once in the log."""
    global _said_no_service
    if not sys.platform.startswith("linux") or not (no_service(e) or isinstance(e, FileNotFoundError)):
        return False
    if not _said_no_service:
        _said_no_service = True
        applog.note(f"keyring: none on this computer ({type(e).__name__}: {e}): usernames are kept in {NAMES}, and "
                    "passwords only until HPC Hub quits. Install GNOME Keyring or KWallet to keep them")
    return True


def keyring_missing() -> bool:
    """Whether this computer has no keyring to keep a password in (asked now)."""
    try:
        _lookup(_attrs("hpc-hub", "check"))
    except Exception as e:  # noqa: BLE001 - any other trouble (a locked keyring) is still a keyring
        return _no_keyring(e)
    return False


def _names() -> dict[str, str]:
    path = config.CONFIG_DIR / NAMES
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return {k: v for k, v in found.items() if isinstance(v, str)}
    except FileNotFoundError:  # quiet: this computer has a keyring, or nothing is saved yet
        pass
    except (ValueError, AttributeError) as e:  # only usernames: you are asked for them again
        applog.note(f"keyring: {path} can't be read: {type(e).__name__}: {e}")
    return {}


def _set_name(attrs: dict, username: str) -> None:
    """Keep the username in NAMES; "" takes it out. The password never comes here."""
    path = config.CONFIG_DIR / NAMES
    if not username and not path.exists():
        return
    with saving(path):
        names = _names()
        before = dict(names)
        names.pop(_account(attrs), None)
        if username:
            names[_account(attrs)] = username
        if names != before:
            write_atomic(path, json.dumps(names, indent=1) + "\n")
            path.chmod(0o600)


def save(cluster_id: str, kind: str, login: Login) -> None:
    global _changes
    secret = json.dumps({"username": login.username, "password": login.password})
    attrs = _attrs(cluster_id, kind)
    _forget(attrs)  # a store that fails leaves nothing kept: the next load asks the keyring what it has
    try:
        _store(attrs, f"HPC Hub {kind.upper()} login ({cluster_id})", secret)
        kept = ""  # the keyring has it: a name from before there was one goes
    except Exception as e:
        if kind not in (SSH, VPN) or not _no_keyring(e):
            raise
        kept = login.username
    if kind in (SSH, VPN):
        _set_name(attrs, kept)
    with _cache_lock:
        _changes += 1
        _cache[_key(attrs)] = secret


def load(cluster_id: str, kind: str) -> Login | None:
    attrs = _attrs(cluster_id, kind)
    try:
        secret = _cached_lookup(attrs)
    except Exception as e:
        if not _no_keyring(e):
            raise
        secret = None
    if not secret:
        name = _names().get(_account(attrs), "") if kind in (SSH, VPN) else ""
        return Login(name, "") if name else None
    try:
        data = json.loads(secret)
        return Login(data.get("username", ""), data.get("password", ""))
    except (ValueError, AttributeError) as e:
        # what is saved isn't a login HPC Hub wrote: say so (the error's kind only, never what the keyring gave)
        applog.note(f"keyring: the saved {kind} login for {cluster_id} can't be read ({type(e).__name__}): "
                    "it counts as none")
        return None


def clear(cluster_id: str, kind: str) -> None:
    attrs = _attrs(cluster_id, kind)
    try:
        _clear(attrs)
    except Exception as e:
        if not _no_keyring(e):  # with no keyring nothing was saved in one
            raise
    finally:
        _forget(attrs)  # even when the clear failed: the keyring is asked again
        _set_name(attrs, "")


def _vault():
    """macOS Keychain or Windows Credential Manager, picked by name: left to itself, keyring may fall back to a
    weak store (a plain file) on a system without a vault, and other people's passwords must never land there."""
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    elif sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring as Keyring
    elif sys.platform == "android":
        from .vault_file import FileVault as Keyring
    else:
        raise RuntimeError("No safe place to keep passwords here. Install GNOME Keyring or KWallet")
    return Keyring()


def store_name() -> str:
    """Which store keeps the passwords here, so the app can name it next to Remember my password: "keychain"
    (macOS), "windows" (Credential Manager), "phone" (the encrypted file on Android), "kwallet" (Linux on KDE)
    or "gnome-keyring" (Linux otherwise: libsecret and secretstorage both reach the desktop's Secret Service)."""
    if sys.platform == "darwin":
        return "keychain"
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "android":
        return "phone"
    if "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper():
        return "kwallet"
    return "gnome-keyring"


def _secret_service() -> bool:
    return Secret is None and sys.platform.startswith("linux")


def _account(attrs: dict) -> str:
    return f"{attrs['cluster']}/{attrs['kind']}"


def _store(attrs: dict, label: str, secret: str) -> None:
    if Secret:
        Secret.password_store_sync(SCHEMA, attrs, Secret.COLLECTION_DEFAULT, label, secret, None)
    elif _secret_service():
        import secretstorage

        with closing(secretstorage.dbus_init()) as conn:
            collection = secretstorage.get_default_collection(conn)
            if collection.is_locked():
                collection.unlock()
            # libsecret keeps the schema name in xdg:schema, so both apps find the same entry
            collection.create_item(label, {"xdg:schema": SCHEMA_NAME, **attrs}, secret.encode(), replace=True)
    else:
        _vault().set_password(SERVICE, _account(attrs), secret)


def _lookup(attrs: dict) -> str | None:
    if Secret:
        return Secret.password_lookup_sync(SCHEMA, attrs, None)
    if _secret_service():
        import secretstorage

        with closing(secretstorage.dbus_init()) as conn:
            for item in secretstorage.search_items(conn, {"xdg:schema": SCHEMA_NAME, **attrs}):
                if item.is_locked():
                    item.unlock()
                return item.get_secret().decode()
        return None
    return _vault().get_password(SERVICE, _account(attrs))


def _clear(attrs: dict) -> None:
    if Secret:
        Secret.password_clear_sync(SCHEMA, attrs, None)
    elif _secret_service():
        import secretstorage

        with closing(secretstorage.dbus_init()) as conn:
            for item in secretstorage.search_items(conn, {"xdg:schema": SCHEMA_NAME, **attrs}):
                item.delete()
    elif sys.platform == "android":
        _vault().delete_password(SERVICE, _account(attrs))
    else:
        from keyring.errors import PasswordDeleteError

        try:
            _vault().delete_password(SERVICE, _account(attrs))
        except PasswordDeleteError:  # quiet: nothing was saved, which is what clearing wants
            pass
