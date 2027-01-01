"""Add a server: a machine of your own next to the clusters (Clusters page, Add a server). It signs in with an SSH key
only: HPC Hub never asks for, types, keeps or logs its password. The key gets there through a Terminal tab
(copy_key_terminal) where you type the password to ssh yourself, or by hand.

keys -> make_key / use_key -> check (key-only ssh that reads the machine, core/machine.py) -> add. remove takes it
away again (disconnected first)."""

import ipaddress
import re
import shlex

from ...core import applog, config, credentials, machine, my_key, ssh
from ...core.credentials import Login
from ...core.text import message, t
from ..hub import hub
from ..server import method
from .app import cluster_json
from .cluster_settings import NAME_LIMIT, _int, _text

NEW_KEY = "hpchub_ed25519"  # the key Make a new key makes in ~/.ssh (never over one that is there)
# a name's parts between its dots: letters, digits, "_" and "-", never first or last a "-"; a final dot is allowed (a
# full DNS name). An IPv4 address fits too; an IPv6 one is read by ipaddress (_host)
_LABEL = r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"
HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL})*\.?")
ZONE = re.compile(r"[A-Za-z0-9_.-]{1,32}")  # the network card after an IPv6 address: fe80::1%eth0
# jdoe, jdoe+lab, jdoe@example.edu, or Active Directory's CAMPUS\\jdoe: one backslash, a name on both sides. Nothing a
# shell reads (no quote, space, $, ; & | < > or control character), and never first a "-", which ssh reads as an option
USER = re.compile(r"(?:[A-Za-z0-9._][A-Za-z0-9._-]*\\)?[A-Za-z0-9._][A-Za-z0-9._+@-]*")
# what Check's reasons (my_key.Result) say for a server
CHECK = {"ok": "ok", "not_yet": "notYet", "no_vpn": "unreachable", "unreachable": "unreachable",
         "host_key": "hostKey", "new_key": "newKey", "unfinished": "unfinished", "no_ssh": "noSsh",
         "no_answer": "noAnswer"}


# -- what you typed ----------------------------------------------------------------------------------------------

def _name(name) -> str:
    name = _text(name, t("backend.servers.labels.name"), NAME_LIMIT)
    if not name:
        raise ValueError(t("backend.servers.nameEmpty"))
    return name


def check_user(user) -> str:
    user = _text(user, t("backend.servers.labels.user"), 64)
    if not user:
        raise ValueError(t("backend.servers.userEmpty"))
    if not USER.fullmatch(user):
        raise ValueError(t("backend.servers.badUser", user=user))
    return user


def check_host(host: str) -> str:
    """The address as it is saved, or ValueError."""
    found = _host(host)
    if not found:
        raise ValueError(t("backend.servers.badAddress", address=host))
    return found


def _host(host: str) -> str:
    """A name, an IPv4 address or an IPv6 one ([::1] too; written one way, so the same server isn't added twice);
    "" when it is none."""
    if ":" not in host:
        return host if HOST.fullmatch(host) else ""
    try:
        found = ipaddress.IPv6Address(host[1:-1] if host.startswith("[") and host.endswith("]") else host)
    except ValueError:  # quiet: not an address, as the caller says
        return ""
    return str(found) if found.scope_id is None or ZONE.fullmatch(found.scope_id) else ""


def _address(host, port, user) -> tuple[str, int, str]:
    """The server's address, port and your user name there, checked: none of them can become an ssh option."""
    host = _text(host, t("backend.servers.labels.address"), 253).rpartition("@")[2]
    if not host:
        raise ValueError(t("backend.servers.addressEmpty"))
    host = check_host(host)
    if isinstance(port, str) and port.strip().isdigit():
        port = int(port.strip())
    port = _int(port, t("backend.servers.labels.port"), 1, 65535)
    return host, port, check_user(user)


