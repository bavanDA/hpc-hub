"""Claude on a cluster with an API key that stays in this computer's keyring (agents/key_links.py): saving the key,
what each tab used, and Stop."""

import subprocess
import time

from ...agents import key_links, key_proxy, key_relay
from ...agents.key_links import LINKS
from ...core import credentials
from ...core.text import t
from ...files import remote_fs
from ..hub import DISCONNECTED, hub
from ..server import method

MOST_DOLLARS, MOST_HOURS = 500, 72


def limits(c, key: dict) -> None:
    """The start window's choice into the agent's settings: {here, dollars, hours}."""
    here, dollars, hours = key.get("here"), key.get("dollars", c.key_dollars), key.get("hours", c.key_hours)
    if not isinstance(here, bool) or isinstance(dollars, bool) or isinstance(hours, bool) \
            or not isinstance(dollars, int) or not isinstance(hours, int) \
            or not (1 <= dollars <= MOST_DOLLARS and 1 <= hours <= MOST_HOURS):
        raise ValueError(t("backend.agentKey.badLimits", dollars=MOST_DOLLARS, hours=MOST_HOURS))
    c.key_here, c.key_dollars, c.key_hours = here, dollars, hours


def check() -> None:
    """Before a node is asked for: is there a key at all?"""
    if not key_links.saved():
        raise RuntimeError(t("backend.agentKey.noKey"))


def give(s, cluster: str, node: str, tab: str, title: str, c) -> None:
    """A new pass for the tab, and a link to its node that answers. Nothing is left of it when that fails."""
    check()
    seconds = c.key_hours * 3600
    p = key_proxy.Pass(cluster, tab, title, float(c.key_dollars), time.time() + seconds, node)
    try:
        LINKS.open(p, lambda: s.ssh if s.connected else None)
        remote_fs.pipe(s.ssh, key_relay.WRITE, [tab],
                       key_relay.tab_file(p.token, key_links.link_name(node), seconds), timeout=60)
        LINKS.add(p)
    except remote_fs.FsError as e:
        raise RuntimeError(t("backend.agentKey.notWritten", error=str(e))) from e
    finally:
        LINKS.give_up(p)  # nothing, once it was added


def has(s, tab: str) -> bool:
    """Whether the tab's Claude was started with the key here (also by an HPC Hub that has closed since)."""
    return "here" in s.ssh.run(key_relay.has_file(tab), timeout=30).stdout.split()


def had(s, chat_id: str) -> bool:
    """Whether this chat's last tab used the key here: a chat you continue goes on with what you chose for it."""
    return "here" in s.ssh.run(key_relay.had_file(chat_id[:8]), timeout=30).stdout.split()


def ended(s, cluster: str, tab: str) -> None:
    """The tab is gone: so is its pass, and its file there."""
    if LINKS.stop(cluster, tab):
        s.ssh.run(key_relay.remove(tab), timeout=30)


def not_here(s, chat_id: str) -> None:
    """The chat starts without the key: no file from before says otherwise when you restart or continue it."""
    s.ssh.run(key_relay.forget(chat_id[:8]), timeout=30)


@method("agent_keys.state")
def state() -> dict:
    """{saved, store, tabs}: is a key saved and where, and each tab that has a pass with what it used (dollars)."""
    return {"saved": bool(key_links.saved()), "store": credentials.store_name(),
            "tabs": [{"cluster": p.cluster, "tab": p.tab, "title": p.title, "spent": round(p.spent, 4),
                      "dollars": p.dollars, "ends": p.ends, "over": p.over} for p in LINKS.live()]}


@method("agent_keys.save")
def save(key: str) -> dict:
    key_links.save(key)
    return state()


@method("agent_keys.forget")
def forget() -> dict:
    """Takes the key out of the keyring; no tab can use it any more."""
    LINKS.stop()
    credentials.clear(*key_links.KEY)
    return state()


@method("agent_keys.stop")
def stop(cluster: str, tab: str) -> dict:
    """The tab can't use the key any more; the tab itself stays."""
    LINKS.stop(cluster, tab)
    s = hub().session(cluster)
    hub().log(s, f"{tab} can't use the API key any more")
    if s.connected:
        try:  # so that Claude there says why, instead of trying again
            remote_fs.pipe(s.ssh, key_relay.WRITE, [tab], key_relay.tab_file("-", key_relay.STOPPED), timeout=30)
        except (remote_fs.FsError, OSError, subprocess.SubprocessError) as e:
            hub().log(s, f"Claude there couldn't be told: {type(e).__name__}: {e}")
    return state()


DISCONNECTED.append(lambda cluster: LINKS.stop(cluster) and None)
