"""A server's host key the first time: HPC Hub reads it, shows it, and saves it only after you trust it.

Every sign-in refuses a key that isn't known (ssh_async._Client, OpenSSH's StrictHostKeyChecking=yes). So whoever makes
a first connection comes here before it: settle(cfg, ask) for Connect and the key test, look and trust for Add a server.
look reads the key and hangs up: no user name, password or key of yours is sent to that server. Your user name there
only says which of the Match lines in your ssh_config count, as for the sign-in. A jump host in your
ssh_config is signed in to on the way, and its own key must be known already."""

import asyncio
import contextlib
import errno
import os
import shutil
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

import asyncssh

from . import applog, known_hosts, ssh_async, tunnels
from .config import ClusterConfig
from .ssh import SshError
from .text import t

TIMEOUT = 20.0  # seconds to reach a server and read its key
# the kinds a server may show, best first; never a certificate: what you compare and what is saved is a plain key
KINDS = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
         "rsa-sha2-512", "rsa-sha2-256")
CERTIFICATES = ("ssh-ed25519-cert-v01@openssh.com", "ecdsa-sha2-nistp256-cert-v01@openssh.com",
                "ecdsa-sha2-nistp384-cert-v01@openssh.com", "ecdsa-sha2-nistp521-cert-v01@openssh.com",
                "rsa-sha2-512-cert-v01@openssh.com", "rsa-sha2-256-cert-v01@openssh.com")
NAMES = {"ssh-ed25519": "ED25519", "ssh-rsa": "RSA"}


def kind_name(key: asyncssh.SSHKey) -> str:
    """"ED25519", as ssh-keygen -l writes it."""
    kind = key.get_algorithm()
    return NAMES.get(kind) or ("ECDSA" if kind.startswith("ecdsa-") else kind)