def _key(path) -> my_key.MyKey:
    """The key you picked (its private file), as my_key.load takes it: a key with a passphrase is refused."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError(t("backend.servers.noKey"))
    try:
        return my_key.load(path.strip())
    except OSError as e:
        raise ValueError(message(e)) from e


def _known() -> list[config.ClusterConfig]:
    """Every cluster and server: the ones shown, then the ones saved but not shown."""
    shown = list(hub().clusters)
    ids = {c.id for c in shown}
    return shown + [c for c in config.load(config.CONFIG_FILE) if c.id not in ids]


def unique(name: str, host: str, port: int, skip: str = "") -> None:
    """No other cluster or server has this name, or this address and port. skip: the server being changed."""
    for c in _known():
        if c.id == skip:
            continue
        if c.name.strip().lower() == name.strip().lower():
            raise ValueError(t("backend.servers.nameTaken", name=c.name))
        if c.host.strip().lower() == host.strip().lower() and c.port == port:
            raise ValueError(t("backend.servers.addressTaken", address=host if port == 22 else f"{host}:{port}",
                               name=c.name))


# -- keys ----------------------------------------------------------------------------------------------------------

def _new_key_there() -> bool:
    """Either half with something in it: an empty file (a disk that was full) is no key."""
    new = my_key.ssh_dir() / NEW_KEY
    return any(f.exists() and f.stat().st_size > 0 for f in (new, new.with_name(f"{NEW_KEY}.pub")))


@method("servers.keys")
def keys() -> dict:
    """The keys in ~/.ssh (only their .pub files are read): {default: the one ssh tries first (as keys.mine) or
    None, keys: [{file, path, kind}], new_name: what Make a new key makes, new_exists: it is there already}."""
    default = my_key.find()
    return {"default": default.json() if default else None,
            "keys": [{"file": k.file, "path": k.path, "kind": k.kind} for k in my_key.all_keys()],
            "new_name": NEW_KEY, "new_exists": _new_key_there()}


@method("servers.make_key")
def make_key() -> dict:
    """~/.ssh/hpchub_ed25519, made without a passphrase; when it is there already, that one (never overwritten)."""
    if not _new_key_there():
        try:
            return my_key.create(NEW_KEY).json()
        except FileExistsError:  # quiet: made meanwhile, so that one is used below
            pass
    return _key(str(my_key.ssh_dir() / NEW_KEY)).json()


@method("servers.use_key")
def use_key(path: str) -> dict:
    """A key you already have (its private file, or its .pub next to it): as keys.mine answers it."""
    return _key(path).json()


# -- check and put the key there -----------------------------------------------------------------------------------

@method("servers.host_key", slow=True)
def host_key(host: str, port: int, user: str = "") -> dict:
    """The server's host key, read without signing in (new_host_key.HostKey): {state: known, new, changed, revoked or
    unreachable, kind, fingerprint, trusted, text}. The window asks for it before Check and before Open Terminal. user:
    for the Match lines of your ssh_config; it isn't sent."""
    from ...core import new_host_key  # only now: it loads asyncssh
    host, port, user = _address(host, port, user or "user")
    return new_host_key.look(host, port, user).json()


@method("servers.trust_key", slow=True)
def trust_key(host: str, port: int, fingerprint: str) -> dict:
    """You compared the key host_key just showed and trust it: saved in your known_hosts. No other key can be saved
    here, and none that is there is replaced."""
    from ...core import new_host_key
    host, port, _ = _address(host, port, "user")
    new_host_key.trust(host, port, _text(fingerprint, "fingerprint", 200))
    return {"trusted": True}


def _check_json(result: my_key.Result, host: str) -> dict:
    """my_key's result in a server's words, with what PROBE read when it signed in: {ok, reason, text, kind, last,
    machine?, slurm?}."""
    found, slurm = machine.parse(result.output) if result.ok else (None, None)
    reason = result.reason
    if reason == "ok" and slurm is None:  # in, but PROBE said nothing (or it went on to a second step)
        reason = "no_answer"
    text = t(f"backend.servers.check.{CHECK[reason]}", host=host, last=result.last)
    out = {"ok": reason == "ok", "reason": reason, "text": text if text == text.strip() else text.strip(),
           "kind": "ok" if reason == "ok" else "wait" if reason == "not_yet" else "error", "last": result.last}
    if reason == "ok":
        out |= {"machine": {"os": found.os, "cores": found.cores, "mem_gb": found.mem_gb, "gpus": found.gpus,
                            "hostname": found.hostname}, "slurm": bool(slurm)}
    return out


@method("servers.check", slow=True)
def check(host: str, port: int, user: str, key: str) -> dict:
    """Sign in with only this key and no questions, and read what the server is (core/machine.py PROBE). Where
    there is no ssh program (the phone), or it doesn't take the user name, through asyncssh, which answers nothing it
    is asked."""
    host, port, user = _address(host, port, user)
    k = _key(key)
    result = my_key.test(k, user, host, port, host, command=machine.PROBE)
    if result.reason == "no_ssh":
        cfg = config.new_server("srv-check", host)
        cfg.host, cfg.port, cfg.ssh_key = host, port, k.path
        result = my_key.test_asyncssh(k, user, cfg, command=machine.PROBE)
    return _check_json(result, host)


def _public_line(k: my_key.MyKey) -> str:
    """The key's public line, checked so it can only be a key: its comment goes when it isn't plain."""
    line = my_key.public_line(k.public)
    if not line:
        raise ValueError(t("backend.servers.badPublicKey", file=k.file))
    return line


