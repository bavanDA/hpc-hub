"""Settings > Back up: HPC Hub's settings and saved logins in one file locked with a password you choose, to keep
somewhere safe or bring to another computer, and to import back.

What goes in: the settings files (~/.config/hpc-hub: clusters, app settings, projects, layout) and the logins HPC Hub
saved in the system keyring (each cluster's SSH and VPN login, the Globus sign-in). Not: SSH keys in ~/.ssh (yours,
not HPC Hub's), anything on the clusters.

The file is JSON: a header (format, scrypt settings, salt, nonce) and the contents sealed with AES-256-GCM under a key
scrypt makes from the password; the header is checked with it, so it can't be changed either. Without the password
the file tells nothing but that it is an HPC Hub backup."""

import base64
import json
import os
import shutil
import time
from pathlib import Path

from . import applog, credentials
from .config import CONFIG_DIR
from .text import t, tn
from .toml_file import CONTROL, is_text

FORMAT = "hpc-hub-backup"
SUFFIX = ".hpchub"
MIN_PASSWORD = 8
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}  # about 32 MB and a fraction of a second, per try
MAX_FILE = 20_000_000
MAX_MEMORY = 256 * 1024 * 1024  # what opening a file may cost at most, whatever its header asks
FILE_TYPES = (".toml", ".json")  # the settings files; backups like clusters.toml.bak-* stay out


class BackupError(Exception):
    pass


class WrongPassword(BackupError):
    pass


def _key(password: str, salt: bytes, kdf: dict) -> bytes:
    """Python's own scrypt (the frozen app always has it): 128 * r * n bytes of memory."""
    import hashlib
    return hashlib.scrypt(password.encode(), salt=salt, n=kdf["n"], r=kdf["r"], p=kdf["p"],
                          maxmem=2 * MAX_MEMORY, dklen=32)


def seal(contents: dict, password: str) -> bytes:
    """The file's bytes: contents locked with password."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if len(password) < MIN_PASSWORD:
        raise BackupError(tn("backend.core.backupShortPassword", MIN_PASSWORD))
    salt, nonce = os.urandom(16), os.urandom(12)
    header = {"format": FORMAT, "v": 1, "kdf": {"name": "scrypt", **SCRYPT},
              "salt": base64.b64encode(salt).decode(), "nonce": base64.b64encode(nonce).decode()}
    aad = json.dumps(header, sort_keys=True).encode()
    data = AESGCM(_key(password, salt, SCRYPT)).encrypt(nonce, json.dumps(contents).encode(), aad)
    return json.dumps({**header, "data": base64.b64encode(data).decode()}, indent=1).encode()


def unseal(blob: bytes, password: str) -> dict:
    """The contents; WrongPassword, or BackupError for a file that isn't an HPC Hub backup."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    try:
        whole = json.loads(blob)
        header = {k: whole[k] for k in ("format", "v", "kdf", "salt", "nonce")}
        if header["format"] != FORMAT or header["v"] != 1 or header["kdf"].get("name") != "scrypt":
            raise ValueError
        kdf = {k: int(header["kdf"][k]) for k in ("n", "r", "p")}
        if not (2 ** 10 <= kdf["n"] <= 2 ** 20 and kdf["n"] & (kdf["n"] - 1) == 0  # scrypt's n: a power of 2
                and 1 <= kdf["r"] <= 32 and 1 <= kdf["p"] <= 16
                and 128 * kdf["r"] * kdf["n"] <= MAX_MEMORY):  # no file makes us churn
            raise ValueError
        salt, nonce = base64.b64decode(header["salt"]), base64.b64decode(header["nonce"])
        if not salt or len(nonce) != 12:  # seal() writes 16 and 12 bytes; AESGCM refuses other nonces raw
            raise ValueError
        data = base64.b64decode(whole["data"])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):  # nested past Python's limit too
        raise BackupError(t("backend.core.backupNotOurs")) from None
    aad = json.dumps(header, sort_keys=True).encode()
    try:
        plain = AESGCM(_key(password, salt, kdf)).decrypt(nonce, data, aad)
    except InvalidTag:
        raise WrongPassword(t("backend.core.backupWrongPassword")) from None
    except ValueError:  # what scrypt or AES-GCM still refuse in a header: not ours either
        raise BackupError(t("backend.core.backupNotOurs")) from None
    try:
        contents = json.loads(plain)
    except (ValueError, RecursionError):
        contents = None
    if not isinstance(contents, dict):
        raise BackupError(t("backend.core.backupDamaged"))
    return contents


