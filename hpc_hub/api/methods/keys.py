"""This computer's SSH key, for clusters you log in to with one (core/my_key.py): show it, make it, test it."""

from urllib.parse import urlsplit

from ...connect import key_added, key_page_proxy, network
from ...core import credentials, my_key, pairing, tunnels
from ...core.text import t
from ..hub import hub
from ..server import method
from .pairing import svg


def _chosen(cluster: str) -> str:
    return hub().session(cluster).cfg.ssh_key if cluster else ""


@method("keys.mine")
def mine(cluster: str = "") -> dict | None:
    """The key this cluster signs in with: the one you picked for it, else the one ssh finds by itself."""
    key = my_key.find(_chosen(cluster))
    return key.json() if key else None


PAGE_WAIT = 1.0  # seconds: the screen asks every second


@method("keys.page_reachable", slow=True)
def page_reachable(cluster: str) -> dict:
    """Whether the cluster's key page answers from this computer now: Yale's only does on its network (its name is
    a private Yale address), however you got there: HPC Hub's own VPN, Yale's own VPN app, or campus. Setup asks
    every second and goes on once it does (2026-11-23, owner: "check every second if they got connected")."""
    parts = urlsplit(hub().session(cluster).cfg.key_page)
    if not parts.hostname:
        return {"reachable": False, "via_vpn": False}
    try:
        port = parts.port or (80 if parts.scheme == "http" else 443)
    except ValueError:  # quiet: a port that isn't a number can't be reached, which is the answer
        return {"reachable": False, "via_vpn": False}
    local = tunnels.local_port(parts.hostname, port)
    if local and network.reachable("127.0.0.1", local, timeout=PAGE_WAIT):
        return {"reachable": True, "via_vpn": True}
    return {"reachable": network.reachable(parts.hostname, port, timeout=PAGE_WAIT), "via_vpn": False}


@method("keys.page_open")
def page_open(cluster: str) -> dict:
    """URL of the cluster's key page and, when routed through HPC Hub's no-admin VPN, the local HTTP CONNECT proxy.
    Opening it counts as adding your key now (key_added.py): a refused key says to wait for a while."""
    url = hub().session(cluster).cfg.key_page
    key_added.added(cluster)
    return {"url": url, "proxy": key_page_proxy.proxy_url_for(url)}


@method("keys.added")
def added(cluster: str) -> None:
    """You said you added your key on the cluster's key page (I pasted it, I already added this key): the cluster
    may take a while to pick it up, which a refused Connect says for a while (key_added.py)."""
    hub().session(cluster)  # a cluster that is there
    key_added.added(cluster)


@method("keys.create")
def create() -> dict:
    """A new key, unless there is one: then that one (yours is never replaced)."""
    key = my_key.find()
    return (key or my_key.create()).json()


@method("keys.qr")
def qr(cluster: str = "") -> str | None:
    """The public key this cluster signs in with as a QR code (SVG), so a computer can read it off the phone."""
    key = my_key.find(_chosen(cluster))
    return svg(pairing.matrix(key.public)) if key else None


@method("keys.use")
def use(cluster: str, path: str, temporary: bool = False) -> dict:
    """Sign in to this cluster with a key you already have (its private key file). Saved with the cluster.
    temporary: the file picker's copy (the phone), which is kept in ~/.ssh first."""
    key = my_key.load(my_key.adopt(path) if temporary else path)
    hub().session(cluster).cfg.ssh_key = key.path
    hub().save_clusters()
    return key.json()


@method("keys.test", slow=True)
def test(cluster: str, username: str) -> dict:
    """Try a sign-in with only the key and no prompts. {ok, text, kind, reason, last}. The screen only asks once
    there are a key and a username."""
    cfg = hub().session(cluster).cfg
    key = my_key.find(cfg.ssh_key)
    # as Connect will use it (logins.set_login); a server's as typed
    username = username.strip() if cfg.is_server else credentials.cluster_username(cfg.host, username)
    if not key or not username:
        raise ValueError(t("backend.keys.keyAndUsernameFirst"))
    # tried, an email got "not picked up yet", which it never will be (2026-12-16)
    if "@" in username and not cfg.is_server:
        raise ValueError(t("backend.keys.emailNotId", who=cfg.who,
                           label=cfg.username_label or t("backend.connect.usernameWord")))
    from ...core import new_host_key  # only now: it loads asyncssh
    new_host_key.settle(cfg, username, lambda found: hub().trust_server(cfg, found))
    if tunnels.local_port(cfg.host, cfg.port):
        return my_key.test_asyncssh(key, username.strip(), cfg).json()
    result = my_key.test(key, username.strip(), cfg.host, cfg.port, cfg.who, cfg.vpn.enabled)
    if result.reason == "no_ssh":
        result = my_key.test_asyncssh(key, username.strip(), cfg)
    return result.json()