@dataclass
class HostKey:
    state: str  # known, new, changed, revoked, unreachable
    host: str
    port: int
    kind: str = ""  # of the key it shows now
    fingerprint: str = ""  # SHA256:..., as OpenSSH writes it
    trusted: list[dict] = field(default_factory=list)  # changed: the keys known for it, {kind, fingerprint}
    text: str = ""  # why it is refused, or why it wasn't reached
    entry: str = ""  # changed: what the line of the known key calls it ("[lab]:2222"), for ssh-keygen -R

    def json(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Shown:
    """A key, and how the sign-in looks it up: not always under the name you typed (HostName, HostKeyAlias and
    CanonicalizeHostname in your ssh_config change it)."""
    name: str
    addr: str
    port: int
    key: asyncssh.SSHKey
    alias: bool = False  # name is a HostKeyAlias: OpenSSH looks that up without the port


_seen: dict[tuple[str, int], Shown] = {}  # (host, port) as it was asked -> the last new key shown for it
_seen_lock = threading.Lock()


def _master(host: str, port: int, user: str = "") -> ssh_async.AsyncSshMaster:
    """Only for its way of reading known_hosts and your ssh_config: it never signs in."""
    return ssh_async.AsyncSshMaster(ClusterConfig(id="host-key", name=host, host=host, port=port), user, {},
                                    lambda line: applog.note(f"host key: {line}"))


def _config(cfg: ClusterConfig, user: str, ssh_key: str | None):
    """The ssh_config a sign-in goes by, which decides the name it looks the key up under: none of it when it names a
    key file or a program that isn't there (ssh_async._connect). ssh_key: the key you picked, "" without one; None:
    not picked yet, so only the program counts."""
    config = ssh_async.OPTIONS.get("config", ())
    keys: dict = {"client_keys": None}
    if ssh_key is not None:
        keys = {"client_keys": [ssh_key]} if ssh_key and Path(ssh_key).is_file() else {}
        keys |= {k: v for k, v in ssh_async.OPTIONS.items() if k == "client_keys"}
    try:
        told = asyncssh.SSHClientConnectionOptions(host=cfg.host, port=cfg.port, username=user, config=config,
                                                   agent_path=None, **keys)
    except FileNotFoundError:  # quiet: the sign-in says which file it leaves your settings out for
        return []
    except (OSError, ValueError, asyncssh.Error):  # quiet: the sign-in says what is wrong with it
        return config
    if told.proxy_command and not tunnels.local_port(cfg.host, cfg.port) and not shutil.which(told.proxy_command[0]):
        return []
    return config


def _told(host: str, port: int, user: str, config):
    """What your ssh_config says of host; None when it can't be read (a sign-in says what is wrong with it)."""
    try:
        return ssh_async._settings(host, config, port, user)[-1]
    except (OSError, ValueError, asyncssh.Error) as e:
        applog.note(f"host key: your SSH settings weren't used ({type(e).__name__}: {e})")
        return None


def _name(host: str, told) -> tuple[str, bool]:
    """The name its line in known_hosts has, as far as your ssh_config says it, and whether that is an alias."""
    if told and told.host_key_alias:
        return told.host_key_alias, True
    return (told and told.host) or host, False


def _more_files(told) -> list[Path]:
    """Files OpenSSH also reads for it and a sign-in here doesn't: the ones your ssh_config names, and the old
    known_hosts2. A key in one of them is one you trust already."""
    named = [f for option in ("UserKnownHostsFile", "GlobalKnownHostsFile")
             for f in (told.config.get(option) if told else None) or [] if f != "none"]
    files = [*(Path(f).expanduser() for f in named), ssh_async.KNOWN_HOSTS.with_name("known_hosts2")]
    return [f for f in files if f != ssh_async.KNOWN_HOSTS]


def _files(m: ssh_async.AsyncSshMaster) -> known_hosts.Known:
    """What a sign-in reads. A file that can't be read raises: it never makes a key new."""
    return m._known_hosts(strict=True, say=False)


def _ports(port: int, alias: bool) -> tuple[int, ...]:
    return (port, 22) if alias and port != 22 else (port,)


def _accepted(known: known_hosts.Known, name: str, addr: str, port: int, alias: bool) -> tuple:
    """(keys, authorities, revoked) a sign-in goes by (ssh_async._known_by_now)."""
    sets = [known.match(name, addr, p) for p in _ports(port, alias)]
    return tuple([key for one in sets for key in one[n]] for n in range(3))


def _own(known: known_hosts.Known, name: str, port: int, alias: bool) -> dict[str, list]:
    """The keys known for exactly this server, by what their line calls it. A line without the port is about the
    server on port 22: another key there says nothing of this one, as in OpenSSH."""
    found = {known_hosts.form(name, p).decode("utf-8", "surrogateescape"): known.exactly(name, p)[0]
             for p in _ports(port, alias)}
    return {entry: keys for entry, keys in found.items() if keys}


def is_new(host: str, port: int, user: str, config) -> bool:
    """This computer knows no key for exactly this server: it has to be looked at before a sign-in. Also when only an
    authority is known for it: whether the server has a certificate of it is seen there."""
    told = _told(host, port, user, config)
    name, alias = _name(host, told)
    try:
        return not _own(_files(_master(host, port)), name, port, alias)
    except (OSError, ValueError, asyncssh.Error):  # quiet: the sign-in refuses it then, and says which file it was
        return False


class _Look(asyncssh.SSHClient):
    """Takes down the key and the names a sign-in would look it up by, and refuses it: the connection ends there,
    before a user name is sent."""
    got: tuple | None = None
    authority: asyncssh.SSHKey | None = None  # of the certificate it showed: the sign-in checks that one

    def validate_host_public_key(self, host: str, addr: str, port: int, key: asyncssh.SSHKey) -> bool:
        self.got = (host, addr, port, key)
        return False

    def validate_host_ca_key(self, host: str, addr: str, port: int, key: asyncssh.SSHKey) -> bool:
        self.authority = key
        return False


async def _read(m: ssh_async.AsyncSshMaster, config, kinds) -> tuple | asyncssh.SSHKey | None:
    """(name, address, port, key) the server shows for one of kinds, or the authority of the certificate it shows."""
    local = tunnels.local_port(m.cfg.host, m.cfg.port)
    options = {} if config == () else {"config": config}  # (): where asyncssh looks for it itself
    if local:
        options["tunnel"] = ssh_async._LocalPort(local)

    async def once(options: dict) -> tuple | None:
        folder = await asyncio.to_thread(m._jump_hosts_known, options)
        if folder:
            options = {**options, "config": m._with_copy(options, folder)}
        client = _Look()
        try:
            async with asyncio.timeout(TIMEOUT):
                conn = await asyncssh.connect(
                    m.cfg.host, m.cfg.port, username=m.username, client_factory=lambda: client, client_keys=None,
                    agent_path=None, known_hosts=lambda *_: ([], [], []), server_host_key_algs=list(kinds), **options)
                conn.abort()  # never here: a key that _Look refuses ends it, before the user name is sent
        except asyncssh.HostKeyNotVerifiable:
            if client.authority:
                return client.authority
            if client.got is None:  # a jump host's key
                raise
        finally:
            if folder:
                m._remove_copy(folder)
        return client.got
    try:
        return await once(options)
    except OSError as e:
        if e.errno != errno.ENOENT:
            raise
        return await once({**options, "config": []})  # your ssh_config names a missing program: as the sign-in does


def _shown(m: ssh_async.AsyncSshMaster, config, kinds) -> tuple | asyncssh.SSHKey | None:
    return ssh_async.call(_read(m, config, kinds), TIMEOUT * 2 + 10)


def _fits(keys: list) -> list[str]:
    fits = {kind.decode() for key in keys for kind in key.sig_algorithms}
    return [kind for kind in KINDS if kind in fits]


def look(host: str, port: int = 22, user: str = "") -> HostKey:
    """Read the server's key, without signing in, and say whether it is known."""
    m = _master(host, port, user)
    found, shown = _look(m, _config(m.cfg, user, None))  # the key it will sign in with is HPC Hub's own
    if shown:
        with _seen_lock:
            _seen[host, port] = shown
    return found


def _look(m: ssh_async.AsyncSshMaster, config) -> tuple[HostKey, Shown | None]:
    """What look says, and with a new key what trusting it saves."""
    host, port = m.cfg.host, m.cfg.port
    told = _told(host, port, m.username, config)
    name, alias = _name(host, told)

    def unreachable(text: str) -> tuple[HostKey, None]:
        return HostKey("unreachable", host, port, text=text), None
    try:
        known = _files(m)
    except (OSError, ValueError, asyncssh.Error) as e:
        return unreachable(m._unusable(host, e))
    keys, authorities, _ = _accepted(known, name, "", port, alias)
    kinds = _fits(keys) or KINDS  # as a sign-in, which takes only the kinds that are known
    if authorities and not keys:  # and a certificate first
        kinds = (*CERTIFICATES, *KINDS)
    try:
        got = _shown(m, config, kinds)
        if got is None:
            raise asyncssh.ConnectionLost("no key")
    except asyncssh.HostKeyNotVerifiable as e:  # a jump host's: the server's own isn't checked in there
        return unreachable(ssh_async.jump_host_message(host, e.reason))
    except (OSError, ValueError, TimeoutError, asyncssh.Error, SshError) as e:
        got = None
        if keys:
            try:
                got = _shown(m, config, KINDS)  # it has none of the kinds known for it: as much another key
            except (OSError, ValueError, TimeoutError, asyncssh.Error, SshError):  # quiet: e says why
                got = None
        if got is None:
            old = ssh_async.old_key_message(host, getattr(e, "reason", ""))
            why = str(getattr(e, "reason", "") or getattr(e, "strerror", "") or e)
            applog.note(f"host key: {host}:{port} showed none ({type(e).__name__}: {why})")
            return unreachable(old or t("backend.servers.hostKey.unreachable", host=host, port=port))
    if not isinstance(got, tuple):
        if got in authorities:
            return HostKey("known", host, port), None
        return unreachable(t("backend.ssh.hostCertificate", host=host, reason="Host CA key is not trusted"))
    shown = Shown(*got, alias=bool(told and told.host_key_alias == got[0]))
    key, where = shown.key, (shown.name, shown.addr, shown.port, shown.alias)
    found = HostKey("known", host, port, kind_name(key), key.get_fingerprint())
    accepted = _accepted(known, *where)
    if key in accepted[2]:
        found.state = "revoked"
        found.text = ssh_async.revoked_key_message(host, [(shown.name, shown.port, m._known_files())])
        return found, None
    own = _own(known, shown.name, shown.port, shown.alias)
    if key in accepted[0]:
        if not own:  # known by its address or without its port: under its own name it isn't looked at again each time
            with contextlib.suppress(SshError, ValueError):  # a file that can't be written changes nothing
                _save(m, shown)
        return found, None
    if not own:
        more = known_hosts.Known([ssh_async._parsed(f) for f in _more_files(told)])
        also = _accepted(more, *where)
        if key in also[2]:
            found.state, found.text = "revoked", t("backend.servers.hostKey.revoked", host=host)
            return found, None
        if key in also[0]:
            _save(m, shown)  # you trust it in ssh already: a sign-in reads only known_hosts
            return found, None
        own = _own(more, shown.name, shown.port, shown.alias)
    if own:
        found.state, found.entry = "changed", next(iter(own))
        found.text = t("backend.servers.hostKey.changed", host=host)
        found.trusted = [{"kind": kind_name(k), "fingerprint": k.get_fingerprint()} for keys in own.values()
                         for k in keys]
        return found, None
    found.state = "new"
    return found, shown


def trust(host: str, port: int, fingerprint: str) -> None:
    """Save the key you were just shown, and only that one. Never in the place of another key."""
    with _seen_lock:
        shown = _seen.get((host, port))
    if shown is None or shown.key.get_fingerprint() != fingerprint:
        raise ValueError(t("backend.servers.hostKey.notShown", host=host))
    _save(_master(host, port), shown)


def _save(m: ssh_async.AsyncSshMaster, shown: Shown) -> None:
    """One line more in your known_hosts. One HPC Hub at a time: two windows can't each save another key."""
    host, name, port, key = m.cfg.host, shown.name, shown.port, shown.key
    try:
        ssh_async.KNOWN_HOSTS.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with ssh_async.known_hosts_turn():
            known = _files(m)
            if key in _accepted(known, name, shown.addr, port, shown.alias)[2]:
                raise ValueError(t("backend.servers.hostKey.revoked", host=host))
            own = _own(known, name, port, shown.alias)
            if any(key in keys for keys in own.values()):
                return
            if own:
                raise ValueError(t("backend.servers.hostKey.changed", host=host))
            entry = name if port == 22 else f"[{name}]:{port}"
            if shown.alias and port != 22:  # OpenSSH looks a HostKeyAlias up without the port
                entry = f"{name},{entry}"
            kind, data = key.export_public_key().decode().split()[:2]
            with open(ssh_async.KNOWN_HOSTS, "a+b") as fh:
                fh.seek(0, os.SEEK_END)
                if fh.tell():  # a file whose last line has no newline: the new line starts on its own
                    fh.seek(-1, os.SEEK_END)
                    if fh.read(1) != b"\n":
                        fh.write(b"\n")
                fh.write(f"{entry} {kind} {data}\n".encode())
    except TimeoutError as e:
        raise SshError(t("backend.ssh.keyTurnBusy", host=host)) from e
    except OSError as e:
        raise SshError(m._unusable(host, e)) from e
    applog.note(f"host key: {entry}'s {kind} key {key.get_fingerprint()} saved in {ssh_async.KNOWN_HOSTS}")


def settle(cfg: ClusterConfig, user: str, ask: Callable[[HostKey], bool] | None) -> None:
    """Before a sign-in: a server nothing is known of is shown to you first (ask), and its key saved when you trust
    it. SshError when you don't, or when nobody is asked (ask None). Anything else is left to the sign-in, which
    refuses every key that isn't known and says why."""
    if not cfg.host:
        return
    config = _config(cfg, user, cfg.ssh_key)
    if not is_new(cfg.host, cfg.port, user, config):
        return
    found, shown = _look(_master(cfg.host, cfg.port, user), config)
    if shown is None:
        return
    if ask is None:
        raise SshError(t("backend.ssh.newHostKey", host=cfg.host))
    if not ask(found):
        raise SshError(t("backend.ssh.keyNotTrusted", host=cfg.host))
    try:
        _save(_master(cfg.host, cfg.port), shown)  # fine when another window saved this very key meanwhile
    except ValueError as e:  # and another key, or this one revoked
        raise SshError(str(e)) from e
