"""A server's host key the first time: HPC Hub reads it, shows it, and saves it only after you trust it.

Every sign-in refuses a key that isn't known (ssh_async._Client, OpenSSH's StrictHostKeyChecking=yes). So whoever makes
a first connection comes here before it: settle(cfg, ask) for Connect and the key test, look and trust for Add a server.
look reads the key and hangs up: no user name, password or key of yours is sent to that server. A jump host in your
ssh_config is signed in to on the way, and its own key must be known already."""

import asyncio
import os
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
# none of your keys is even read for this
NO_KEYS = asyncssh.SSHClientConnectionOptions(config=None, client_keys=None, agent_path=None)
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

    def json(self) -> dict:
        return asdict(self)


_seen: dict[tuple[str, int], tuple[str, asyncssh.SSHKey]] = {}  # (host, port) -> its name in known_hosts, its key
_seen_lock = threading.Lock()


def _master(host: str, port: int) -> ssh_async.AsyncSshMaster:
    """Only for its way of reading known_hosts and your ssh_config: it never signs in."""
    return ssh_async.AsyncSshMaster(ClusterConfig(id="host-key", name=host, host=host, port=port), "", {},
                                    lambda line: applog.note(f"host key: {line}"))


def _told(host: str, port: int):
    """What your ssh_config says of host; None when it can't be read (a sign-in says what is wrong with it)."""
    try:
        return ssh_async._settings(host, ssh_async.OPTIONS.get("config", ()), port, ())[-1]
    except (OSError, ValueError, asyncssh.Error) as e:
        applog.note(f"host key: your SSH settings weren't used ({type(e).__name__}: {e})")
        return None


def _more_files(told) -> list[Path]:
    """Files OpenSSH also reads for it and a sign-in here doesn't: your ssh_config's own known_hosts, and the old
    known_hosts2. A key in one of them is one you trust already."""
    named = told.config.get("UserKnownHostsFile") if told else None
    files = [Path(f).expanduser() for f in named or [] if f != "none"]
    return [f for f in [*files, ssh_async.KNOWN_HOSTS.with_name("known_hosts2")] if f != ssh_async.KNOWN_HOSTS]


def _known(m: ssh_async.AsyncSshMaster, name: str, port: int) -> tuple:
    """(keys, authorities, revoked) known for it. A file that can't be read raises: it never makes a key new. A
    HostKeyAlias stands without its port in OpenSSH, so that line counts too."""
    found = m._known_hosts(strict=True, say=False)
    sets = [found.match(name, "", port)]
    if name != m.cfg.host and port != 22:
        sets.append(found.match(name, "", 22))
    return tuple([key for one in sets for key in one[n]] for n in range(3))


def is_new(host: str, port: int) -> bool:
    """Nothing is known of this server on this computer: its key has to be shown before a sign-in."""
    told = _told(host, port)
    try:
        return not any(_known(_master(host, port), (told and told.host_key_alias) or host, port))
    except (OSError, ValueError, asyncssh.Error):  # quiet: the sign-in refuses it then, and says which file it was
        return False


async def _read(m: ssh_async.AsyncSshMaster, kinds) -> asyncssh.SSHKey | None:
    """The key the server shows for one of kinds. asyncssh ends the connection right after the key exchange."""
    local = tunnels.local_port(m.cfg.host, m.cfg.port)
    options = {k: v for k, v in ssh_async.OPTIONS.items() if k == "config"}
    if local:
        options["tunnel"] = ssh_async._LocalPort(local)
    folder = await asyncio.to_thread(m._jump_hosts_known, options)
    if folder:
        options["config"] = m._with_copy(options, folder)
    try:
        async with asyncio.timeout(TIMEOUT):
            return await asyncssh.get_server_host_key(m.cfg.host, m.cfg.port, server_host_key_algs=list(kinds),
                                                      options=NO_KEYS, **options)
    finally:
        if folder:
            m._remove_copy(folder)


def _shown(m: ssh_async.AsyncSshMaster, kinds) -> asyncssh.SSHKey | None:
    return ssh_async.call(_read(m, kinds), TIMEOUT + 10)


def _fits(keys: list) -> list[str]:
    fits = {kind.decode() for key in keys for kind in key.sig_algorithms}
    return [kind for kind in KINDS if kind in fits]