# -- what goes in, and back -------------------------------------------------------------------------------

def _settings_files() -> dict[str, str]:
    out = {}
    if CONFIG_DIR.is_dir():
        for p in sorted(CONFIG_DIR.iterdir()):
            if p.is_file() and p.suffix in FILE_TYPES:
                try:
                    out[p.name] = p.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as e:  # left out of the backup: that must not go unsaid
                    applog.note(f"settings backup: {p.name} can't be read, so it isn't in the backup: "
                                f"{type(e).__name__}: {e}")
    return out


def _logins(cluster_ids: list[str]) -> list[dict]:
    from ..globus.api import KEY as GLOBUS
    found = []
    for cluster, kind in [*((c, k) for c in cluster_ids for k in (credentials.SSH, credentials.VPN)), GLOBUS]:
        try:
            login = credentials.load(cluster, kind)
        except Exception as e:  # noqa: BLE001  a keyring that can't answer: that login stays out, and that is said
            applog.note(f"settings backup: the keyring couldn't give the {kind} login for {cluster}, so it isn't in "
                        f"the backup: {type(e).__name__}: {e}")
            login = None
        if login and (login.username or login.password):
            found.append({"cluster": cluster, "kind": kind, "username": login.username, "password": login.password})
    return found


def gather(cluster_ids: list[str], version: str) -> dict:
    return {"made": int(time.time()), "version": version, "files": _settings_files(),
            "logins": _logins(cluster_ids)}


def _one_line(v) -> bool:
    return isinstance(v, str) and bool(v) and not CONTROL.search(v)


def logins_of(contents: dict) -> list[dict]:
    """The backup's logins HPC Hub can take: a cluster and a kind, each one line of text, and text for the username
    and password. Any other entry is left out, of the import and of what it says it holds."""
    found = contents.get("logins")
    return [x for x in (found if isinstance(found, list) else [])
            if isinstance(x, dict) and _one_line(x.get("cluster")) and _one_line(x.get("kind"))
            and isinstance(x.get("username", ""), str) and isinstance(x.get("password", ""), str)]


def summary(contents: dict) -> dict:
    """What a backup holds, as the import asks about it (no passwords)."""
    files = contents.get("files")
    files = files if isinstance(files, dict) else {}
    clusters = []
    try:
        import tomllib
        table = tomllib.loads(files.get("clusters.toml", "")).get("clusters", {})
        clusters = [(v.get("name") or k) for k, v in table.items() if isinstance(v, dict)]
    except (ValueError, ImportError, AttributeError, TypeError, RecursionError) as e:  # then it names no clusters
        applog.note(f"settings backup: the backup's clusters.toml can't be read ({type(e).__name__})")
    logins = logins_of(contents)
    return {"made": contents.get("made"), "version": contents.get("version", ""),
            "files": sorted(n for n in files if isinstance(n, str)),
            "clusters": [c for c in clusters if isinstance(c, str) and c],
            "logins": sorted({f"{x['cluster']} ({x['kind'].upper()})" for x in logins if x["cluster"] != "globus"}),
            "globus": any(x["cluster"] == "globus" for x in logins)}


def write(folder: str, contents: dict, password: str) -> Path:
    """Seal and save in folder as hpc-hub-backup-<date>.hpchub (only you may read it). Returns its path."""
    where = Path(folder).expanduser()
    if not where.is_dir():
        raise BackupError(t("backend.core.notFolder", path=str(where)))
    path = where / f"hpc-hub-backup-{time.strftime('%Y-%m-%d')}{SUFFIX}"
    n = 2
    while path.exists():
        path = where / f"hpc-hub-backup-{time.strftime('%Y-%m-%d')}-{n}{SUFFIX}"
        n += 1
    blob = seal(contents, password)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(blob)
    return path