def put_key_script(line: str, host: str) -> str:
    """sh that adds line to ~/.ssh/authorized_keys unless the key is there (folder 700, file 600), then says so."""
    body = " ".join(line.split()[:2])  # the same key with another comment is the same key
    keys = '"$HOME/.ssh/authorized_keys"'
    said = {k: shlex.quote(str(t(f"backend.servers.putKey.{k}", host=host))) for k in ("added", "there", "failed")}
    return (f'umask 077 && mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh" && touch {keys} && chmod 600 {keys} && '
            f"if grep -qF -- {shlex.quote(body)} {keys}; then echo {said['there']}; "
            f'else {{ if [ -s {keys} ] && [ -n "$(tail -c 1 {keys})" ]; then echo >> {keys}; fi; '
            f"printf '%s\\n' {shlex.quote(line)} >> {keys} && echo {said['added']}; }}; fi "
            f"|| echo {said['failed']}")


def copy_key_argv(host: str, port: int, user: str, line: str) -> list[str]:
    """ssh that signs in with the server's password, which you type in the Terminal tab (never HPC Hub), and puts
    the key there. No key and no shared login are tried, so the password is asked even where a key works. A
    supported cluster's host keys are the ones HPC Hub came with, as in Check."""
    return ["ssh", "-o", "PubkeyAuthentication=no", "-o", "ControlMaster=no", "-o", "ControlPath=none",
            "-o", "StrictHostKeyChecking=yes", *ssh.known_hosts_option(host, port),
            "-o", "PreferredAuthentications=keyboard-interactive,password",
            "-p", str(port), "-l", user, "--", host, f"sh -c {shlex.quote(put_key_script(line, host))}"]


@method("servers.copy_key_terminal")
def copy_key_terminal(host: str, port: int, user: str, key: str) -> dict:
    """The Terminal tab that puts the key on the server: {argv, title}, for tabs.openCommand. Its argv is told to
    the window (ssh.ON_TERMINAL), which starts only an argv the backend made."""
    host, port, user = _address(host, port, user)
    if not my_key.ssh_takes(user, host):
        raise ValueError(t("backend.servers.putKey.backslash", host=host))
    argv = copy_key_argv(host, port, user, _public_line(_key(key)))
    for told in ssh.ON_TERMINAL:
        told(argv)
    return {"argv": argv, "title": t("backend.servers.putKey.title", host=host)}


# -- add and remove ------------------------------------------------------------------------------------------------

@method("servers.add")
def add(name: str, host: str, port: int, user: str, key: str, machine: dict | None = None,
        slurm: bool = False) -> dict:
    """Add the server Check signed in to: shown from now on, saved, its user name in the keyring (no password).
    Answers it as clusters.list does."""
    h = hub()
    if h.blocked:
        raise RuntimeError(h.why)
    name = _name(name)
    host, port, user = _address(host, port, user)
    k = _key(key)
    unique(name, host, port)
    taken = {c.id for c in _known()} | {c.id for c in config.default_clusters()}
    cfg = config.new_server(config.server_id(name, taken), name)
    cfg.host, cfg.port, cfg.ssh_key = host, port, k.path
    cfg.machine = _machine(machine)
    cfg.slurm = slurm is True
    credentials.save(cfg.id, credentials.SSH, Login(user, ""))
    try:
        h.add_cluster(cfg)
    except Exception:
        h.clusters = [c for c in h.clusters if c.id != cfg.id]
        h.sessions.pop(cfg.id, None)
        credentials.clear(cfg.id, credentials.SSH)
        raise
    app = config.load_app(config.APP_FILE)
    if app.clusters:  # you chose which clusters to show (or none, Skip on the first start): this one too
        app.clusters = config.use_ids([*app.clusters.split(","), cfg.id])
        config.save_app(app, config.APP_FILE)
    applog.note(f"servers: added {cfg.id} ({'with' if cfg.slurm else 'without'} Slurm)")
    return cluster_json(cfg)


def _machine(data) -> config.Machine:
    return machine.from_json(data)


@method("servers.remove")
def remove(cluster: str) -> dict:
    """Take a server away: from the list, the file, the keyring (its user name). Not while it is connected."""
    h = hub()
    s = h.session(cluster)
    if not s.cfg.is_server:
        raise ValueError(t("backend.servers.notAServer", name=s.cfg.name))
    h.remove_cluster(cluster)
    for kind in (credentials.SSH, credentials.VPN):
        try:
            credentials.clear(cluster, kind)
        except Exception as e:  # noqa: BLE001 - a locked keyring keeps a user name, nothing more: said in the log
            applog.note(f"servers: the saved {kind} login of {cluster} couldn't be removed: {type(e).__name__}: {e}")
    app = config.load_app(config.APP_FILE)
    ids = [i for i in app.clusters.split(",") if i]
    if cluster in ids:  # it was the last one you used: none left (NO_CLUSTERS), never all of them again
        app.clusters = config.use_ids([i for i in ids if i != cluster])
        config.save_app(app, config.APP_FILE)
    config.remove(cluster, config.CONFIG_FILE)
    applog.note(f"servers: removed {cluster}")
    return {"removed": True}