def look(host: str, port: int = 22) -> HostKey:
    """Read the server's key, without signing in, and say whether it is known."""
    m, told = _master(host, port), _told(host, port)
    name = (told and told.host_key_alias) or host
    try:
        keys, authorities, revoked = _known(m, name, port)
    except (OSError, ValueError, asyncssh.Error) as e:
        return HostKey("unreachable", host, port, text=m._unusable(host, e))
    if authorities and not keys:  # a certificate: the sign-in checks it, there is no key to compare
        return HostKey("known", host, port)
    try:
        key = _shown(m, _fits(keys) or KINDS)  # as a sign-in, which takes only the kinds that are known
        if key is None:
            raise asyncssh.ConnectionLost("no key")
    except asyncssh.HostKeyNotVerifiable as e:  # a jump host's: the server's own isn't checked in there
        return HostKey("unreachable", host, port, text=ssh_async.jump_host_message(host, e.reason))
    except (OSError, ValueError, TimeoutError, asyncssh.Error, SshError) as e:
        if keys:
            try:
                key = _shown(m, KINDS)  # it has none of the kinds known for it: as much a changed key
            except (OSError, ValueError, TimeoutError, asyncssh.Error, SshError):  # quiet: e says why
                key = None
        else:
            key = None
        if key is None:
            old = ssh_async.old_key_message(host, getattr(e, "reason", ""))
            why = str(getattr(e, "reason", "") or getattr(e, "strerror", "") or e)
            applog.note(f"host key: {host}:{port} showed none ({type(e).__name__}: {why})")
            return HostKey("unreachable", host, port, text=old or t("backend.servers.hostKey.unreachable", host=host,
                                                                    port=port))
    found = HostKey("known", host, port, kind_name(key), key.get_fingerprint())
    if key in revoked:
        found.state = "revoked"
        found.text = ssh_async.revoked_key_message(host, [(name, port, m._known_files())])
    elif key in keys:
        pass
    elif keys:
        found.state = "changed"
        found.trusted = [{"kind": kind_name(k), "fingerprint": k.get_fingerprint()} for k in keys]
        found.text = t("backend.servers.hostKey.changed", host=host)
    else:
        mine = known_hosts.Known([ssh_async._parsed(f) for f in _more_files(told)])
        sets = [mine.match(name, "", p) for p in {port, 22 if name != host else port}]
        if any(key in one[2] for one in sets):
            found.state, found.text = "revoked", t("backend.servers.hostKey.revoked", host=host)
        elif any(one[0] and key not in one[0] for one in sets):
            found.state, found.text = "changed", t("backend.servers.hostKey.changed", host=host)
            found.trusted = [{"kind": kind_name(k), "fingerprint": k.get_fingerprint()} for one in sets for k in one[0]]
        elif any(key in one[0] for one in sets):
            _save(m, name, port, key)  # you trust it in ssh already: a sign-in reads only known_hosts
        else:
            found.state = "new"
            with _seen_lock:
                _seen[host, port] = (name, key)
    return found


def trust(host: str, port: int, fingerprint: str) -> None:
    """Save the key you were just shown, and only that one. Never in the place of another key."""
    with _seen_lock:
        name, key = _seen.get((host, port), ("", None))
    if key is None or key.get_fingerprint() != fingerprint:
        raise ValueError(t("backend.servers.hostKey.notShown", host=host))
    _save(_master(host, port), name, port, key)
    with _seen_lock:
        _seen.pop((host, port), None)


def _save(m: ssh_async.AsyncSshMaster, name: str, port: int, key: asyncssh.SSHKey) -> None:
    """One line more in your known_hosts. One HPC Hub at a time: two windows can't each save another key."""
    host = m.cfg.host
    try:
        ssh_async.KNOWN_HOSTS.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with ssh_async.known_hosts_turn():
            keys, authorities, revoked = _known(m, name, port)
            if key in revoked:
                raise ValueError(t("backend.servers.hostKey.revoked", host=host))
            if key in keys:
                return
            if keys or authorities:
                raise ValueError(t("backend.servers.hostKey.changed", host=host))
            entry = name if port == 22 else f"[{name}]:{port}"
            if name != host and port != 22:  # OpenSSH looks a HostKeyAlias up without the port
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


def settle(cfg: ClusterConfig, ask: Callable[[HostKey], bool] | None) -> None:
    """Before a sign-in: a server nothing is known of is shown to you first (ask), and its key saved when you trust
    it. SshError when you don't, or when nobody is asked (ask None). Anything else is left to the sign-in, which
    refuses every key that isn't known and says why."""
    if not cfg.host or not is_new(cfg.host, cfg.port):
        return
    found = look(cfg.host, cfg.port)
    if found.state != "new":
        return
    if ask is None:
        raise SshError(t("backend.ssh.newHostKey", host=cfg.host))
    if not ask(found):
        raise SshError(t("backend.ssh.keyNotTrusted", host=cfg.host))
    trust(cfg.host, cfg.port, found.fingerprint)