def read(path: str, password: str) -> dict:
    p = Path(path).expanduser()
    try:
        if p.stat().st_size > MAX_FILE:
            raise BackupError(t("backend.core.backupTooBig"))
        blob = p.read_bytes()
    except OSError as e:
        raise BackupError(t("backend.core.cantRead", path=str(p), error=str(e.strerror or e))) from None
    return unseal(blob, password)


def _settings_of(files) -> dict[str, str]:
    """The backup's settings files, checked as the settings dialog checks a change: each one must read as what it
    is (TOML, JSON), clusters.toml and app.toml in their shape, and no text in them may hold a control character
    (cluster_settings.CONTROL: a newline in a Slurm option would be a line of its own in a batch script), and the
    text must be one that can be written (no lone surrogate, toml_file.is_text). Any file
    that isn't one refuses the whole import, before anything is set aside. Names that aren't a settings file's are
    left out (as before)."""
    import tomllib
    if not isinstance(files, dict):
        raise BackupError(t("backend.core.backupDamaged"))
    out = {}
    for name, text in files.items():
        if not (isinstance(name, str) and name == Path(name).name and Path(name).suffix in FILE_TYPES
                and not name.startswith(".")):
            continue
        if not isinstance(text, str) or not is_text(text):  # a lone surrogate (JSON can carry one) can't be written
            raise BackupError(t("backend.core.backupFileNotText", file=name))
        try:
            data = tomllib.loads(text) if name.endswith(".toml") else json.loads(text)
        except (ValueError, RecursionError):  # the parser's own words stay out: they are Python's, not ours
            raise BackupError(t("backend.core.backupFileUnreadable", file=name)) from None
        if name in ("clusters.toml", "app.toml"):
            top = "clusters" if name == "clusters.toml" else "app"
            if not isinstance(data.get(top, {}), dict):
                raise BackupError(t("backend.core.backupBadSetting", file=name, where=f"[{top}]"))
            bad = _control(data)
            if bad:
                raise BackupError(t("backend.core.backupBadSetting", file=name, where=bad))
        out[name] = text
    return out


def _control(data, where: str = "") -> str:
    """Where in a TOML table text holds a control character ("" for nowhere)."""
    if isinstance(data, dict):
        for k, v in data.items():
            found = _control(v, f"{where}.{k}" if where else str(k)) or (
                where or k if CONTROL.search(str(k)) else "")
            if found:
                return found
    elif isinstance(data, list):
        for i, v in enumerate(data):
            found = _control(v, f"{where}[{i}]")
            if found:
                return found
    elif isinstance(data, str) and CONTROL.search(data):
        return where
    return ""


def _aside_folder() -> Path:
    """A folder for the settings there now that no import has used: two imports in one second get two."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    aside, n = CONFIG_DIR / f"before-import-{stamp}", 2
    while aside.exists():
        aside, n = CONFIG_DIR / f"before-import-{stamp}-{n}", n + 1
    return aside


def restore(contents: dict) -> dict:
    """Put the backup's settings and logins in place. The settings there now are moved aside first, to
    ~/.config/hpc-hub/before-import-<time>/, so nothing is lost. Returns how many of each came back. A backup with a
    settings file HPC Hub would not take from the settings dialog changes nothing (BackupError)."""
    files = _settings_of(contents.get("files") or {})
    logins = logins_of(contents)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    aside = _aside_folder()
    for name in files:
        if (CONFIG_DIR / name).exists():
            aside.mkdir(exist_ok=True)
            shutil.copy2(CONFIG_DIR / name, aside / name)
    for name, text in files.items():
        tmp = CONFIG_DIR / f".{name}.import"
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, CONFIG_DIR / name)
    for x in logins:
        credentials.save(x["cluster"], x["kind"],
                         credentials.Login(x.get("username", ""), x.get("password", "")))
    return {"files": len(files), "logins": len(logins), "aside": str(aside) if aside.exists() else ""}
